"""Conectores por API JSON: EZTV (séries) e The Pirate Bay via apibay."""

from unittest.mock import AsyncMock

import httpx

from app.scrapers.apibay import ApibayScraper
from app.scrapers.eztv import EZTVScraper

MATRIX = "tt0133093"
RELOADED = "tt0234215"
BREAKING_BAD = "tt0903747"


def _resp(status=200, json_data=None, text=""):
    if json_data is not None:
        return httpx.Response(status, json=json_data)
    return httpx.Response(status, text=text)


class TestEZTVScraper:
    async def test_busca_por_imdb_numerico_e_filtra_episodio(self):
        scraper = EZTVScraper()
        payload = {
            "torrents_count": 120,
            "limit": 100,
            "page": 1,
            "torrents": [
                {
                    "title": "Breaking Bad S01E01 1080p WEB-DL",
                    "filename": "Breaking.Bad.S01E01.1080p.mkv",
                    "hash": "A" * 40,
                    "magnet_url": "magnet:?xt=urn:btih:" + "a" * 40 + "&dn=Breaking",
                    "imdb_id": BREAKING_BAD[2:],
                    "season": "1",
                    "episode": "1",
                    "seeds": 42,
                    "size_bytes": "1234567890",
                },
                {
                    "title": "Breaking Bad S01E02 1080p WEB-DL",
                    "hash": "B" * 40,
                    "magnet_url": "magnet:?xt=urn:btih:" + "b" * 40,
                    "imdb_id": BREAKING_BAD[2:],
                    "season": "1",
                    "episode": "2",
                    "seeds": 10,
                    "size_bytes": "1000000000",
                },
                {
                    "title": "Outra Serie S01E01 1080p",
                    "hash": "C" * 40,
                    "magnet_url": "magnet:?xt=urn:btih:" + "c" * 40,
                    "imdb_id": "9999",
                    "season": "1",
                    "episode": "1",
                    "seeds": 99,
                    "size_bytes": "100",
                },
            ],
        }
        scraper._get_with_fallback = AsyncMock(return_value=_resp(json_data=payload))
        try:
            resultados = await scraper.search(
                "Breaking Bad", BREAKING_BAD, "series", season=1, episode=1
            )
        finally:
            await scraper.close()

        assert len(resultados) == 1
        torrent = resultados[0]
        assert torrent.title.startswith("Breaking Bad S01E01")
        assert torrent.info_hash == "a" * 40
        assert torrent.magnet.startswith("magnet:?xt=urn:btih:" + "a" * 40)
        assert torrent.seeders == 42
        assert torrent.size == "1.15 GB"
        assert torrent.source == "EZTV"
        urls = scraper._get_with_fallback.await_args.args[0]
        assert len(urls) == 3
        assert (
            urls[0]
            == f"https://eztv.wf/api/get-torrents?imdb_id={BREAKING_BAD[2:]}&limit=100&page=1"
        )
        assert "tt1396" not in urls[0]

    async def test_pagina_seguinte_quando_episodio_nao_esta_na_primeira(self):
        scraper = EZTVScraper()
        pagina_1 = {
            "torrents_count": 150,
            "limit": 100,
            "page": 1,
            "torrents": [
                {
                    "title": "Breaking Bad S02E02 720p",
                    "hash": "B" * 40,
                    "imdb_id": BREAKING_BAD[2:],
                    "season": "2",
                    "episode": "2",
                    "seeds": 5,
                }
            ],
        }
        pagina_2 = {
            "torrents_count": 150,
            "limit": 100,
            "page": 2,
            "torrents": [
                {
                    "title": "Breaking Bad S01E01 720p",
                    "hash": "D" * 40,
                    "imdb_id": BREAKING_BAD[2:],
                    "season": "1",
                    "episode": "1",
                    "seeds": 7,
                    "size_bytes": "500000000",
                }
            ],
        }
        scraper._get_with_fallback = AsyncMock(
            side_effect=[_resp(json_data=pagina_1), _resp(json_data=pagina_2)]
        )
        try:
            resultados = await scraper.search(
                "Breaking Bad", BREAKING_BAD, "series", season=1, episode=1
            )
        finally:
            await scraper.close()

        assert [r.info_hash for r in resultados] == ["d" * 40]
        assert scraper._get_with_fallback.await_count == 2
        segunda_url = scraper._get_with_fallback.await_args_list[1].args[0][0]
        assert "page=2" in segunda_url
        assert resultados[0].size == "477 MB"

    async def test_sem_temporada_ou_episodio_nao_consulta(self):
        scraper = EZTVScraper()
        scraper._get_with_fallback = AsyncMock()
        try:
            assert await scraper.search("Breaking Bad", BREAKING_BAD, "series") == []
            assert await scraper.search("Matrix", MATRIX, "movie") == []
        finally:
            await scraper.close()
        scraper._get_with_fallback.assert_not_awaited()

    async def test_json_invalido_vira_erro(self):
        scraper = EZTVScraper()
        scraper._get_with_fallback = AsyncMock(return_value=_resp(text="<html>erro</html>"))
        try:
            assert (
                await scraper.search("Breaking Bad", BREAKING_BAD, "series", season=1, episode=1)
                == []
            )
            assert "JSON inválido" in (scraper.last_error or "")
        finally:
            await scraper.close()


class TestApibayScraper:
    async def test_filme_por_imdb_e_relevancia(self):
        scraper = ApibayScraper()
        payload = [
            {
                "id": "1",
                "name": "The Matrix (1999) 1080p BluRay x264",
                "info_hash": "A" * 40,
                "seeders": "852",
                "size": "1992277407",
                "imdb": MATRIX,
            },
            {
                "id": "0",
                "name": "No results returned",
                "info_hash": "0" * 40,
                "seeders": "0",
                "size": "0",
                "imdb": "",
            },
            {
                "id": "2",
                "name": "The Matrix Reloaded (2003) 1080p",
                "info_hash": "B" * 40,
                "seeders": "10",
                "size": "1000000000",
                "imdb": RELOADED,
            },
            {
                "id": "3",
                "name": "The Matrix 1999 720p",
                "info_hash": "C" * 40,
                "seeders": "5",
                "size": "700000000",
                "imdb": "",
            },
            {
                "id": "4",
                "name": "Outro Filme Qualquer 1080p",
                "info_hash": "D" * 40,
                "seeders": "999",
                "size": "900000000",
                "imdb": "",
            },
        ]
        scraper._get = AsyncMock(return_value=_resp(json_data=payload))
        try:
            resultados = await scraper.search("The Matrix", MATRIX, "movie")
        finally:
            await scraper.close()

        assert [r.info_hash for r in resultados] == ["a" * 40, "c" * 40]
        assert resultados[0].seeders == 852
        assert resultados[0].size == "1.86 GB"
        assert resultados[0].magnet == "magnet:?xt=urn:btih:" + "a" * 40
        assert resultados[0].source == "The Pirate Bay"
        url = scraper._get.await_args.args[0]
        assert url == "https://apibay.org/q.php?q=The%20Matrix&cat=200"

    async def test_serie_consulta_com_marcador_e_filtra_episodio(self):
        scraper = ApibayScraper()
        payload = [
            {
                "id": "10",
                "name": "Breaking.Bad.S01E01.Pilot.1080p.WEB-DL",
                "info_hash": "E" * 40,
                "seeders": "53",
                "size": "2000000000",
                "imdb": "",
            },
            {
                "id": "11",
                "name": "Breaking.Bad.S01E02.Cat's.in.the.Bag.1080p",
                "info_hash": "F" * 40,
                "seeders": "40",
                "size": "2000000000",
                "imdb": "",
            },
            {
                "id": "12",
                "name": "Breaking.Bad.S01E01.720p",
                "info_hash": "1" * 40,
                "seeders": "12",
                "size": "900000000",
                "imdb": BREAKING_BAD,
            },
        ]
        scraper._get = AsyncMock(return_value=_resp(json_data=payload))
        try:
            resultados = await scraper.search(
                "Breaking Bad", BREAKING_BAD, "series", season=1, episode=1
            )
        finally:
            await scraper.close()

        assert [r.info_hash for r in resultados] == ["e" * 40, "1" * 40]
        url = scraper._get.await_args.args[0]
        assert "Breaking%20Bad%20S01E01" in url
        assert "cat=200" in url

    async def test_sem_resultados_do_apibay_devolve_lista_vazia(self):
        scraper = ApibayScraper()
        payload = [
            {
                "id": "0",
                "name": "No results returned",
                "info_hash": "0" * 40,
                "seeders": "0",
                "size": "0",
                "imdb": "",
            }
        ]
        scraper._get = AsyncMock(return_value=_resp(json_data=payload))
        try:
            assert await scraper.search("Filme Inexistente", MATRIX, "movie") == []
        finally:
            await scraper.close()

    async def test_serie_sem_temporada_ou_episodio_nao_consulta(self):
        scraper = ApibayScraper()
        scraper._get = AsyncMock()
        try:
            assert await scraper.search("Breaking Bad", BREAKING_BAD, "series") == []
        finally:
            await scraper.close()
        scraper._get.assert_not_awaited()
