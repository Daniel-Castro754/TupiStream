"""TMDB: onde assistir grátis no Brasil (dados de disponibilidade do JustWatch)."""

from __future__ import annotations

import logging
import re

from app.models.config import settings
from app.models.direct import DirectResult
from app.scrapers.direct_base import DirectProvider, parse_year

logger = logging.getLogger(__name__)

_IMDB_RE = re.compile(r"^tt\d{5,10}$")
_REGION_RE = re.compile(r"^[A-Z]{2}$")
MAX_NAMES = 6


def provider_names(entries: object) -> list[str]:
    """Nomes na ordem de prioridade do TMDB, sem duplicata."""
    if not isinstance(entries, list):
        return []
    valid = [e for e in entries if isinstance(e, dict) and isinstance(e.get("provider_name"), str)]
    valid.sort(key=lambda e: e.get("display_priority") if isinstance(e.get("display_priority"), int) else 999)
    return list(dict.fromkeys(e["provider_name"].strip()[:40] for e in valid if e["provider_name"].strip()))


class TmdbWatchProvider(DirectProvider):
    """
    Lista os serviços onde o título está disponível sem assinatura (grátis ou
    com anúncios) na região configurada, com link para a página do TMDB.

    A região vai na consulta, não depende do IP do servidor. Nada de login:
    o stream abre a página no navegador do usuário. Os dados de
    disponibilidade vêm do JustWatch e precisam ser atribuídos a ele.
    """

    name = "TMDB • JustWatch"
    base_url = "https://api.themoviedb.org"
    stability = "estável"
    kind_label = "Link / onde assistir"
    SUPPORTED_TYPES = ("movie", "series")
    NEEDS_TITLE_YEAR = False
    cache_ttl = 6 * 3600
    negative_cache_ttl = 3600

    @classmethod
    def is_configured(cls) -> bool:
        return bool(settings.TMDB_ACCESS_TOKEN)

    def __init__(self) -> None:
        super().__init__()
        self.client.headers["Authorization"] = f"Bearer {settings.TMDB_ACCESS_TOKEN}"
        self.client.headers["Accept"] = "application/json"
        region = (settings.TMDB_WATCH_REGION or "BR").strip().upper()
        self.region = region if _REGION_RE.fullmatch(region) else "BR"

    def cache_scope(self) -> str:
        return self.region

    def _host_permitido(self, host: str) -> bool:
        # A API fica em api.themoviedb.org; o link devolvido, em www.themoviedb.org.
        return host in ("api.themoviedb.org", "www.themoviedb.org")

    async def _json(self, url: str) -> dict | None:
        response = await self._get(url, retries=0)
        if response is None:
            return None
        try:
            data = response.json()
        except ValueError:
            self.last_error = "Resposta JSON inválida do TMDB"
            return None
        return data if isinstance(data, dict) else None

    async def search_direct(
        self, query: str, imdb_id: str, type: str, year: int | None
    ) -> list[DirectResult]:
        if type not in self.SUPPORTED_TYPES or not _IMDB_RE.fullmatch(imdb_id):
            return []
        media = "movie" if type == "movie" else "tv"

        found = await self._json(
            f"{self.base_url}/3/find/{imdb_id}?external_source=imdb_id&language=pt-BR"
        )
        if found is None:
            return []
        matches = found.get(f"{media}_results")
        if not isinstance(matches, list) or not matches or not isinstance(matches[0], dict):
            return []  # o TMDB não conhece este ID: não é erro
        tmdb_id = matches[0].get("id")
        if not isinstance(tmdb_id, int) or tmdb_id <= 0:
            return []
        title = str(matches[0].get("title") or matches[0].get("name") or query or imdb_id)
        release_year = parse_year(matches[0].get("release_date") or matches[0].get("first_air_date"))

        data = await self._json(f"{self.base_url}/3/{media}/{tmdb_id}/watch/providers")
        if data is None:
            return []
        results = data.get("results")
        region = results.get(self.region) if isinstance(results, dict) else None
        if not isinstance(region, dict):
            return []

        free = provider_names(region.get("free"))
        ads = [n for n in provider_names(region.get("ads")) if n not in free]
        link = region.get("link")
        if not (free or ads) or not isinstance(link, str):
            return []

        parts = []
        if free:
            parts.append("Grátis: " + ", ".join(free[:MAX_NAMES]))
        if ads:
            parts.append("Com anúncios: " + ", ".join(ads[:MAX_NAMES]))
        result = DirectResult(
            kind="external",
            target=link,
            title=title,
            source=self.name,
            year=release_year,
            license=f"Grátis ({self.region})",
            note=" • ".join(parts) + "\nDados de disponibilidade: JustWatch",
        )
        kept = self.validated([result])
        logger.info(f"{self._log_prefix()} {imdb_id}: {len(free)} grátis, {len(ads)} com anúncios")
        return kept
