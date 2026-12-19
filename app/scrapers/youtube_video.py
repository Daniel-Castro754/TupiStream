"""YouTube: filmes completos de canais licenciados escolhidos pelo administrador."""

from __future__ import annotations

import asyncio
import logging
import re
import time
from urllib.parse import quote

from app.models.config import settings
from app.models.direct import DirectResult
from app.scrapers.direct_base import DirectProvider, parse_year, year_matches
from app.scrapers.relevance import normalize_release_title

logger = logging.getLogger(__name__)

_CHANNEL_ID_RE = re.compile(r"^UC[A-Za-z0-9_-]{22}$")
_DURATION_RE = re.compile(r"^PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?$")
MIN_FEATURE_MINUTES = 60
MAX_CHANNELS = 5
QUOTA_PAUSE_SECONDS = 3600


def parse_channel_ids(raw: str) -> list[str]:
    """IDs de canal válidos, sem duplicata, no limite de MAX_CHANNELS."""
    ids = [part.strip() for part in (raw or "").split(",")]
    return list(dict.fromkeys(i for i in ids if _CHANNEL_ID_RE.fullmatch(i)))[:MAX_CHANNELS]


def duration_minutes(iso: object) -> float | None:
    match = _DURATION_RE.fullmatch(str(iso or ""))
    if not match or not any(match.groups()):
        return None
    hours, minutes, seconds = (int(g or 0) for g in match.groups())
    return hours * 60 + minutes + seconds / 60


def title_variants(title: str) -> list[str]:
    """"Duna (2021) | Filme Completo Dublado" também vale como "Duna (2021)"."""
    parts = [title, *re.split(r"\s+[|\-–—]\s+", title)[:1]]
    return list(dict.fromkeys(p.strip() for p in parts if p.strip()))


class YouTubeVideoProvider(DirectProvider):
    """
    Filmes completos publicados por canais de distribuidores licenciados.

    O administrador define os canais (`YOUTUBE_CHANNEL_IDS`); a fonte nunca
    busca no YouTube inteiro, onde há cópias não autorizadas. Um vídeo só é
    aceito quando o título (sem ano e termos como "Filme Completo Dublado") é
    igual ao do filme, o ano no título confere e a duração passa de 60 minutos.
    O Stremio abre o vídeo no YouTube (`ytId`).
    """

    name = "YouTube (canais licenciados)"
    base_url = "https://www.googleapis.com"
    stability = "variável"
    kind_label = "YouTube / canais licenciados"
    # Cada busca custa 100 unidades da cota diária (10.000 por padrão).
    cache_ttl = 24 * 3600
    negative_cache_ttl = 6 * 3600

    @classmethod
    def is_configured(cls) -> bool:
        return bool(settings.YOUTUBE_API_KEY and parse_channel_ids(settings.YOUTUBE_CHANNEL_IDS))

    def __init__(self) -> None:
        super().__init__()
        # Cabeçalho, não query string: a URL aparece em logs de requisição.
        self.client.headers["X-Goog-Api-Key"] = settings.YOUTUBE_API_KEY
        self.channel_ids = parse_channel_ids(settings.YOUTUBE_CHANNEL_IDS)

    def _host_permitido(self, host: str) -> bool:
        return host == "www.googleapis.com"

    async def _api(self, url: str) -> dict | None:
        response = await self._get(url, retries=0)
        if response is None:
            if (self.last_error or "").startswith("HTTP 403"):
                # Cota diária esgotada ou chave recusada: para de consultar por um tempo.
                self.last_error = "YouTube: cota esgotada ou chave inválida"
                self.rate_limited_until = max(
                    self.rate_limited_until, time.monotonic() + QUOTA_PAUSE_SECONDS
                )
            return None
        try:
            data = response.json()
        except ValueError:
            self.last_error = "Resposta JSON inválida do YouTube"
            return None
        if not isinstance(data, dict) or data.get("error"):
            self.last_error = "Consulta ao YouTube recusada"
            return None
        return data

    async def search_direct(
        self, query: str, imdb_id: str, type: str, year: int | None
    ) -> list[DirectResult]:
        wanted = normalize_release_title(query)
        if type != "movie" or year is None or not wanted or not self.channel_ids:
            return []

        searches = await asyncio.gather(
            *(self._search_channel(channel, query) for channel in self.channel_ids)
        )
        candidates: dict[str, dict] = {}
        for items in searches:
            for item in items:
                video_id = (item.get("id") or {}).get("videoId") if isinstance(item, dict) else None
                snippet = item.get("snippet") if isinstance(item, dict) else None
                if not isinstance(video_id, str) or not isinstance(snippet, dict):
                    continue
                title = str(snippet.get("title") or "")
                if not any(normalize_release_title(v) == wanted for v in title_variants(title)):
                    continue
                if not year_matches(parse_year(title), year):
                    continue
                candidates[video_id] = {"title": title, "channel": snippet.get("channelTitle")}
        if not candidates:
            return []

        details = await self._api(
            f"{self.base_url}/youtube/v3/videos?part=contentDetails"
            f"&id={quote(','.join(candidates), safe=',')}&maxResults=50"
        )
        if details is None:
            return []
        results: list[DirectResult] = []
        for entry in details.get("items") or []:
            video_id = entry.get("id") if isinstance(entry, dict) else None
            info = candidates.get(video_id) if isinstance(video_id, str) else None
            content = entry.get("contentDetails") if isinstance(entry, dict) else None
            if info is None or not isinstance(content, dict):
                continue
            minutes = duration_minutes(content.get("duration"))
            if minutes is None or minutes < MIN_FEATURE_MINUTES:
                continue
            dubbed = "dublad" in info["title"].lower()
            results.append(
                DirectResult(
                    kind="youtube",
                    target=video_id,
                    title=normalize_title_for_display(info["title"], query),
                    source=f"YouTube • {info['channel']}" if info["channel"] else "YouTube",
                    quality="HD" if content.get("definition") == "hd" else "SD",
                    year=parse_year(info["title"]),
                    license="Grátis (YouTube)",
                    dubbed=dubbed,
                    audio_languages=["pt-br"] if dubbed else [],
                )
            )
        results = self.validated(results)
        logger.info(f"{self._log_prefix()} {len(results)} vídeo(s) para '{query}' ({year})")
        return results

    async def _search_channel(self, channel_id: str, query: str) -> list[dict]:
        url = (
            f"{self.base_url}/youtube/v3/search?part=snippet&type=video"
            f"&channelId={quote(channel_id, safe='')}&q={quote(query, safe='')}"
            "&videoDuration=long&maxResults=10"
        )
        data = await self._api(url)
        items = data.get("items") if data else None
        return items if isinstance(items, list) else []


def normalize_title_for_display(video_title: str, query: str) -> str:
    """Mostra o título do filme, não o do vídeo com "Filme Completo Dublado"."""
    return " ".join(query.split())
