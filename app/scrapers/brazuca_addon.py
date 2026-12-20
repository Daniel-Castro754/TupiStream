import asyncio
import json
import logging
import re

from app.audio import release_audio
from app.info_hash import info_hash_from_magnet, normalize_info_hash
from app.media_tags import release_tags
from app.models.config import settings
from app.models.torrent import TorrentResult
from app.scrapers.base import BaseScraper

logger = logging.getLogger(__name__)


class BrazilianAddonScraper(BaseScraper):
    """Adaptador de streams de torrents publicados por addons brasileiros."""

    SUPPORTED_TYPES = ("movie", "series")
    TIMEOUT_SECONDS = 4.0
    stability = "variável"
    # Busca só por imdb_id (+ season/episode) — o texto de `query` nunca é usado.
    USES_TEXT_QUERY = False
    # Marcador de seeders no texto do stream; cada addon usa o seu ícone.
    SEEDS_PATTERN = re.compile(r"(?:👥|seeders?\s*[:=]?)\s*(\d{1,8})\b", re.I)
    # Quando definido, a resposta é lida em fluxo e abortada neste limite.
    MAX_BODY_BYTES: int | None = None

    async def search(
        self,
        query: str,
        imdb_id: str,
        type: str,
        season: int | None = None,
        episode: int | None = None,
    ) -> list[TorrentResult]:
        resultados: list[TorrentResult] = []
        if type not in self.SUPPORTED_TYPES:
            return resultados

        stremio_id = imdb_id
        if type == "series" and season is not None and episode is not None:
            stremio_id = f"{imdb_id}:{season}:{episode}"

        url = f"{self.base_url}/stream/{type}/{stremio_id}.json"
        timeout = min(self.TIMEOUT_SECONDS, settings.SCRAPER_TIMEOUT_SECONDS)
        try:
            if self.MAX_BODY_BYTES is None:
                response = await asyncio.wait_for(self._get(url, retries=0), timeout=timeout)
                payload = response if response else None
            else:
                payload = await asyncio.wait_for(
                    self._get_bytes_limited(url, self.MAX_BODY_BYTES), timeout=timeout
                )
        except TimeoutError:
            self.last_error = f"timeout do addon de origem após {timeout:g}s"
            logger.warning(f"[{self.name}] {self.last_error}")
            return resultados
        if not payload:
            return resultados

        try:
            data = json.loads(payload) if isinstance(payload, bytes) else payload.json()
        except Exception as e:
            self.last_error = "JSON inválido na origem"
            logger.warning(f"[{self.name}] {self.last_error}: {e}")
            return resultados

        streams = data.get("streams") if isinstance(data, dict) else None
        if not isinstance(streams, list):
            self.last_error = "campo streams nao e uma lista"
            return resultados

        # Limita ANTES de criar TorrentResult. Uma origem comprometida ou com
        # bug não pode nos fazer instanciar/deduplicar milhares de objetos.
        streams = self._select_streams(streams, type, season, episode)

        for stream in streams:
            if not isinstance(stream, dict):
                continue
            if stream.get("type") and stream["type"] != type:
                continue
            if stream.get("metaId") and stream["metaId"] not in (imdb_id, stremio_id):
                continue
            try:
                torrent = self._parsear_stream(stream)
                if torrent:
                    resultados.append(torrent)
            except Exception as e:
                logger.error(f"[{self.name}] Erro ao processar stream: {e}")
                continue

        logger.info(f"[{self.name}] Encontrados {len(resultados)} torrents para '{stremio_id}'")
        return resultados

    def _select_streams(self, streams, content_type, season, episode):
        return streams[: settings.MAX_UPSTREAM_STREAMS]

    def _parsear_stream(self, stream: dict) -> TorrentResult | None:
        """Só aceita torrents com BTIH válido. Nunca abre uma URL da resposta."""
        info_hash = normalize_info_hash(stream.get("infoHash") or stream.get("info_hash"))
        if info_hash is None:
            info_hash = info_hash_from_magnet(stream.get("url")) or info_hash_from_magnet(
                stream.get("externalUrl")
            )
        if info_hash is None:
            return None

        magnet = f"magnet:?xt=urn:btih:{info_hash}"

        # Extrai título do stream
        titulo = next(
            (v[:500] for key in ("title", "description", "name")
             if isinstance(v := stream.get(key), str) and v.strip()),
            "Sem título",
        )
        hints = stream.get("behaviorHints")
        filename = hints.get("filename") if isinstance(hints, dict) else None
        metadata = " | ".join(
            part[:500] for part in (titulo, stream.get("name"), stream.get("description"), filename)
            if isinstance(part, str)
        )
        languages, dual, dubbed = release_audio(metadata)
        quality = self._detectar_qualidade(metadata)
        size = self._extrair_tamanho_titulo(metadata)
        seeds = self.SEEDS_PATTERN.search(metadata)

        file_idx_raw = stream.get("fileIdx")
        file_idx = (
            file_idx_raw
            if isinstance(file_idx_raw, int)
            and not isinstance(file_idx_raw, bool)
            and file_idx_raw >= 0
            else None
        )
        raw_sources = stream.get("sources")
        sources = [
            source
            for source in (raw_sources[:30] if isinstance(raw_sources, list) else [])
            if isinstance(source, str)
            and source.startswith(("tracker:", "dht:"))
        ]

        return TorrentResult(
            title=titulo,
            info_hash=info_hash,
            magnet=magnet,
            quality=quality,
            source=self.name,
            size=size,
            seeders=int(seeds[1]) if seeds else None,
            explicit_br="pt-br" in release_audio(metadata, infer=False)[0],
            audio_languages=languages,
            dubbed=dubbed,
            dual_audio=dual,
            media_tags=release_tags(metadata),
            file_idx=file_idx,
            sources=sources,
        )

    def _detectar_qualidade(self, titulo: str) -> str:
        """Detecta a qualidade pelo título"""
        titulo_upper = titulo.upper()
        if "4K" in titulo_upper or "2160P" in titulo_upper:
            return "4K"
        if "1080P" in titulo_upper:
            return "1080p"
        if "720P" in titulo_upper:
            return "720p"
        if "480P" in titulo_upper:
            return "480p"
        return "Desconhecida"

    def _extrair_tamanho_titulo(self, titulo: str) -> str | None:
        """Tenta extrair o tamanho do arquivo a partir do texto do título"""
        match = re.search(r"(\d+[.,]?\d*\s*(?:GB|MB|TB))", titulo, re.IGNORECASE)
        return match.group(1).strip() if match else None


class BrazucaAddonScraper(BrazilianAddonScraper):
    name = "Brazuca Torrents"
    base_url = "https://94c8cb9f702d-brazuca-torrents.baby-beamup.club"
