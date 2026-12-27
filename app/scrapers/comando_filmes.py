import logging
from urllib.parse import quote

from bs4 import BeautifulSoup

from app.models.torrent import TorrentResult
from app.scrapers.relevance import build_series_queries
from app.scrapers.wordpress import WordPressScraper

logger = logging.getLogger(__name__)


class ComandoFilmesScraper(WordPressScraper):
    """Scraper para o site Comando Filmes (WordPress)"""

    name = "Comando Filmes"
    # Os domínios antigos redirecionam para baixetorrents.net. O host com
    # `www` respondeu 200 e expôs magnets em smoke test real (25/08/2026).
    base_url = "https://www.baixetorrents.net"
    _fallback_urls = [
        "https://www.baixetorrents.net",
        "https://baixetorrents.net",
    ]
    # Os domínios legados não são mirrors de busca: redirecionam toda URL
    # ``?s=...`` para a home canônica, descartando a consulta. Mantê-los aqui
    # gastava budget parseando a homepage e ampliava a allowlist com domínios
    # expirando/recompráveis sem oferecer fallback real.

    async def search(
        self,
        query: str,
        imdb_id: str,
        type: str,
        season: int | None = None,
        episode: int | None = None,
    ) -> list[TorrentResult]:
        """Busca torrents no Comando Filmes por título.

        Para séries, tenta primeiro a query com S01E05 (episódio avulso) e,
        se não achar nada, cai para a query só com o título (pacote de
        temporada completa).
        """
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

        logger.info(f"[{self.name}] Encontrados {len(resultados)} torrents para '{query}'")
        return resultados

    async def _buscar_query(
        self, query: str, season: int | None, episode: int | None
    ) -> list[TorrentResult]:
        """Executa uma única rodada de busca+extração para uma query."""
        resultados: list[TorrentResult] = []

        urls_busca = [f"{base}/?s={quote(query)}" for base in self._fallback_urls]
        response = await self._get_with_fallback(urls_busca)
        links_posts: list[str] = []
        if response:
            soup = BeautifulSoup(response.text, "html.parser")
            links_posts = self._extrair_links_posts(soup, str(response.url))
        if not links_posts:
            # Fallback: feed RSS de busca do próprio WordPress.
            links_posts = await self._links_do_feed(query)
        if not links_posts:
            logger.debug(f"[{self.name}] Nenhum post na busca HTML nem no feed RSS")
            return resultados

        return await self._buscar_posts(links_posts, query, season, episode)

    def _extrair_links_posts(self, soup: BeautifulSoup, url_da_pagina: str) -> list[str]:
        """Tenta múltiplos seletores WordPress em fallback"""
        seletores_article = [
            "#main .movies-list .item",
            ".kn-cards-container .kn-card",
            "article.post",
            "article",
            ".post",
        ]
        seletores_link = [
            ".item .title a",
            ".kn-card-title a",
            "h2.entry-title a",
            ".entry-title a",
            "h2 a",
        ]

        # Tenta seletores de article primeiro
        for seletor in seletores_article:
            elementos = soup.select(seletor)
            if elementos:
                logger.debug(
                    f"[{self.name}] Seletor '{seletor}' retornou "
                    f"{len(elementos)} elementos"
                )
                links: list[str] = []
                for el in elementos:
                    link = self._extrair_link_de_article(el, url_da_pagina)
                    if link and link not in links:
                        links.append(link)
                if links:
                    return links

        # Tenta seletores de link direto
        for seletor in seletores_link:
            elementos = soup.select(seletor)
            if elementos:
                logger.debug(
                    f"[{self.name}] Seletor '{seletor}' retornou "
                    f"{len(elementos)} elementos"
                )
                links = []
                for el in elementos:
                    link = self._resolver_link(el.get("href", ""), str(url_da_pagina))
                    if link and link not in links:
                        links.append(link)
                if links:
                    return links

        return []

    def _extrair_link_de_article(self, article: BeautifulSoup, url_da_pagina: str) -> str | None:
        """Extrai o link principal de um elemento <article>"""
        for sel in [
            ".title a",
            ".kn-card-title a",
            ".kn-card-link",
            "h2 a",
            "h3 a",
            ".entry-title a",
        ]:
            tag = article.select_one(sel)
            if tag:
                link = self._resolver_link(tag.get("href", ""), str(url_da_pagina))
                if link:
                    return link

        # Fallback: primeiro <a> que aponte para um host permitido
        for tag in article.find_all("a", href=True):
            link = self._resolver_link(tag["href"], str(url_da_pagina))
            if link:
                return link
        return None
