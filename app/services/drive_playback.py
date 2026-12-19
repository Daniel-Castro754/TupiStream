"""Reprodução de arquivos do Drive pelo servidor (proxy com suporte a Range).

A URL entregue ao Stremio carrega um token cifrado e com validade, nunca o
token do Google. O servidor busca os bytes com a credencial do usuário e os
repassa; assim funciona em qualquer cliente (inclusive Stremio Web e TV) e a
credencial não sai daqui. Custo: o tráfego do vídeo passa pelo servidor.
"""

from __future__ import annotations

import logging
import re
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass
from urllib.parse import urlsplit

import httpx

from app.models.config import settings
from app.services.configuration_store import ConfigurationCorruptError, open_json, seal_json
from app.services.google_drive import CONNECTION_ID_RE, DriveAuthError, google_drive_auth

logger = logging.getLogger(__name__)

FILES_URL = "https://www.googleapis.com/drive/v3/files"
_FILE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{10,128}$")
# Um único intervalo. Vários intervalos ou sintaxe estranha são ignorados (200 completo).
_RANGE_RE = re.compile(r"^bytes=(?:\d+-\d*|-\d+)$")
_REDIRECT_CODES = {301, 302, 303, 307, 308}
_REDIRECT_HOST_SUFFIXES = (".googleusercontent.com", ".googleapis.com")
_CONTENT_TYPE_RE = re.compile(r"^(?:video|audio)/[A-Za-z0-9.+-]+$")
CHUNK_SIZE = 256 * 1024


class PlaybackError(Exception):
    """Falha ao abrir o arquivo; `status` e `message` são seguros para o cliente."""

    def __init__(self, status: int, message: str, retry_after: int | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.message = message
        self.retry_after = retry_after


def make_play_token(connection_id: str, file_id: str) -> str:
    exp = int(time.time()) + settings.DRIVE_PLAY_LINK_TTL_SECONDS
    return seal_json({"c": connection_id, "f": file_id, "e": exp})


def read_play_token(token: str) -> tuple[str, str]:
    """(connection_id, file_id) de um token válido; PlaybackError 404 caso contrário."""
    try:
        data = open_json(token)
    except ConfigurationCorruptError:
        raise PlaybackError(404, "Link de reprodução inválido ou expirado.") from None
    conn, file_id, exp = data.get("c"), data.get("f"), data.get("e")
    if (
        not isinstance(conn, str)
        or not CONNECTION_ID_RE.fullmatch(conn)
        or not isinstance(file_id, str)
        or not _FILE_ID_RE.fullmatch(file_id)
        or not isinstance(exp, int)
        or exp < time.time()
    ):
        raise PlaybackError(404, "Link de reprodução inválido ou expirado.")
    return conn, file_id


@dataclass
class OpenedStream:
    status: int
    headers: dict[str, str]
    body: AsyncIterator[bytes]
    close: object  # corrotina que libera conexão e vaga


class DrivePlayback:
    def __init__(self, auth=google_drive_auth, client_factory=None) -> None:
        self._auth = auth
        self._client_factory = client_factory or (
            lambda: httpx.AsyncClient(
                timeout=httpx.Timeout(15.0, read=60.0), follow_redirects=False
            )
        )
        self.active = 0

    async def open(
        self, connection_id: str, file_id: str, range_header: str | None
    ) -> OpenedStream:
        if self.active >= max(1, settings.DRIVE_MAX_CONCURRENT_STREAMS):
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
            response = await self._request(client, connection_id, file_id, range_header)
        except BaseException:
            await release()
            raise

        status = response.status_code
        headers = {"Accept-Ranges": "bytes"}
        for name in ("Content-Length", "Content-Range"):
            value = response.headers.get(name)
            if value and re.fullmatch(r"[0-9 \-/*bytes]{1,64}", value):
                headers[name] = value
        ctype = response.headers.get("Content-Type", "")
        headers["Content-Type"] = (
            ctype if _CONTENT_TYPE_RE.fullmatch(ctype.split(";")[0].strip()) else "application/octet-stream"
        )

        async def body() -> AsyncIterator[bytes]:
            try:
                async for chunk in response.aiter_raw(CHUNK_SIZE):
                    yield chunk
            except httpx.HTTPError as exc:
                logger.warning("[DRIVE] fluxo interrompido: %s", type(exc).__name__)
            finally:
                await release()

        return OpenedStream(status=status, headers=headers, body=body(), close=release)

    async def _request(
        self,
        client: httpx.AsyncClient,
        connection_id: str,
        file_id: str,
        range_header: str | None,
    ) -> httpx.Response:
        range_ok = range_header if range_header and _RANGE_RE.fullmatch(range_header) else None
        response: httpx.Response | None = None
        for attempt in (1, 2):
            try:
                token = await self._auth.access_token(connection_id)
            except DriveAuthError:
                raise PlaybackError(
                    401, "A conexão com o Google expirou. Conecte de novo em /configure."
                ) from None
            # identity: o Content-Length e o Range precisam valer para os bytes enviados.
            headers = {"Authorization": f"Bearer {token}", "Accept-Encoding": "identity"}
            if range_ok:
                headers["Range"] = range_ok
            response = await self._send(
                client,
                client.build_request(
                    "GET",
                    f"{FILES_URL}/{file_id}",
                    params={"alt": "media", "supportsAllDrives": "true"},
                    headers=headers,
                ),
            )
            if response.status_code == 401 and attempt == 1:
                await response.aclose()
                self._auth.drop_access_token(connection_id)
                continue
            break
        assert response is not None
        if response.status_code in _REDIRECT_CODES:
            response = await self._follow_redirect(client, response, range_ok)
        return await self._check(response)

    @staticmethod
    async def _send(client: httpx.AsyncClient, request: httpx.Request) -> httpx.Response:
        try:
            return await client.send(request, stream=True)
        except httpx.HTTPError as exc:
            logger.warning("[DRIVE] falha de rede na reprodução: %s", type(exc).__name__)
            raise PlaybackError(502, "Não foi possível falar com o Google Drive.") from None

    async def _follow_redirect(
        self, client: httpx.AsyncClient, response: httpx.Response, range_header: str | None
    ) -> httpx.Response:
        """Um único redirecionamento, só para hosts do Google e sem a credencial."""
        location = response.headers.get("Location", "")
        await response.aclose()
        parts = urlsplit(location)
        host = (parts.hostname or "").lower()
        if parts.scheme != "https" or not host.endswith(_REDIRECT_HOST_SUFFIXES):
            raise PlaybackError(502, "O Drive respondeu de um jeito inesperado.")
        headers = {"Accept-Encoding": "identity"}
        if range_header:
            headers["Range"] = range_header
        return await self._send(client, client.build_request("GET", location, headers=headers))

    @staticmethod
    async def _check(response: httpx.Response) -> httpx.Response:
        status = response.status_code
        if status in (200, 206, 416):
            return response
        await response.aclose()
        if status == 404:
            raise PlaybackError(404, "Arquivo não encontrado no Drive.")
        if status in (401, 403):
            raise PlaybackError(502, "O Drive recusou o acesso ao arquivo.")
        if status == 429:
            raise PlaybackError(503, "O Drive pediu para aguardar. Tente de novo.", 10)
        raise PlaybackError(502, f"O Drive respondeu HTTP {status}.")


drive_playback = DrivePlayback()
