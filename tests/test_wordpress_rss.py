"""Fallback de busca por RSS nos scrapers WordPress."""

from unittest.mock import AsyncMock

import httpx
import pytest

from app.models.torrent import TorrentResult
from app.scrapers.apache_torrent import ApacheTorrentScraper
from app.scrapers.comando_filmes import ComandoFilmesScraper
from app.scrapers.hdr_torrent import HDRTorrentScraper

SCRAPER_CLASSES = [ApacheTorrentScraper, ComandoFilmesScraper, HDRTorrentScraper]


def _feed(links: list[str]) -> str:
    items = "".join(
        f"<item><title>Post {i}</title><link>{link}</link></item>" for i, link in enumerate(links)
    )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        f'<rss version="2.0"><channel><title>Busca</title>{items}</channel></rss>'
    )


def _response(text: str, url: str) -> httpx.Response:
    return httpx.Response(200, text=text, request=httpx.Request("GET", url))


@pytest.mark.parametrize("scraper_cls", SCRAPER_CLASSES)
class TestFeedRssWordPress:
    async def test_feed_vira_links_permitidos_e_limitados(self, scraper_cls):
        scraper = scraper_cls()
        base = scraper.base_url
        links = [f"{base}/post-{i}/" for i in range(12)]
        links += ["https://evil.example/post/", f"{base}/post-0/"]
        scraper._get = AsyncMock(return_value=httpx.Response(200, text=_feed(links)))
        try:
            achados = await scraper._links_do_feed("Filme Teste")
        finally:
            await scraper.close()

        assert len(achados) == scraper.MAX_DETAIL_PAGES
        assert all(link.startswith(base + "/post-") for link in achados)
        assert achados[0] == f"{base}/post-0/"
        assert len(set(achados)) == len(achados)
        assert scraper._get.await_args.args[0] == f"{base}/?feed=rss2&s=Filme%20Teste"

    async def test_feed_com_doctype_ou_xml_invalido_e_ignorado(self, scraper_cls):
        scraper = scraper_cls()
        try:
            scraper._get = AsyncMock(
                return_value=httpx.Response(200, text='<!DOCTYPE rss [<!ENTITY x "y">]><rss></rss>')
            )
            assert await scraper._links_do_feed("Filme") == []
            scraper._get = AsyncMock(return_value=httpx.Response(200, text="<rss><channel>"))
            assert await scraper._links_do_feed("Filme") == []
        finally:
            await scraper.close()

    async def test_feed_tenta_o_mirror_seguinte_quando_o_primeiro_falha(self, scraper_cls):
        scraper = scraper_cls()
        bases = list(getattr(scraper, "_fallback_urls", None) or [scraper.base_url])
        if len(bases) < 2:
            pytest.skip("classe sem mirror alternativo")
        segundo = bases[1]
        scraper._get = AsyncMock(
            side_effect=[None, httpx.Response(200, text=_feed([f"{segundo}/post-9/"]))]
        )
        try:
            achados = await scraper._links_do_feed("Filme Teste")
        finally:
            await scraper.close()

        assert achados == [f"{segundo}/post-9/"]
        assert scraper._get.await_count == 2
        assert scraper._get.await_args_list[0].args[0].startswith(f"{bases[0]}/?feed=rss2")
        assert scraper._get.await_args_list[1].args[0].startswith(f"{segundo}/?feed=rss2")

    async def test_search_usa_feed_quando_html_nao_traz_links(self, scraper_cls):
        scraper = scraper_cls()
        base = scraper.base_url
        html = _response("<html><body>sem posts aqui</body></html>", f"{base}/?s=Filme%20Teste")
        feed = _feed([f"{base}/post-1/"])
        torrent = TorrentResult(
            title="Filme Teste 2026 1080p Dublado",
            info_hash="a" * 40,
            magnet="magnet:?xt=urn:btih:" + "a" * 40,
            quality="1080p",
            dubbed=True,
            source=scraper_cls.name,
        )
        scraper._get_with_fallback = AsyncMock(return_value=html)
        scraper._get = AsyncMock(return_value=httpx.Response(200, text=feed))
        scraper._extrair_torrents = AsyncMock(return_value=[torrent])
        try:
            resultados = await scraper.search("Filme Teste", "tt0000000", "movie")
        finally:
            await scraper.close()

        assert [r.info_hash for r in resultados] == ["a" * 40]
        assert scraper._get.await_args.args[0] == f"{base}/?feed=rss2&s=Filme%20Teste"
        scraper._extrair_torrents.assert_awaited_once_with(f"{base}/post-1/")

    async def test_search_usa_feed_quando_listagem_html_falha(self, scraper_cls):
        scraper = scraper_cls()
        base = scraper.base_url
        feed = _feed([f"{base}/post-2/"])
        torrent = TorrentResult(
            title="Filme Teste 2026 1080p Dublado",
            info_hash="b" * 40,
            magnet="magnet:?xt=urn:btih:" + "b" * 40,
            quality="1080p",
            source=scraper_cls.name,
        )
        scraper._get_with_fallback = AsyncMock(return_value=None)
        scraper._get = AsyncMock(return_value=httpx.Response(200, text=feed))
        scraper._extrair_torrents = AsyncMock(return_value=[torrent])
        try:
            resultados = await scraper.search("Filme Teste", "tt0000000", "movie")
        finally:
            await scraper.close()

        assert [r.info_hash for r in resultados] == ["b" * 40]

    async def test_sem_html_e_sem_feed_retorna_vazio(self, scraper_cls):
        scraper = scraper_cls()
        scraper._get_with_fallback = AsyncMock(return_value=None)
        scraper._get = AsyncMock(return_value=None)
        scraper._extrair_torrents = AsyncMock()
        try:
            assert await scraper.search("Nada", "tt0000000", "movie") == []
        finally:
            await scraper.close()
        scraper._extrair_torrents.assert_not_awaited()
