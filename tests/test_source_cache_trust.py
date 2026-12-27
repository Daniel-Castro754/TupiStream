"""Entrega 4: cache por fonte (stale-while-revalidate) e trust score no roteamento."""

import asyncio
import time
from unittest.mock import patch

import pytest

from app.models.config import settings
from app.models.torrent import TorrentResult
from app.scrapers.base import BaseScraper
from app.services.source_trust import (
    NEUTRAL_SCORE,
    SourceStats,
    SourceTrust,
    score_of,
    source_trust,
)
from app.services.stream_aggregator import (
    SOURCE_ID_BY_CLASS,
    StreamAggregator,
    _sort_streams,
)


class _MemoryCache:
    def __init__(self):
        self.data = {}
        self.sets = []

    async def get(self, key):
        return self.data.get(key)

    async def set(self, key, value, ttl=None):
        self.sets.append((key, ttl))
        self.data[key] = value


def _torrent(h: str, source: str) -> TorrentResult:
    return TorrentResult(
        title="Filme Teste 2026 1080p Dublado",
        info_hash=h * 40,
        magnet="magnet:?xt=urn:btih:" + h * 40,
        quality="1080p",
        source=source,
        seeders=10,
    )


class _FakeScraper(BaseScraper):
    name = "Fonte Fake"
    base_url = "https://fake.example"
    USES_TEXT_QUERY = True

    def __init__(self, name="Fonte Fake", results=None, error=None):
        super().__init__()
        self.name = name
        self.results = list(results or [])
        self.error = error
        self.calls = 0

    async def search(self, query, imdb_id, type, season=None, episode=None):
        self.calls += 1
        if self.error:
            self.last_error = self.error
            return []
        return list(self.results)


def _aggregator(scrapers):
    with (
        patch("app.services.stream_aggregator._build_scraper_list", return_value=list(scrapers)),
        patch("app.services.stream_aggregator._build_direct_list", return_value=[]),
    ):
        return StreamAggregator()


@pytest.fixture(autouse=True)
def _ambiente_limpo(monkeypatch, tmp_path):
    source_trust.clear()
    monkeypatch.setattr(settings, "CACHE_DB_PATH", str(tmp_path / "cache.db"))
    monkeypatch.setattr(settings, "PER_SOURCE_CACHE_ENABLED", True)
    monkeypatch.setattr(settings, "SOURCE_CACHE_TTL_SECONDS", 3600)
    monkeypatch.setattr(settings, "SOURCE_CACHE_STALE_SECONDS", 10800)
    monkeypatch.setattr(settings, "SOURCE_TRUST_ENABLED", True)
    yield
    source_trust.clear()


class TestCachePorFonte:
    async def test_fresco_evita_nova_rede(self):
        memory = _MemoryCache()
        fonte = _FakeScraper("Fonte A", results=[_torrent("a", "Fonte A")])
        agg = _aggregator([fonte])
        with patch("app.services.stream_aggregator.cache", memory):
            try:
                r1 = await agg._run_scrapers("Filme Teste", "tt1234567", "movie", "r1", "ptbr", 5.0)
                r2 = await agg._run_scrapers("Filme Teste", "tt1234567", "movie", "r2", "ptbr", 5.0)
            finally:
                await agg.close()
        assert [t.info_hash for t in r1.torrents] == ["a" * 40]
        assert [t.info_hash for t in r2.torrents] == ["a" * 40]
        assert fonte.calls == 1
        assert r2.ok_sources == 1
        assert any(key.startswith("src:v1:") for key in memory.data)
        assert source_trust.snapshot("Fonte A")["calls"] == 1  # cache hit não conta

    async def test_compõe_resultado_pela_selecao_de_fontes(self, monkeypatch):
        class ScraperA(_FakeScraper):
            pass

        class ScraperB(_FakeScraper):
            pass

        monkeypatch.setitem(SOURCE_ID_BY_CLASS, ScraperA, "yts")
        monkeypatch.setitem(SOURCE_ID_BY_CLASS, ScraperB, "apache")
        memory = _MemoryCache()
        a = ScraperA(name="Fonte A", results=[_torrent("a", "Fonte A")])
        b = ScraperB(name="Fonte B", results=[_torrent("b", "Fonte B")])
        agg = _aggregator([a, b])
        with patch("app.services.stream_aggregator.cache", memory):
            try:
                ambos = await agg._run_scrapers(
                    "Filme Teste", "tt1234567", "movie", "r1", "ptbr", 5.0
                )
                so_a = await agg._run_scrapers(
                    "Filme Teste",
                    "tt1234567",
                    "movie",
                    "r2",
                    "ptbr",
                    5.0,
                    selected_sources=frozenset({"yts"}),
                )
                so_b = await agg._run_scrapers(
                    "Filme Teste",
                    "tt1234567",
                    "movie",
                    "r3",
                    "ptbr",
                    5.0,
                    selected_sources=frozenset({"apache"}),
                )
            finally:
                await agg.close()
        assert {t.info_hash for t in ambos.torrents} == {"a" * 40, "b" * 40}
        assert [t.info_hash for t in so_a.torrents] == ["a" * 40]
        assert [t.info_hash for t in so_b.torrents] == ["b" * 40]
        assert (a.calls, b.calls) == (1, 1)

    async def test_stale_serve_na_hora_e_revalida_em_segundo_plano(self, monkeypatch):
        monkeypatch.setattr(settings, "SOURCE_CACHE_TTL_SECONDS", 10)
        monkeypatch.setattr(settings, "SOURCE_CACHE_STALE_SECONDS", 100)
        relogio = {"t": 1000.0}
        monkeypatch.setattr(time, "time", lambda: relogio["t"])
        memory = _MemoryCache()
        antigo, novo = _torrent("a", "Fonte A"), _torrent("b", "Fonte A")
        fonte = _FakeScraper("Fonte A", results=[antigo])
        agg = _aggregator([fonte])
        with patch("app.services.stream_aggregator.cache", memory):
            try:
                await agg._run_scrapers("Filme Teste", "tt1234567", "movie", "r1", "ptbr", 5.0)
                assert fonte.calls == 1

                relogio["t"] = 1020.0  # venceu o fresco, ainda dentro do stale
                fonte.results = [novo]
                stale = await agg._run_scrapers(
                    "Filme Teste", "tt1234567", "movie", "r2", "ptbr", 5.0
                )
                assert [t.info_hash for t in stale.torrents] == ["a" * 40]
                assert fonte.calls == 1  # revalidação ainda não rodou
                tarefas = list(agg._refresh_tasks)
                assert len(tarefas) == 1
                await asyncio.gather(*tarefas)
                assert fonte.calls == 2

                relogio["t"] = 1021.0
                fresco = await agg._run_scrapers(
                    "Filme Teste", "tt1234567", "movie", "r3", "ptbr", 5.0
                )
                assert [t.info_hash for t in fresco.torrents] == ["b" * 40]
                assert fonte.calls == 2
            finally:
                await agg.close()

    async def test_revalidacao_nao_duplica_tarefa(self, monkeypatch):
        monkeypatch.setattr(settings, "SOURCE_CACHE_TTL_SECONDS", 10)
        monkeypatch.setattr(settings, "SOURCE_CACHE_STALE_SECONDS", 100)
        relogio = {"t": 1000.0}
        monkeypatch.setattr(time, "time", lambda: relogio["t"])
        memory = _MemoryCache()
        fonte = _FakeScraper("Fonte A", results=[_torrent("a", "Fonte A")])
        agg = _aggregator([fonte])
        with patch("app.services.stream_aggregator.cache", memory):
            try:
                await agg._run_scrapers("Filme Teste", "tt1234567", "movie", "r1", "ptbr", 5.0)
                relogio["t"] = 1020.0
                await agg._run_scrapers("Filme Teste", "tt1234567", "movie", "r2", "ptbr", 5.0)
                await agg._run_scrapers("Filme Teste", "tt1234567", "movie", "r3", "ptbr", 5.0)
                assert len(agg._refresh_tasks) == 1
                await asyncio.gather(*list(agg._refresh_tasks))
                assert fonte.calls == 2
            finally:
                await agg.close()

    async def test_alem_do_stale_roda_de_novo(self, monkeypatch):
        monkeypatch.setattr(settings, "SOURCE_CACHE_TTL_SECONDS", 10)
        monkeypatch.setattr(settings, "SOURCE_CACHE_STALE_SECONDS", 100)
        relogio = {"t": 1000.0}
        monkeypatch.setattr(time, "time", lambda: relogio["t"])
        memory = _MemoryCache()
        fonte = _FakeScraper("Fonte A", results=[_torrent("a", "Fonte A")])
        agg = _aggregator([fonte])
        with patch("app.services.stream_aggregator.cache", memory):
            try:
                await agg._run_scrapers("Filme Teste", "tt1234567", "movie", "r1", "ptbr", 5.0)
                relogio["t"] = 1200.0
                fonte.results = [_torrent("b", "Fonte A")]
                resultado = await agg._run_scrapers(
                    "Filme Teste", "tt1234567", "movie", "r2", "ptbr", 5.0
                )
                assert [t.info_hash for t in resultado.torrents] == ["b" * 40]
                assert fonte.calls == 2
            finally:
                await agg.close()

    async def test_vazio_confirmado_usa_ttl_curto(self, monkeypatch):
        monkeypatch.setattr(settings, "NEGATIVE_CACHE_TTL_SECONDS", 300)
        monkeypatch.setattr(settings, "SOURCE_CACHE_STALE_SECONDS", 0)
        relogio = {"t": 1000.0}
        monkeypatch.setattr(time, "time", lambda: relogio["t"])
        memory = _MemoryCache()
        fonte = _FakeScraper("Fonte Vazia", results=[])
        agg = _aggregator([fonte])
        with patch("app.services.stream_aggregator.cache", memory):
            try:
                await agg._run_scrapers("Filme Teste", "tt1234567", "movie", "r1", "ptbr", 5.0)
                chave = next(k for k in memory.data if k.startswith("src:v1:"))
                assert memory.data[chave]["fresh_until"] == 1300.0
                assert memory.data[chave]["results"] == []
                assert memory.data[chave]["stale_until"] == 1300.0

                relogio["t"] = 1100.0
                vazio = await agg._run_scrapers(
                    "Filme Teste", "tt1234567", "movie", "r2", "ptbr", 5.0
                )
                assert vazio.torrents == []
                assert vazio.ok_sources == 1
                assert fonte.calls == 1

                relogio["t"] = 1301.0
                await agg._run_scrapers("Filme Teste", "tt1234567", "movie", "r3", "ptbr", 5.0)
                assert fonte.calls == 2
            finally:
                await agg.close()

    async def test_erro_nao_e_cacheado_por_fonte(self):
        memory = _MemoryCache()
        fonte = _FakeScraper("Fonte Ruim", error="HTTP 403: bloqueado")
        agg = _aggregator([fonte])
        with patch("app.services.stream_aggregator.cache", memory):
            try:
                r1 = await agg._run_scrapers("Filme Teste", "tt1234567", "movie", "r1", "ptbr", 5.0)
                r2 = await agg._run_scrapers("Filme Teste", "tt1234567", "movie", "r2", "ptbr", 5.0)
            finally:
                await agg.close()
        assert not any(k.startswith("src:v1:") for k in memory.data)
        assert r1.failed_sources == r2.failed_sources == 1
        assert fonte.calls == 2
        assert source_trust.snapshot("Fonte Ruim")["failures"] == 2

    async def test_fonte_com_trust_baixo_e_pulada_com_budget_curto(self):
        for _ in range(5):
            source_trust.record("Fonte Ruim", "error", elapsed_ms=1000, results=0)
        assert source_trust.score("Fonte Ruim") < 35
        memory = _MemoryCache()
        fonte = _FakeScraper("Fonte Ruim", results=[_torrent("a", "Fonte Ruim")])
        agg = _aggregator([fonte])
        with patch("app.services.stream_aggregator.cache", memory):
            try:
                curto = await agg._run_scrapers(
                    "Filme Teste", "tt1234567", "movie", "r1", "ptbr", 2.0
                )
                assert curto.torrents == []
                assert curto.skipped_sources == 1
                assert fonte.calls == 0

                longo = await agg._run_scrapers(
                    "Filme Teste", "tt1234567", "movie", "r2", "ptbr", 5.0
                )
                assert [t.info_hash for t in longo.torrents] == ["a" * 40]
                assert fonte.calls == 1
            finally:
                await agg.close()


class TestTrustScore:
    def test_score_neutro_e_extremos(self):
        assert score_of(None) == NEUTRAL_SCORE
        assert score_of(SourceStats()) == NEUTRAL_SCORE
        bom = SourceStats(calls=10, successes=10, total_results=100, avg_latency_ms=150)
        ruim = SourceStats(calls=10, successes=0, failures=10, avg_latency_ms=9000)
        assert score_of(bom) > 90
        assert score_of(ruim) < 15
        poucas = SourceStats(calls=1, successes=1, total_results=10, avg_latency_ms=100)
        assert 50 < score_of(poucas) < 70  # encolhe para o neutro com 1 amostra

    def test_registra_sucesso_vazio_e_erro(self):
        trust = SourceTrust()
        trust.record("A", "ok", elapsed_ms=200, results=4)
        trust.record("A", "empty", elapsed_ms=300)
        trust.record("A", "error", elapsed_ms=8000)
        snap = trust.snapshot("A")
        assert snap["calls"] == 3
        assert snap["successes"] == 2
        assert snap["failures"] == 1
        assert snap["empty"] == 1
        assert snap["avg_results"] == 2.0  # 4 resultados divididos pelos 2 sucessos
        assert snap["avg_latency_ms"] == 8000.0 * 0.3 + (200.0 * 0.7 + 300.0 * 0.3) * 0.7

    def test_desabilitado_nao_registra(self, monkeypatch):
        monkeypatch.setattr(settings, "SOURCE_TRUST_ENABLED", False)
        trust = SourceTrust()
        trust.record("A", "ok", elapsed_ms=100, results=3)
        assert trust.snapshot("A")["calls"] == 0
        assert trust.breaker_threshold("A", 3) == 3
        assert trust.should_skip_for_budget("A", 1.0) is False

    def test_limiar_do_breaker_ajustado_pela_confianca(self):
        trust = SourceTrust()
        for _ in range(10):
            trust.record("Boa", "ok", elapsed_ms=100, results=8)
            trust.record("Ruim", "error", elapsed_ms=5000)
        assert trust.breaker_threshold("Boa", 3) == 5
        assert trust.breaker_threshold("Ruim", 3) == 2
        assert trust.breaker_threshold("Neutra", 3) == 3
        trust.record("Nova", "error")
        assert trust.breaker_threshold("Nova", 3) == 3  # amostra pequena

    def test_registrar_falha_usa_limiar_da_fonte(self):
        trust = source_trust
        for _ in range(10):
            trust.record("Fonte Boa", "ok", elapsed_ms=100, results=8)
            trust.record("Fonte Ruim", "error", elapsed_ms=5000)
        agg = _aggregator([])
        try:
            health = {}
            for _ in range(4):
                agg._registrar_falha(health, "erro", nome="Fonte Boa")
            assert "skip_until" not in health
            agg._registrar_falha(health, "erro", nome="Fonte Boa")
            assert "skip_until" in health

            health_ruim = {}
            agg._registrar_falha(health_ruim, "erro", nome="Fonte Ruim")
            assert "skip_until" not in health_ruim
            agg._registrar_falha(health_ruim, "erro", nome="Fonte Ruim")
            assert "skip_until" in health_ruim

            health_base = {}
            for _ in range(3):
                agg._registrar_falha(health_base, "erro")
            assert "skip_until" in health_base
        finally:
            asyncio.run(agg.close())

    def test_desempate_na_ordenacao_usa_trust(self):
        for _ in range(6):
            source_trust.record("Fonte Boa", "ok", elapsed_ms=100, results=8)
            source_trust.record("Fonte Ruim", "error", elapsed_ms=5000)
        ruim = _torrent("c", "Fonte Ruim")
        boa = _torrent("d", "Fonte Boa")
        ordenado = _sort_streams([(ruim, False), (boa, False)])
        assert ordenado[0][0] is boa
        assert source_trust.score_for_source("Fonte Boa + Outra") == source_trust.score("Fonte Boa")

    async def test_persistir_e_restaurar(self):
        memory = _MemoryCache()
        trust = SourceTrust()
        trust.record("A", "ok", elapsed_ms=250, results=5)
        trust.record("A", "error", elapsed_ms=1000)
        with patch("app.services.source_trust.cache", memory):
            await trust.persist()
            restaurado = SourceTrust()
            await restaurado.restore()
        assert restaurado.snapshot("A") == trust.snapshot("A")
        assert "source_trust:v1" in memory.data

    def test_health_inclui_trust(self):
        agg = _aggregator([])
        try:
            linhas = agg.get_source_health()
        finally:
            asyncio.run(agg.close())
        assert linhas
        assert all("trust" in linha and isinstance(linha["trust"], dict) for linha in linhas)
        assert linhas[0]["trust"]["score"] == NEUTRAL_SCORE

    def test_padroes_das_configuracoes(self, monkeypatch):
        monkeypatch.undo()
        assert settings.PER_SOURCE_CACHE_ENABLED is True
        assert settings.SOURCE_CACHE_TTL_SECONDS == 3600
        assert settings.SOURCE_CACHE_STALE_SECONDS == 10800
        assert settings.SOURCE_TRUST_ENABLED is True
