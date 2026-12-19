"""Pastas compartilhadas do Mega (somente leitura, sem login).

Uma pasta compartilhada do Mega tem um link com a chave de leitura dentro dele
(`https://mega.nz/folder/ID#CHAVE`). Quem tem o link lê aquela pasta e mais nada;
não existe senha nem conta envolvida. O link é um segredo: fica cifrado na
configuração privada e nunca vai para URL de reprodução, log ou resposta.

Protocolo (confirmado com a implementação de referência `mega.py`): os nomes e
as chaves de cada nó vêm cifrados em AES com a chave do link; o conteúdo é
AES-CTR com a chave do arquivo. O tamanho e o `Range` são tratados por nós.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import re
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import urlsplit

import httpx
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from app.services.drive_library import _EXTENSION, DriveFile, match_library

logger = logging.getLogger(__name__)

API_URL = "https://g.api.mega.co.nz/cs"
MAX_LINKS = 3
MAX_NODES = 20000
MAX_FOLDER_DEPTH = 3
INDEX_TTL_SECONDS = 900
MAX_CACHED_INDEXES = 32
URL_TTL_SECONDS = 300
MAX_RESULTS = 5
HTTP_TIMEOUT_SECONDS = 12.0
_HOST_SUFFIXES = (".mega.co.nz", ".mega.nz")
_HANDLE = r"[A-Za-z0-9_-]{8}"
_KEY = r"[A-Za-z0-9_-]{22}"
_NEW_LINK = re.compile(rf"^(?P<h>{_HANDLE})$")
_LEGACY_FRAGMENT = re.compile(rf"^F!(?P<h>{_HANDLE})!(?P<k>{_KEY})(?:!.*)?$")
_NEW_FRAGMENT = re.compile(rf"^(?P<k>{_KEY})(?:/.*)?$")
_NEW_PATH = re.compile(rf"^/folder/(?P<h>{_HANDLE})/?$")
_LINK_HOSTS = {"mega.nz", "www.mega.nz", "mega.co.nz", "www.mega.co.nz"}

# Códigos de erro da API (negativos). Só os que tratamos de modo distinto.
ERR_AGAIN = -3
ERR_NOT_FOUND = -9
ERR_BLOCKED = -16
ERR_OVER_QUOTA = -17


class MegaError(Exception):
    """Falha no Mega. A mensagem é segura para mostrar ao usuário e para log."""

    def __init__(self, message: str, *, status: int = 502, retry_after: int | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.status = status
        self.retry_after = retry_after


@dataclass(frozen=True, slots=True)
class FolderLink:
    handle: str
    key: bytes  # 16 bytes

    @property
    def key_b64(self) -> str:
        return _b64e(self.key)

    @property
    def fingerprint(self) -> str:
        """Identifica a pasta nos caches em memória sem guardar a chave em claro."""
        return f"{self.handle}:{self.key_b64[:6]}"


# ── base64 e AES ──


def _b64d(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _b64e(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _ecb_decrypt(key: bytes, data: bytes) -> bytes:
    """Cada bloco de 16 bytes é cifrado sozinho (CBC com IV zero por bloco = ECB)."""
    decryptor = Cipher(algorithms.AES(key), modes.ECB()).decryptor()  # noqa: S305
    return decryptor.update(data) + decryptor.finalize()


def _decrypt_attributes(data: bytes, key: bytes) -> dict | None:
    if not data or len(data) % 16:
        return None
    decryptor = Cipher(algorithms.AES(key), modes.CBC(b"\0" * 16)).decryptor()
    text = (decryptor.update(data) + decryptor.finalize()).rstrip(b"\0")
    if not text.startswith(b'MEGA{"'):
        return None
    try:
        parsed = json.loads(text[4:].decode("utf-8"))
    except (UnicodeError, ValueError):
        return None
    return parsed if isinstance(parsed, dict) else None


def file_cipher_key(node_key: bytes) -> tuple[bytes, bytes]:
    """(chave AES de 16 bytes, nonce de 8 bytes) a partir da chave de 32 bytes do arquivo."""
    aes_key = bytes(a ^ b for a, b in zip(node_key[:16], node_key[16:32], strict=True))
    return aes_key, node_key[16:24]


def ctr_decryptor(node_key: bytes, offset: int):
    """Decifrador AES-CTR posicionado em `offset` (múltiplo de 16)."""
    aes_key, nonce = file_cipher_key(node_key)
    counter = nonce + (offset // 16).to_bytes(8, "big")
    return Cipher(algorithms.AES(aes_key), modes.CTR(counter)).decryptor()


# ── link ──


def parse_folder_link(text: str) -> FolderLink:
    """Aceita `mega.nz/folder/ID#CHAVE` e o formato antigo `#F!ID!CHAVE`."""
    candidate = (text or "").strip()
    if len(candidate) > 300 or any(c.isspace() for c in candidate):
        raise MegaError("Link do Mega inválido.", status=422)
    try:
        parts = urlsplit(candidate)
    except ValueError:
        raise MegaError("Link do Mega inválido.", status=422) from None
    if parts.scheme != "https" or (parts.hostname or "").lower() not in _LINK_HOSTS:
        raise MegaError("Use o link de pasta compartilhada (https://mega.nz/folder/...).", status=422)
    legacy = _LEGACY_FRAGMENT.match(parts.fragment)
    if legacy:
        handle, key = legacy["h"], legacy["k"]
    else:
        path, fragment = _NEW_PATH.match(parts.path), _NEW_FRAGMENT.match(parts.fragment)
        if not path or not fragment:
            raise MegaError(
                "Esse link não é de uma pasta compartilhada do Mega (com a chave após o #).",
                status=422,
            )
        handle, key = path["h"], fragment["k"]
    return FolderLink(handle, _b64d(key))


# ── índice ──


@dataclass(frozen=True, slots=True)
class MegaIndex:
    link: FolderLink
    files: list[DriveFile]  # `id` = handle do arquivo
    keys: dict[str, bytes]  # handle do arquivo -> chave de 32 bytes


def _pick_key(k_field: str, handle: str) -> bytes | None:
    """Parte cifrada da chave do nó: "dono:chave" (ou várias separadas por "/")."""
    pieces = [p for p in k_field.split("/") if ":" in p]
    chosen = next((p for p in pieces if p.split(":", 1)[0] == handle), pieces[-1] if pieces else None)
    if chosen is None:
        return None
    try:
        return _b64d(chosen.split(":", 1)[1])
    except ValueError:
        return None


def build_index(link: FolderLink, nodes: list[dict]) -> MegaIndex:
    folders: dict[str, tuple[str, str | None]] = {}
    pending_files: list[tuple[str, str | None, str, int | None, bytes]] = []
    for node in nodes[:MAX_NODES]:
        if not isinstance(node, dict):
            continue
        handle, kind = node.get("h"), node.get("t")
        k_field, attrs = node.get("k"), node.get("a")
        if not all(isinstance(v, str) for v in (handle, k_field, attrs)) or kind not in (0, 1):
            continue
        encrypted = _pick_key(k_field, handle)
        if encrypted is None or len(encrypted) % 16 or len(encrypted) not in (16, 32):
            continue
        node_key = _ecb_decrypt(link.key, encrypted)
        if kind == 1:
            attr_key = node_key[:16]
        elif len(node_key) == 32:
            attr_key = file_cipher_key(node_key)[0]
        else:
            continue
        try:
            decoded = _decrypt_attributes(_b64d(attrs), attr_key)
        except ValueError:
            continue
        name = decoded.get("n") if decoded else None
        if not isinstance(name, str) or not name:
            continue
        parent = node.get("p") if isinstance(node.get("p"), str) else None
        if kind == 1:
            folders[handle] = (name, parent)
        elif _EXTENSION.search(name):
            size = node.get("s")
            pending_files.append(
                (handle, parent, name, size if isinstance(size, int) and size > 0 else None, node_key)
            )

    def path_of(parent: str | None) -> tuple[str, ...]:
        names: list[str] = []
        seen: set[str] = set()
        while parent and parent in folders and parent not in seen and len(names) < MAX_FOLDER_DEPTH:
            seen.add(parent)
            name, parent = folders[parent]
            names.append(name)
        return tuple(names)

    files: list[DriveFile] = []
    keys: dict[str, bytes] = {}
    for handle, parent, name, size, node_key in pending_files:
        files.append(DriveFile(handle, name, size, None, path_of(parent)))
        keys[handle] = node_key
    return MegaIndex(link, files, keys)


class MegaClient:
    """Cliente mínimo da API pública do Mega para pastas compartilhadas."""

    def __init__(self, client_factory: Callable[[], httpx.AsyncClient] | None = None) -> None:
        self._client_factory = client_factory or (
            lambda: httpx.AsyncClient(timeout=HTTP_TIMEOUT_SECONDS, follow_redirects=False)
        )
        self._seq = int(time.time()) % 1_000_000

    async def command(self, folder_handle: str, command: dict) -> dict:
        for attempt in (1, 2, 3):
            self._seq += 1
            try:
                async with self._client_factory() as client:
                    response = await client.post(
                        API_URL,
                        params={"id": str(self._seq), "n": folder_handle},
                        content=json.dumps([command]),
                    )
            except httpx.HTTPError as exc:
                logger.warning("[MEGA] falha de rede: %s", type(exc).__name__)
                raise MegaError("Não foi possível falar com o Mega.") from None
            if response.status_code != 200:
                raise MegaError(f"O Mega respondeu HTTP {response.status_code}.")
            try:
                data = response.json()
            except ValueError:
                raise MegaError("Resposta do Mega inválida.") from None
            code = data if isinstance(data, int) else data[0] if isinstance(data, list) and data and isinstance(data[0], int) else None
            if code == ERR_AGAIN and attempt < 3:
                await asyncio.sleep(0.4 * attempt)
                continue
            if code is not None:
                raise _api_error(code)
            if isinstance(data, list) and data and isinstance(data[0], dict):
                return data[0]
            raise MegaError("Resposta do Mega inválida.")
        raise MegaError("O Mega está instável. Tente de novo.", status=503)

    async def list_folder(self, link: FolderLink) -> MegaIndex:
        data = await self.command(link.handle, {"a": "f", "c": 1, "r": 1})
        nodes = data.get("f")
        if not isinstance(nodes, list):
            raise MegaError("O Mega não devolveu a lista da pasta.")
        return build_index(link, nodes)

    async def download_url(self, folder_handle: str, file_handle: str) -> tuple[str, int | None]:
        data = await self.command(folder_handle, {"a": "g", "g": 1, "n": file_handle})
        url, size = data.get("g"), data.get("s")
        if not isinstance(url, str) or not _url_ok(url):
            raise MegaError("O Mega não liberou o arquivo.")
        return url, size if isinstance(size, int) and size >= 0 else None


def _url_ok(url: str) -> bool:
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    host = (parts.hostname or "").lower()
    return parts.scheme == "https" and host.endswith(_HOST_SUFFIXES)


def _api_error(code: int) -> MegaError:
    if code in (ERR_NOT_FOUND, -2, -11):
        return MegaError("Pasta ou arquivo não encontrado no Mega (link apagado ou inválido).", status=404)
    if code == ERR_BLOCKED:
        return MegaError("O Mega bloqueou esse conteúdo.", status=404)
    if code == ERR_OVER_QUOTA:
        return MegaError(
            "O Mega limitou a transferência deste servidor por um tempo. Tente mais tarde.",
            status=503,
            retry_after=600,
        )
    return MegaError(f"O Mega recusou o pedido (código {code}).")


class MegaLibrary:
    """Índice em memória das pastas (15 min) e busca por título."""

    def __init__(self, client: MegaClient | None = None) -> None:
        self.client = client or MegaClient()
        self._indexes: OrderedDict[str, tuple[float, MegaIndex]] = OrderedDict()
        self._building: dict[str, asyncio.Task[MegaIndex]] = {}

    async def index(self, link: FolderLink) -> MegaIndex:
        key = link.fingerprint
        cached = self._indexes.get(key)
        if cached and cached[0] > time.monotonic():
            self._indexes.move_to_end(key)
            return cached[1]
        task = self._building.get(key)
        if task is None:
            task = asyncio.create_task(self.client.list_folder(link))
            self._building[key] = task
            task.add_done_callback(lambda t: self._finish(key, t))
        return await asyncio.shield(task)

    def _finish(self, key: str, task: asyncio.Task[MegaIndex]) -> None:
        self._building.pop(key, None)
        if task.cancelled() or task.exception() is not None:
            return
        self._indexes[key] = (time.monotonic() + INDEX_TTL_SECONDS, task.result())
        self._indexes.move_to_end(key)
        while len(self._indexes) > MAX_CACHED_INDEXES:
            self._indexes.popitem(last=False)

    async def find(
        self,
        link: FolderLink,
        *,
        titles: list[str],
        year: int | None,
        type: str,
        season: int | None = None,
        episode: int | None = None,
    ) -> list[tuple[DriveFile, bytes, str]]:
        """[(arquivo, chave do arquivo, handle da pasta)] dos que casam com o título."""
        index = await self.index(link)
        matched = match_library(
            index.files, titles=titles, year=year, type=type, season=season, episode=episode
        )
        return [(f, index.keys[f.id], link.handle) for f in matched if f.id in index.keys][:MAX_RESULTS]


mega_client = MegaClient()
mega_library = MegaLibrary(mega_client)
