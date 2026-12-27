import logging
import re
from urllib.parse import quote

from bs4 import BeautifulSoup

from app.models.torrent import TorrentResult
from app.scrapers.relevance import build_series_queries
from app.scrapers.wordpress import WordPressScraper

logger = logging.getLogger(__name__)


class HDRTorrentScraper(WordPressScraper):
    """Scraper para o site HDR Torrent — foco em conteúdo 4K/HDR"""

    name = "HDR Torrent"
    base_url = "https://www.hdrtorrent.net"
    stability = "dominio_indisponivel"
    _fallback_urls = [
        "https://www.hdrtorrent.net",
        "https://hdrtorrent.com",
    ]

    async def search(
        self,
        query: str,
        imdb_id: str,
        type: str,
        season: int | None = None,
        episode: int | None = None,
    ) -> list[TorrentResult]:
        """Busca torrents no HDR Torrent por título.

        Para séries, tenta primeiro a query com S01E05 (episódio avulso) e,
        se não achar nada, cai para a query só com o título (pacote de
        temporada completa) — mesmo padrão do Apache Torrent/Comando Filmes.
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

        # Antes faltava quote() aqui — espaços e acentos na query iam sem
        # codificação nenhuma pra URL.
        urls_busca = [f"{u}/?s={quote(query)}" for u in self._fallback_urls]
        response = await self._get_with_fallback(urls_busca)
        links_posts: list[str] = []
        if response:
            soup = BeautifulSoup(response.text, "html.parser")
            # Extrai links dos posts (padrão WordPress). `href.startswith("http")`
            # nao e validacao: _resolver_link resolve relativo contra a pagina e
            # confere o hostname contra os mirrors declarados.
            for tag in soup.select("article a, .post a, h2 a, h3 a"):
                link = self._resolver_link(tag.get("href", ""), str(response.url))
                if link and link not in links_posts:
                    links_posts.append(link)
        if not links_posts:
            # Fallback: feed RSS de busca do próprio WordPress.
            links_posts = await self._links_do_feed(query)
        if not links_posts:
            return resultados

        return await self._buscar_posts(links_posts, query, season, episode)

    def _detectar_qualidade(self, titulo: str) -> str:
        """Detecta a qualidade pelo título — foco especial em 4K/HDR"""
        titulo_upper = titulo.upper()
        # Normaliza pontos/underscores pra espaço só pra achar a frase "DOLBY
        # VISION" — cobre tanto títulos de blog ("Dolby Vision") quanto nomes
        # de release no estilo scene ("Dolby.Vision").
        titulo_normalizado = titulo_upper.replace(".", " ").replace("_", " ")

        # "DV" isolado (não colado a outras letras/números) — evita falso
        # positivo em "DVDRip"/"DVD" etc., que contêm "DV" como substring mas
        # não têm nada a ver com Dolby Vision.
        tem_dv_isolado = bool(re.search(r"(?<![A-Z0-9])DV(?![A-Z0-9])", titulo_upper))

        # Prioriza detecção de HDR e Dolby Vision
        if "DOLBY VISION" in titulo_normalizado or "DOLBYVISION" in titulo_upper or tem_dv_isolado:
            return "4K DolbyVision"
        if "HDR" in titulo_upper and ("4K" in titulo_upper or "2160P" in titulo_upper):
            return "4K HDR"
        if "4K" in titulo_upper or "2160P" in titulo_upper:
            return "4K"
        if "1080P" in titulo_upper:
            return "1080p"
        if "720P" in titulo_upper:
            return "720p"
        if "480P" in titulo_upper:
            return "480p"
        return "Desconhecida"
