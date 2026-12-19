"""Pastas compartilhadas do Mega: link, índice, decifragem, reprodução e integração."""

import json
import logging
import time
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from cryptography.fernet import Fernet
from httpx import ASGITransport, AsyncClient

from app.main import app
from app.models.config import settings
from app.services.configuration_store import ConfigurationStore, seal_json
from app.services.drive_library import DriveFile
from app.services.drive_playback import PlaybackError
from app.services.mega import (
    FolderLink,
    MegaClient,
    MegaError,
    MegaLibrary,
    _b64d,
    build_index,
    ctr_decryptor,
    parse_folder_link,
)
from app.services.mega import (
    _b64e as mega_b64e,
)
from app.services.mega_playback import (
    MegaPlayback,
    make_play_token,
    read_play_token,
    resolve_range,
)
from app.services.stream_aggregator import StreamAggregator

# Pasta e arquivo gerados com as funções de criptografia do mega.py (referência).
FIXTURE = json.loads((Path(__file__).parent / "fixtures" / "mega_folder.json").read_text())
FOLDER_KEY = FIXTURE["folder_key"]
FOLDER = "ROOTROOT"
FILE = "FILEHDL1"
CONTENT = bytes.fromhex(FIXTURE["content_hex"])
CIPHER = bytes.fromhex(FIXTURE["cipher_hex"])
NODE_KEY = bytes.fromhex(FIXTURE["file_key_hex"])
LINK = f"https://mega.nz/folder/{FOLDER}#{FOLDER_KEY}"
DOWNLOAD = "https://gfs123.userstorage.mega.co.nz/dl/abcdef"


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setattr(settings, "CONFIG_ENCRYPTION_KEY", Fernet.generate_key().decode())
    monkeypatch.setattr(settings, "ENABLE_MEGA", True)


class TestLink:
    @pytest.mark.parametrize(
        "text",
        [
            LINK,
            f"https://mega.nz/folder/{FOLDER}#{FOLDER_KEY}/folder/SUBFLDR1",
            f"https://mega.co.nz/#F!{FOLDER}!{FOLDER_KEY}",
            f"  {LINK}  ",
        ],
    )
    def test_formatos_aceitos(self, text):
        link = parse_folder_link(text)
        assert link.handle == FOLDER
        assert link.key == _b64d(FOLDER_KEY) and len(link.key) == 16

    @pytest.mark.parametrize(
        "text",
        [
            "",
            "texto qualquer",
            f"http://mega.nz/folder/{FOLDER}#{FOLDER_KEY}",
            f"https://evil.example/folder/{FOLDER}#{FOLDER_KEY}",
            f"https://mega.nz.evil.example/folder/{FOLDER}#{FOLDER_KEY}",
            f"https://mega.nz/file/{FOLDER}#{FOLDER_KEY}",  # arquivo, não pasta
            f"https://mega.nz/folder/{FOLDER}",  # sem chave
            f"https://mega.nz/folder/curto#{FOLDER_KEY}",
            f"https://mega.nz/folder/{FOLDER}#curta",
            "https://mega.nz/folder/" + "a" * 400,
        ],
    )
    def test_formatos_recusados(self, text):
        with pytest.raises(MegaError) as exc:
            parse_folder_link(text)
        assert exc.value.status == 422

    def test_erro_nao_repete_o_link(self):
        bad = f"https://evil.example/folder/{FOLDER}#{FOLDER_KEY}"
        with pytest.raises(MegaError) as exc:
            parse_folder_link(bad)
        assert FOLDER_KEY not in exc.value.message and FOLDER not in exc.value.message

    def test_impressao_digital_nao_expoe_a_chave(self):
        link = parse_folder_link(LINK)
        assert FOLDER_KEY not in link.fingerprint


class TestIndiceEDecifragem:
    def test_indice_com_nomes_e_pastas(self):
        link = FolderLink(FOLDER, _b64d(FOLDER_KEY))
        index = build_index(link, FIXTURE["nodes"])
        assert [(f.id, f.name, f.size, f.folders) for f in index.files] == [
            (FILE, "video.mkv", len(CONTENT), ("The Matrix (1999)", "Filmes"))
        ]
        assert index.keys[FILE] == NODE_KEY

    def test_chave_errada_nao_decifra_nada(self):
        link = FolderLink(FOLDER, bytes(16))
        assert build_index(link, FIXTURE["nodes"]).files == []

    def test_nos_malformados_sao_ignorados(self):
        link = FolderLink(FOLDER, _b64d(FOLDER_KEY))
        junk = [None, 5, {}, {"h": "x", "t": 0}, {"h": FILE, "t": 0, "k": "sem-dois-pontos", "a": "AAAA"}]
        assert build_index(link, [*junk, *FIXTURE["nodes"]]).files != []

    def test_arquivo_que_nao_e_video_fica_de_fora(self):
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

        from app.services.mega import file_cipher_key

        def encrypt_name(name: str) -> dict:
            node_key = bytes(range(32))
            aes_key, _ = file_cipher_key(node_key)
            raw = f'MEGA{{"n":"{name}"}}'.encode()
            raw += b"\0" * (-len(raw) % 16)
            enc = Cipher(algorithms.AES(aes_key), modes.CBC(bytes(16))).encryptor()
            attrs = enc.update(raw) + enc.finalize()
            key_enc = Cipher(algorithms.AES(_b64d(FOLDER_KEY)), modes.ECB()).encryptor()
            wrapped = key_enc.update(node_key) + key_enc.finalize()
            return {
                "h": "TXTFILE1", "p": FOLDER, "t": 0, "s": 10,
                "k": "OWNER123:" + mega_b64e(wrapped), "a": mega_b64e(attrs),
            }

        link = FolderLink(FOLDER, _b64d(FOLDER_KEY))
        txt = build_index(link, [encrypt_name("notas.txt")])
        mkv = build_index(link, [encrypt_name("filme.mkv")])
        assert txt.files == []
        assert [f.name for f in mkv.files] == ["filme.mkv"]  # a mesma construção aceita vídeo

    def test_decifra_o_arquivo_inteiro(self):
        assert ctr_decryptor(NODE_KEY, 0).update(CIPHER) == CONTENT

    @pytest.mark.parametrize("offset", [16, 160, 2048, 4080])
    def test_decifra_a_partir_de_um_deslocamento(self, offset):
        plain = ctr_decryptor(NODE_KEY, offset).update(CIPHER[offset:])
        assert plain == CONTENT[offset:]


# ── API simulada ──


class FakeMegaApi:
    def __init__(self):
        self.requests: list[httpx.Request] = []
        self.bodies: list[list] = []
        self.error: int | None = None
        self.again_times = 0
        self.download_url = DOWNLOAD

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        command = json.loads(request.content)[0]
        self.bodies.append(command)
        if self.again_times:
            self.again_times -= 1
            return httpx.Response(200, json=[-3])
        if self.error is not None:
            return httpx.Response(200, json=[self.error])
        if command["a"] == "f":
            return httpx.Response(200, json=[{"f": FIXTURE["nodes"]}])
        if command["a"] == "g":
            return httpx.Response(200, json=[{"g": self.download_url, "s": len(CONTENT)}])
        return httpx.Response(400)


def make_client(api: FakeMegaApi) -> MegaClient:
    return MegaClient(
        client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(api.handler))
    )


class TestCliente:
    @pytest.mark.asyncio
    async def test_lista_a_pasta_pelo_handle_da_pasta(self):
        api = FakeMegaApi()
        index = await make_client(api).list_folder(parse_folder_link(LINK))
        assert len(index.files) == 1
        sent = api.requests[0]
        assert sent.url.params["n"] == FOLDER
        assert FOLDER_KEY not in str(sent.url) and FOLDER_KEY not in sent.content.decode()
        assert api.bodies[0] == {"a": "f", "c": 1, "r": 1}

    @pytest.mark.asyncio
    async def test_download_pede_o_arquivo_dentro_da_pasta(self):
        api = FakeMegaApi()
        url, size = await make_client(api).download_url(FOLDER, FILE)
        assert (url, size) == (DOWNLOAD, len(CONTENT))
        assert api.bodies[0] == {"a": "g", "g": 1, "n": FILE}
        assert api.requests[0].url.params["n"] == FOLDER

    @pytest.mark.asyncio
    async def test_tenta_de_novo_quando_o_mega_pede(self):
        api = FakeMegaApi()
        api.again_times = 2
        index = await make_client(api).list_folder(parse_folder_link(LINK))
        assert len(index.files) == 1 and len(api.requests) == 3

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("code", "status"), [(-9, 404), (-16, 404), (-17, 503), (-99, 502)]
    )
    async def test_codigos_de_erro(self, code, status):
        api = FakeMegaApi()
        api.error = code
        with pytest.raises(MegaError) as exc:
            await make_client(api).list_folder(parse_folder_link(LINK))
        assert exc.value.status == status
        assert FOLDER_KEY not in exc.value.message

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "url",
        [
            "http://gfs1.userstorage.mega.co.nz/dl/x",
            "https://evil.example/dl/x",
            "https://mega.co.nz.evil.example/dl/x",
            "https://169.254.169.254/",
        ],
    )
    async def test_url_de_download_fora_do_mega_e_recusada(self, url):
        api = FakeMegaApi()
        api.download_url = url
        with pytest.raises(MegaError):
            await make_client(api).download_url(FOLDER, FILE)


class TestBiblioteca:
    @pytest.mark.asyncio
    async def test_acha_pelo_titulo_da_pasta_e_guarda_indice(self):
        api = FakeMegaApi()
        library = MegaLibrary(make_client(api))
        link = parse_folder_link(LINK)
        found = await library.find(link, titles=["The Matrix"], year=1999, type="movie")
        assert [(f.name, key, folder) for f, key, folder in found] == [("video.mkv", NODE_KEY, FOLDER)]
        await library.find(link, titles=["The Matrix"], year=1999, type="movie")
        assert len(api.requests) == 1  # índice em memória

    @pytest.mark.asyncio
    async def test_outro_filme_nao_casa(self):
        library = MegaLibrary(make_client(FakeMegaApi()))
        link = parse_folder_link(LINK)
        assert await library.find(link, titles=["Nosferatu"], year=1922, type="movie") == []
        assert await library.find(link, titles=["The Matrix"], year=2021, type="movie") == []

    @pytest.mark.asyncio
    async def test_erro_nao_fica_em_cache(self):
        api = FakeMegaApi()
        api.error = -9
        library = MegaLibrary(make_client(api))
        link = parse_folder_link(LINK)
        with pytest.raises(MegaError):
            await library.index(link)
        api.error = None
        assert len((await library.index(link)).files) == 1

    @pytest.mark.asyncio
    async def test_log_sem_link_chave_nem_nome(self, caplog):
        caplog.set_level(logging.DEBUG)
        api = FakeMegaApi()
        library = MegaLibrary(make_client(api))
        await library.find(parse_folder_link(LINK), titles=["The Matrix"], year=1999, type="movie")
        assert FOLDER_KEY not in caplog.text
        assert "video.mkv" not in caplog.text and "The Matrix (1999)" not in caplog.text


# ── reprodução ──


class TestIntervalo:
    def test_sem_range_e_arquivo_inteiro(self):
        assert resolve_range(None, 100) == (0, 99, False)

    @pytest.mark.parametrize(
        ("header", "expected"),
        [
            ("bytes=10-19", (10, 19, True)),
            ("bytes=90-", (90, 99, True)),
            ("bytes=-10", (90, 99, True)),
            ("bytes=50-5000", (50, 99, True)),
            ("bytes=0-0", (0, 0, True)),
        ],
    )
    def test_intervalos(self, header, expected):
        assert resolve_range(header, 100) == expected

    @pytest.mark.parametrize("header", ["bytes=100-", "bytes=500-600", "bytes=20-10", "bytes=-0"])
    def test_fora_do_arquivo_e_416(self, header):
        with pytest.raises(PlaybackError) as exc:
            resolve_range(header, 100)
        assert exc.value.status == 416

    @pytest.mark.parametrize("header", ["bytes=abc", "bytes=1-2,5-6", "lixo", ""])
    def test_sintaxe_estranha_vira_arquivo_inteiro(self, header):
        assert resolve_range(header, 100) == (0, 99, False)


class TestToken:
    def test_ida_e_volta_sem_revelar_a_chave(self):
        token = make_play_token(FOLDER, FILE, NODE_KEY, len(CONTENT))
        assert read_play_token(token) == (FOLDER, FILE, NODE_KEY, len(CONTENT))
        assert FIXTURE["file_key_hex"] not in token and FOLDER not in token and FILE not in token
        assert len(token) < 1500

    def test_expirado_ou_adulterado(self):
        expired = seal_json(
            {"m": FOLDER, "n": FILE, "k": "A" * 43, "s": 5, "e": int(time.time()) - 1}
        )
        for token in (expired, "x" * 80):
            with pytest.raises(PlaybackError) as exc:
                read_play_token(token)
            assert exc.value.status == 404

    def test_chave_de_tamanho_errado(self):
        token = seal_json({"m": FOLDER, "n": FILE, "k": "AAAA", "s": 5, "e": int(time.time()) + 60})
        with pytest.raises(PlaybackError):
            read_play_token(token)


class FakeStorage:
    """Servidor de arquivos do Mega: entrega o conteúdo CIFRADO; trecho vem no sufixo da URL."""

    def __init__(self):
        self.requests: list[httpx.Request] = []
        self.status = 200

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.status != 200:
            return httpx.Response(self.status)
        suffix = request.url.path.rsplit("/", 1)[-1]
        data = CIPHER
        if "-" in suffix and suffix.replace("-", "").isdigit():
            first, last = (int(x) for x in suffix.split("-"))
            data = CIPHER[first : last + 1]
        return httpx.Response(
            200, headers={"Content-Length": str(len(data))}, stream=httpx.ByteStream(data)
        )


def make_playback(api=None, storage=None):
    api = api or FakeMegaApi()
    storage = storage or FakeStorage()
    playback = MegaPlayback(
        client=make_client(api),
        client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(storage.handler)),
    )
    return playback, api, storage


@pytest.fixture
def served(monkeypatch):
    playback, api, storage = make_playback()
    monkeypatch.setattr("app.routes.mega_play.mega_playback", playback)
    return playback, api, storage


def _url():
    return "/mega/play/" + make_play_token(FOLDER, FILE, NODE_KEY, len(CONTENT))


def _client():
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


class TestRota:
    @pytest.mark.asyncio
    async def test_arquivo_inteiro_chega_decifrado(self, served):
        playback, api, storage = served
        async with _client() as client:
            response = await client.get(_url())
        assert response.status_code == 200
        assert response.content == CONTENT
        assert response.headers["content-length"] == str(len(CONTENT))
        assert response.headers["accept-ranges"] == "bytes"
        assert response.headers["cache-control"] == "private, no-store"
        assert storage.requests[0].url.path == "/dl/abcdef"  # URL pura, sem sufixo
        assert playback.active == 0

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("header", "first", "last"),
        [
            ("bytes=0-99", 0, 99),
            ("bytes=17-300", 17, 300),  # começa no meio de um bloco AES
            ("bytes=1000-", 1000, len(CONTENT) - 1),
            ("bytes=-50", len(CONTENT) - 50, len(CONTENT) - 1),
            ("bytes=4095-4098", 4095, 4098),
        ],
    )
    async def test_range_decifra_so_o_trecho(self, served, header, first, last):
        _, _, storage = served
        async with _client() as client:
            response = await client.get(_url(), headers={"Range": header})
        assert response.status_code == 206
        assert response.content == CONTENT[first : last + 1]
        assert response.headers["content-range"] == f"bytes {first}-{last}/{len(CONTENT)}"
        assert response.headers["content-length"] == str(last - first + 1)
        # O pedido ao armazenamento começa no limite do bloco de 16 bytes.
        asked = storage.requests[0].url.path.rsplit("/", 1)[-1]
        assert int(asked.split("-")[0]) == first - first % 16
        assert "authorization" not in storage.requests[0].headers

    @pytest.mark.asyncio
    async def test_head_so_cabecalhos_e_libera_vaga(self, served):
        playback, _, storage = served
        async with _client() as client:
            response = await client.head(_url(), headers={"Range": "bytes=0-9"})
        assert response.status_code == 206 and response.content == b""
        assert playback.active == 0

    @pytest.mark.asyncio
    async def test_url_de_download_e_reaproveitada_nos_seeks(self, served):
        _, api, _ = served
        async with _client() as client:
            await client.get(_url(), headers={"Range": "bytes=0-9"})
            await client.get(_url(), headers={"Range": "bytes=100-109"})
        assert [b["a"] for b in api.bodies] == ["g"]

    @pytest.mark.asyncio
    async def test_range_fora_do_arquivo_416(self, served):
        async with _client() as client:
            response = await client.get(_url(), headers={"Range": "bytes=99999-"})
        assert response.status_code == 416

    @pytest.mark.asyncio
    @pytest.mark.parametrize(("upstream", "expected"), [(509, 503), (429, 503), (500, 502), (404, 502)])
    async def test_erros_do_armazenamento(self, served, upstream, expected):
        playback, _, storage = served
        storage.status = upstream
        async with _client() as client:
            response = await client.get(_url())
        assert response.status_code == expected
        assert playback.active == 0

    @pytest.mark.asyncio
    async def test_cota_do_mega_na_api_vira_503_com_retry_after(self, served):
        _, api, _ = served
        api.error = -17
        async with _client() as client:
            response = await client.get(_url())
        assert response.status_code == 503
        assert response.headers["retry-after"] == "600"

    @pytest.mark.asyncio
    async def test_limite_de_reproducoes(self, served, monkeypatch):
        playback, _, _ = served
        monkeypatch.setattr(settings, "MEGA_MAX_CONCURRENT_STREAMS", 1)
        first = await playback.open(FOLDER, FILE, NODE_KEY, len(CONTENT), None)
        with pytest.raises(PlaybackError) as exc:
            await playback.open(FOLDER, FILE, NODE_KEY, len(CONTENT), None)
        assert exc.value.status == 503
        await first.close()
        assert playback.active == 0

    @pytest.mark.asyncio
    async def test_cliente_que_desiste_libera_a_vaga(self, served):
        playback, _, _ = served
        opened = await playback.open(FOLDER, FILE, NODE_KEY, len(CONTENT), None)
        await anext(opened.body)
        await opened.body.aclose()
        assert playback.active == 0

    @pytest.mark.asyncio
    async def test_desabilitado_devolve_404(self, served, monkeypatch):
        monkeypatch.setattr(settings, "ENABLE_MEGA", False)
        async with _client() as client:
            response = await client.get(_url())
        assert response.status_code == 404

    @pytest.mark.asyncio
    async def test_token_invalido(self, served):
        async with _client() as client:
            response = await client.get("/mega/play/" + "x" * 60)
        assert response.status_code == 404


# ── configuração, verificação e agregador ──


class TestConfiguracao:
    @pytest.mark.asyncio
    async def test_cria_so_com_mega_e_cifra_o_link(self, tmp_path, monkeypatch):
        from app.services.cache import SQLiteCacheBackend

        backend = SQLiteCacheBackend(str(tmp_path / "cache.db"))
        await backend.init()
        monkeypatch.setattr("app.services.configuration_store.cache", backend)
        monkeypatch.setattr("app.routes.configurations.configuration_store", ConfigurationStore())
        try:
            async with _client() as client:
                response = await client.post(
                    "/api/configurations",
                    json={"mega_links": [LINK, LINK], "source_ids": ["yts"]},
                )
                config_id = response.json()["manifest_url"].split("/")[-2]
            loaded = await ConfigurationStore().get(config_id)
        finally:
            await backend.close()
        assert response.status_code == 201
        assert FOLDER_KEY not in response.text
        assert loaded.mega_links == (LINK,)  # repetido some
        assert loaded.rd_token == ""

    @pytest.mark.asyncio
    async def test_link_invalido_nao_e_ecoado(self):
        bad = f"https://evil.example/folder/{FOLDER}#{FOLDER_KEY}"
        async with _client() as client:
            response = await client.post(
                "/api/configurations", json={"mega_links": [bad], "source_ids": ["yts"]}
            )
        assert response.status_code == 422
        assert FOLDER_KEY not in response.text

    @pytest.mark.asyncio
    async def test_mega_desabilitado_recusa(self, monkeypatch):
        monkeypatch.setattr(settings, "ENABLE_MEGA", False)
        async with _client() as client:
            response = await client.post(
                "/api/configurations", json={"mega_links": [LINK], "source_ids": ["yts"]}
            )
        assert response.status_code == 422

    @pytest.mark.asyncio
    async def test_mais_de_tres_links_e_recusado(self):
        async with _client() as client:
            response = await client.post(
                "/api/configurations",
                json={"mega_links": [LINK] * 4, "source_ids": ["yts"]},
            )
        assert response.status_code == 422


class TestVerificacao:
    @pytest.mark.asyncio
    async def test_link_bom_conta_os_videos(self, monkeypatch):
        library = MegaLibrary(make_client(FakeMegaApi()))
        monkeypatch.setattr("app.routes.mega_check.mega_library", library)
        async with _client() as client:
            response = await client.post("/api/mega/check", json={"link": LINK})
        assert response.json() == {"ok": True, "videos": 1}
        assert response.headers["cache-control"] == "no-store"

    @pytest.mark.asyncio
    async def test_link_apagado_explica_sem_vazar(self, monkeypatch):
        api = FakeMegaApi()
        api.error = -9
        monkeypatch.setattr("app.routes.mega_check.mega_library", MegaLibrary(make_client(api)))
        async with _client() as client:
            response = await client.post("/api/mega/check", json={"link": LINK})
        body = response.json()
        assert body["ok"] is False and "não encontrado" in body["error"]
        assert FOLDER_KEY not in response.text

    @pytest.mark.asyncio
    async def test_link_malformado_e_desabilitado(self, monkeypatch):
        async with _client() as client:
            bad = await client.post("/api/mega/check", json={"link": "https://evil.example/x"})
            monkeypatch.setattr(settings, "ENABLE_MEGA", False)
            off = await client.post("/api/mega/check", json={"link": LINK})
        assert bad.json()["ok"] is False
        assert off.status_code == 404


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


async def _streams(library, base_url="https://tupi.example", links=(LINK,), drive=None):
    with (
        patch("app.services.stream_aggregator.mega_library", library),
        patch("app.services.stream_aggregator.cache", _Cache()),
        patch.object(StreamAggregator, "_fetch_title", AsyncMock(return_value=("The Matrix", "Matrix"))),
        patch.object(StreamAggregator, "_fetch_year", AsyncMock(return_value=1999)),
        patch.object(StreamAggregator, "_search_and_cache", AsyncMock(return_value=[])),
    ):
        return await _aggregator().get_streams(
            "tt0133093", "movie", "req", mega_links=links, request_base_url=base_url,
            drive_connection_id=drive,
        )


class TestAgregador:
    @pytest.mark.asyncio
    async def test_arquivo_do_mega_toca_pelo_proxy(self):
        streams = await _streams(MegaLibrary(make_client(FakeMegaApi())))
        assert len(streams) == 1
        stream = streams[0]
        assert stream.url.startswith("https://tupi.example/mega/play/")
        token = stream.url.rsplit("/", 1)[1]
        assert read_play_token(token) == (FOLDER, FILE, NODE_KEY, len(CONTENT))
        assert "Mega" in stream.title and "Minha biblioteca" in stream.name
        assert FOLDER_KEY not in stream.url and FOLDER_KEY not in stream.title
        assert stream.behaviorHints["videoSize"] == len(CONTENT)
        assert stream.behaviorHints["notWebReady"] is True
        assert stream.behaviorHints["bingeGroup"] == "tupi-mega"

    @pytest.mark.asyncio
    async def test_pasta_com_erro_nao_derruba_as_outras_nem_os_torrents(self):
        api = FakeMegaApi()
        api.error = -9
        streams = await _streams(MegaLibrary(make_client(api)))
        assert streams == []

    @pytest.mark.asyncio
    async def test_sem_url_base_nao_ha_o_que_tocar(self):
        assert await _streams(MegaLibrary(make_client(FakeMegaApi())), base_url=None) == []

    @pytest.mark.asyncio
    async def test_link_malformado_na_config_e_ignorado(self):
        assert await _streams(MegaLibrary(make_client(FakeMegaApi())), links=("lixo",)) == []

    @pytest.mark.asyncio
    async def test_desabilitado_nao_consulta_o_mega(self, monkeypatch):
        monkeypatch.setattr(settings, "ENABLE_MEGA", False)
        api = FakeMegaApi()
        assert await _streams(MegaLibrary(make_client(api))) == []
        assert api.requests == []

    @pytest.mark.asyncio
    async def test_drive_e_mega_juntos(self):
        drive = AsyncMock()
        drive.find.return_value = [DriveFile("1AbCdEfGhIjKlMnOpQrStUv", "The Matrix 1999.mp4", 10, None, ())]
        with patch("app.services.stream_aggregator.drive_library", drive):
            streams = await _streams(MegaLibrary(make_client(FakeMegaApi())), drive="A" * 32)
        assert [("/drive/play/" in s.url, "/mega/play/" in s.url) for s in streams] == [
            (True, False),
            (False, True),
        ]

    @pytest.mark.asyncio
    async def test_configuracao_repassa_os_links_ao_agregador(self):
        from app.services.configuration_store import PrivateConfiguration

        private = PrivateConfiguration("", False, ("yts",), "any", None, (LINK,))
        with (
            patch("app.routes.configurations.configuration_store.get", AsyncMock(return_value=private)),
            patch("app.routes.stream.aggregator.get_streams", AsyncMock(return_value=[])) as get_streams,
        ):
            async with _client() as client:
                response = await client.get(f"/config/{'B' * 32}/stream/movie/tt0133093.json")
        assert response.status_code == 200
        assert get_streams.await_args.kwargs["mega_links"] == (LINK,)


class TestPaginaDeConfiguracao:
    @pytest.mark.asyncio
    async def test_cartao_aparece_so_quando_habilitado(self, monkeypatch):
        async with _client() as client:
            on = await client.get("/configure")
            monkeypatch.setattr(settings, "ENABLE_MEGA", False)
            off = await client.get("/configure")
        assert 'id="mega-card"' in on.text and "__MEGA_SECTION__" not in on.text
        assert 'id="mega-card"' not in off.text and "__MEGA_SECTION__" not in off.text
        assert 'type="password" class="mega-link"' in on.text  # o link é segredo

