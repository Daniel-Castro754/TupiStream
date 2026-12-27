"""Ferramentas do Source Watch: auditoria de fontes, relatório e registro."""

import asyncio
import json
import time
from unittest.mock import AsyncMock, patch

import pytest

from app.models.config import settings
from app.models.torrent import TorrentResult
from app.scrapers.apibay import ApibayScraper
from app.scrapers.direct_base import DirectProvider
from app.scrapers.eztv import EZTVScraper
from app.services.panel import IDS, Preferences
from app.services.stream_aggregator import (
    ALL_REGISTRY,
    SCRAPER_REGISTRY,
    SOURCE_ID_BY_FLAG,
    StreamAggregator,
    parse_source_ids,
)
from app.tools import source_audit, source_watch


class TestRegistroNovasFontes:
    def test_eztv_e_tpb_estao_no_registry_como_opt_in(self, monkeypatch):
        from app.routes.configure import OPTIONAL_SOURCE_FLAGS, _get_scraper_entries

        classes = {cls for _, cls in SCRAPER_REGISTRY}
        assert EZTVScraper in classes
        assert ApibayScraper in classes
        assert SOURCE_ID_BY_FLAG["ENABLE_EZTV"] == "eztv"
        assert SOURCE_ID_BY_FLAG["ENABLE_TPB"] == "tpb"
        assert parse_source_ids("eztv,tpb") == frozenset({"eztv", "tpb"})
        assert {"ENABLE_EZTV", "ENABLE_TPB"} <= OPTIONAL_SOURCE_FLAGS
        assert ("ENABLE_EZTV", EZTVScraper) in ALL_REGISTRY

        ativos, _ = _get_scraper_entries()
        assert "eztv" not in {entry["id"] for entry in ativos}  # desligado por padrão

        monkeypatch.setattr(settings, "ENABLE_EZTV", True)
        ativos, _ = _get_scraper_entries()
        entrada = next(entry for entry in ativos if entry["id"] == "eztv")
        assert entrada["default_selected"] == "false"

    async def test_painel_inclui_fontes_novas_habilitadas_como_primarias(self):
        torrent = TorrentResult(
            title="Matrix 1999 1080p",
            info_hash="a" * 40,
            magnet="magnet:?xt=urn:btih:" + "a" * 40,
            quality="1080p",
            source="EZTV",
        )
        with (
            patch(
                "app.services.stream_aggregator._build_scraper_list",
                return_value=[EZTVScraper()],
            ),
            patch("app.services.stream_aggregator._build_direct_list", return_value=[]),
        ):
            aggregator = StreamAggregator()
        cached = AsyncMock(return_value=[torrent])
        aggregator._get_cached_torrents = cached
        p = Preferences(source=[2] * len(IDS), backup=0, limit=1)
        try:
            await aggregator._get_streams_core(
                "tt1234567",
                "movie",
                "test",
                t_start=time.monotonic(),
                preferences=p,
            )
        finally:
            await aggregator.close()
        assert "sources=eztv:panel-raw" in cached.await_args_list[0].args[0]


class _FakeBase:
    name = "Fake"
    base_url = "https://fake.example/path?segredo=1"
    SUPPORTED_TYPES = ("movie", "series")
    last_error = None

    def __init__(self):
        self.calls = []
        self.closed = False

    async def close(self):
        self.closed = True


class TestAuditSource:
    async def test_ok_classifica_e_nao_expoe_caminho_da_url(self, monkeypatch):
        monkeypatch.setattr(settings, "ENABLE_YTS", True)

        class _Ok(_FakeBase):
            async def search(self, query, imdb_id, type, season=None, episode=None):
                self.calls.append((query, imdb_id, type))
                return [object(), object()]

        row = await source_audit.audit_source("ENABLE_YTS", _Ok, timeout=5)
        assert row["status"] == "ok"
        assert row["count"] == 2
        assert row["id"] == "yts"
        assert row["origin"] == "https://fake.example"
        assert row["error"] is None
        assert row["elapsed_ms"] >= 0

    async def test_serie_usa_amostra_de_serie(self, monkeypatch):
        monkeypatch.setattr(settings, "ENABLE_YTS", True)

        class _Serie(_FakeBase):
            SUPPORTED_TYPES = ("series",)

            async def search(self, query, imdb_id, type, season=None, episode=None):
                self.calls.append((query, imdb_id, type, season, episode))
                return [object()]

        row = await source_audit.audit_source("ENABLE_YTS", _Serie, timeout=5)
        assert row["status"] == "ok"
        assert row["count"] == 1
        scraper = _Serie()
        amostras = source_audit.samples_for(scraper)
        assert [a[2] for a in amostras] == ["series"]
        assert amostras[0][4] == 1 and amostras[0][5] == 1

    async def test_fonte_que_aceita_year_recebe_o_ano(self, monkeypatch):
        monkeypatch.setattr(settings, "ENABLE_YTS", True)

        class _ComAno(_FakeBase):
            async def search(self, query, imdb_id, type, season=None, episode=None, *, year=None):
                self.calls.append((query, imdb_id, type, year))
                return [object()]

        row = await source_audit.audit_source("ENABLE_YTS", _ComAno, timeout=5)
        assert row["status"] == "ok"

    async def test_vazio_sem_erro_e_empty(self, monkeypatch):
        monkeypatch.setattr(settings, "ENABLE_YTS", True)

        class _Vazio(_FakeBase):
            async def search(self, query, imdb_id, type, season=None, episode=None):
                return []

        row = await source_audit.audit_source("ENABLE_YTS", _Vazio, timeout=5)
        assert row["status"] == "empty"
        assert row["count"] == 0
        assert row["error"] is None

    async def test_last_error_vira_error(self, monkeypatch):
        monkeypatch.setattr(settings, "ENABLE_YTS", True)

        class _Bloqueado(_FakeBase):
            async def search(self, query, imdb_id, type, season=None, episode=None):
                self.last_error = "HTTP 403: bloqueado"
                return []

        row = await source_audit.audit_source("ENABLE_YTS", _Bloqueado, timeout=5)
        assert row["status"] == "error"
        assert "403" in row["error"]

    async def test_excecao_vira_error(self, monkeypatch):
        monkeypatch.setattr(settings, "ENABLE_YTS", True)

        class _Quebra(_FakeBase):
            async def search(self, query, imdb_id, type, season=None, episode=None):
                raise RuntimeError("boom")

        row = await source_audit.audit_source("ENABLE_YTS", _Quebra, timeout=5)
        assert row["status"] == "error"
        assert "boom" in row["error"]

    async def test_timeout(self, monkeypatch):
        monkeypatch.setattr(settings, "ENABLE_YTS", True)

        class _Lento(_FakeBase):
            async def search(self, query, imdb_id, type, season=None, episode=None):
                await asyncio.sleep(1)
                return []

        row = await source_audit.audit_source("ENABLE_YTS", _Lento, timeout=0.05)
        assert row["status"] == "timeout"
        assert "0s" not in row["error"] or "sem resposta" in row["error"]

    async def test_desabilitada_nao_instancia(self, monkeypatch):
        monkeypatch.setattr(settings, "ENABLE_YTS", False)

        class _Nunca(_FakeBase):
            def __init__(self):
                raise AssertionError("não deveria instanciar fonte desabilitada")

            async def search(self, query, imdb_id, type, season=None, episode=None):
                return []

        row = await source_audit.audit_source("ENABLE_YTS", _Nunca, timeout=5)
        assert row["status"] == "disabled"

    async def test_sem_configuracao(self, monkeypatch):
        monkeypatch.setattr(settings, "ENABLE_YOUTUBE", True)

        class _SemChave(_FakeBase):
            @classmethod
            def is_configured(cls):
                return False

            async def search(self, query, imdb_id, type, season=None, episode=None):
                return []

        row = await source_audit.audit_source("ENABLE_YOUTUBE", _SemChave, timeout=5)
        assert row["status"] == "not_configured"

    async def test_betor_sem_catalogo_local(self, monkeypatch, tmp_path):
        monkeypatch.setattr(settings, "ENABLE_BETOR", True)
        monkeypatch.setattr(settings, "BETOR_DB_PATH", str(tmp_path / "ausente.db"))

        class _Betor(_FakeBase):
            async def search(self, query, imdb_id, type, season=None, episode=None):
                return []

        row = await source_audit.audit_source("ENABLE_BETOR", _Betor, timeout=5)
        assert row["status"] == "sem_catalogo"

    async def test_fonte_direta_chama_search_direct_com_ano(self, monkeypatch):
        monkeypatch.setattr(settings, "ENABLE_YOUTUBE", True)

        class _Direta(DirectProvider):
            name = "Direta"
            base_url = "https://direct.example"

            async def search_direct(self, query, imdb_id, type, year):
                self.ultima = (query, imdb_id, type, year)
                return []

        row = await source_audit.audit_source("ENABLE_YOUTUBE", _Direta, timeout=5)
        assert row["status"] == "empty"


class TestRunAuditEReport:
    async def test_run_audit_agrega_e_filtra_por_id(self, monkeypatch):
        monkeypatch.setattr(settings, "ENABLE_YTS", True)
        monkeypatch.setattr(settings, "ENABLE_ARCHIVE_ORG", False)

        class _Ok(_FakeBase):
            async def search(self, query, imdb_id, type, season=None, episode=None):
                return [object()]

        monkeypatch.setattr(
            source_audit,
            "ALL_REGISTRY",
            [("ENABLE_YTS", _Ok), ("ENABLE_ARCHIVE_ORG", _Ok)],
        )
        report = await source_audit.run_audit(source_ids=["yts"], timeout=5)
        assert report["generated_at"]
        assert [row["id"] for row in report["results"]] == ["yts"]
        assert report["results"][0]["status"] == "ok"

        completo = await source_audit.run_audit(timeout=5)
        assert [row["status"] for row in completo["results"]] == ["ok", "disabled"]
        assert "yts" in source_audit.format_table(completo)

    def test_render_markdown_e_falhas(self):
        report = {
            "generated_at": "2026-01-01T00:00:00+00:00",
            "results": [
                {
                    "id": "yts",
                    "status": "ok",
                    "count": 3,
                    "elapsed_ms": 100,
                    "origin": "https://yts",
                },
                {
                    "id": "eztv",
                    "status": "timeout",
                    "count": 0,
                    "elapsed_ms": 15000,
                    "error": "sem resposta | lento",
                },
                {"id": "betor", "status": "sem_catalogo", "count": 0, "elapsed_ms": 0},
                {"id": "youtube", "status": "not_configured", "count": 0, "elapsed_ms": 0},
            ],
        }
        failed = source_watch.failed_results(report)
        assert [row["id"] for row in failed] == ["eztv"]
        markdown = source_watch.render_markdown(report)
        assert "1 com falha" in markdown
        assert "| eztv | timeout |" in markdown
        assert "sem resposta \\| lento" in markdown
        assert "Ação sugerida" in markdown
        assert "`eztv`" in markdown

    def test_cli_do_relatorio(self, tmp_path, capsys):
        report = {
            "generated_at": "agora",
            "results": [
                {"id": "yts", "status": "ok", "count": 1, "elapsed_ms": 10},
                {"id": "tpb", "status": "error", "count": 0, "elapsed_ms": 20, "error": "boom"},
            ],
        }
        origem = tmp_path / "audit.json"
        origem.write_text(json.dumps(report), encoding="utf-8")

        assert source_watch.main(["--report", str(origem), "--failed-count"]) == 0
        assert capsys.readouterr().out.strip() == "1"

        destino = tmp_path / "issue.md"
        resumo = tmp_path / "summary.md"
        assert (
            source_watch.main(
                ["--report", str(origem), "--markdown", str(destino), "--summary", str(resumo)]
            )
            == 0
        )
        assert "Source Watch" in destino.read_text(encoding="utf-8")
        assert "Source Watch" in resumo.read_text(encoding="utf-8")

    def test_relatorio_invalido(self, tmp_path):
        origem = tmp_path / "ruim.json"
        origem.write_text(json.dumps({"nada": True}), encoding="utf-8")
        with pytest.raises(ValueError):
            source_watch.load_report(origem)

    def test_cli_source_audit_rejeita_fonte_desconhecida(self):
        with pytest.raises(SystemExit):
            source_audit.main(["--source", "nao-existe"])
