"""Reprodução de arquivos do Mega pelo servidor: busca o conteúdo cifrado e decifra no caminho."""

from __future__ import annotations

import logging
import re
import time
from collections.abc import AsyncIterator

import httpx

from app.models.config import settings
from app.services.configuration_store import ConfigurationCorruptError, open_json, seal_json
from app.services.drive_playback import OpenedStream, PlaybackError
from app.services.mega import (
    MegaClient,
    MegaError,
    _b64d,
    _b64e,
    ctr_decryptor,
    mega_client,
)

logger = logging.getLogger(__name__)

_HANDLE_RE = re.compile(r"^[A-Za-z0-9_-]{8}$")
_RANGE_RE = re.compile(r"^bytes=(\d*)-(\d*)$")
CHUNK_SIZE = 256 * 1024
URL_TTL_SECONDS = 300
BLOCK = 16


def make_play_token(folder_handle: str, file_handle: str, node_key: bytes, size: int) -> str:
    exp = int(time.time()) + settings.DRIVE_PLAY_LINK_TTL_SECONDS
    return seal_json(
        {"m": folder_handle, "n": file_handle, "k": _b64e(node_key), "s": size, "e": exp}
    )


def read_play_token(token: str) -> tuple[str, str, bytes, int]:
    """(pasta, arquivo, chave do arquivo, tamanho); PlaybackError 404 se inválido ou vencido."""
    bad = PlaybackError(404, "Link de reprodução inválido ou expirado.")
    try:
        data = open_json(token)
    except ConfigurationCorruptError:
        raise bad from None
    folder, handle, key, size, exp = (data.get(k) for k in ("m", "n", "k", "s", "e"))
    if (
        not isinstance(folder, str)
        or not _HANDLE_RE.fullmatch(folder)
        or not isinstance(handle, str)
        or not _HANDLE_RE.fullmatch(handle)
        or not isinstance(key, str)
        or not isinstance(size, int)
        or isinstance(size, bool)
        or size <= 0
        or not isinstance(exp, int)
        or exp < time.time()
    ):
        raise bad
    try:
        node_key = _b64d(key)
    except ValueError:
        raise bad from None
    if len(node_key) != 32:
        raise bad
    return folder, handle, node_key, size


def resolve_range(header: str | None, size: int) -> tuple[int, int, bool]:
    """(primeiro, último, é_parcial). Levanta 416 quando o intervalo não cabe no arquivo."""
    match = _RANGE_RE.fullmatch(header or "")
    if not match or (not match[1] and not match[2]):
        return 0, size - 1, False
    if not match[1]:  # "-N": os últimos N bytes
        count = int(match[2])
        if count == 0:
            raise PlaybackError(416, "Intervalo inválido.")
        return max(0, size - count), size - 1, True
    first = int(match[1])
    last = min(int(match[2]), size - 1) if match[2] else size - 1
    if first >= size or last < first:
        raise PlaybackError(416, "Intervalo fora do arquivo.")
    return first, last, True


class MegaPlayback:
    def __init__(self, client: MegaClient = mega_client, client_factory=None) -> None:
        self._client = client
        self._client_factory = client_factory or (
            lambda: httpx.AsyncClient(
                timeout=httpx.Timeout(15.0, read=60.0), follow_redirects=False
            )
        )
        self._urls: dict[tuple[str, str], tuple[float, str]] = {}
        self.active = 0

    async def _url(self, folder: str, handle: str) -> str:
        key = (folder, handle)
        cached = self._urls.get(key)
        if cached and cached[0] > time.monotonic():
            return cached[1]
        try:
            url, _size = await self._client.download_url(folder, handle)
        except MegaError as exc:
            raise PlaybackError(exc.status, exc.message, exc.retry_after) from None
        if len(self._urls) > 256:
            self._urls.clear()
        self._urls[key] = (time.monotonic() + URL_TTL_SECONDS, url)
        return url

    async def open(
        self, folder: str, handle: str, node_key: bytes, size: int, range_header: str | None
    ) -> OpenedStream:
        first, last, partial = resolve_range(range_header, size)
        if self.active >= max(1, settings.MEGA_MAX_CONCURRENT_STREAMS):
            raise PlaybackError(503, "Muitas reproduções em andamento. Tente de novo.", 5)
        self.active += 1
        client = self._client_factory()
        response: httpx.Response | None = None
        released = False

        async def release() -> None:
            nonlocal released
            if released:
                return
            released = True
            self.active -= 1
            if response is not None:
                await response.aclose()
            await client.aclose()

        try:
            aligned = first - first % BLOCK
            base = await self._url(folder, handle)
            # O arquivo inteiro usa a URL pura; um trecho, o sufixo /início-fim (fim incluído).
            url = base if aligned == 0 and last == size - 1 else f"{base}/{aligned}-{last}"
            try:
                response = await client.send(client.build_request("GET", url), stream=True)
            except httpx.HTTPError as exc:
                logger.warning("[MEGA] falha de rede na reprodução: %s", type(exc).__name__)
                raise PlaybackError(502, "Não foi possível falar com o Mega.") from None
            if response.status_code == 509 or response.status_code == 429:
                raise PlaybackError(503, "O Mega limitou a transferência. Tente mais tarde.", 600)
            if response.status_code not in (200, 206):
                raise PlaybackError(502, f"O Mega respondeu HTTP {response.status_code}.")
        except BaseException:
            await release()
            raise

        skip = first - aligned
        length = last - first + 1
        decryptor = ctr_decryptor(node_key, aligned)

        async def body() -> AsyncIterator[bytes]:
            remaining, to_skip = length, skip
            try:
                async for chunk in response.aiter_raw(CHUNK_SIZE):
                    plain = decryptor.update(chunk)
                    if to_skip:
                        drop = min(to_skip, len(plain))
                        plain, to_skip = plain[drop:], to_skip - drop
                    if len(plain) > remaining:
                        plain = plain[:remaining]
                    if plain:
                        remaining -= len(plain)
                        yield plain
                    if remaining <= 0:
                        break
            except httpx.HTTPError as exc:
                logger.warning("[MEGA] fluxo interrompido: %s", type(exc).__name__)
            finally:
                await release()

        headers = {
            "Accept-Ranges": "bytes",
            "Content-Length": str(length),
            "Content-Type": "application/octet-stream",
        }
        if partial:
            headers["Content-Range"] = f"bytes {first}-{last}/{size}"
        return OpenedStream(
            status=206 if partial else 200, headers=headers, body=body(), close=release
        )


mega_playback = MegaPlayback()
