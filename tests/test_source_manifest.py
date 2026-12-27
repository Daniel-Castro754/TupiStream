"""Manifesto declarativo de fontes: validação, assinatura, aprovação e integração."""

import json
import time
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError

from app.models.config import settings
from app.models.torrent import TorrentResult
from app.routes import configure, panel
from app.services import source_manifest
from app.services.source_manifest import (
    Manifest,
    ManifestError,
    approve_pending,
    diff_manifests,
    discard_pending,
    generate_keypair,
    load_active_manifest,
    parse_manifest_payload,
    pending_document,
    refresh_remote,
    sign_manifest,
    verify_signature,
)
from app.services.stream_aggregator import StreamAggregator
from app.tools import source_manifest as manifest_tool


def _fonte(**overrides) -> dict:
    base = {
        "id": "meusite",
        "name": "Meu Site",
        "type": "wordpress",
        "base_url": "https://meusite.example",
        "mirrors": ["https://www.meusite.example/"],
        "types": ["movie", "series"],
        "selectors": {"articles": ["article.post"], "links": ["h2 a"]},
        "search_path": "/",
        "query_param": "s",
        "enabled": True,
    }
    base.update(overrides)
    return base


def _manifesto(*fontes, version=1) -> dict:
    return {"version": version, "updated_at": "", "sources": list(fontes or [_fonte()])}


def _envelope(manifest: dict, key: str) -> dict:
    return {"manifest": manifest, "signature": sign_manifest(manifest, key)}


class TestValidacao:
    def test_entrada_valida_normaliza_urls_e_expande(self):
        parsed = parse_manifest_payload(_manifesto())
        [source] = parsed.sources
        assert source.id == "meusite"
        assert source.base_url == "https://meusite.example"
        assert source.mirrors == ["https://www.meusite.example"]
        assert source.urls == ["https://meusite.example", "https://www.meusite.example"]
        assert source.selectors.articles == ["article.post"]

    def test_manifesto_empacotado_e_valido(self):
        manifest = Manifest.model_validate(
            json.loads(source_manifest.BUNDLED_PATH.read_text(encoding="utf-8"))
        )
        assert isinstance(manifest.sources, list)

    @pytest.mark.parametrize(
        "campo, valor",
        [
            ("base_url", "http://meusite.example"),
            ("base_url", "https://127.0.0.1"),
            ("base_url", "https://site.local"),
            ("base_url", "https://user:senha@meusite.example"),
            ("base_url", "https://meusite.example:8443"),
            ("base_url", "https://meusite.example/?x=1"),
            ("base_url", "https://meusite.example/#topo"),
            ("base_url", "ftp://meusite.example"),
            ("mirrors", ["https://outro.example/../x"]),
            ("mirrors", ["http://outro.example"]),
            ("mirrors", [f"https://m{i}.example" for i in range(5)]),
            ("id", "MeuSite"),
            ("id", "a"),
            ("name", "Site\x00ruim"),
            ("type", "wordpress2"),
            ("types", ["anime"]),
            ("types", []),
            ("enabled", "true"),
            ("selectors", {"articles": ["article{color:red}"]}),
            ("selectors", {"links": ["a" * 81]}),
            ("selectors", {"links": [f"a{i}" for i in range(5)]}),
            ("selectors", {"articles": ["article"], "extra": []}),
            ("search_path", "/busca/../admin"),
            ("query_param", "s!x"),
            ("max_detail_pages", 11),
            ("desconhecido", 1),
        ],
    )
    def test_rejeita_entrada_invalida(self, campo, valor):
        with pytest.raises((ValidationError, ValueError)):
            parse_manifest_payload(_manifesto(_fonte(**{campo: valor})))

    def test_rejeita_ids_duplicados_e_colisao_com_fonte_nativa(self):
        with pytest.raises(ValidationError):
            parse_manifest_payload(_manifesto(_fonte(), _fonte(name="Outro")))
        with pytest.raises(ValueError):
            parse_manifest_payload(_manifesto(_fonte(id="yts", name="Colide")))

    def test_rejeita_mais_de_vinte_fontes(self):
        fontes = [_fonte(id=f"site{i}", name=f"Site {i}") for i in range(21)]
        with pytest.raises(ValidationError):
            parse_manifest_payload(_manifesto(*fontes))


class TestAssinatura:
    def test_assina_e_verifica(self):
        chave_privada, chave_publica = generate_keypair()
        manifest = _manifesto()
        assinatura = sign_manifest(manifest, chave_privada)
        assert verify_signature(manifest, assinatura, chave_publica) is True

    def test_manifesto_adulterado_ou_chave_errada_falham(self):
        privada, publica = generate_keypair()
        _outra_privada, outra_publica = generate_keypair()
        manifest = _manifesto()
        assinatura = sign_manifest(manifest, privada)
        adulterado = _manifesto(_fonte(base_url="https://outro.example"))
        assert verify_signature(adulterado, assinatura, publica) is False
        assert verify_signature(manifest, assinatura, outra_publica) is False
        assert verify_signature(manifest, "nao-e-base64", publica) is False

    def test_canonical_independe_da_ordem_das_chaves(self):
        a = {"sources": [{"id": "x"}], "version": 1}
        b = {"version": 1, "sources": [{"id": "x"}]}
        assert source_manifest.canonical_bytes(a) == source_manifest.canonical_bytes(b)


class TestDiffEAtivo:
    def test_diff_detecta_adicionada_removida_e_alterada(self):
        ativo = Manifest.model_validate(
            _manifesto(
                _fonte(id="sitea", name="A"),
                _fonte(id="siteb", name="B"),
            )
        )
        alvo = Manifest.model_validate(
            _manifesto(
                _fonte(id="sitea", name="A", mirrors=["https://novo.example"], enabled=False),
                _fonte(id="sitec", name="C"),
            )
        )
        mudancas = {m["id"]: m for m in diff_manifests(ativo, alvo)}
        assert mudancas["sitea"]["change"] == "changed"
        assert set(mudancas["sitea"]["fields"]) == {"mirrors", "enabled"}
        assert mudancas["siteb"]["change"] == "removed"
        assert mudancas["sitec"]["change"] == "added"
        assert mudancas["sitec"]["fields"] == []

    def test_ativo_corrompido_cai_para_o_empacotado(self, tmp_path, monkeypatch):
        monkeypatch.setattr(settings, "CACHE_DB_PATH", str(tmp_path / "cache.db"))
        (tmp_path / source_manifest.ACTIVE_FILE).write_text("{invalido", encoding="utf-8")
        assert load_active_manifest().sources == []

    def test_ativo_valido_e_usado(self, tmp_path, monkeypatch):
        monkeypatch.setattr(settings, "CACHE_DB_PATH", str(tmp_path / "cache.db"))
        (tmp_path / source_manifest.ACTIVE_FILE).write_text(
            json.dumps(_manifesto()), encoding="utf-8"
        )
        assert [s.id for s in load_active_manifest().sources] == ["meusite"]


class TestRefreshEAprovacao:
    @pytest.fixture
    def chaves(self, tmp_path, monkeypatch):
        privada, publica = generate_keypair()
        monkeypatch.setattr(settings, "CACHE_DB_PATH", str(tmp_path / "cache.db"))
        monkeypatch.setattr(
            settings, "SOURCE_MANIFEST_URL", "https://manifest.example/sources.json"
        )
        monkeypatch.setattr(settings, "SOURCE_MANIFEST_PUBLIC_KEY", publica)
        monkeypatch.setattr(settings, "SOURCE_MANIFEST_AUTO_APPROVE", False)
        return privada, publica

    def _cliente(self, body: bytes, status: int = 200) -> AsyncMock:
        client = AsyncMock()
        client.get = AsyncMock(
            return_value=httpx.Response(
                status,
                content=body,
                request=httpx.Request("GET", "https://manifest.example/sources.json"),
            )
        )
        return client

    async def test_nao_configurado(self, tmp_path, monkeypatch):
        monkeypatch.setattr(settings, "CACHE_DB_PATH", str(tmp_path / "cache.db"))
        monkeypatch.setattr(settings, "SOURCE_MANIFEST_URL", "")
        resultado = await refresh_remote(client=AsyncMock())
        assert resultado["ok"] is False
        assert "não configurados" in resultado["error"]

    async def test_baixa_assinado_fica_pendente_e_depois_aprova(self, chaves):
        privada, publica = chaves
        alvo = _manifesto(version=2)
        body = json.dumps(_envelope(alvo, privada)).encode()
        resultado = await refresh_remote(client=self._cliente(body))
        assert resultado == {
            "ok": True,
            "error": None,
            "changed": True,
            "pending": True,
            "activated": False,
        }
        pendente = pending_document()
        assert pendente is not None and pendente["source_host"] == "manifest.example"
        estado = source_manifest.status()
        assert estado["configured"] is True
        assert estado["pending"]["diff"][0]["id"] == "meusite"
        assert estado["pending"]["diff"][0]["change"] == "added"
        assert estado["active"]["sources"] == []

        aprovado = approve_pending()
        assert aprovado.version == 2
        assert pending_document() is None
        estado = source_manifest.status()
        assert estado["pending"] is None
        assert estado["active"]["from_remote"] is True
        assert [s["id"] for s in estado["active"]["sources"]] == ["meusite"]
        assert estado["active"]["sources"][0]["host"] == "meusite.example"
        assert load_active_manifest().version == 2

        # Mesmo manifesto de novo: não cria pendência.
        repetido = await refresh_remote(client=self._cliente(body))
        assert repetido["ok"] is True and repetido["changed"] is False
        assert pending_document() is None

    async def test_assinatura_invalida_e_recusada(self, chaves):
        privada, _publica = chaves
        outra_privada, _ = generate_keypair()
        alvo = _manifesto()
        body = json.dumps(_envelope(alvo, outra_privada)).encode()
        resultado = await refresh_remote(client=self._cliente(body))
        assert resultado["ok"] is False
        assert resultado["error"] == "assinatura inválida"
        assert pending_document() is None
        assert source_manifest.status()["last_error"] == "assinatura inválida"

    async def test_schema_invalido_mesmo_assinado_e_recusado(self, chaves):
        privada, _ = chaves
        alvo = _manifesto(_fonte(base_url="http://inseguro.example"), version=2)
        body = json.dumps(_envelope(alvo, privada)).encode()
        resultado = await refresh_remote(client=self._cliente(body))
        assert resultado["ok"] is False
        assert resultado["error"] == "manifesto inválido"
        assert pending_document() is None

    async def test_http_erro_e_registrado(self, chaves):
        resultado = await refresh_remote(client=self._cliente(b"", status=503))
        assert resultado["ok"] is False
        assert resultado["error"] == "HTTP 503"
        assert source_manifest.status()["last_error"] == "HTTP 503"

    async def test_auto_approve_ativa_na_hora(self, chaves, monkeypatch):
        privada, _ = chaves
        monkeypatch.setattr(settings, "SOURCE_MANIFEST_AUTO_APPROVE", True)
        body = json.dumps(_envelope(_manifesto(version=3), privada)).encode()
        resultado = await refresh_remote(client=self._cliente(body))
        assert resultado["activated"] is True
        assert resultado["pending"] is False
        assert pending_document() is None
        assert load_active_manifest().version == 3

    def test_approve_sem_pendente_falha(self, chaves):
        with pytest.raises(ManifestError):
            approve_pending()

    def test_approve_com_assinatura_adulterada_falha(self, chaves):
        privada, _ = chaves
        pendente = _envelope(_manifesto(version=2), privada)
        pendente["manifest"]["sources"][0]["base_url"] = "https://outro.example"
        path = source_manifest._state_path(source_manifest.PENDING_FILE)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(pendente), encoding="utf-8")
        with pytest.raises(ManifestError):
            approve_pending()
        assert load_active_manifest().sources == []

    def test_discard_remove_pendente(self, chaves):
        path = source_manifest._state_path(source_manifest.PENDING_FILE)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"manifest": _manifesto()}), encoding="utf-8")
        discard_pending()
        assert not path.exists()


class TestScraperDeclarativoEAgregador:
    def _ativar_manifesto(self, tmp_path, monkeypatch, **overrides) -> None:
        monkeypatch.setattr(settings, "CACHE_DB_PATH", str(tmp_path / "cache.db"))
        fonte = _fonte(
            id="meusite",
            name="Meu Site",
            search_path="/busca",
            query_param="q",
            selectors={"articles": ["article.custom"], "links": ["h3 a"]},
            **overrides,
        )
        (tmp_path / source_manifest.ACTIVE_FILE).write_text(
            json.dumps(_manifesto(fonte, version=4)), encoding="utf-8"
        )

    async def test_factory_e_busca_com_seletores_do_manifesto(self, tmp_path, monkeypatch):
        from app.scrapers.declarative import build_scraper

        self._ativar_manifesto(tmp_path, monkeypatch)
        [fonte] = load_active_manifest().sources
        cls = build_scraper(fonte)
        scraper = cls()
        html = (
            '<html><body><article class="custom"><h2><a href="/post-1/">Post 1</a></h2>'
            "</article></body></html>"
        )
        response = httpx.Response(
            200, text=html, request=httpx.Request("GET", "https://meusite.example/busca/?q=x")
        )
        torrent = TorrentResult(
            title="Filme Teste 2026 1080p Dublado",
            info_hash="a" * 40,
            magnet="magnet:?xt=urn:btih:" + "a" * 40,
            quality="1080p",
            source="Meu Site",
        )
        scraper._get_with_fallback = AsyncMock(return_value=response)
        scraper._get = AsyncMock(return_value=None)
        scraper._extrair_torrents = AsyncMock(return_value=[torrent])
        try:
            resultados = await scraper.search("Filme Teste", "tt1234567", "movie")
        finally:
            await scraper.close()
        assert [r.info_hash for r in resultados] == ["a" * 40]
        assert scraper.name == "Meu Site"
        assert scraper.source_id == "meusite"
        assert scraper._get_with_fallback.await_args.args[0][0] == (
            "https://meusite.example/busca/?q=Filme%20Teste"
        )
        scraper._extrair_torrents.assert_awaited_once_with("https://meusite.example/post-1/")

    async def test_agregador_carrega_roda_e_ignora_em_selecao_explicita(
        self, tmp_path, monkeypatch
    ):
        self._ativar_manifesto(tmp_path, monkeypatch)
        with (
            patch("app.services.stream_aggregator._build_scraper_list", return_value=[]),
            patch("app.services.stream_aggregator._build_direct_list", return_value=[]),
        ):
            aggregator = StreamAggregator()
        assert [s.name for s in aggregator.scrapers] == ["Meu Site"]
        health = aggregator.get_source_health()
        assert any(row.get("manifest") and row["id"] == "meusite" for row in health)

        torrent = TorrentResult(
            title="Filme Teste 2026 1080p",
            info_hash="b" * 40,
            magnet="magnet:?xt=urn:btih:" + "b" * 40,
            quality="1080p",
            source="Meu Site",
        )
        agregado = aggregator.scrapers[0]
        agregado.search = AsyncMock(return_value=[torrent])
        try:
            outcome = await aggregator._run_scrapers(
                "Filme Teste", "tt1234567", "movie", "req1", "ptbr", 5.0, selected_sources=None
            )
            assert [t.info_hash for t in outcome.torrents] == ["b" * 40]
            agregado.search.reset_mock()
            outcome = await aggregator._run_scrapers(
                "Filme Teste",
                "tt1234567",
                "movie",
                "req2",
                "ptbr",
                5.0,
                selected_sources=frozenset({"yts"}),
            )
            assert outcome.torrents == []
            agregado.search.assert_not_awaited()
        finally:
            await aggregator.close()

    async def test_cache_key_inclui_tag_do_manifesto(self, tmp_path, monkeypatch):
        self._ativar_manifesto(tmp_path, monkeypatch)
        tag = source_manifest.cache_tag()
        assert tag
        with (
            patch("app.services.stream_aggregator._build_scraper_list", return_value=[]),
            patch("app.services.stream_aggregator._build_direct_list", return_value=[]),
        ):
            aggregator = StreamAggregator()
        cached = AsyncMock(return_value=[])
        aggregator._get_cached_torrents = cached
        try:
            await aggregator._get_streams_core(
                "tt1234567", "movie", "req", t_start=time.monotonic()
            )
        finally:
            await aggregator.close()
        assert f":mf={tag}" in cached.await_args_list[0].args[0]

    async def test_apply_manifest_troca_fontes_e_fecha_as_antigas(self, tmp_path, monkeypatch):
        self._ativar_manifesto(tmp_path, monkeypatch)
        with (
            patch("app.services.stream_aggregator._build_scraper_list", return_value=[]),
            patch("app.services.stream_aggregator._build_direct_list", return_value=[]),
        ):
            aggregator = StreamAggregator()
        antigo = aggregator.scrapers[0]
        fonte_nova = _fonte(id="novosite", name="Novo Site", base_url="https://novo.example")
        (tmp_path / source_manifest.ACTIVE_FILE).write_text(
            json.dumps(_manifesto(fonte_nova, version=5)), encoding="utf-8"
        )
        await aggregator.apply_manifest()
        try:
            assert [s.name for s in aggregator.scrapers] == ["Novo Site"]
            assert antigo.client.is_closed is True
            ids = {row["id"] for row in aggregator.get_source_health() if row.get("manifest")}
            assert ids == {"novosite"}
        finally:
            await aggregator.close()


class TestPainelEManifesto:
    @pytest.fixture
    def app_local(self, tmp_path, monkeypatch):
        monkeypatch.setattr(settings, "CACHE_DB_PATH", str(tmp_path / "cache.db"))
        monkeypatch.setattr(settings, "ENABLE_LOCAL_PANEL", True)
        monkeypatch.setattr(settings, "PANEL_TV_PORT", 8001)
        app = FastAPI()
        app.include_router(configure.router)
        app.include_router(panel.router)
        return app

    async def test_endpoints_do_manifesto(self, app_local, tmp_path, monkeypatch):
        host = "http://127.0.0.1:8000"
        headers = {"X-TupiStream": "panel-v2", "Origin": host}
        (tmp_path / source_manifest.ACTIVE_FILE).write_text(
            json.dumps(_manifesto()), encoding="utf-8"
        )
        transport = ASGITransport(app=app_local, client=("127.0.0.1", 43210))
        async with AsyncClient(transport=transport, base_url=host) as client:
            assert (await client.get("/panel/manifest")).status_code == 403
            client.headers.update(headers)
            estado = (await client.get("/panel/manifest")).json()
            assert [s["id"] for s in estado["active"]["sources"]] == ["meusite"]
            assert estado["pending"] is None

            # Sem pendência: aprovar devolve 409.
            assert (await client.post("/panel/manifest/approve", json={})).status_code == 409

            # Refresh usa o manifesto remoto (mockado).
            monkeypatch.setattr(
                source_manifest,
                "refresh_remote",
                AsyncMock(return_value={"ok": True, "error": None, "changed": False}),
            )
            resposta = await client.post("/panel/manifest/refresh", json={})
            assert resposta.status_code == 200
            source_manifest.refresh_remote.assert_awaited_once()

            # Aprovação: promove pendente e recarrega o agregador.
            privada, publica = generate_keypair()
            monkeypatch.setattr(settings, "SOURCE_MANIFEST_PUBLIC_KEY", publica)
            pendente = _envelope(_manifesto(_fonte(id="outro", name="Outro"), version=6), privada)
            (tmp_path / source_manifest.PENDING_FILE).write_text(
                json.dumps(pendente), encoding="utf-8"
            )
            agregador = __import__("app.routes.stream", fromlist=["aggregator"]).aggregator
            with patch.object(agregador, "apply_manifest", AsyncMock()) as aplicar:
                resposta = await client.post("/panel/manifest/approve", json={})
            assert resposta.status_code == 200
            assert resposta.json()["ok"] is True
            aplicar.assert_awaited_once()
            assert [s["id"] for s in resposta.json()["active"]["sources"]] == ["outro"]

            # Descarte de pendente.
            (tmp_path / source_manifest.PENDING_FILE).write_text(
                json.dumps(pendente), encoding="utf-8"
            )
            resposta = await client.post("/panel/manifest/discard", json={})
            assert resposta.status_code == 200
            assert pending_document() is None

    async def test_endpoint_nao_local_retorna_404(self, app_local):
        transport = ASGITransport(app=app_local, client=("192.0.2.10", 1111))
        async with AsyncClient(transport=transport, base_url="http://192.0.2.10:8000") as client:
            assert (await client.get("/panel/manifest")).status_code == 404


class TestFerramentaCli:
    def test_gera_chave_assina_e_verifica(self, tmp_path, capsys):
        chave = tmp_path / "manifest.key"
        assert manifest_tool.main(["generate-key", "--key-file", str(chave)]) == 0
        publica = capsys.readouterr().out.strip()
        assert len(publica) >= 40
        assert chave.read_text(encoding="ascii").strip()

        origem = tmp_path / "sources.json"
        origem.write_text(json.dumps(_manifesto()), encoding="utf-8")
        assinado = tmp_path / "signed.json"
        assert (
            manifest_tool.main(
                [
                    "sign",
                    "--manifest",
                    str(origem),
                    "--key-file",
                    str(chave),
                    "--out",
                    str(assinado),
                ]
            )
            == 0
        )
        envelope = json.loads(assinado.read_text(encoding="utf-8"))
        assert verify_signature(envelope["manifest"], envelope["signature"], publica)

        assert manifest_tool.main(["verify", "--file", str(assinado), "--public-key", publica]) == 0
        assert capsys.readouterr().out.strip().splitlines()[-1] == "ok"

        envelope["manifest"]["version"] = 99
        assinado.write_text(json.dumps(envelope), encoding="utf-8")
        assert manifest_tool.main(["verify", "--file", str(assinado), "--public-key", publica]) == 1
        assert capsys.readouterr().out.strip().splitlines()[-1] == "assinatura inválida"
