import json
import sys
import time
from unittest.mock import AsyncMock

import pytest

from app.scrapers.torrentscsv import MAX_RESULTS, TorrentsCSVScraper
from app.scrapers.torrentsdb import TorrentsDBScraper

cache_module = sys.modules.setdefault("app.services.cache", __import__("app.services.cache", fromlist=["x"]))


def _csv(name, h, **extra):
    return {
        "infohash": (h * 40)[:40], "name": name, "size_bytes": 2 * 1024**3,
        "seeders": 12, "leechers": 3, "scraped_date": int(time.time()),
        **extra,
    }


async def _csv_search(items, *args, year=None, monkeypatch=None):
    scraper = TorrentsCSVScraper()
    scraper._get_bytes_limited = AsyncMock(return_value=json.dumps({"torrents": items}).encode())
    if monkeypatch is not None:
        monkeypatch.setattr(
            TorrentsCSVScraper, "_cached_year", staticmethod(AsyncMock(return_value=year))
        )
    try:
        return scraper, await scraper.search(*args)
    finally:
        await scraper.close()


class TestTorrentsCSV:
    @pytest.mark.asyncio
    async def test_filtra_outra_obra_e_aceita_a_certa(self, monkeypatch):
        items = [
            _csv("Interstellar 2014 1080p BluRay DUAL 5.1", "a"),
            _csv("Zoey 102 S01E01", "b"),
            _csv("Interstellar 2 2031 1080p", "c"),
            "lixo", None, {"name": "sem hash"},
        ]
        scraper, res = await _csv_search(items, "Interstellar", "tt0816692", "movie", monkeypatch=monkeypatch)
        assert [r.info_hash for r in res] == ["a" * 40]
        r = res[0]
        assert r.quality == "1080p" and r.seeders == 12 and r.size == "2.00 GB"
        assert r.magnet.startswith("magnet:?xt=urn:btih:" + "a" * 40)
        assert r.source == "Torrents-CSV"
        assert "q=Interstellar" in scraper._get_bytes_limited.await_args.args[0]

    @pytest.mark.asyncio
    async def test_ano_em_cache_corta_remake_homonimo(self, monkeypatch):
        items = [_csv("Dune 1984 1080p", "a"), _csv("Dune 2021 1080p", "b")]
        _, res = await _csv_search(items, "Dune", "tt1160419", "movie", year=2021, monkeypatch=monkeypatch)
        assert [r.info_hash for r in res] == ["b" * 40]

    @pytest.mark.asyncio
    async def test_serie_exige_episodio_exato(self, monkeypatch):
        items = [_csv(f"Show {t} 1080p", c) for t, c in (("S01", "a"), ("S01E01", "b"), ("S01E02", "c"))]
        scraper, res = await _csv_search(items, "Show", "tt1", "series", 1, 2, monkeypatch=monkeypatch)
        assert [r.info_hash for r in res] == ["c" * 40]
        assert "S01E02" in scraper._get_bytes_limited.await_args.args[0]

    @pytest.mark.asyncio
    async def test_serie_sem_episodio_e_titulo_igual_ao_id_nao_consultam(self):
        scraper = TorrentsCSVScraper()
        scraper._get_bytes_limited = AsyncMock()
        try:
            assert await scraper.search("Show", "tt1", "series") == []
            assert await scraper.search("tt1", "tt1", "movie") == []
            assert await scraper.search("  ", "tt1", "movie") == []
            scraper._get_bytes_limited.assert_not_awaited()
        finally:
            await scraper.close()

    @pytest.mark.asyncio
    async def test_contagem_velha_ou_invalida_vira_desconhecida_nunca_zero(self, monkeypatch):
        velho = int(time.time()) - 90 * 86400
        items = [
            _csv("Matrix 1999 1080p", "a", seeders=0, scraped_date=velho),
            _csv("Matrix 1999 720p", "b", seeders=-5),
            _csv("Matrix 1999 480p", "c", seeders=True),
            _csv("Matrix 1999 2160p", "d", seeders=0),
        ]
        _, res = await _csv_search(items, "Matrix", "tt2", "movie", monkeypatch=monkeypatch)
        by = {r.info_hash[0]: r.seeders for r in res}
        assert by == {"a": None, "b": None, "c": None, "d": 0}

    @pytest.mark.asyncio
    async def test_limite_de_resultados(self, monkeypatch):
        items = [_csv(f"Matrix 1999 1080p v{i}", format(i + 1, "040x")) for i in range(80)]
        _, res = await _csv_search(items, "Matrix", "tt2", "movie", monkeypatch=monkeypatch)
        assert len(res) == MAX_RESULTS

    @pytest.mark.asyncio
    @pytest.mark.parametrize("payload", [b"nao json", b"[]", b'{"torrents": {"x": 1}}'])
    async def test_resposta_invalida_nao_quebra(self, payload):
        scraper = TorrentsCSVScraper()
        scraper._get_bytes_limited = AsyncMock(return_value=payload)
        try:
            assert await scraper.search("Matrix", "tt2", "movie") == []
            assert scraper.last_error
        finally:
            await scraper.close()

    @pytest.mark.asyncio
    async def test_falha_de_rede_retorna_vazio(self):
        scraper = TorrentsCSVScraper()
        scraper._get_bytes_limited = AsyncMock(return_value=None)
        try:
            assert await scraper.search("Matrix", "tt2", "movie") == []
        finally:
            await scraper.close()

    @pytest.mark.asyncio
    async def test_ano_em_cache_real(self, monkeypatch):
        calls = {}

        class FakeCache:
            async def get(self, key):
                calls["key"] = key
                return {"year": 2014}

        monkeypatch.setattr(cache_module, "cache", FakeCache())
        assert await TorrentsCSVScraper._cached_year("tt0816692") == 2014
        assert calls["key"] == "meta_year:v1:tt0816692"

    @pytest.mark.asyncio
    async def test_cache_quebrado_nao_derruba_a_busca(self, monkeypatch):
        class Broken:
            async def get(self, key):
                raise RuntimeError("redis fora")

        monkeypatch.setattr(cache_module, "cache", Broken())
        assert await TorrentsCSVScraper._cached_year("tt1") is None


def _db_stream(title, h="a", **extra):
    return {"name": "TorrentsDB\n1080p", "title": title, "infoHash": h * 40, **extra}


class TestTorrentsDB:
    @pytest.mark.asyncio
    async def test_extrai_nome_seeders_e_file_idx(self):
        scraper = TorrentsDBScraper()
        body = {"streams": [
            _db_stream("Interestelar.2014.1080p.BluRay.DUAL\n👤 17 💾 2.4 GB ⚙️ SiteX", fileIdx=2,
                       sources=["tracker:udp://t.example:80", "http://nao"]),
            _db_stream("Sem icone 720p", "b"),
        ]}
        scraper._get_bytes_limited = AsyncMock(return_value=json.dumps(body).encode())
        try:
            a, b = await scraper.search("x", "tt0816692", "movie")
        finally:
            await scraper.close()
        assert a.title == "Interestelar.2014.1080p.BluRay.DUAL"
        assert a.seeders == 17 and a.file_idx == 2 and a.size == "2.4 GB"
        assert a.sources == ["tracker:udp://t.example:80"]
        assert b.seeders is None
        assert scraper._get_bytes_limited.await_args.args[0] == (
            "https://torrentsdb.com/stream/movie/tt0816692.json"
        )
        assert scraper._get_bytes_limited.await_args.args[1] == 1_048_576

    @pytest.mark.asyncio
    async def test_episodio_usa_id_composto(self):
        scraper = TorrentsDBScraper()
        scraper._get_bytes_limited = AsyncMock(return_value=b'{"streams": []}')
        try:
            await scraper.search("x", "tt0903747", "series", 1, 1)
        finally:
            await scraper.close()
        assert scraper._get_bytes_limited.await_args.args[0].endswith("/stream/series/tt0903747:1:1.json")

    @pytest.mark.asyncio
    async def test_resposta_enorme_vira_vazio(self):
        scraper = TorrentsDBScraper()
        scraper._get_bytes_limited = AsyncMock(return_value=None)
        try:
            assert await scraper.search("x", "tt1", "movie") == []
        finally:
            await scraper.close()

    @pytest.mark.asyncio
    async def test_corpo_invalido_e_registrado(self):
        scraper = TorrentsDBScraper()
        scraper._get_bytes_limited = AsyncMock(return_value=b"<html>")
        try:
            assert await scraper.search("x", "tt1", "movie") == []
            assert scraper.last_error == "JSON inválido na origem"
        finally:
            await scraper.close()


class TestRegistro:
    def test_flags_desligadas_por_padrao_e_opt_in(self):
        from app.models.config import Settings
        from app.routes.configure import OPTIONAL_SOURCE_FLAGS
        from app.services.stream_aggregator import (
            ALL_SOURCE_IDS,
            SOURCE_ID_BY_FLAG,
            TORRENT_SOURCE_IDS,
        )

        assert Settings.model_fields["ENABLE_TORRENTSCSV"].default is False
        assert Settings.model_fields["ENABLE_TORRENTSDB"].default is False
        assert {"ENABLE_TORRENTSCSV", "ENABLE_TORRENTSDB"} <= OPTIONAL_SOURCE_FLAGS
        assert {"torrentscsv", "torrentsdb"} <= ALL_SOURCE_IDS
        assert {"torrentscsv", "torrentsdb"} <= TORRENT_SOURCE_IDS
        assert SOURCE_ID_BY_FLAG["ENABLE_TORRENTSCSV"] == "torrentscsv"

    def test_aparecem_na_tela_de_configuracao(self):
        from app.routes.configure import _build_config_html

        html = _build_config_html()
        assert 'data-source-id="torrentscsv"' in html
        assert 'data-source-id="torrentsdb"' in html


class TestAmostrasReais:
    """Trechos de respostas reais (dezembro/2026) para travar o formato."""

    @pytest.mark.asyncio
    async def test_torrentsdb_hash_maiusculo_e_dub_russo_nao_vira_ptbr(self):
        body = {"streams": [{
            "name": "TorrentsDB\n2160p",
            "title": "Interstellar [2014 UHD BDRip 2160p HDR10] [IMAX] Dub (Rus Ukr) + MVO + "
                     "Original (Eng) + Sub (Rus Eng)\n👤 256 💾 41.40 GB ⚙️ knaben",
            "infoHash": "4E601D51B73C9A860BF2A8754B7D4579366E1CCD",
            "fileIdx": 0,
            "behaviorHints": {"bingeGroup": "torrentsdb|2160p|bdrip|x265",
                              "filename": "Interstellar.2014.2160p.UHD.BDRip.HDR.x265.mkv"},
        }]}
        scraper = TorrentsDBScraper()
        scraper._get_bytes_limited = AsyncMock(return_value=json.dumps(body).encode())
        try:
            [r] = await scraper.search("Interstellar", "tt0816692", "movie")
        finally:
            await scraper.close()
        assert r.info_hash == "4e601d51b73c9a860bf2a8754b7d4579366e1ccd"
        assert r.quality == "4K" and r.seeders == 256 and r.size == "41.40 GB" and r.file_idx == 0
        assert "pt-br" not in r.audio_languages and not r.dubbed

    @pytest.mark.asyncio
    async def test_torrentscsv_resposta_real_com_titulo_em_portugues(self, monkeypatch):
        items = [
            {"infohash": "89599bf4dc369a3a8eca26411c5ccf922d78b486",
             "name": "Interestelar (2014) BRrip IMAX Blu-Ray 1080p 5.1 Ch Dublado - AndreTPF",
             "size_bytes": 2889816064, "created_unix": 1426426450, "seeders": 18,
             "leechers": 2, "completed": 10, "scraped_date": int(time.time()), "id": 1},
            {"infohash": "fa9773b96054338d1f1c10f2a4d2d9bd5a578b92",
             "name": "Interstellar (2014)", "size_bytes": 8976481649, "created_unix": 1622025010,
             "seeders": 373, "leechers": 70, "completed": 4515,
             "scraped_date": int(time.time()), "id": 2},
        ]
        _, res = await _csv_search(items, "Interestelar", "tt0816692", "movie", year=2014, monkeypatch=monkeypatch)
        assert [r.audio_languages for r in res if r.dubbed] == [["pt-br"]]
        assert res[0].seeders == 18 and res[0].quality == "1080p"
