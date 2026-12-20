"""Consulta somente o índice público em cache, sem abrir as páginas dos resultados."""

import asyncio
import json
import re
import time
from collections import OrderedDict
from urllib.parse import urlencode

from app.audio import language_code, release_audio
from app.episode_matching import matches_explicit_episode
from app.info_hash import info_hash_from_magnet, normalize_info_hash
from app.media_tags import release_quality, release_tags
from app.models.config import settings
from app.models.torrent import TorrentResult
from app.scrapers.base import BaseScraper

_IMDB = re.compile(r"(?:https?://(?:www\.)?imdb\.com/title/)?(tt[0-9]+)/?")
_AUDIO = re.compile(r"\(([^()]{1,120})\)\s*$")
_SIZE = re.compile(r"[0-9]+(?:[.,][0-9]+)?\s*[KMGT]I?B", re.I)


class IndexBrScraper(BaseScraper):
    """Torrent Indexer BR. A busca é aproximada, mesmo ao pesquisar um ID."""

    name = "Índice BR"
    base_url = "https://torrent-indexer.darklyn.org"
    USES_TEXT_QUERY = False
    stability = "variável"

    def __init__(self):
        super().__init__()
        self._recent: OrderedDict[str, tuple[float, list[TorrentResult]]] = OrderedDict()
        self._locks = [asyncio.Lock() for _ in range(32)]

    async def search(
        self, query: str, imdb_id: str, type: str,
        season: int | None = None, episode: int | None = None,
    ) -> list[TorrentResult]:
        if type not in ("movie", "series") or not re.fullmatch(r"tt[0-9]+", imdb_id):
            return []
        if type == "series" and (season is None or episode is None):
            return []
        # O índice responde por obra, inclusive para séries. Compartilhar
        # apenas a resposta bruta validada e filtrar o episódio a cada pedido.
        async with self._locks[hash(imdb_id) % len(self._locks)]:
            stamp, cached = self._recent.get(imdb_id, (0, []))
            if imdb_id not in self._recent or time.monotonic() - stamp > 300:
                items = await self._load(imdb_id)
                if not self.last_error:
                    self._recent[imdb_id] = (time.monotonic(), items)
                    self._recent.move_to_end(imdb_id)
                    if len(self._recent) > 64:
                        self._recent.popitem(last=False)
                elif time.monotonic() - stamp < 900:
                    items = cached
            else:
                items = cached
        if type == "series":
            return [t for t in items if matches_explicit_episode(t.title, season, episode)]
        return items.copy()

    async def _load(self, imdb_id: str) -> list[TorrentResult]:
        limit = min(100, settings.MAX_UPSTREAM_STREAMS)
        params = urlencode({"q": imdb_id, "limit": limit})
        try:
            raw = await asyncio.wait_for(
                self._get_bytes_limited(f"{self.base_url}/search?{params}", 1_048_576),
                timeout=min(4.0, settings.SCRAPER_TIMEOUT_SECONDS),
            )
        except TimeoutError:
            self.last_error = "timeout do índice brasileiro"
            return []
        if raw is None:
            return []
        try:
            data = json.loads(raw)
        except (ValueError, RecursionError):
            self.last_error = "JSON inválido no índice brasileiro"
            return []
        if not isinstance(data, dict) or not isinstance(data.get("results"), list):
            self.last_error = "campo results inválido no índice brasileiro"
            return []

        torrents = []
        for item in data["results"][:limit]:
            if not isinstance(item, dict):
                continue
            torrent = self._parse(item, imdb_id)
            if torrent is None:
                continue
            torrents.append(torrent)
        return torrents

    def _parse(self, item: dict, imdb_id: str) -> TorrentResult | None:
        match = _IMDB.fullmatch(str(item.get("imdb", "")).strip())
        if not match or match[1] != imdb_id:
            return None
        title = item.get("title")
        if not isinstance(title, str) or not title.strip() or len(title) > 500:
            return None

        # O sufixo do índice distingue "brazilian" de "por". O campo
        # estruturado frequentemente traz apenas "Português" para os dois.
        suffix = _AUDIO.search(title)
        tags = [v.strip().lower() for v in suffix[1].split(",")] if suffix else []
        audio = item.get("audio")
        if isinstance(audio, list):
            tags += [v.strip().lower() for v in audio[:12] if isinstance(v, str)]
        languages, dual, dubbed = release_audio(title)
        # Um título marcado "legendado" pode mencionar PT-BR só nas legendas.
        if re.search(r"\blegendad[oa]\b", title, re.I) and not (dual or dubbed):
            return None
        for tag in tags:
            code = "pt-br" if tag in ("brazilian", "dublado", "dublada") else language_code(tag)
            if code and code not in languages:
                languages.append(code)
            dubbed |= tag in ("dublado", "dublada")
        if "pt-br" not in languages:
            return None
        languages = ["pt-br"] + [x for x in languages if x not in ("pt-br", "pt")]

        info_hash = normalize_info_hash(item.get("info_hash"))
        magnet = item.get("magnet_link")
        if not info_hash or not isinstance(magnet, str) or len(magnet) > 16384:
            return None
        if info_hash_from_magnet(magnet) != info_hash:
            return None
        size = item.get("size")
        seeds = item.get("seed_count")
        return TorrentResult(
            title=title.strip(),
            info_hash=info_hash,
            magnet=magnet,
            quality=release_quality(title) or "Desconhecida",
            source=self.name,
            explicit_br=any(t == "brazilian" or language_code(t) == "pt-br" for t in tags),
            audio_languages=languages,
            dual_audio=dual,
            dubbed=dubbed,
            size=size if isinstance(size, str) and _SIZE.fullmatch(size) else None,
            seeders=seeds if type(seeds) is int and seeds >= 0 else None,
            media_tags=release_tags(title),
        )
