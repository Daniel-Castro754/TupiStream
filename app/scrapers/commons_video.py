"""Wikimedia Commons: filmes e curtas livres, com reprodução direta."""

from __future__ import annotations

import logging
import re
from urllib.parse import quote

from app.models.direct import DirectResult
from app.scrapers.archive_video import format_size, quality_from_height
from app.scrapers.direct_base import DirectProvider, parse_year, year_matches
from app.scrapers.relevance import normalize_release_title

logger = logging.getLogger(__name__)

# A Wikimedia pede um User-Agent que identifique o cliente; o do navegador
# genérico usado pelas outras fontes pode ser limitado.
USER_AGENT = "TupiStream/1.0 (https://github.com/Daniel-Castro754/TupiStream; addon do Stremio)"

_EXTENSION = re.compile(r"\.(?:webm|ogv|ogg|mp4)$", re.IGNORECASE)
_TRAILING_YEAR = re.compile(r"\s*[\(\[]?\s*((?:18|19|20)\d{2})\s*[\)\]]?\s*$")
_MIME_RANK = {"video/mp4": 0, "video/webm": 1, "video/ogg": 2}
_STRIP_TAGS = re.compile(r"<[^>]+>")


def split_file_title(file_title: str) -> tuple[str, int | None]:
    """"File:Nosferatu (1922).webm" -> ("Nosferatu", 1922)."""
    name = file_title.split(":", 1)[-1]
    name = _EXTENSION.sub("", name).replace("_", " ").strip()
    match = _TRAILING_YEAR.search(name)
    if match:
        return name[: match.start()].strip(" -–"), int(match.group(1))
    return name, None


def _meta_value(extmetadata: object, key: str) -> str:
    if not isinstance(extmetadata, dict):
        return ""
    entry = extmetadata.get(key)
    value = entry.get("value") if isinstance(entry, dict) else ""
    return _STRIP_TAGS.sub("", str(value or "")).strip()


class CommonsVideoProvider(DirectProvider):
    """
    Vídeos hospedados no Wikimedia Commons (conteúdo livre).

    O acervo de longas é pequeno; a fonte entra como complemento do Internet
    Archive. Só aceita arquivo cujo título, sem o ano, seja igual ao do filme
    e cujo ano (no nome do arquivo ou na data do metadado) confira.
    """

    name = "Wikimedia Commons"
    base_url = "https://commons.wikimedia.org"
    stability = "estável"
    kind_label = "Vídeo direto / conteúdo livre"
    MAX_RESULTS = 3

    def __init__(self) -> None:
        super().__init__()
        self.client.headers["User-Agent"] = USER_AGENT

    def _host_permitido(self, host: str) -> bool:
        # A API fica em commons.wikimedia.org e os arquivos em upload.wikimedia.org.
        return host in ("commons.wikimedia.org", "upload.wikimedia.org")

    async def search_direct(
        self, query: str, imdb_id: str, type: str, year: int | None
    ) -> list[DirectResult]:
        wanted = normalize_release_title(query)
        if type != "movie" or year is None or not wanted:
            return []

        search = f'"{query}" filetype:video'.replace("\n", " ")
        url = (
            f"{self.base_url}/w/api.php?action=query&format=json&generator=search"
            f"&gsrsearch={quote(search, safe='')}&gsrnamespace=6&gsrlimit=15"
            "&prop=imageinfo&iiprop=url%7Csize%7Cmime%7Cextmetadata"
            "&iiextmetadatafilter=DateTimeOriginal%7CLicenseShortName"
        )
        response = await self._get(url)
        if not response:
            return []
        try:
            data = response.json()
        except ValueError:
            self.last_error = "Resposta JSON inválida da Wikimedia"
            return []
        if isinstance(data, dict) and data.get("error"):
            self.last_error = "Consulta à Wikimedia recusada"
            return []
        pages = ((data or {}).get("query") or {}).get("pages") if isinstance(data, dict) else None
        if pages is None:
            return []  # busca sem nenhum resultado
        if not isinstance(pages, dict):
            self.last_error = "Resposta da Wikimedia sem lista de páginas"
            return []

        found: list[tuple[int, DirectResult]] = []
        for page in pages.values():
            if not isinstance(page, dict):
                continue
            info_list = page.get("imageinfo")
            info = info_list[0] if isinstance(info_list, list) and info_list else None
            if not isinstance(info, dict):
                continue
            mime = info.get("mime")
            if mime not in _MIME_RANK:
                continue
            title, title_year = split_file_title(str(page.get("title") or ""))
            if normalize_release_title(title) != wanted:
                continue
            candidate_year = title_year or parse_year(
                _meta_value(info.get("extmetadata"), "DateTimeOriginal")
            )
            if not year_matches(candidate_year, year):
                continue
            target = info.get("url")
            if not isinstance(target, str):
                continue
            license_label = _meta_value(info.get("extmetadata"), "LicenseShortName") or "Conteúdo livre"
            found.append(
                (
                    _MIME_RANK[mime],
                    DirectResult(
                        kind="url",
                        target=target,
                        title=title,
                        source=self.name,
                        quality=quality_from_height(info.get("height")),
                        size=format_size(info.get("size")),
                        year=candidate_year,
                        license=license_label[:40],
                    ),
                )
            )

        found.sort(key=lambda item: item[0])
        results = self.validated([r for _, r in found])[: self.MAX_RESULTS]
        logger.info(f"{self._log_prefix()} {len(results)} vídeo(s) para '{query}' ({year})")
        return results
