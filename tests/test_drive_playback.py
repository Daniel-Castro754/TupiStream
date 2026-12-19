"""Biblioteca do Drive — etapa 3: reprodução pelo servidor (proxy com Range)."""

import logging
import time
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from cryptography.fernet import Fernet
from httpx import ASGITransport, AsyncClient

from app.main import app
from app.models.config import settings
from app.services.configuration_store import seal_json
from app.services.drive_library import DriveFile, DriveLibrary, playback_hints
from app.services.drive_playback import (
    DrivePlayback,
    PlaybackError,
    make_play_token,
    read_play_token,
)
from app.services.google_drive import DriveAuthError
from app.services.stream_aggregator import StreamAggregator

CONN = "A" * 32
FILE_ID = "1AbCdEfGhIjKlMnOpQrStUvWxYz"
VIDEO = bytes(range(256)) * 40  # 10 240 bytes
ACCESS = "ya29.token-de-acesso-secreto"


@pytest.fixture(autouse=True)
def _key(monkeypatch):
    monkeypatch.setattr(settings, "CONFIG_ENCRYPTION_KEY", Fernet.generate_key().decode())


class FakeAuth:
    def __init__(self):
        self.dropped = 0
        self.revoked = False

    async def access_token(self, connection_id):
        if self.revoked:
            raise DriveAuthError("revogada")
        return ACCESS

    def drop_access_token(self, connection_id):
        self.dropped += 1


def _stream(status, content=b"", headers=None):
    """Resposta ainda não lida, como a de uma conexão real (MockTransport lê `content=`)."""
    headers = {**(headers or {}), "Content-Length": str(len(content))}
    return httpx.Response(status, headers=headers, stream=httpx.ByteStream(content))


class FakeGoogle:
    def __init__(self):
        self.requests: list[httpx.Request] = []
        self.unauthorized_once = False
        self.status = None
        self.content_type = "video/x-matroska"
        self.redirect_to = None

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.url.host.endswith("googleusercontent.com"):
            return self._media(request)
        if self.unauthorized_once:
            self.unauthorized_once = False
            return httpx.Response(401)
        if self.redirect_to:
            return httpx.Response(302, headers={"Location": self.redirect_to})
        if self.status:
            return httpx.Response(self.status, text="detalhe interno do google " + ACCESS)
        return self._media(request)

    def _media(self, request):
        rng = request.headers.get("range")
        headers = {"Content-Type": self.content_type}
        if rng:
            start, _, end = rng.removeprefix("bytes=").partition("-")
            if start == "":
                first, last = max(0, len(VIDEO) - int(end)), len(VIDEO) - 1
            else:
                first = int(start)
                last = int(end) if end else len(VIDEO) - 1
            if first >= len(VIDEO):
                return _stream(416, b"", {"Content-Range": f"bytes */{len(VIDEO)}"})
            chunk = VIDEO[first : last + 1]
            headers["Content-Range"] = f"bytes {first}-{last}/{len(VIDEO)}"
            return _stream(206, chunk, headers)
        return _stream(200, VIDEO, headers)


@pytest.fixture
def env(monkeypatch):
    google = FakeGoogle()
    auth = FakeAuth()
    playback = DrivePlayback(
        auth=auth,
        client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(google.handler)),
    )
    monkeypatch.setattr("app.routes.drive_play.drive_playback", playback)
    return google, auth, playback


def _client():
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


def _url():
    return f"/drive/play/{make_play_token(CONN, FILE_ID)}"


class TestToken:
    def test_ida_e_volta(self):
        assert read_play_token(make_play_token(CONN, FILE_ID)) == (CONN, FILE_ID)

    def test_nao_revela_a_conexao_nem_o_arquivo(self):
        token = make_play_token(CONN, FILE_ID)
        assert CONN not in token and FILE_ID not in token

    @pytest.mark.parametrize("token", ["lixo" * 10, "", "gAAAA" + "x" * 80])
    def test_token_invalido(self, token):
        with pytest.raises(PlaybackError) as exc:
            read_play_token(token)
        assert exc.value.status == 404

    def test_expirado(self):
        token = seal_json({"c": CONN, "f": FILE_ID, "e": int(time.time()) - 1})
        with pytest.raises(PlaybackError):
            read_play_token(token)

    def test_ids_malformados(self):
        for payload in (
            {"c": "curto", "f": FILE_ID, "e": int(time.time()) + 60},
            {"c": CONN, "f": "../../x", "e": int(time.time()) + 60},
            {"c": CONN, "f": FILE_ID, "e": "amanha"},
        ):
            with pytest.raises(PlaybackError):
                read_play_token(seal_json(payload))

    def test_chave_diferente_nao_abre(self, monkeypatch):
        token = make_play_token(CONN, FILE_ID)
        monkeypatch.setattr(settings, "CONFIG_ENCRYPTION_KEY", Fernet.generate_key().decode())
        with pytest.raises(PlaybackError):
            read_play_token(token)


class TestRota:
    @pytest.mark.asyncio
    async def test_entrega_o_arquivo_com_a_credencial_so_no_cabecalho(self, env):
        google, _, playback = env
        async with _client() as client:
            response = await client.get(_url())

        assert response.status_code == 200
        assert response.content == VIDEO
        assert response.headers["accept-ranges"] == "bytes"
        assert response.headers["content-type"] == "video/x-matroska"
        assert response.headers["cache-control"] == "private, no-store"
        sent = google.requests[0]
        assert sent.headers["authorization"] == f"Bearer {ACCESS}"
        assert sent.headers["accept-encoding"] == "identity"
        assert sent.url.params["alt"] == "media"
        assert ACCESS not in str(sent.url)
        assert playback.active == 0

    @pytest.mark.asyncio
    async def test_range_vira_206(self, env):
        google, _, _ = env
        async with _client() as client:
            response = await client.get(_url(), headers={"Range": "bytes=100-199"})

        assert response.status_code == 206
        assert response.content == VIDEO[100:200]
        assert response.headers["content-range"] == f"bytes 100-199/{len(VIDEO)}"
        assert google.requests[0].headers["range"] == "bytes=100-199"

    @pytest.mark.asyncio
    async def test_range_do_fim_e_aberto(self, env):
        async with _client() as client:
            suffix = await client.get(_url(), headers={"Range": "bytes=-50"})
            open_ended = await client.get(_url(), headers={"Range": "bytes=10000-"})
        assert suffix.content == VIDEO[-50:]
        assert open_ended.content == VIDEO[10000:]

    @pytest.mark.asyncio
    async def test_range_invalido_ou_multiplo_e_ignorado(self, env):
        google, _, _ = env
        async with _client() as client:
            multi = await client.get(_url(), headers={"Range": "bytes=0-1,5-9"})
            junk = await client.get(_url(), headers={"Range": "bytes=abc"})
        assert multi.status_code == junk.status_code == 200
        assert all("range" not in r.headers for r in google.requests)

    @pytest.mark.asyncio
    async def test_range_alem_do_fim_devolve_416(self, env):
        async with _client() as client:
            response = await client.get(_url(), headers={"Range": "bytes=99999-"})
        assert response.status_code == 416

    @pytest.mark.asyncio
    async def test_head_so_cabecalhos_e_libera_a_vaga(self, env):
        _, _, playback = env
        async with _client() as client:
            response = await client.head(_url())
        assert response.status_code == 200
        assert response.content == b""
        assert response.headers["content-length"] == str(len(VIDEO))
        assert playback.active == 0

    @pytest.mark.asyncio
    async def test_content_type_estranho_vira_octet_stream(self, env):
        google, _, _ = env
        google.content_type = "text/html"
        async with _client() as client:
            response = await client.get(_url())
        assert response.headers["content-type"] == "application/octet-stream"

    @pytest.mark.asyncio
    async def test_401_do_google_renova_e_repete(self, env):
        google, auth, _ = env
        google.unauthorized_once = True
        async with _client() as client:
            response = await client.get(_url())
        assert response.status_code == 200
        assert auth.dropped == 1

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("upstream", "expected"), [(404, 404), (403, 502), (500, 502), (429, 503)]
    )
    async def test_erros_do_google_sem_vazar_detalhes(self, env, upstream, expected):
        google, _, playback = env
        google.status = upstream
        async with _client() as client:
            response = await client.get(_url())
        assert response.status_code == expected
        assert "detalhe interno" not in response.text
        assert ACCESS not in response.text
        assert playback.active == 0
        if upstream == 429:
            assert response.headers["retry-after"] == "10"

    @pytest.mark.asyncio
    async def test_conexao_revogada_pede_para_reconectar(self, env):
        _, auth, playback = env
        auth.revoked = True
        async with _client() as client:
            response = await client.get(_url())
        assert response.status_code == 401
        assert "Conecte de novo" in response.text
        assert playback.active == 0

    @pytest.mark.asyncio
    async def test_token_invalido_devolve_404(self, env):
        async with _client() as client:
            response = await client.get("/drive/play/" + "x" * 60)
        assert response.status_code == 404

    @pytest.mark.asyncio
    async def test_cors_expoe_cabecalhos_de_range(self, env):
        async with _client() as client:
            response = await client.get(_url(), headers={"Origin": "https://web.stremio.com"})
        exposed = response.headers["access-control-expose-headers"].lower()
        assert "content-range" in exposed and "accept-ranges" in exposed


class TestRedirecionamento:
    @pytest.mark.asyncio
    async def test_segue_so_host_do_google_e_sem_credencial(self, env):
        google, _, _ = env
        google.redirect_to = "https://abc.googleusercontent.com/download?sig=1"
        async with _client() as client:
            response = await client.get(_url(), headers={"Range": "bytes=0-9"})
        assert response.status_code == 206
        redirected = google.requests[-1]
        assert redirected.url.host == "abc.googleusercontent.com"
        assert "authorization" not in redirected.headers

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "target",
        [
            "https://evil.example/x",
            "http://abc.googleusercontent.com/x",
            "https://googleusercontent.com.evil.example/x",
            "https://169.254.169.254/",
        ],
    )
    async def test_destino_fora_do_google_e_recusado(self, env, target):
        google, _, playback = env
        google.redirect_to = target
        async with _client() as client:
            response = await client.get(_url())
        assert response.status_code == 502
        assert len(google.requests) == 1  # nunca chegou a pedir o destino
        assert playback.active == 0


class TestLimites:
    @pytest.mark.asyncio
    async def test_limite_de_reproducoes_simultaneas(self, env, monkeypatch):
        _, _, playback = env
        monkeypatch.setattr(settings, "DRIVE_MAX_CONCURRENT_STREAMS", 1)
        first = await playback.open(CONN, FILE_ID, None)
        assert playback.active == 1
        with pytest.raises(PlaybackError) as exc:
            await playback.open(CONN, FILE_ID, None)
        assert exc.value.status == 503 and exc.value.retry_after
        await first.close()
        assert playback.active == 0
        again = await playback.open(CONN, FILE_ID, None)
        await again.close()

    @pytest.mark.asyncio
    async def test_cliente_que_desiste_libera_a_vaga(self, env):
        _, _, playback = env
        opened = await playback.open(CONN, FILE_ID, None)
        chunks = opened.body
        await anext(chunks)
        await chunks.aclose()  # o player fechou a conexão no meio
        assert playback.active == 0

    @pytest.mark.asyncio
    async def test_fechar_duas_vezes_nao_libera_duas(self, env):
        _, _, playback = env
        opened = await playback.open(CONN, FILE_ID, None)
        await opened.close()
        await opened.close()
        assert playback.active == 0


class TestLog:
    @pytest.mark.asyncio
    async def test_log_sem_token_nem_ids(self, env, caplog):
        caplog.set_level(logging.DEBUG)
        google, _, _ = env
        google.status = 500
        url = _url()
        async with _client() as client:
            await client.get(url)
        assert ACCESS not in caplog.text


# ── agregador ──


class _Cache:
    async def get(self, key):
        return None

    async def set(self, key, value, ttl=None):
        pass


def _aggregator():
    with (
        patch("app.services.stream_aggregator._build_scraper_list", return_value=[]),
        patch("app.services.stream_aggregator._build_direct_list", return_value=[]),
    ):
        return StreamAggregator()


async def _streams(files, base_url="https://tupi.example"):
    library = DriveLibrary(auth=FakeAuth())
    library.index = AsyncMock(return_value=files)
    with (
        patch("app.services.stream_aggregator.drive_library", library),
        patch("app.services.stream_aggregator.cache", _Cache()),
        patch.object(StreamAggregator, "_fetch_title", AsyncMock(return_value=("The Matrix", "Matrix"))),
        patch.object(StreamAggregator, "_fetch_year", AsyncMock(return_value=1999)),
        patch.object(StreamAggregator, "_search_and_cache", AsyncMock(return_value=[])),
    ):
        return await _aggregator().get_streams(
            "tt0133093", "movie", "req", drive_connection_id=CONN, request_base_url=base_url
        )


class TestAgregador:
    @pytest.mark.asyncio
    async def test_arquivo_toca_no_stremio_pelo_proxy(self):
        entry = DriveFile(FILE_ID, "The Matrix 1999 1080p.mkv", 3_000_000_000, 1080, ("Filmes",))
        streams = await _streams([entry])

        assert len(streams) == 1
        stream = streams[0]
        assert stream.url.startswith("https://tupi.example/drive/play/")
        assert stream.externalUrl is None
        token = stream.url.rsplit("/", 1)[1]
        assert read_play_token(token) == (CONN, FILE_ID)
        assert stream.behaviorHints["notWebReady"] is True
        assert stream.behaviorHints["videoSize"] == 3_000_000_000
        assert stream.behaviorHints["filename"] == "The Matrix 1999 1080p.mkv"
        assert FILE_ID not in stream.url and ACCESS not in stream.url

    @pytest.mark.asyncio
    async def test_mp4_e_web_ready(self):
        entry = DriveFile(FILE_ID, "The Matrix 1999.mp4", 1000, None, ())
        streams = await _streams([entry])
        assert "notWebReady" not in streams[0].behaviorHints

    @pytest.mark.asyncio
    async def test_sem_url_base_abre_no_drive(self):
        entry = DriveFile(FILE_ID, "The Matrix 1999.mkv", 1000, None, ())
        streams = await _streams([entry], base_url=None)
        assert streams[0].externalUrl == f"https://drive.google.com/file/d/{FILE_ID}/view"
        assert streams[0].url is None

    def test_dicas_sem_tamanho(self):
        hints = playback_hints(DriveFile(FILE_ID, "a.webm", None, None, ()))
        assert "videoSize" not in hints and "notWebReady" not in hints
