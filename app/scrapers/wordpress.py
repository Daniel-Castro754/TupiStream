"""Extração compartilhada das variantes de um post brasileiro."""

import asyncio
import logging
import re
import xml.etree.ElementTree as ET
from urllib.parse import parse_qs, quote, unquote, urlsplit

from bs4 import BeautifulSoup

from app.episode_matching import extract_explicit_episode
from app.info_hash import info_hash_from_magnet
from app.media_tags import release_quality
from app.models.torrent import TorrentResult
from app.scrapers.base import BaseScraper
from app.scrapers.relevance import is_relevant_release, matches_episode, normalize_release_title

logger = logging.getLogger(__name__)

_SIZE = re.compile(r"\d+(?:[.,]\d+)?\s*(?:GB|MB|TB)\b", re.I)
_MAGNET = re.compile(r"^magnet:", re.I)
_BUTTON = re.compile(r"(?:baixar|download|via|magnet|link|torrent|\d+|\s)+", re.I)


class WordPressScraper(BaseScraper):
    MAX_VARIANTS = 12
    MAX_DETAIL_PAGES = 10
    MAX_CONCURRENT_DETAIL_FETCHES = 5
    FEED_MAX_BYTES = 256 * 1024
    stability = "variável"

    async def _links_do_feed(self, query: str) -> list[str]:
        """Links de posts pelo feed RSS de busca do WordPress (`?feed=rss2&s=`).

        Fallback de listagem: muitos temas expõem o feed mesmo quando o HTML
        da busca muda de layout ou vem bloqueado. Os ímãs continuam sendo
        extraídos da página de cada post. Tenta os mirrors declarados na
        mesma ordem preferencial da busca HTML.
        """
        bases = list(getattr(self, "_fallback_urls", None) or [self.base_url])
        for base in self._prioritize_fallback_urls(bases):
            url = f"{base.rstrip('/')}/?feed=rss2&s={quote(query)}"
            response = await self._get(url)
            if not response:
                continue
            try:
                texto = str(response.text)[: self.FEED_MAX_BYTES]
                if "<!DOCTYPE" in texto.upper() or "<!ENTITY" in texto.upper():
                    continue
                raiz = ET.fromstring(texto)
            except (ET.ParseError, ValueError, TypeError):
                continue
            links: list[str] = []
            for item in raiz.iter("item"):
                candidato = (item.findtext("link") or item.findtext("guid") or "").strip()
                link = self._resolver_link(candidato, f"{base.rstrip('/')}/")
                if link and link not in links:
                    links.append(link)
                if len(links) >= self.MAX_DETAIL_PAGES:
                    break
            if links:
                logger.info(f"[{self.name}] Feed RSS de busca retornou {len(links)} post(s)")
                return links
        return []

    async def _buscar_posts(
        self, links: list[str], query: str, season: int | None, episode: int | None
    ) -> list[TorrentResult]:
        semaforo = asyncio.Semaphore(self.MAX_CONCURRENT_DETAIL_FETCHES)

        async def extrair(link: str) -> list[TorrentResult]:
            async with semaforo:
                try:
                    return await self._extrair_torrents(link)
                except Exception as exc:
                    logger.warning("[%s] Falha em um post: %s", self.name, exc)
                    return []

        candidatos = links[:self.MAX_DETAIL_PAGES]
        paginas = await asyncio.gather(*(extrair(link) for link in candidatos))
        return [
            torrent
            for link, pagina in zip(candidatos, paginas, strict=True)
            for torrent in pagina
            if is_relevant_release(query, torrent.title, link)
            and matches_episode(torrent.title, season, episode)
        ]

    def _magnet_links(self, post: BeautifulSoup) -> list:
        return post.find_all("a", href=_MAGNET, limit=self.MAX_VARIANTS * 3)

    def _extrair_tamanho(self, post: BeautifulSoup) -> str | None:
        tamanho = _SIZE.search(post.get_text(" ", strip=True))
        return tamanho[0] if tamanho else None

    async def _extrair_torrents(self, url_post: str) -> list[TorrentResult]:
        response = await self._get(url_post)
        if not response:
            return []
        soup = BeautifulSoup(response.text, "html.parser")
        cabecalho = (
            soup.select_one("h1.title, h1.entry-title, h1.post-title")
            or soup.find("h1") or soup.find("title")
        )
        titulo = cabecalho.get_text(" ", strip=True) if cabecalho else ""
        titulo = titulo[:350] or unquote(url_post.split("/")[-2])[:350]
        post = soup.select_one(".entry-content, .post-content, article") or soup
        links = self._magnet_links(post)
        if not links and post is not soup:
            links = self._magnet_links(soup)

        resultados = []
        vistos = set()
        for link in links:
            magnet = link["href"]
            info_hash = info_hash_from_magnet(magnet)
            if not info_hash or info_hash in vistos:
                continue
            nome = parse_qs(urlsplit(magnet).query).get("dn", [""])[0].strip()[:350]
            rotulo = link.get_text(" ", strip=True)[:150]
            extra = str(link.get("title") or link.get("aria-label") or "")[:120]
            if extra and extra != rotulo and not _BUTTON.fullmatch(extra):
                rotulo = f"{rotulo} {extra}".strip()
            if _BUTTON.fullmatch(rotulo):
                rotulo = ""
            # Uma página pode listar áudio original, dublagem e resoluções
            # distintas. Não propagar o áudio ou o tamanho global entre links.
            variante = len(links) > 1 or bool(re.search(r"\blegendad[oa]\b", f"{nome} {rotulo}", re.I))
            if variante:
                if nome and normalize_release_title(nome):
                    if not is_relevant_release(titulo, nome):
                        continue
                    base = nome
                else:
                    obra = normalize_release_title(titulo) or "Filme"
                    ep = extract_explicit_episode(titulo)
                    if ep and not extract_explicit_episode(f"{nome} {rotulo}"):
                        obra += f" S{ep[0]:02d}E{ep[1]:02d}"
                    base = f"{obra} {nome}".strip()
                detalhe = f"{base} {rotulo}".strip()
                medida = _SIZE.search(detalhe)
                tamanho = medida[0] if medida else None
            else:
                detalhe = " ".join(dict.fromkeys(p for p in (titulo, nome, rotulo) if p))
                tamanho = self._extrair_tamanho(post)

            # Um tamanho como "2 GB" pode parecer o número de uma sequência
            # para o filtro de relevância. Já aparece no campo de tamanho.
            detalhe = _SIZE.sub("", detalhe).strip()
            resultados.append(TorrentResult(
                title=detalhe,
                info_hash=info_hash,
                magnet=magnet,
                quality=self._detectar_qualidade(detalhe),
                source=self.name,
                size=tamanho,
            ))
            vistos.add(info_hash)
            if len(resultados) >= self.MAX_VARIANTS:
                break
        if links and not resultados and not any(info_hash_from_magnet(a["href"]) for a in links):
            self.last_error = "magnet com BTIH inválido"
        return resultados

    def _detectar_qualidade(self, titulo: str) -> str:
        return release_quality(titulo) or "Desconhecida"
