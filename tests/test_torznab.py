"""Torznab genérico: parsing de XML, montagem de URL e scraper configurável."""

from unittest.mock import AsyncMock

import httpx
import pytest

from app.models.config import settings
from app.scrapers.torznab import (
    TorznabScraper,
    parse_torznab_urls,
    parse_torznab_xml,
)

MATRIX = "tt0133093"
BREAKING_BAD = "tt0903747"


def _xml(items: str) -> str:
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<rss version="2.0" xmlns:torznab="http://torznab.com/schemas/2015/feed">'
        f"<channel><title>Indexer</title>{items}</channel></rss>"
    )


def _item(
    title: str,
    *,
    infohash: str = "",
    magnet: str = "",
    enclosure: str = "",
    link: str = "",
    attrs: dict | None = None,
    size: str = "",
) -> str:
    parts = [f"<title>{title}</title>"]
    if link:
        parts.append(f"<link>{link}</link>")
    if size:
        parts.append(f"<size>{size}</size>")
    if enclosure:
        parts.append(
            f'<enclosure url="{enclosure}" length="1000" type="application/x-bittorrent" />'
        )
    if magnet:
        parts.append(f'<torznab:attr name="magneturl" value="{magnet}" />')
    for name, value in (attrs or {}).items():
        parts.append(f'<torznab:attr name="{name}" value="{value}" />')
    return "<item>" + "".join(parts) + "</item>"


class TestParseTorznabXml:
    def test_item_com_magneturl_seeders_tamanho_e_imdb(self):
        xml = _xml(
            _item(
                "The Matrix 1999 1080p BluRay",
                magnet="magnet:?xt=urn:btih:" + "a" * 40,
                attrs={"seeders": "42", "size": "2147483648", "imdb": MATRIX[2:]},
            )
        )
        [torrent] = parse_torznab_xml(
            xml, query="The Matrix", imdb_id=MATRIX, type="movie", source_label="Torznab · x"
        )
        assert torrent.title == "The Matrix 1999 1080p BluRay"
        assert torrent.info_hash == "a" * 40
        assert torrent.magnet == "magnet:?xt=urn:btih:" + "a" * 40
        assert torrent.seeders == 42
        assert torrent.size == "2.00 GB"
        assert torrent.source == "Torznab · x"

    def test_infohash_sem_magnet_monta_magnet(self):
        xml = _xml(
            _item(
                "The Matrix 1999 1080p",
                attrs={"infohash": "B" * 40, "imdb": "tt0133093", "seeders": "3"},
            )
        )
        [torrent] = parse_torznab_xml(
            xml, query="The Matrix", imdb_id=MATRIX, type="movie", source_label="T"
        )
        assert torrent.info_hash == "b" * 40
        assert torrent.magnet == "magnet:?xt=urn:btih:" + "b" * 40

    def test_enclosure_magnet_e_link_magnet(self):
        xml = _xml(
            _item("The Matrix 1999 720p", enclosure="magnet:?xt=urn:btih:" + "c" * 40)
            + _item("The Matrix 1999 480p", link="magnet:?xt=urn:btih:" + "d" * 40)
        )
        torrents = parse_torznab_xml(
            xml, query="The Matrix", imdb_id=MATRIX, type="movie", source_label="T"
        )
        assert [t.info_hash for t in torrents] == ["c" * 40, "d" * 40]

    def test_imdb_divergente_e_sem_hash_sao_descartados(self):
        xml = _xml(
            _item(
                "The Matrix Reloaded 2003 1080p",
                attrs={"infohash": "e" * 40, "imdb": "0234215"},
            )
            + _item("The Matrix 1999 1080p", attrs={"seeders": "5"})
            + _item("No results", attrs={"infohash": "0" * 40})
        )
        assert (
            parse_torznab_xml(
                xml, query="The Matrix", imdb_id=MATRIX, type="movie", source_label="T"
            )
            == []
        )

    def test_sem_imdb_usa_relevancia_do_titulo(self):
        xml = _xml(
            _item("The Matrix 1999 1080p BluRay", attrs={"infohash": "f" * 40})
            + _item("Outro Filme Qualquer 2020 1080p", attrs={"infohash": "1" * 40})
        )
        torrents = parse_torznab_xml(
            xml, query="The Matrix", imdb_id=MATRIX, type="movie", source_label="T"
        )
        assert [t.info_hash for t in torrents] == ["f" * 40]

    def test_serie_filtra_temporada_e_episodio(self):
        xml = _xml(
            _item("Breaking Bad S01E02 1080p", attrs={"infohash": "2" * 40})
            + _item(
                "Breaking Bad S01E01 1080p",
                attrs={"infohash": "3" * 40, "imdb": "0903747"},
            )
        )
        torrents = parse_torznab_xml(
            xml,
            query="Breaking Bad",
            imdb_id=BREAKING_BAD,
            type="series",
            season=1,
            episode=1,
            source_label="T",
        )
        assert [t.info_hash for t in torrents] == ["3" * 40]

    def test_doctype_ou_entity_e_recusado(self):
        with pytest.raises(ValueError):
            parse_torznab_xml(
                '<!DOCTYPE rss [<!ENTITY x "y">]><rss></rss>',
                query="x",
                imdb_id=MATRIX,
                type="movie",
            )

    def test_xml_invalido_levanta(self):
        import xml.etree.ElementTree as ET

        with pytest.raises(ET.ParseError):
            parse_torznab_xml("<rss><channel>", query="x", imdb_id=MATRIX, type="movie")


class TestUrlsEParams:
    def test_parse_urls_separa_por_ponto_e_virgula_e_valida(self):
        raw = (
            " https://p1.example/api?apikey=AAA ; "
            "ftp://ignorado.example/api ; "
            "http://192.168.0.5:9696/1/api?apikey=BBB ; "
            "https://p1.example/api?apikey=AAA ; "
            "https://user:pass@p2.example/api ; "
            "sem-url"
        )
        assert parse_torznab_urls(raw) == [
            "https://p1.example/api?apikey=AAA",
            "http://192.168.0.5:9696/1/api?apikey=BBB",
        ]

    def test_limite_de_cinco_endpoints(self):
        raw = ";".join(f"https://p{i}.example/api?apikey=K{i}" for i in range(8))
        assert len(parse_torznab_urls(raw)) == 5

    def test_params_de_filme_e_serie(self):
        filme = TorznabScraper.query_params("The Matrix", MATRIX, "movie")
        assert filme == {
            "t": "movie",
            "limit": "30",
            "imdbid": "0133093",
            "q": "The Matrix",
        }
        serie = TorznabScraper.query_params("Breaking Bad", BREAKING_BAD, "series", 1, 2)
        assert serie == {
            "t": "tvsearch",
            "limit": "30",
            "imdbid": "0903747",
            "q": "Breaking Bad",
            "season": "1",
            "ep": "2",
        }
        sem_ep = TorznabScraper.query_params("Breaking Bad", BREAKING_BAD, "series")
        assert "season" not in sem_ep and "ep" not in sem_ep


class TestTorznabScraper:
    def test_is_configured_e_registry(self, monkeypatch):
        from app.routes.configure import OPTIONAL_SOURCE_FLAGS, _get_scraper_entries
        from app.services.stream_aggregator import (
            ALL_REGISTRY,
            SOURCE_ID_BY_FLAG,
            parse_source_ids,
        )

        monkeypatch.setattr(settings, "TORZNAB_URLS", "")
        assert TorznabScraper.is_configured() is False
        monkeypatch.setattr(settings, "TORZNAB_URLS", "https://p1.example/api?apikey=A")
        assert TorznabScraper.is_configured() is True
        assert ("ENABLE_TORZNAB", TorznabScraper) in ALL_REGISTRY
        assert SOURCE_ID_BY_FLAG["ENABLE_TORZNAB"] == "torznab"
        assert parse_source_ids("torznab") == frozenset({"torznab"})
        assert "ENABLE_TORZNAB" in OPTIONAL_SOURCE_FLAGS
        ativos, _ = _get_scraper_entries()
        assert "torznab" not in {entry["id"] for entry in ativos}  # opt-in

    async def test_agrega_dois_endpoints_e_deduplica(self, monkeypatch):
        monkeypatch.setattr(
            settings,
            "TORZNAB_URLS",
            "https://p1.example/api?apikey=SEGREDO1;http://192.168.0.5:9696/1/api?apikey=SEGREDO2",
        )
        monkeypatch.setattr(settings, "ENABLE_TORZNAB", True)
        scraper = TorznabScraper()

        def xml_com(hash_hex: str) -> str:
            return _xml(
                _item(
                    "The Matrix 1999 1080p",
                    attrs={"infohash": hash_hex, "seeders": "7"},
                )
            )

        scraper.client.get = AsyncMock(
            side_effect=[
                httpx.Response(200, text=xml_com("a" * 40)),
                httpx.Response(200, text=xml_com("b" * 40)),
            ]
        )
        try:
            torrents = await scraper.search("The Matrix", MATRIX, "movie")
        finally:
            await scraper.close()

        assert [t.info_hash for t in torrents] == ["a" * 40, "b" * 40]
        assert {t.source for t in torrents} == {"Torznab · p1.example", "Torznab · 192.168.0.5"}
        assert scraper.base_url == "https://p1.example"
        assert scraper.client.get.await_count == 2
        chamada = scraper.client.get.await_args_list[0]
        assert chamada.args[0] == "https://p1.example/api?apikey=SEGREDO1"
        assert chamada.kwargs["params"]["t"] == "movie"
        assert chamada.kwargs["params"]["imdbid"] == "0133093"
        assert chamada.kwargs["follow_redirects"] is True

    async def test_erro_http_nao_expoe_chave(self, monkeypatch):
        monkeypatch.setattr(settings, "TORZNAB_URLS", "https://p1.example/api?apikey=SEGREDO")
        scraper = TorznabScraper()
        scraper.client.get = AsyncMock(return_value=httpx.Response(401, text="negado"))
        try:
            assert await scraper.search("The Matrix", MATRIX, "movie") == []
            assert "401" in (scraper.last_error or "")
            assert "SEGREDO" not in (scraper.last_error or "")
        finally:
            await scraper.close()

    async def test_429_agenda_cooldown(self, monkeypatch):
        monkeypatch.setattr(settings, "TORZNAB_URLS", "https://p1.example/api?apikey=K")
        scraper = TorznabScraper()
        scraper.client.get = AsyncMock(
            return_value=httpx.Response(429, headers={"Retry-After": "120"})
        )
        try:
            assert await scraper.search("The Matrix", MATRIX, "movie") == []
            assert scraper.rate_limited_until > 0
        finally:
            await scraper.close()

    async def test_timeout_e_xml_invalido(self, monkeypatch):
        import asyncio

        monkeypatch.setattr(settings, "TORZNAB_URLS", "https://p1.example/api?apikey=K")
        monkeypatch.setattr(settings, "TORZNAB_TIMEOUT_SECONDS", 0.05)
        scraper = TorznabScraper()

        async def lento(*args, **kwargs):
            await asyncio.sleep(0.2)
            return httpx.Response(200, text=_xml(""))

        scraper.client.get = AsyncMock(side_effect=lento)
        try:
            assert await scraper.search("The Matrix", MATRIX, "movie") == []
            assert scraper.last_error == "timeout"
        finally:
            await scraper.close()

        scraper2 = TorznabScraper()
        scraper2.client.get = AsyncMock(return_value=httpx.Response(200, text="<html>nao xml"))
        try:
            assert await scraper2.search("The Matrix", MATRIX, "movie") == []
            assert "inválida" in (scraper2.last_error or "")
        finally:
            await scraper2.close()

    async def test_sem_endpoints_nao_consulta(self, monkeypatch):
        monkeypatch.setattr(settings, "TORZNAB_URLS", "")
        scraper = TorznabScraper()
        scraper.client.get = AsyncMock()
        try:
            assert await scraper.search("The Matrix", MATRIX, "movie") == []
        finally:
            await scraper.close()
        scraper.client.get.assert_not_awaited()
