"""Scrapers WordPress montados a partir de dados (manifesto de fontes).

O motor é o mesmo `WordPressScraper` (listagem -> posts -> ímãs), mas a URL de
busca e os seletores vêm da entrada do manifesto assinado: um site novo entra
sem código, só com dados revisados e assinados. A subclasse é criada em tempo
de execução por `build_scraper`.
"""

from __future__ import annotations

from urllib.parse import quote

from bs4 import BeautifulSoup

from app.models.torrent import TorrentResult
from app.scrapers.relevance import build_series_queries
from app.scrapers.wordpress import WordPressScraper

DEFAULT_ARTICLE_SELECTORS = ("article.post", "article", ".post")
DEFAULT_LINK_SELECTORS = ("h2.entry-title a", ".entry-title a", "h2 a")
GENERIC_LINK_SELECTOR = "article a, .post a, h2 a, h3 a"


class DeclarativeWordPressScraper(WordPressScraper):
    """WordPress com seletores e URL de busca definidos pela entrada do manifesto."""

    ARTICLE_SELECTORS: tuple[str, ...] = DEFAULT_ARTICLE_SELECTORS
    LINK_SELECTORS: tuple[str, ...] = DEFAULT_LINK_SELECTORS
    SEARCH_PATH: str = "/"
    QUERY_PARAM: str = "s"
    source_id: str = ""

    async def search(
        self,
        query: str,
        imdb_id: str,
        type: str,
        season: int | None = None,
        episode: int | None = None,
    ) -> list[TorrentResult]:
        resultados: list[TorrentResult] = []
        vistos: set[str] = set()
        for tentativa in build_series_queries(query, season, episode):
            encontrados = await self._buscar_query(tentativa, season, episode)
            for torrent in encontrados:
                if torrent.info_hash not in vistos:
                    vistos.add(torrent.info_hash)
                    resultados.append(torrent)
            if resultados:
                break
        return resultados

    def _url_busca(self, base: str, query: str) -> str:
        caminho = self.SEARCH_PATH if self.SEARCH_PATH.startswith("/") else "/" + self.SEARCH_PATH
        raiz = base.rstrip("/")
        if caminho in ("", "/"):
            return f"{raiz}/?{self.QUERY_PARAM}={quote(query)}"
        return f"{raiz}{caminho.rstrip('/')}/?{self.QUERY_PARAM}={quote(query)}"

    async def _buscar_query(
        self, query: str, season: int | None, episode: int | None
    ) -> list[TorrentResult]:
        bases = list(self._fallback_urls or [self.base_url])
        urls_busca = [self._url_busca(base, query) for base in bases]
        response = await self._get_with_fallback(urls_busca)
        links_posts: list[str] = []
        if response:
            soup = BeautifulSoup(response.text, "html.parser")
            links_posts = self._extrair_links_posts(soup, str(response.url))
        if not links_posts:
            links_posts = await self._links_do_feed(query)
        if not links_posts:
            return []
        return await self._buscar_posts(links_posts, query, season, episode)

    def _extrair_links_posts(self, soup: BeautifulSoup, url_da_pagina: str) -> list[str]:
        for seletor in self.ARTICLE_SELECTORS:
            elementos = soup.select(seletor)
            if not elementos:
                continue
            links: list[str] = []
            for el in elementos:
                link = self._link_do_article(el, url_da_pagina)
                if link and link not in links:
                    links.append(link)
            if links:
                return links
        for seletor in self.LINK_SELECTORS:
            elementos = soup.select(seletor)
            if not elementos:
                continue
            links = []
            for el in elementos:
                link = self._resolver_link(el.get("href", ""), url_da_pagina)
                if link and link not in links:
                    links.append(link)
            if links:
                return links
        links = []
        for tag in soup.select(GENERIC_LINK_SELECTOR):
            link = self._resolver_link(tag.get("href", ""), url_da_pagina)
            if link and link not in links:
                links.append(link)
        return links

    def _link_do_article(self, article: BeautifulSoup, url_da_pagina: str) -> str | None:
        for sel in ("h2 a", "h3 a", ".entry-title a"):
            tag = article.select_one(sel)
            if tag:
                link = self._resolver_link(tag.get("href", ""), url_da_pagina)
                if link:
                    return link
        for tag in article.find_all("a", href=True):
            link = self._resolver_link(tag["href"], url_da_pagina)
            if link:
                return link
        return None


def build_scraper(source) -> type[DeclarativeWordPressScraper]:
    """Cria a subclasse configurada a partir de uma entrada do manifesto."""
    attrs = {
        "name": source.name,
        "base_url": source.base_url,
        "_fallback_urls": list(source.urls),
        "ARTICLE_SELECTORS": tuple(source.selectors.articles) or DEFAULT_ARTICLE_SELECTORS,
        "LINK_SELECTORS": tuple(source.selectors.links) or DEFAULT_LINK_SELECTORS,
        "SEARCH_PATH": source.search_path,
        "QUERY_PARAM": source.query_param,
        "MAX_DETAIL_PAGES": source.max_detail_pages,
        "source_id": source.id,
        "stability": "variável",
    }
    return type(f"Manifest_{source.id}", (DeclarativeWordPressScraper,), attrs)
