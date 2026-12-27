"""Polidez do BaseScraper: pacing por host, robots.txt e cache condicional."""

import asyncio
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from app.models.config import settings
from app.scrapers.base import BaseScraper


class _Scraper(BaseScraper):
    name = "Teste"
    base_url = "https://example.com"

    async def search(self, query, imdb_id, type, season=None, episode=None):
        return []


class _RobotsScraper(_Scraper):
    RESPECT_ROBOTS = True


def _response(status=200, text="", headers=None):
    request = httpx.Request("GET", "https://example.com/x")
    return httpx.Response(status, text=text, headers=headers or {}, request=request)


class _StreamResponse:
    def __init__(self, status=200, chunks=(b"",), headers=None):
        self.status_code = status
        self.headers = dict(headers or {})
        self._chunks = list(chunks)

    def raise_for_status(self):
        if self.status_code >= 400:
            request = httpx.Request("GET", "https://example.com/x")
            raise httpx.HTTPStatusError(
                "erro", request=request, response=httpx.Response(self.status_code)
            )

    async def aiter_bytes(self):
        for chunk in self._chunks:
            yield chunk

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False


@pytest.fixture(autouse=True)
def _sem_pacing_por_padrao(monkeypatch):
    monkeypatch.setattr(settings, "SCRAPER_HOST_MIN_INTERVAL_SECONDS", 0.0)


class TestPacingPorHost:
    async def test_espaca_requisicoes_ao_mesmo_host_e_ignora_outro(self, monkeypatch):
        monkeypatch.setattr(settings, "SCRAPER_HOST_MIN_INTERVAL_SECONDS", 1.0)
        scraper = _Scraper()
        agora = {"t": 0.0}
        monkeypatch.setattr("app.scrapers.base.time.monotonic", lambda: agora["t"])
        dormiu = AsyncMock()
        monkeypatch.setattr("app.scrapers.base.asyncio.sleep", dormiu)
        try:
            async with scraper._host_turn("https://example.com/a"):
                pass
            agora["t"] = 0.3
            async with scraper._host_turn("https://example.com/b"):
                pass
            dormiu.assert_awaited_once()
            assert dormiu.await_args.args[0] == pytest.approx(0.7)

            agora["t"] = 0.3
            async with scraper._host_turn("https://outro.example/x"):
                pass
            assert dormiu.await_count == 1
        finally:
            await scraper.close()

    async def test_serializa_requisicoes_concorrentes_ao_mesmo_host(self, monkeypatch):
        monkeypatch.setattr(settings, "SCRAPER_HOST_MIN_INTERVAL_SECONDS", 0.01)
        scraper = _Scraper()
        ordem = []

        async def usar(nome):
            async with scraper._host_turn("https://example.com/x"):
                ordem.append(f"in:{nome}")
                await asyncio.sleep(0.02)
                ordem.append(f"out:{nome}")

        try:
            await asyncio.gather(usar("a"), usar("b"))
        finally:
            await scraper.close()
        assert ordem == ["in:a", "out:a", "in:b", "out:b"]

    def test_intervalo_da_subclasse_vence_o_global(self, monkeypatch):
        monkeypatch.setattr(settings, "SCRAPER_HOST_MIN_INTERVAL_SECONDS", 0.1)

        class _Lento(_Scraper):
            HOST_MIN_INTERVAL_SECONDS = 0.5

        scraper = _Lento()
        try:
            assert scraper._host_interval() == 0.5
        finally:
            asyncio.run(scraper.close())


class TestRobots:
    async def test_disallow_bloqueia_sem_requisicao_ao_alvo(self):
        scraper = _RobotsScraper()
        scraper.client.get = AsyncMock(
            return_value=_response(200, "User-agent: *\nDisallow: /search")
        )
        try:
            assert await scraper._get("https://example.com/search?q=x") is None
            assert "robots" in (scraper.last_error or "")
            assert scraper.client.get.await_count == 1
            assert scraper.client.get.await_args.args[0] == "https://example.com/robots.txt"
        finally:
            await scraper.close()

    async def test_allow_libera_e_cacheia_robots_por_origem(self):
        scraper = _RobotsScraper()
        scraper.client.get = AsyncMock(
            side_effect=[
                _response(200, "User-agent: *\nDisallow: /privado"),
                _response(200, text="pagina 1"),
                _response(200, text="pagina 2"),
            ]
        )
        try:
            assert await scraper._get("https://example.com/busca") is not None
            assert await scraper._get("https://example.com/outra") is not None
            assert scraper.client.get.await_count == 3
        finally:
            await scraper.close()

    async def test_robots_ausente_ou_com_erro_libera(self):
        scraper = _RobotsScraper()
        scraper.client.get = AsyncMock(side_effect=[_response(404), _response(200, text="ok")])
        try:
            assert await scraper._get("https://example.com/a") is not None
        finally:
            await scraper.close()

        scraper2 = _RobotsScraper()
        scraper2.client.get = AsyncMock(
            side_effect=[httpx.ConnectError("sem rede"), _response(200, text="ok")]
        )
        try:
            assert await scraper2._get("https://example.com/b") is not None
        finally:
            await scraper2.close()

    async def test_robots_so_e_consultado_quando_habilitado(self):
        scraper = _Scraper()
        scraper.client.get = AsyncMock(return_value=_response(200, text="ok"))
        try:
            await scraper._get("https://example.com/a")
            assert scraper.client.get.await_count == 1
            assert scraper.client.get.await_args.args[0] == "https://example.com/a"
        finally:
            await scraper.close()

    async def test_robots_bloqueia_download_limitado(self):
        scraper = _RobotsScraper()
        scraper.client.get = AsyncMock(return_value=_response(200, "User-agent: *\nDisallow: /"))
        scraper.client.stream = MagicMock()
        try:
            assert await scraper._get_bytes_limited("https://example.com/arquivo", 100) is None
        finally:
            await scraper.close()
        scraper.client.stream.assert_not_called()


class TestCacheCondicional:
    async def test_dentro_do_ttl_nao_ha_rede(self):
        scraper = _Scraper()
        scraper.client.stream = MagicMock(
            side_effect=[_StreamResponse(200, [b"v1"], {"etag": '"abc"'})]
        )
        try:
            assert (
                await scraper._get_bytes_limited("https://example.com/lista", 100, cache_ttl=60)
                == b"v1"
            )
            assert (
                await scraper._get_bytes_limited("https://example.com/lista", 100, cache_ttl=60)
                == b"v1"
            )
            assert scraper.client.stream.call_count == 1
        finally:
            await scraper.close()

    async def test_expirado_envia_if_none_match_e_304_reaproveita(self, monkeypatch):
        scraper = _Scraper()
        agora = {"t": 100.0}
        monkeypatch.setattr("app.scrapers.base.time.monotonic", lambda: agora["t"])
        scraper.client.stream = MagicMock(
            side_effect=[
                _StreamResponse(200, [b"v1"], {"etag": '"abc"'}),
                _StreamResponse(304, []),
            ]
        )
        try:
            url = "https://example.com/lista"
            assert await scraper._get_bytes_limited(url, 100, cache_ttl=60) == b"v1"
            agora["t"] = 200.0
            assert await scraper._get_bytes_limited(url, 100, cache_ttl=60) == b"v1"
            chamada = scraper.client.stream.call_args_list[1]
            assert chamada.kwargs["headers"] == {"If-None-Match": '"abc"'}
            assert await scraper._get_bytes_limited(url, 100, cache_ttl=60) == b"v1"
            assert scraper.client.stream.call_count == 2
        finally:
            await scraper.close()

    async def test_200_novo_substitui_corpo_e_validadores(self, monkeypatch):
        scraper = _Scraper()
        agora = {"t": 100.0}
        monkeypatch.setattr("app.scrapers.base.time.monotonic", lambda: agora["t"])
        scraper.client.stream = MagicMock(
            side_effect=[
                _StreamResponse(200, [b"v1"], {"etag": '"abc"'}),
                _StreamResponse(200, [b"v2"], {"etag": '"def"'}),
                _StreamResponse(304, []),
            ]
        )
        try:
            url = "https://example.com/lista"
            assert await scraper._get_bytes_limited(url, 100, cache_ttl=60) == b"v1"
            agora["t"] = 200.0
            assert await scraper._get_bytes_limited(url, 100, cache_ttl=60) == b"v2"
            assert await scraper._get_bytes_limited(url, 100, cache_ttl=60) == b"v2"
            agora["t"] = 300.0
            assert await scraper._get_bytes_limited(url, 100, cache_ttl=60) == b"v2"
            chamada = scraper.client.stream.call_args_list[2]
            assert chamada.kwargs["headers"] == {"If-None-Match": '"def"'}
        finally:
            await scraper.close()

    async def test_sem_cache_ttl_nao_guarda_nada(self):
        scraper = _Scraper()
        scraper.client.stream = MagicMock(
            side_effect=[_StreamResponse(200, [b"v1"]), _StreamResponse(200, [b"v1"])]
        )
        try:
            url = "https://example.com/lista"
            assert await scraper._get_bytes_limited(url, 100) == b"v1"
            assert await scraper._get_bytes_limited(url, 100) == b"v1"
            assert scraper.client.stream.call_count == 2
            segunda = scraper.client.stream.call_args_list[1]
            assert "headers" not in segunda.kwargs
        finally:
            await scraper.close()
