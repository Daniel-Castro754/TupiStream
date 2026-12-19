"""Addons Stremio do próprio usuário: URL como entrada hostil, streams e integração."""

import asyncio
import json
import logging
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from cryptography.fernet import Fernet
from httpx import ASGITransport, AsyncClient

from app.main import app
from app.models.config import settings
from app.models.torrent import TorrentResult
from app.services.configuration_store import CONFIG_CACHE_PREFIX, ConfigurationStore
from app.services.drive_library import DriveFile
from app.services.stream_aggregator import StreamAggregator
from app.services.user_addons import (
    AddonClient,
    AddonError,
    UserAddons,
    _is_public,
    parse_addon_url,
    parse_streams,
    resolve_public,
)

SECRET = "rdkey-segredo-do-usuario"
URL = f"https://indexa.example.com/{SECRET}/manifest.json"
HASH = "a" * 40
IMDB = "tt0133093"


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setattr(settings, "CONFIG_ENCRYPTION_KEY", Fernet.generate_key().decode())
    monkeypatch.setattr(settings, "ENABLE_USER_ADDONS", True)


# ── URL ──


class TestUrl:
    @pytest.mark.parametrize(
        ("text", "path"),
        [
            (URL, f"/{SECRET}"),
            (f"stremio://indexa.example.com/{SECRET}/manifest.json", f"/{SECRET}"),
            ("https://addon.example.org/manifest.json", ""),
            (f"  https://a.b.example.com:443/x/{SECRET}%3D/manifest.json ", f"/x/{SECRET}%3D"),
        ],
    )
    def test_aceita(self, text, path):
        ref = parse_addon_url(text)
        assert ref.base_path == path
        assert ref.host.endswith(".com") or ref.host.endswith(".org")

    @pytest.mark.parametrize(
        "text",
        [
            "",
            "texto",
            f"http://indexa.example.com/{SECRET}/manifest.json",  # sem TLS
            "https://127.0.0.1/manifest.json",  # IP literal
            "https://[::1]/manifest.json",
            "https://169.254.169.254/manifest.json",
            "https://localhost/manifest.json",
            "https://servidor/manifest.json",  # nome sem ponto
            "https://app.internal/manifest.json",
            "https://nas.local/manifest.json",
            "https://example.com:8443/manifest.json",
            "https://user:senha@example.com/manifest.json",
            "https://example.com/manifest.json?x=1",
            "https://example.com/manifest.json#a",
            "https://example.com/stream/movie/tt1.json",  # não é o manifest
            "https://example.com/a/../b/manifest.json",
            "https://example.com/a/%2e%2e/b/manifest.json",
            "https://example.com//manifest.json",
            "https://exa mple.com/manifest.json",
            "https://example.com/" + "a" * 700 + "/manifest.json",
            "ftp://example.com/manifest.json",
            "javascript:alert(1)//manifest.json",
        ],
    )
    def test_recusa(self, text):
        with pytest.raises(AddonError) as exc:
            parse_addon_url(text)
        assert SECRET not in exc.value.message and "example.com" not in exc.value.message

    def test_impressao_digital_nao_expoe_a_chave(self):
        assert SECRET not in parse_addon_url(URL).fingerprint


class TestEnderecos:
    @pytest.mark.parametrize(
        ("address", "public"),
        [
            ("8.8.8.8", True),
            ("2606:4700:4700::1111", True),
            ("127.0.0.1", False),
            ("10.1.2.3", False),
            ("172.16.0.5", False),
            ("192.168.1.1", False),
            ("169.254.169.254", False),
            ("100.64.0.1", False),
            ("0.0.0.0", False),
            ("224.0.0.1", False),
            ("::1", False),
            ("fc00::1", False),
            ("fe80::1", False),
            ("::ffff:127.0.0.1", False),
            ("::ffff:10.0.0.1", False),
            ("não é ip", False),
        ],
    )
    def test_so_enderecos_publicos(self, address, public):
        assert _is_public(address) is public

    @pytest.mark.asyncio
    async def test_resolve_para_o_ip_validado(self, monkeypatch):
        loop = asyncio.get_running_loop()

        async def fake(host, port, **kwargs):
            return [(2, 1, 6, "", ("93.184.216.34", 443)), (10, 1, 6, "", ("2606:2800::1", 443, 0, 0))]

        monkeypatch.setattr(loop, "getaddrinfo", fake)
        assert await resolve_public("example.com") == "93.184.216.34"

    @pytest.mark.asyncio
    async def test_qualquer_endereco_privado_derruba_o_dominio(self, monkeypatch):
        loop = asyncio.get_running_loop()

        async def rebinding(host, port, **kwargs):
            return [(2, 1, 6, "", ("93.184.216.34", 443)), (2, 1, 6, "", ("10.0.0.5", 443))]

        monkeypatch.setattr(loop, "getaddrinfo", rebinding)
        with pytest.raises(AddonError, match="não pública"):
            await resolve_public("example.com")

    @pytest.mark.asyncio
    async def test_dns_que_falha(self, monkeypatch):
        loop = asyncio.get_running_loop()

        async def nx(host, port, **kwargs):
            raise OSError("nxdomain")

        monkeypatch.setattr(loop, "getaddrinfo", nx)
        with pytest.raises(AddonError) as exc:
            await resolve_public("example.com")
        assert exc.value.status == 502


# ── cliente ──


def _json(status, payload=None, raw=None, headers=None):
    """Resposta ainda não lida, como a de uma conexão real (MockTransport lê `content=`)."""
    body = raw if raw is not None else json.dumps(payload).encode()
    return httpx.Response(status, headers=headers or {}, stream=httpx.ByteStream(body))


class FakeAddon:
    def __init__(self):
        self.requests: list[httpx.Request] = []
        self.status = 200
        self.location = None
        self.body: object = {"streams": []}
        self.raw: bytes | None = None
        self.manifest = {"name": "IndexaBR", "types": ["movie", "series", "anime"], "resources": ["catalog", "stream"]}

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.location:
            return _json(302, {}, headers={"Location": self.location})
        if self.status != 200:
            return _json(self.status, {})
        if request.url.path.endswith("/manifest.json"):
            return _json(200, self.manifest)
        if self.raw is not None:
            return _json(200, raw=self.raw)
        return _json(200, self.body)


async def _resolver(host):
    return "93.184.216.34"


def make_client(addon: FakeAddon) -> AddonClient:
    return AddonClient(transport=httpx.MockTransport(addon.handler), resolver=_resolver)


class TestCliente:
    @pytest.mark.asyncio
    async def test_conecta_no_ip_validado_com_host_e_sni_do_dominio(self):
        addon = FakeAddon()
        ref = parse_addon_url(URL)
        await make_client(addon).get_json(ref, f"/stream/movie/{IMDB}.json", 4)
        sent = addon.requests[0]
        assert sent.url.host == "93.184.216.34"
        assert sent.url.path == f"/{SECRET}/stream/movie/{IMDB}.json"
        assert sent.headers["host"] == "indexa.example.com"
        assert sent.extensions["sni_hostname"] == "indexa.example.com"

    @pytest.mark.asyncio
    async def test_redirecionamento_nao_e_seguido(self):
        addon = FakeAddon()
        addon.location = "http://169.254.169.254/latest/meta-data"
        with pytest.raises(AddonError) as exc:
            await make_client(addon).get_json(parse_addon_url(URL), "/x.json", 4)
        assert exc.value.status == 502
        assert len(addon.requests) == 1

    @pytest.mark.asyncio
    @pytest.mark.parametrize("status", [404, 500])
    async def test_status_diferente_de_200(self, status):
        addon = FakeAddon()
        addon.status = status
        with pytest.raises(AddonError, match=str(status)):
            await make_client(addon).get_json(parse_addon_url(URL), "/x.json", 4)

    @pytest.mark.asyncio
    async def test_resposta_grande_demais_invalida_ou_nao_objeto(self):
        ref = parse_addon_url(URL)
        for raw in (b"x" * 1_100_000, b"nao e json", b"[1,2]"):
            addon = FakeAddon()
            addon.raw = raw
            with pytest.raises(AddonError):
                await make_client(addon).get_json(ref, "/x.json", 4)

    @pytest.mark.asyncio
    async def test_erro_de_rede_nao_cita_a_url(self):
        def boom(request):
            raise httpx.ConnectError(f"falhou {request.url}")

        client = AddonClient(transport=httpx.MockTransport(boom), resolver=_resolver)
        with pytest.raises(AddonError) as exc:
            await client.get_json(parse_addon_url(URL), "/x.json", 4)
        assert SECRET not in exc.value.message and "93.184" not in exc.value.message

    @pytest.mark.asyncio
    async def test_manifest_exige_stream_e_filtra_tipos(self):
        addon = FakeAddon()
        info = await make_client(addon).manifest(parse_addon_url(URL))
        assert info == {"name": "IndexaBR", "types": ["movie", "series"]}
        addon.manifest = {"name": "So catalogo", "resources": ["catalog"]}
        with pytest.raises(AddonError, match="não oferece streams"):
            await make_client(addon).manifest(parse_addon_url(URL))
        addon.manifest = {"name": "Objeto", "resources": [{"name": "stream", "types": ["movie"]}]}
        assert (await make_client(addon).manifest(parse_addon_url(URL)))["name"] == "Objeto"


# ── streams ──


def parse(items, **kw):
    return parse_streams(
        {"streams": items}, type=kw.get("type", "movie"), imdb_id=IMDB,
        stremio_id=kw.get("stremio_id", IMDB), fallback_label="indexa.example.com",
    )


class TestStreams:
    def test_torrent_e_link_direto(self):
        out = parse([
            {"name": "IndexaBR\n1080p", "title": "Matrix 1999\n👤 12", "infoHash": HASH.upper(),
             "fileIdx": 2, "sources": ["tracker:udp://t", "http://x", "dht:" + HASH]},
            {"name": "RD", "title": "Matrix", "url": "https://cdn.real-debrid.com/d/abc",
             "behaviorHints": {"filename": "Matrix.mkv", "videoSize": 5, "notWebReady": True}},
        ])
        torrent, link = out
        assert torrent.infoHash == HASH and torrent.fileIdx == 2
        assert torrent.sources == ["tracker:udp://t", "dht:" + HASH]
        assert torrent.name == "Tupi Stream • IndexaBR"
        assert torrent.title == "Matrix 1999\n👤 12"  # quebra de linha preservada
        assert link.url == "https://cdn.real-debrid.com/d/abc"
        assert link.behaviorHints == {"filename": "Matrix.mkv", "videoSize": 5, "notWebReady": True}

    @pytest.mark.parametrize(
        "item",
        [
            "texto",
            {"name": "x"},
            {"url": "http://cdn.example.com/v.mp4"},  # sem TLS
            {"url": "https://u:p@cdn.example.com/v.mp4"},
            {"url": "javascript:alert(1)"},
            {"url": "https://cdn.example.com/a b"},
            {"url": "https://cdn.example.com/" + "a" * 2100},
            {"infoHash": "zz"},
            {"externalUrl": "https://x.example.com/", "ytId": "AAAAAAAAAAA"},
            {"url": "https://cdn.example.com/v.mp4", "type": "series"},
            {"url": "https://cdn.example.com/v.mp4", "metaId": "tt9999999"},
        ],
    )
    def test_descarta(self, item):
        assert parse([item]) == []

    def test_dicas_de_proxy_e_campos_desconhecidos_ficam_de_fora(self):
        out = parse([{
            "url": "https://cdn.example.com/v.mp4",
            "behaviorHints": {"proxyHeaders": {"request": {"Authorization": "x"}},
                              "videoSize": True, "notWebReady": "sim", "bingeGroup": "g", "outro": 1},
        }])
        assert out[0].behaviorHints == {"bingeGroup": "g"}

    def test_limpa_controles_e_limita_tamanho(self):
        out = parse([{"url": "https://cdn.example.com/v", "name": "A\x00B\x1b" + "x" * 200,
                      "title": "linha1\n\x07linha2" + "y" * 900}])
        assert "\x00" not in out[0].name and "\x1b" not in out[0].name and len(out[0].name) <= 80
        assert "\x07" not in out[0].title and len(out[0].title) <= 400 and "\n" in out[0].title

    def test_repetidos_somem_e_ha_teto(self):
        same = {"url": "https://cdn.example.com/v.mp4"}
        assert len(parse([same, dict(same)])) == 1
        many = [{"url": f"https://cdn.example.com/{i}"} for i in range(40)]
        assert len(parse(many)) == 15

    def test_serie_confere_o_meta_id(self):
        item = {"url": "https://cdn.example.com/e1", "metaId": f"{IMDB}:1:2"}
        assert len(parse([item], type="series", stremio_id=f"{IMDB}:1:2")) == 1
        assert parse([item], type="series", stremio_id=f"{IMDB}:1:3") == []

    def test_streams_que_nao_e_lista(self):
        assert parse_streams({"streams": "x"}, type="movie", imdb_id=IMDB, stremio_id=IMDB, fallback_label="h") == []


class TestUserAddons:
    @pytest.mark.asyncio
    async def test_cache_curto_por_addon_e_episodio(self):
        addon = FakeAddon()
        addon.body = {"streams": [{"url": "https://cdn.example.com/v.mp4"}]}
        service = UserAddons(make_client(addon))
        first = await service.streams(URL, type="movie", stremio_id=IMDB, imdb_id=IMDB)
        again = await service.streams(URL, type="movie", stremio_id=IMDB, imdb_id=IMDB)
        assert first == again and len(addon.requests) == 1
        other = URL.replace(SECRET, "outra-chave")
        await service.streams(other, type="movie", stremio_id=IMDB, imdb_id=IMDB)
        assert len(addon.requests) == 2  # a chave de outro usuário não reaproveita o cache

    @pytest.mark.asyncio
    async def test_copias_independentes(self):
        addon = FakeAddon()
        addon.body = {"streams": [{"url": "https://cdn.example.com/v.mp4"}]}
        service = UserAddons(make_client(addon))
        first = await service.streams(URL, type="movie", stremio_id=IMDB, imdb_id=IMDB)
        first[0].name = "alterado"
        second = await service.streams(URL, type="movie", stremio_id=IMDB, imdb_id=IMDB)
        assert second[0].name != "alterado"

    @pytest.mark.asyncio
    async def test_id_invalido_nao_chama_o_addon(self):
        addon = FakeAddon()
        service = UserAddons(make_client(addon))
        assert await service.streams(URL, type="movie", stremio_id="../x", imdb_id="x") == []
        assert await service.streams(URL, type="anime", stremio_id=IMDB, imdb_id=IMDB) == []
        assert addon.requests == []

    @pytest.mark.asyncio
    async def test_url_da_serie_leva_temporada_e_episodio(self):
        addon = FakeAddon()
        service = UserAddons(make_client(addon))
        await service.streams(URL, type="series", stremio_id=f"{IMDB}:2:5", imdb_id=IMDB)
        assert addon.requests[0].url.path == f"/{SECRET}/stream/series/{IMDB}:2:5.json"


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


def _torrent():
    return TorrentResult(
        title="Matrix 1080p", info_hash="b" * 40, magnet="magnet:?xt=urn:btih:" + "b" * 40,
        quality="1080p", source="Teste",
    )


async def _run(service, urls=(URL,), title=("The Matrix", "Matrix"), drive=None, **kwargs):
    with (
        patch("app.services.stream_aggregator.user_addons", service),
        patch("app.services.stream_aggregator.cache", _Cache()),
        patch.object(StreamAggregator, "_fetch_title", AsyncMock(return_value=title)),
        patch.object(StreamAggregator, "_fetch_year", AsyncMock(return_value=1999)),
        patch.object(StreamAggregator, "_search_and_cache", AsyncMock(return_value=[_torrent()])),
    ):
        return await _aggregator().get_streams(
            IMDB, "movie", "req", addon_urls=urls, request_base_url="https://tupi.example",
            drive_connection_id=drive, **kwargs,
        )


class TestAgregador:
    @pytest.mark.asyncio
    async def test_streams_do_addon_vem_antes_dos_torrents(self):
        addon = FakeAddon()
        addon.body = {"streams": [{"name": "IndexaBR", "url": "https://cdn.example.com/v.mp4"}]}
        streams = await _run(UserAddons(make_client(addon)))
        assert [bool(s.url) for s in streams] == [True, False]
        assert streams[0].url == "https://cdn.example.com/v.mp4"
        assert streams[1].infoHash == "b" * 40

    @pytest.mark.asyncio
    async def test_addon_com_erro_nao_derruba_os_outros_nem_os_torrents(self):
        good, bad = FakeAddon(), FakeAddon()
        good.body = {"streams": [{"url": "https://cdn.example.com/ok.mp4"}]}
        bad.status = 500

        def route(request):
            return (bad if "ruim.example.com" in request.headers["host"] else good).handler(request)

        service = UserAddons(AddonClient(transport=httpx.MockTransport(route), resolver=_resolver))
        streams = await _run(service, urls=("https://ruim.example.com/k/manifest.json", URL))
        assert [s.url for s in streams if s.url] == ["https://cdn.example.com/ok.mp4"]
        assert any(s.infoHash for s in streams)

    @pytest.mark.asyncio
    async def test_roda_mesmo_sem_resolver_o_titulo(self):
        addon = FakeAddon()
        addon.body = {"streams": [{"url": "https://cdn.example.com/v.mp4"}]}
        streams = await _run(UserAddons(make_client(addon)), title=(IMDB, IMDB), drive="A" * 32)
        assert streams[0].url == "https://cdn.example.com/v.mp4"

    @pytest.mark.asyncio
    async def test_desabilitado_nao_consulta_o_addon(self, monkeypatch):
        monkeypatch.setattr(settings, "ENABLE_USER_ADDONS", False)
        addon = FakeAddon()
        streams = await _run(UserAddons(make_client(addon)))
        assert addon.requests == [] and [s.url for s in streams] == [None]

    @pytest.mark.asyncio
    async def test_arquivo_do_drive_vem_antes_do_addon(self):
        addon = FakeAddon()
        addon.body = {"streams": [{"url": "https://cdn.example.com/addon.mp4"}]}
        drive = AsyncMock()
        drive.find.return_value = [DriveFile("1AbCdEfGhIjKlMnOpQrStUv", "The Matrix 1999.mp4", 10, None, ())]
        with patch("app.services.stream_aggregator.drive_library", drive):
            streams = await _run(UserAddons(make_client(addon)), drive="A" * 32)
        assert "/drive/play/" in streams[0].url
        assert streams[1].url == "https://cdn.example.com/addon.mp4"

    @pytest.mark.asyncio
    async def test_log_nunca_tem_a_url_do_usuario(self, caplog):
        caplog.set_level(logging.DEBUG)
        addon = FakeAddon()
        addon.status = 500
        await _run(UserAddons(make_client(addon)))
        assert SECRET not in caplog.text

    @pytest.mark.asyncio
    async def test_configuracao_repassa_as_urls(self):
        from app.services.configuration_store import PrivateConfiguration

        private = PrivateConfiguration("", False, ("yts",), "any", None, (), (URL,))
        with (
            patch("app.routes.configurations.configuration_store.get", AsyncMock(return_value=private)),
            patch("app.routes.stream.aggregator.get_streams", AsyncMock(return_value=[])) as get_streams,
        ):
            async with _client() as client:
                response = await client.get(f"/config/{'B' * 32}/stream/movie/{IMDB}.json")
        assert response.status_code == 200
        assert get_streams.await_args.kwargs["addon_urls"] == (URL,)


def _client():
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


# ── configuração, verificação e tela ──


class TestConfiguracao:
    @pytest.mark.asyncio
    async def test_cria_so_com_addon_normaliza_e_nao_ecoa(self, tmp_path, monkeypatch):
        from app.services.cache import SQLiteCacheBackend

        backend = SQLiteCacheBackend(str(tmp_path / "cache.db"))
        await backend.init()
        monkeypatch.setattr("app.services.configuration_store.cache", backend)
        monkeypatch.setattr("app.routes.configurations.configuration_store", ConfigurationStore())
        stremio = f"stremio://indexa.example.com/{SECRET}/manifest.json"
        try:
            async with _client() as client:
                response = await client.post(
                    "/api/configurations",
                    json={"addon_urls": [stremio, URL], "source_ids": ["yts"]},
                )
            config_id = response.json()["manifest_url"].split("/")[-2]
            loaded = await ConfigurationStore().get(config_id)
        finally:
            await backend.close()
        assert response.status_code == 201 and SECRET not in response.text
        assert loaded.addon_urls == (URL,)  # stremio:// virou https:// e o repetido sumiu
        assert loaded.rd_token == "" and loaded.mega_links == ()

    @pytest.mark.asyncio
    async def test_url_invalida_nao_e_ecoada(self):
        async with _client() as client:
            response = await client.post(
                "/api/configurations",
                json={"addon_urls": [f"http://10.0.0.1/{SECRET}/manifest.json"], "source_ids": ["yts"]},
            )
        assert response.status_code == 422 and SECRET not in response.text

    @pytest.mark.asyncio
    async def test_desabilitado_e_limite(self, monkeypatch):
        async with _client() as client:
            many = await client.post(
                "/api/configurations", json={"addon_urls": [URL] * 6, "source_ids": ["yts"]}
            )
            monkeypatch.setattr(settings, "ENABLE_USER_ADDONS", False)
            off = await client.post(
                "/api/configurations", json={"addon_urls": [URL], "source_ids": ["yts"]}
            )
        assert many.status_code == off.status_code == 422

    @pytest.mark.asyncio
    async def test_registro_corrompido_e_recusado(self, tmp_path, monkeypatch):
        from app.services.cache import SQLiteCacheBackend
        from app.services.configuration_store import ConfigurationCorruptError, seal_json

        backend = SQLiteCacheBackend(str(tmp_path / "cache.db"))
        await backend.init()
        monkeypatch.setattr("app.services.configuration_store.cache", backend)
        try:
            for bad in ("texto", [URL] * 6, [123]):
                payload = {"rd_token": "t", "include_p2p": False, "source_ids": ["yts"], "addon_urls": bad}
                await backend.set(CONFIG_CACHE_PREFIX + "C" * 32, {"version": 1, "ciphertext": seal_json(payload)}, ttl=60)
                with pytest.raises(ConfigurationCorruptError):
                    await ConfigurationStore().get("C" * 32)
        finally:
            await backend.close()


class TestVerificacao:
    @pytest.mark.asyncio
    async def test_addon_valido(self, monkeypatch):
        monkeypatch.setattr("app.routes.addon_check.addon_client", make_client(FakeAddon()))
        async with _client() as client:
            response = await client.post("/api/addons/check", json={"url": URL})
        assert response.json() == {"ok": True, "name": "IndexaBR", "types": ["movie", "series"]}
        assert response.headers["cache-control"] == "no-store"

    @pytest.mark.asyncio
    async def test_erros_nao_vazam_a_url(self, monkeypatch):
        addon = FakeAddon()
        addon.status = 500
        monkeypatch.setattr("app.routes.addon_check.addon_client", make_client(addon))
        async with _client() as client:
            down = await client.post("/api/addons/check", json={"url": URL})
            private = await client.post(
                "/api/addons/check", json={"url": f"https://127.0.0.1/{SECRET}/manifest.json"}
            )
        for response in (down, private):
            assert response.json()["ok"] is False and SECRET not in response.text

    @pytest.mark.asyncio
    async def test_desabilitado(self, monkeypatch):
        monkeypatch.setattr(settings, "ENABLE_USER_ADDONS", False)
        async with _client() as client:
            response = await client.post("/api/addons/check", json={"url": URL})
        assert response.status_code == 404


class TestPagina:
    @pytest.mark.asyncio
    async def test_cartao_so_quando_habilitado(self, monkeypatch):
        async with _client() as client:
            on = await client.get("/configure")
            monkeypatch.setattr(settings, "ENABLE_USER_ADDONS", False)
            off = await client.get("/configure")
        assert 'id="addon-card"' in on.text and "__ADDON_SECTION__" not in on.text
        assert 'id="addon-card"' not in off.text and "__ADDON_SECTION__" not in off.text
        assert 'type="password" class="addon-url"' in on.text  # a URL traz chaves
