"""Addons Stremio do próprio usuário (IndexaBR, ProwJack, DebridBR, etc.).

Cada pessoa cola a URL de instalação que já configurou no addon, com a sua
chave de debrid ou o seu Jackett dentro. A URL é segredo: fica cifrada na
configuração privada e nunca vai para log, URL de reprodução ou mensagem de erro.

O servidor busca `{URL}/stream/...` em nome do usuário, então o endereço é
tratado como entrada hostil (SSRF): só `https` na porta 443, só nome de domínio
público, o DNS é resolvido aqui e a conexão é feita no IP validado, sem seguir
redirecionamentos.
"""

from __future__ import annotations

import asyncio
import contextvars
import hashlib
import ipaddress
import json
import logging
import re
import socket
import time
from collections import OrderedDict
from dataclasses import dataclass
from urllib.parse import unquote, urlsplit

import httpx

from app.info_hash import normalize_info_hash
from app.models.config import settings
from app.models.torrent import StreamResult
from app.services.labeler import ADDON_LABEL

logger = logging.getLogger(__name__)

# O httpx registra a URL de cada requisição em INFO, e aqui o caminho da URL é a
# chave de debrid do usuário. Enquanto uma chamada a um addon dele está em curso,
# os registros de rede da biblioteca são descartados (o contexto segue a tarefa).
_SILENCE_NETWORK_LOGS: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "addon_silence_network_logs", default=False
)


class _DropWhileCallingAddon(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        return not _SILENCE_NETWORK_LOGS.get()


for _name in ("httpx", "httpcore"):
    _network_logger = logging.getLogger(_name)
    if not any(isinstance(f, _DropWhileCallingAddon) for f in _network_logger.filters):
        _network_logger.addFilter(_DropWhileCallingAddon())

MAX_ADDONS = 5
MAX_URL_LENGTH = 600
MAX_BODY_BYTES = 1_048_576
MAX_STREAMS_PER_ADDON = 15
CACHE_TTL_SECONDS = 180
MAX_CACHE_ENTRIES = 256
_HOST_RE = re.compile(r"^(?=.{4,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")
_BLOCKED_SUFFIXES = (".local", ".localhost", ".internal", ".lan", ".home", ".corp", ".intranet", ".arpa")
_PATH_RE = re.compile(r"^/[A-Za-z0-9._~%!$&'()*+,;=:@/-]*$")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_CONTROL_KEEP_NEWLINE = re.compile(r"[\x00-\x09\x0b-\x1f\x7f]")
_ID_RE = re.compile(r"^tt[0-9]{7,10}(?::[0-9]{1,4}:[0-9]{1,4})?$")


class AddonError(Exception):
    """Mensagem segura para o usuário e para log: nunca contém a URL."""

    def __init__(self, message: str, *, status: int = 422) -> None:
        super().__init__(message)
        self.message = message
        self.status = status


@dataclass(frozen=True, slots=True)
class AddonRef:
    host: str
    base_path: str  # caminho da instalação, sem /manifest.json e sem barra final

    @property
    def fingerprint(self) -> str:
        return hashlib.sha256(f"{self.host}{self.base_path}".encode()).hexdigest()[:20]


def parse_addon_url(text: str) -> AddonRef:
    """Aceita `https://…/manifest.json` e `stremio://…/manifest.json`."""
    candidate = (text or "").strip()
    if candidate.lower().startswith("stremio://"):
        candidate = "https://" + candidate[len("stremio://"):]
    invalid = AddonError("URL de addon inválida. Cole a URL de instalação (…/manifest.json).")
    if not candidate or len(candidate) > MAX_URL_LENGTH or any(c.isspace() for c in candidate):
        raise invalid
    try:
        parts = urlsplit(candidate)
        port = parts.port
    except ValueError:
        raise invalid from None
    host = (parts.hostname or "").lower()
    if (
        parts.scheme != "https"
        or parts.username is not None
        or parts.password is not None
        or port not in (None, 443)
        or parts.query
        or parts.fragment
        or not parts.path.endswith("/manifest.json")
    ):
        raise invalid
    if not _HOST_RE.fullmatch(host) or host.endswith(_BLOCKED_SUFFIXES):
        raise AddonError("O endereço do addon precisa ser um domínio público (sem IP nem rede local).")
    path = parts.path[: -len("/manifest.json")]
    decoded = unquote(path)
    if (
        (path and not _PATH_RE.fullmatch(path))
        or ".." in decoded.split("/")
        or "\\" in decoded
        or _CONTROL.search(decoded)
        or "//" in path
        or path.endswith("/")
    ):
        raise invalid
    return AddonRef(host=host, base_path=path)


# ── rede ──


def _is_public(address: str) -> bool:
    try:
        ip = ipaddress.ip_address(address.split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return ip.is_global and not ip.is_multicast


async def resolve_public(host: str) -> str:
    """IP validado do domínio; recusa se QUALQUER endereço resolvido for não público."""
    loop = asyncio.get_running_loop()
    try:
        infos = await loop.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    except OSError:
        raise AddonError("Não foi possível resolver o endereço do addon.", status=502) from None
    addresses = sorted({info[4][0] for info in infos}, key=lambda a: (":" in a, a))
    if not addresses or not all(_is_public(a) for a in addresses):
        raise AddonError("O endereço do addon aponta para uma rede não pública.")
    return addresses[0]


class AddonClient:
    def __init__(self, transport: httpx.AsyncBaseTransport | None = None, resolver=None) -> None:
        self._transport = transport
        self._resolve = resolver or resolve_public

    async def get_json(self, ref: AddonRef, path: str, timeout: float) -> dict:
        ip = await self._resolve(ref.host)
        netloc = f"[{ip}]" if ":" in ip else ip
        url = f"https://{netloc}{ref.base_path}{path}"
        kwargs = {"transport": self._transport} if self._transport else {}
        silence = _SILENCE_NETWORK_LOGS.set(True)
        try:
            async with httpx.AsyncClient(
                timeout=timeout, follow_redirects=False, **kwargs
            ) as client:
                request = client.build_request(
                    "GET",
                    url,
                    headers={"Host": ref.host, "Accept": "application/json"},
                    # A conexão vai ao IP validado; o certificado é conferido contra o domínio.
                    extensions={"sni_hostname": ref.host},
                )
                response = await client.send(request, stream=True)
                try:
                    if response.status_code != 200:
                        raise AddonError(
                            f"O addon respondeu HTTP {response.status_code}.", status=502
                        )
                    body = bytearray()
                    async for chunk in response.aiter_raw():
                        body.extend(chunk)
                        if len(body) > MAX_BODY_BYTES:
                            raise AddonError("A resposta do addon é grande demais.", status=502)
                finally:
                    await response.aclose()
        except httpx.HTTPError as exc:
            logger.warning("[ADDON] falha de rede (%s): %s", ref.host, type(exc).__name__)
            raise AddonError("Não foi possível falar com o addon.", status=502) from None
        finally:
            _SILENCE_NETWORK_LOGS.reset(silence)
        try:
            data = json.loads(bytes(body))
        except (ValueError, RecursionError):
            raise AddonError("Resposta do addon inválida.", status=502) from None
        if not isinstance(data, dict):
            raise AddonError("Resposta do addon inválida.", status=502)
        return data

    async def manifest(self, ref: AddonRef) -> dict:
        """{'name', 'types'} do addon, exigindo que ele ofereça streams."""
        data = await self.get_json(ref, "/manifest.json", settings.USER_ADDON_TIMEOUT_SECONDS + 2)
        resources = data.get("resources")
        names = {
            (r if isinstance(r, str) else r.get("name"))
            for r in (resources if isinstance(resources, list) else [])
            if isinstance(r, (str, dict))
        }
        if "stream" not in names:
            raise AddonError("Esse addon não oferece streams (não é um addon de fontes).")
        name = data.get("name")
        types = data.get("types")
        return {
            "name": _clean(name, 60) if isinstance(name, str) else ref.host,
            "types": [t for t in (types if isinstance(types, list) else []) if t in ("movie", "series")],
        }


# ── streams ──


def _clean(value: str, limit: int) -> str:
    return _CONTROL.sub(" ", value).strip()[:limit]


def _multiline(value: str, limit: int) -> str:
    return _CONTROL_KEEP_NEWLINE.sub(" ", value).strip()[:limit]


def _first_line(value: object, limit: int) -> str:
    if not isinstance(value, str):
        return ""
    return _clean(value.strip().splitlines()[0] if value.strip() else "", limit)


def _hints(raw: object) -> dict:
    """Só dicas inofensivas e de tipo conferido; cabeçalhos de proxy ficam de fora."""
    if not isinstance(raw, dict):
        return {}
    out: dict = {}
    binge = raw.get("bingeGroup")
    if isinstance(binge, str) and binge:
        out["bingeGroup"] = _clean(binge, 100)
    filename = raw.get("filename")
    if isinstance(filename, str) and filename:
        out["filename"] = _clean(filename, 255)
    size = raw.get("videoSize")
    if isinstance(size, int) and not isinstance(size, bool) and size > 0:
        out["videoSize"] = size
    if raw.get("notWebReady") is True:
        out["notWebReady"] = True
    return out


def _stream_url(value: object) -> str | None:
    if not isinstance(value, str) or len(value) > 2048 or any(c.isspace() for c in value):
        return None
    try:
        parts = urlsplit(value)
    except ValueError:
        return None
    if parts.scheme != "https" or not parts.hostname or parts.username or parts.password:
        return None
    return value


def parse_streams(
    data: dict, *, type: str, imdb_id: str, stremio_id: str, fallback_label: str
) -> list[StreamResult]:
    raw = data.get("streams")
    if not isinstance(raw, list):
        return []
    out: list[StreamResult] = []
    seen: set[str] = set()
    for item in raw[: settings.MAX_UPSTREAM_STREAMS]:
        if not isinstance(item, dict):
            continue
        if item.get("type") and item["type"] != type:
            continue
        if item.get("metaId") and item["metaId"] not in (imdb_id, stremio_id):
            continue
        label = _first_line(item.get("name"), 60) or fallback_label
        details = item.get("title") or item.get("description")
        title = _multiline(details, 400) if isinstance(details, str) and details.strip() else label
        name = f"{ADDON_LABEL} • {label}"
        info_hash = normalize_info_hash(item.get("infoHash"))
        if info_hash:
            file_idx = item.get("fileIdx")
            file_idx = file_idx if isinstance(file_idx, int) and not isinstance(file_idx, bool) and file_idx >= 0 else None
            key = f"hash:{info_hash}:{file_idx}"
            sources = item.get("sources")
            stream = StreamResult(
                name=name,
                title=title,
                infoHash=info_hash,
                fileIdx=file_idx,
                sources=[
                    s for s in (sources[:30] if isinstance(sources, list) else [])
                    if isinstance(s, str) and s.startswith(("tracker:", "dht:")) and len(s) < 300
                ] or None,
                behaviorHints=_hints(item.get("behaviorHints")),
            )
        else:
            url = _stream_url(item.get("url"))
            if url is None:
                continue
            key = f"url:{url}"
            stream = StreamResult(
                name=name, title=title, url=url, behaviorHints=_hints(item.get("behaviorHints"))
            )
        if key in seen:
            continue
        seen.add(key)
        out.append(stream)
        if len(out) >= MAX_STREAMS_PER_ADDON:
            break
    return out


class UserAddons:
    def __init__(self, client: AddonClient | None = None) -> None:
        self.client = client or AddonClient()
        self._cache: OrderedDict[str, tuple[float, list[StreamResult]]] = OrderedDict()

    async def streams(
        self, raw_url: str, *, type: str, stremio_id: str, imdb_id: str
    ) -> list[StreamResult]:
        """Streams de um addon do usuário. AddonError nunca cita a URL."""
        if type not in ("movie", "series") or not _ID_RE.fullmatch(stremio_id):
            return []
        ref = parse_addon_url(raw_url)
        key = f"{ref.fingerprint}:{type}:{stremio_id}"
        cached = self._cache.get(key)
        if cached and cached[0] > time.monotonic():
            return [s.model_copy(deep=True) for s in cached[1]]
        data = await self.client.get_json(
            ref, f"/stream/{type}/{stremio_id}.json", settings.USER_ADDON_TIMEOUT_SECONDS
        )
        found = parse_streams(
            data, type=type, imdb_id=imdb_id, stremio_id=stremio_id, fallback_label=ref.host
        )
        self._cache[key] = (time.monotonic() + CACHE_TTL_SECONDS, found)
        self._cache.move_to_end(key)
        while len(self._cache) > MAX_CACHE_ENTRIES:
            self._cache.popitem(last=False)
        return [s.model_copy(deep=True) for s in found]


user_addons = UserAddons()
addon_client = user_addons.client
