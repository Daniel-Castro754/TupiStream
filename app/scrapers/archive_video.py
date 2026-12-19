"""Internet Archive: reprodução direta do MP4, sem torrent."""

from __future__ import annotations

import asyncio
import logging
import re
from urllib.parse import quote

from app.models.direct import DirectResult
from app.scrapers.direct_base import DirectProvider, parse_year, year_matches
from app.scrapers.relevance import normalize_release_title

logger = logging.getLogger(__name__)

_EXTRA = re.compile(
    r"(?:^|[^a-z0-9])(?:trailer|sample|teaser|extras?|making[._ -]?of|clip)(?:[^a-z0-9]|$)"
)


def format_size(size: object) -> str | None:
    try:
        value = float(size)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    if value <= 0:
        return None
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return f"{value:.1f} {unit}" if unit != "B" else f"{int(value)} B"
        value /= 1024
    return None


def best_mp4(files: object) -> dict | None:
    """Maior MP4 reproduzível que não seja trailer, amostra ou extra."""
    if not isinstance(files, list):
        return None
    candidates = []
    for entry in files:
        if not isinstance(entry, dict):
            continue
        name = entry.get("name")
        if not isinstance(name, str) or not name.lower().endswith(".mp4"):
            continue
        if "/" in name or _EXTRA.search(name.lower()):
            continue
        try:
            size = int(entry.get("size") or 0)
        except (TypeError, ValueError):
            size = 0
        if size <= 0:
            continue
        candidates.append((size, entry))
    return max(candidates, key=lambda item: item[0])[1] if candidates else None


def quality_from_height(height: object) -> str:
    try:
        h = int(height)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return "Desconhecida"
    for limit, label in ((2000, "2160p"), (1000, "1080p"), (700, "720p"), (400, "480p")):
        if h >= limit:
            return label
    return f"{h}p" if h > 0 else "Desconhecida"


class ArchiveVideoProvider(DirectProvider):
    """
    Obras de domínio público ou licença aberta hospedadas no Internet Archive.

    Mesma regra de relevância da fonte de torrent do Archive (título exato,
    obra antiga ou licença Creative Commons), mais o ano do filme para não
    confundir refilmagens. O vídeo toca direto do servidor do Archive.
    """

    name = "Internet Archive (vídeo)"
    base_url = "https://archive.org"
    stability = "estável"
    kind_label = "Vídeo direto / domínio público"

    # A busca ordena por downloads; o título exato costuma estar além dos
    # primeiros itens ("Nosferatu" ficava fora dos 8 primeiros entre 43).
    # Pedir mais linhas custa só alguns campos de texto.
    SEARCH_ROWS = 50
    MAX_CANDIDATES = 8
    MAX_CONCURRENT_METADATA = 4
    MAX_RESULTS = 3

    def _host_permitido(self, host: str) -> bool:
        return host == "archive.org" or host.endswith(".archive.org")

    async def search_direct(
        self, query: str, imdb_id: str, type: str, year: int | None
    ) -> list[DirectResult]:
        if type != "movie" or year is None or not normalize_release_title(query):
            return []

        escaped = query.replace("\\", "\\\\").replace('"', '\\"')
        search_query = (
            f'title:("{escaped}") AND mediatype:(movies) AND '
            '(format:"h.264" OR format:"MPEG4") AND '
            f"year:[{year - 1} TO {year + 1}] AND "
            r"(year:[* TO 1930] OR licenseurl:(http\:\/\/creativecommons.org\/* "
            r"OR https\:\/\/creativecommons.org\/*))"
        )
        url = (
            f"{self.base_url}/advancedsearch.php?q={quote(search_query, safe='')}"
            "&fl[]=identifier&fl[]=title&fl[]=year&fl[]=licenseurl"
            f"&sort[]=downloads%20desc&rows={self.SEARCH_ROWS}&page=1&output=json"
        )
        response = await self._get(url)
        if not response:
            return []
        try:
            data = response.json()
        except ValueError:
            self.last_error = "Resposta JSON inválida do Internet Archive"
            return []
        payload = data.get("response") if isinstance(data, dict) and not data.get("error") else None
        docs = payload.get("docs") if isinstance(payload, dict) else None
        if not isinstance(docs, list):
            self.last_error = "Consulta ao Internet Archive sem lista de documentos"
            return []

        wanted = normalize_release_title(query)
        candidates: list[tuple[str, str, str | None]] = []
        for doc in docs[: self.SEARCH_ROWS]:
            if not isinstance(doc, dict):
                continue
            identifier = doc.get("identifier")
            title = str(doc.get("title") or "").strip()
            if not isinstance(identifier, str) or not identifier or not title:
                continue
            if normalize_release_title(title) != wanted:
                continue
            if not year_matches(parse_year(doc.get("year")), year):
                continue
            license_url = doc.get("licenseurl")
            candidates.append((identifier, title, license_url if isinstance(license_url, str) else None))

        candidates = candidates[: self.MAX_CANDIDATES]
        semaphore = asyncio.Semaphore(self.MAX_CONCURRENT_METADATA)

        async def resolve(item: tuple[str, str, str | None]) -> DirectResult | None:
            async with semaphore:
                try:
                    return await self._resolve_item(*item, year=year)
                except Exception as exc:  # um item ruim não derruba os outros
                    logger.warning(f"{self._log_prefix()} erro em {item[0]}: {exc}")
                    return None

        resolved = await asyncio.gather(*(resolve(c) for c in candidates))
        results = self.validated([r for r in resolved if r is not None])
        logger.info(f"{self._log_prefix()} {len(results)} vídeo(s) para '{query}' ({year})")
        return results[: self.MAX_RESULTS]

    async def _resolve_item(
        self, identifier: str, title: str, license_url: str | None, *, year: int
    ) -> DirectResult | None:
        safe_id = quote(identifier, safe="")
        response = await self._get(f"{self.base_url}/metadata/{safe_id}")
        if not response:
            return None
        try:
            meta = response.json()
        except ValueError:
            return None
        entry = best_mp4(meta.get("files") if isinstance(meta, dict) else None)
        if entry is None:
            return None
        name = entry["name"]
        license_label = (
            "Creative Commons"
            if license_url and "creativecommons.org" in license_url
            else "Domínio público"
        )
        return DirectResult(
            kind="url",
            target=f"{self.base_url}/download/{safe_id}/{quote(name, safe='')}",
            title=title,
            source=self.name,
            quality=quality_from_height(entry.get("height")),
            size=format_size(entry.get("size")),
            year=year,
            license=license_label,
        )
