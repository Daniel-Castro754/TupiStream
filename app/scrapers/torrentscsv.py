import asyncio
import json
import logging
import re
import time
from urllib.parse import quote, urlencode

from app.episode_matching import has_explicit_episode_marker, matches_explicit_episode
from app.info_hash import normalize_info_hash
from app.media_tags import release_quality, release_tags
from app.models.config import settings
from app.models.torrent import TorrentResult
from app.scrapers.base import BaseScraper
from app.scrapers.relevance import is_relevant_release

logger = logging.getLogger(__name__)

# Trackers públicos só para montar o magnet a partir do hash.
TORRENTSCSV_TRACKERS = (
    "udp://tracker.opentrackr.org:1337/announce",
    "udp://open.stealth.si:80/announce",
    "udp://tracker.torrent.eu.org:451/announce",
    "udp://exodus.desync.com:6969/announce",
    "udp://open.demonii.com:1337/announce",
)
MAX_BODY_BYTES = 1_048_576
PAGE_SIZE = 100
MAX_RESULTS = 30
# Contagem de seeders mais velha que isso deixa de valer como informação:
# vira "desconhecido", nunca zero.
MAX_SEEDERS_AGE_SECONDS = 30 * 86400


class TorrentsCSVScraper(BaseScraper):
    """
    Busca por título na API pública do Torrents-CSV (JSON, sem login).

    A API não conhece IMDb: a identidade da obra vem da similaridade do nome
    com o título e, quando o ano já está em cache, da divergência de ano.
    Candidatos ambíguos (outra sequência, outro ano) são cortados.
    """

    name = "Torrents-CSV"
    base_url = "https://torrents-csv.com"
    stability = "variável"
    TIMEOUT_SECONDS = 4.0

    async def search(
        self,
        query: str,
        imdb_id: str,
        type: str,
        season: int | None = None,
        episode: int | None = None,
        *, year: int | None = None,
    ) -> list[TorrentResult]:
        if type not in self.SUPPORTED_TYPES or not query.strip() or query == imdb_id:
            return []
        text = query.strip()[:120]
        if type == "movie" and year:
            text = f"{text} {year}"
        if type == "series":
            if season is None or episode is None:
                return []
            text = f"{text} S{season:02d}E{episode:02d}"

        # Não solicitar 100 itens para devolver no máximo 30 quando a
        # consulta já identifica o filme pelo título e pelo ano.
        page_size = MAX_RESULTS if type == "movie" and year else PAGE_SIZE
        url = f"{self.base_url}/service/search?" + urlencode({"q": text, "size": page_size})
        timeout = min(self.TIMEOUT_SECONDS, settings.SCRAPER_TIMEOUT_SECONDS)
        try:
            raw = await asyncio.wait_for(self._get_bytes_limited(url, MAX_BODY_BYTES), timeout=timeout)
        except TimeoutError:
            self.last_error = f"timeout do Torrents-CSV após {timeout:g}s"
            return []
        if raw is None:
            return []
        try:
            data = json.loads(raw)
        except (ValueError, RecursionError):
            self.last_error = "JSON inválido no Torrents-CSV"
            return []
        items = data.get("torrents") if isinstance(data, dict) else None
        if not isinstance(items, list):
            self.last_error = "campo torrents inválido no Torrents-CSV"
            return []

        # Com o ano conhecido (cache do Cinemeta), "Dune 1984" não aceita "Dune 2021".
        year = year or await self._cached_year(imdb_id)
        relevance_query = f"{query} {year}" if year else query

        results: list[TorrentResult] = []
        for item in items[:PAGE_SIZE]:
            torrent = self._parse(item)
            if torrent is None or not is_relevant_release(relevance_query, torrent.title):
                continue
            if type == "movie" and has_explicit_episode_marker(torrent.title):
                continue
            if re.search(r"\b(?:trailer|soundtrack|OST|sample|extras|legendas|subtitles)\b|\.(?:srt|exe|zip|rar|mp3|flac)$", torrent.title, re.I):
                continue
            # Sem fileIdx não há como escolher o episódio dentro de um pacote.
            if type == "series" and not matches_explicit_episode(torrent.title, season, episode):
                continue
            results.append(torrent)
            if len(results) >= MAX_RESULTS:
                break
        logger.info(f"{self._log_prefix()} {len(results)} torrents para '{imdb_id}'")
        return results

    @staticmethod
    async def _cached_year(imdb_id: str) -> int | None:
        # Import tardio: app.services importa o agregador, que importa este módulo.
        from app.services.cache import cache

        try:
            cached = await cache.get(f"meta_year:v1:{imdb_id}")
        except Exception:
            return None
        year = cached.get("year") if isinstance(cached, dict) else None
        return year if isinstance(year, int) and not isinstance(year, bool) else None

    def _parse(self, item: object) -> TorrentResult | None:
        if not isinstance(item, dict):
            return None
        info_hash = normalize_info_hash(item.get("infohash"))
        name = item.get("name")
        if info_hash is None or not isinstance(name, str) or not name.strip():
            return None
        name = " ".join(name.split())[:500]

        seeders = item.get("seeders")
        if not isinstance(seeders, int) or isinstance(seeders, bool) or seeders < 0:
            seeders = None
        scraped = item.get("scraped_date")
        if (
            seeders is not None
            and isinstance(scraped, int)
            and not isinstance(scraped, bool)
            and scraped > 0
            and time.time() - scraped > MAX_SEEDERS_AGE_SECONDS
        ):
            seeders = None  # contagem velha: desconhecida, nunca "morto"

        size_bytes = item.get("size_bytes")
        size = None
        if isinstance(size_bytes, int) and not isinstance(size_bytes, bool) and size_bytes > 0:
            size = (
                f"{size_bytes / 1024**3:.2f} GB" if size_bytes >= 1024**3
                else f"{size_bytes / 1024**2:.0f} MB"
            )

        trackers = "&".join(f"tr={quote(t, safe=':/')}" for t in TORRENTSCSV_TRACKERS)
        return TorrentResult(
            title=name,
            info_hash=info_hash,
            magnet=f"magnet:?xt=urn:btih:{info_hash}&dn={quote(name)}&{trackers}",
            quality=release_quality(name) or "Desconhecida",
            source=self.name,
            size=size,
            seeders=seeders,
            seed_measured_at=(
                scraped if type(scraped) is int and 0 < scraped <= time.time() else None
            ),
            media_tags=release_tags(name),
        )
