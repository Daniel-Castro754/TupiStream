"""EZTV: API JSON pública de séries de TV, consultada pelo ID IMDb numérico."""

from __future__ import annotations

import logging

from app.media_tags import release_quality
from app.models.torrent import TorrentResult
from app.scrapers.base import BaseScraper

logger = logging.getLogger(__name__)

# A API aceita o número do IMDb sem o prefixo "tt" (ex.: imdb_id=1396).
# A resposta filtrada traz até 100 itens por página; para séries longas
# olhamos algumas páginas atrás do episódio pedido.
PAGE_LIMIT = 100
MAX_PAGES = 3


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


class EZTVScraper(BaseScraper):
    """Séries de TV pelo ID IMDb, sem raspar HTML (API JSON do EZTV)."""

    name = "EZTV"
    base_url = "https://eztv.wf"
    _fallback_urls = ["https://eztv.wf", "https://eztv.tf", "https://eztv.yt"]
    SUPPORTED_TYPES = ("series",)
    USES_TEXT_QUERY = False
    RESPECT_ROBOTS = True
    stability = "estável"

    async def search(
        self,
        query: str,
        imdb_id: str,
        type: str,
        season: int | None = None,
        episode: int | None = None,
    ) -> list[TorrentResult]:
        resultados: list[TorrentResult] = []
        if type != "series" or season is None or episode is None:
            return resultados
        numero = str(imdb_id or "").lower().removeprefix("tt")
        if not numero.isdigit():
            return resultados

        vistos: set[str] = set()
        for page in range(1, MAX_PAGES + 1):
            urls = [
                f"{base}/api/get-torrents?imdb_id={numero}&limit={PAGE_LIMIT}&page={page}"
                for base in self._fallback_urls
            ]
            response = await self._get_with_fallback(urls)
            if not response:
                break
            try:
                data = response.json()
            except Exception as exc:
                self.last_error = f"JSON inválido: {exc}"
                logger.error(f"[{self.name}] Erro ao parsear JSON: {exc}")
                return resultados
            torrents = data.get("torrents") if isinstance(data, dict) else None
            if not isinstance(torrents, list) or not torrents:
                break

            for item in torrents:
                if not isinstance(item, dict):
                    continue
                if _int(item.get("season")) != season or _int(item.get("episode")) != episode:
                    continue
                imdb_item = str(item.get("imdb_id") or numero).lower().removeprefix("tt")
                if imdb_item != numero:
                    continue
                titulo = str(item.get("title") or item.get("filename") or "").strip()[:350]
                info_hash = str(item.get("hash") or "").strip()
                if not titulo or not info_hash:
                    continue
                magnet = str(item.get("magnet_url") or "").strip()
                try:
                    torrent = TorrentResult(
                        title=titulo,
                        info_hash=info_hash,
                        magnet=magnet or f"magnet:?xt=urn:btih:{info_hash}",
                        quality=release_quality(titulo) or "Desconhecida",
                        source=self.name,
                        seeders=_int(item.get("seeds")),
                        size=_format_size(item.get("size_bytes")),
                    )
                except ValueError:
                    continue
                if torrent.info_hash in vistos:
                    continue
                vistos.add(torrent.info_hash)
                resultados.append(torrent)

            if resultados:
                break
            total = _int(data.get("torrents_count"))
            if total is not None and page * PAGE_LIMIT >= total:
                break
        return resultados
