"""The Pirate Bay pelo JSON público do apibay.org (sem raspar HTML)."""

from __future__ import annotations

import logging
from urllib.parse import quote

from app.media_tags import release_quality
from app.models.torrent import TorrentResult
from app.scrapers.base import BaseScraper
from app.scrapers.relevance import (
    build_series_queries,
    is_relevant_release,
    matches_episode,
)

logger = logging.getLogger(__name__)

# cat=200 = toda a categoria de vídeo (filmes e séries); o filtro fino é
# feito por relevância, episódio e IMDb quando o item traz o campo.
VIDEO_CATEGORY = "200"
ZERO_HASH = "0" * 40


def _int(value) -> int | None:
    if isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _format_size(value) -> str | None:
    size = _int(value)
    if size is None or size <= 0:
        return None
    if size >= 1024**3:
        return f"{size / 1024**3:.2f} GB"
    return f"{size / 1024**2:.0f} MB"


class ApibayScraper(BaseScraper):
    """The Pirate Bay por API JSON; filtra pela obra pedida e pelo IMDb quando há."""

    name = "The Pirate Bay"
    base_url = "https://apibay.org"
    stability = "variável"
    RESPECT_ROBOTS = True

    async def search(
        self,
        query: str,
        imdb_id: str,
        type: str,
        season: int | None = None,
        episode: int | None = None,
    ) -> list[TorrentResult]:
        resultados: list[TorrentResult] = []
        if type not in self.SUPPORTED_TYPES or not (query or "").strip():
            return resultados
        if type == "series":
            if season is None or episode is None:
                return resultados
            termo = build_series_queries(query, season, episode)[0]
        else:
            termo = query

        url = f"{self.base_url}/q.php?q={quote(termo)}&cat={VIDEO_CATEGORY}"
        response = await self._get(url)
        if not response:
            return resultados
        try:
            data = response.json()
        except Exception as exc:
            self.last_error = f"JSON inválido: {exc}"
            logger.error(f"[{self.name}] Erro ao parsear JSON: {exc}")
            return resultados
        if not isinstance(data, list):
            return resultados

        alvo_imdb = (imdb_id or "").strip().lower()
        vistos: set[str] = set()
        for item in data[:60]:
            if not isinstance(item, dict):
                continue
            if str(item.get("id") or "") == "0":
                continue
            titulo = str(item.get("name") or "").strip()[:350]
            info_hash = str(item.get("info_hash") or "").strip().lower()
            if not titulo or len(info_hash) != 40 or info_hash == ZERO_HASH:
                continue
            item_imdb = str(item.get("imdb") or "").strip().lower()
            if item_imdb.startswith("tt"):
                if alvo_imdb.startswith("tt") and item_imdb != alvo_imdb:
                    continue
            elif not is_relevant_release(query, titulo):
                continue
            if type == "series" and not matches_episode(titulo, season, episode):
                continue
            try:
                torrent = TorrentResult(
                    title=titulo,
                    info_hash=info_hash,
                    magnet=f"magnet:?xt=urn:btih:{info_hash}",
                    quality=release_quality(titulo) or "Desconhecida",
                    source=self.name,
                    seeders=_int(item.get("seeders")),
                    size=_format_size(item.get("size")),
                )
            except ValueError:
                continue
            if torrent.info_hash in vistos:
                continue
            vistos.add(torrent.info_hash)
            resultados.append(torrent)
        return resultados
