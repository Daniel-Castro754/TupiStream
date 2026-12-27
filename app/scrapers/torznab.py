"""Torznab/Newznab genérico: consulta endpoints configurados pelo administrador.

`TORZNAB_URLS` aceita até cinco URLs de API Torznab separadas por `;`, já com a
chave (ex.: `http://prowlarr.local:9696/1/api?apikey=...;http://jackett:9117/api/v2.0/indexers/all/results/torznab/api?apikey=...`).
A URL é tratada como segredo: só o host aparece em log, origem de saúde e
rótulo do resultado. Como o administrador controla os endpoints, eles podem
estar na rede local (diferente de `user_addons`, que só aceita internet pública).
"""

from __future__ import annotations

import asyncio
import logging
import xml.etree.ElementTree as ET
from urllib.parse import urlsplit

import httpx

from app.media_tags import release_quality
from app.models.config import settings
from app.models.torrent import TorrentResult
from app.scrapers.base import BaseScraper
from app.scrapers.relevance import is_relevant_release, matches_episode

logger = logging.getLogger(__name__)

MAX_TORZNAB_ENDPOINTS = 5
MAX_RESULTS_PER_ENDPOINT = 30
MAX_RESPONSE_BYTES = 2 * 1024 * 1024
ZERO_HASH = "0" * 40


def parse_torznab_urls(raw: str) -> list[str]:
    """URLs http(s) válidas, sem duplicatas, na ordem em que foram declaradas."""
    urls: list[str] = []
    for part in (raw or "").split(";"):
        item = part.strip()
        if not item:
            continue
        try:
            parts = urlsplit(item)
        except ValueError:
            continue
        if parts.scheme not in ("http", "https") or not parts.hostname:
            continue
        if parts.username is not None or parts.password is not None:
            continue
        if item not in urls:
            urls.append(item)
        if len(urls) >= MAX_TORZNAB_ENDPOINTS:
            break
    return urls


def _endpoint_label(url: str) -> str:
    host = (urlsplit(url).hostname or "").lower()
    return f"Torznab · {host}" if host else "Torznab"


def _local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def _int(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


def _format_size(value: object) -> str | None:
    size = _int(value)
    if size is None or size <= 0:
        return None
    if size >= 1024**3:
        return f"{size / 1024**3:.2f} GB"
    return f"{size / 1024**2:.0f} MB"


def _hash_from_magnet(magnet: str) -> str | None:
    marker = "urn:btih:"
    pos = magnet.lower().find(marker)
    if pos < 0:
        return None
    tail = magnet[pos + len(marker) :].split("&", 1)[0].strip()
    if len(tail) >= 40:
        return tail[:40].lower()
    return None


def _normalize_imdb(value: object) -> str:
    text = str(value or "").strip().lower()
    if text.startswith("tt"):
        text = text[2:]
    return text if text.isdigit() else ""


def parse_torznab_xml(
    xml_text: str,
    *,
    query: str,
    imdb_id: str,
    type: str,
    season: int | None = None,
    episode: int | None = None,
    source_label: str = "Torznab",
) -> list[TorrentResult]:
    """Converte a resposta RSS/Torznab em TorrentResults filtrados pela obra pedida."""
    upper = xml_text[:4096].upper()
    if "<!DOCTYPE" in upper or "<!ENTITY" in upper:
        raise ValueError("DTD/ENTITY não é aceito em resposta Torznab")
    root = ET.fromstring(xml_text)
    pedido = _normalize_imdb(imdb_id)
    resultados: list[TorrentResult] = []
    vistos: set[str] = set()
    for item in root.iter():
        if _local_name(item.tag) != "item":
            continue
        attrs: dict[str, str] = {}
        titulo = ""
        link = ""
        size_text = ""
        enclosure_url = ""
        enclosure_length = ""
        for child in item:
            local = _local_name(child.tag)
            if local == "title":
                titulo = (child.text or "").strip()[:350]
            elif local == "link":
                link = (child.text or "").strip()
            elif local == "size":
                size_text = (child.text or "").strip()
            elif local == "enclosure":
                enclosure_url = (child.get("url") or "").strip()
                enclosure_length = (child.get("length") or "").strip()
            elif local == "attr":
                name = (child.get("name") or "").strip().lower()
                value = (child.get("value") or "").strip()
                if name and name not in attrs:
                    attrs[name] = value
        if not titulo:
            continue
        magnet = ""
        for candidate in (attrs.get("magneturl", ""), enclosure_url, link):
            if candidate.lower().startswith("magnet:"):
                magnet = candidate
                break
        info_hash = (attrs.get("infohash") or "").strip().lower()
        if len(info_hash) != 40:
            info_hash = (_hash_from_magnet(magnet) or "") if magnet else ""
        if (
            len(info_hash) != 40
            or info_hash == ZERO_HASH
            or not all(c in "0123456789abcdef" for c in info_hash)
        ):
            continue
        if info_hash in vistos:
            continue

        item_imdb = _normalize_imdb(attrs.get("imdb"))
        if item_imdb and pedido and item_imdb != pedido:
            continue
        if type == "series" and not matches_episode(titulo, season, episode):
            continue
        if not item_imdb and not is_relevant_release(query, titulo):
            continue

        try:
            torrent = TorrentResult(
                title=titulo,
                info_hash=info_hash,
                magnet=magnet
                if magnet.lower().startswith("magnet:?xt=urn:btih:")
                else f"magnet:?xt=urn:btih:{info_hash}",
                quality=release_quality(titulo) or "Desconhecida",
                source=source_label,
                seeders=_int(attrs.get("seeders")),
                size=_format_size(attrs.get("size") or size_text or enclosure_length),
            )
        except ValueError:
            continue
        vistos.add(info_hash)
        resultados.append(torrent)
        if len(resultados) >= MAX_RESULTS_PER_ENDPOINT:
            break
    return resultados


class TorznabScraper(BaseScraper):
    """Agrega endpoints Torznab/Newznab configurados em `TORZNAB_URLS`."""

    name = "Torznab"
    base_url = ""
    stability = "variável"
    USES_TEXT_QUERY = True

    def __init__(self) -> None:
        super().__init__()
        self.endpoints = parse_torznab_urls(settings.TORZNAB_URLS)
        if self.endpoints:
            parts = urlsplit(self.endpoints[0])
            self.base_url = f"{parts.scheme}://{parts.netloc}"

    @classmethod
    def is_configured(cls) -> bool:
        return bool(parse_torznab_urls(settings.TORZNAB_URLS))

    @staticmethod
    def query_params(
        query: str,
        imdb_id: str,
        type: str,
        season: int | None = None,
        episode: int | None = None,
    ) -> dict[str, str]:
        numeric = (imdb_id or "").strip().lower().removeprefix("tt")
        params: dict[str, str] = {"t": "tvsearch" if type == "series" else "movie"}
        params["limit"] = str(MAX_RESULTS_PER_ENDPOINT)
        if numeric.isdigit():
            params["imdbid"] = numeric
        if query:
            params["q"] = query
        if type == "series":
            if season is not None:
                params["season"] = str(season)
            if episode is not None:
                params["ep"] = str(episode)
        return params

    async def _query_endpoint(
        self,
        url: str,
        params: dict[str, str],
        query: str,
        imdb_id: str,
        type: str,
        season: int | None,
        episode: int | None,
    ) -> list[TorrentResult]:
        label = _endpoint_label(url)
        try:
            async with asyncio.timeout(settings.TORZNAB_TIMEOUT_SECONDS):
                response = await self.client.get(url, params=params, follow_redirects=True)
        except (TimeoutError, httpx.TimeoutException):
            self.last_error = "timeout"
            return []
        except httpx.HTTPError as exc:
            # Só o tipo: a mensagem do httpx pode citar a URL com a chave.
            self.last_error = f"falha de rede: {type(exc).__name__}"
            return []
        if response.status_code == 429:
            self._rate_limited(response)
            return []
        if response.status_code in (401, 403):
            self.last_error = f"HTTP {response.status_code}: credencial recusada"
            return []
        if response.status_code >= 400:
            self.last_error = f"HTTP {response.status_code}"
            return []
        if len(response.content) > MAX_RESPONSE_BYTES:
            self.last_error = "resposta Torznab grande demais"
            return []
        try:
            return parse_torznab_xml(
                response.text,
                query=query,
                imdb_id=imdb_id,
                type=type,
                season=season,
                episode=episode,
                source_label=label,
            )
        except (ET.ParseError, ValueError):
            self.last_error = "resposta Torznab inválida"
            return []

    async def search(
        self,
        query: str,
        imdb_id: str,
        type: str,
        season: int | None = None,
        episode: int | None = None,
    ) -> list[TorrentResult]:
        if not self.endpoints or type not in self.SUPPORTED_TYPES:
            return []
        params = self.query_params(query, imdb_id, type, season, episode)
        grupos = await asyncio.gather(
            *(
                self._query_endpoint(url, params, query, imdb_id, type, season, episode)
                for url in self.endpoints
            )
        )
        merged: dict[str, TorrentResult] = {}
        for grupo in grupos:
            for torrent in grupo:
                merged.setdefault(torrent.info_hash, torrent)
        return list(merged.values())[:MAX_RESULTS_PER_ENDPOINT]
