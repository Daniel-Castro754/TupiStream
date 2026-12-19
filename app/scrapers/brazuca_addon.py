import asyncio
import logging
import re

from app.audio import release_audio
from app.info_hash import normalize_info_hash
from app.media_tags import release_tags
from app.models.config import settings
from app.models.torrent import TorrentResult
from app.scrapers.base import BaseScraper

logger = logging.getLogger(__name__)


class BrazucaAddonScraper(BaseScraper):
    """Scraper que consome o addon Brazuca Torrents via API Stremio"""

    name = "Brazuca Torrents"
    base_url = "https://94c8cb9f702d-brazuca-torrents.baby-beamup.club"
    # Busca só por imdb_id (+ season/episode) — o texto de `query` nunca é usado.
    USES_TEXT_QUERY = False

    async def search(
        self,
        query: str,
        imdb_id: str,
        type: str,
        season: int | None = None,
        episode: int | None = None,
    ) -> list[TorrentResult]:
        """Busca streams no addon Brazuca Torrents via API JSON.

        Esse scraper é um proxy para outro addon Stremio — para séries,
        o addon de origem espera o id no formato imdb:season:episode para
        retornar os streams do episódio certo. Usando só o imdb_id puro,
        a origem não sabe qual episódio foi pedido.
        """
        resultados: list[TorrentResult] = []

        stremio_id = imdb_id
        if type == "series" and season is not None and episode is not None:
            stremio_id = f"{imdb_id}:{season}:{episode}"

        # Consome a API do addon Stremio diretamente (não faz web scraping)
        url = f"{self.base_url}/stream/{type}/{stremio_id}.json"
        # A origem é apenas um proxy JSON. Repetir uma chamada travada consome
        # quase todo o budget do Stremio sem aumentar a chance de resultado.
        # Falha em até 4s e deixa as demais fontes concluírem normalmente.
        try:
            response = await asyncio.wait_for(
                self._get(url, retries=0),
                timeout=min(4.0, settings.SCRAPER_TIMEOUT_SECONDS),
            )
        except TimeoutError:
            self.last_error = "timeout do addon de origem após 4s"
            logger.warning(f"[{self.name}] {self.last_error}")
            return resultados
        if not response:
            return resultados

        try:
            data = response.json()
        except Exception as e:
            logger.error(f"[{self.name}] Erro ao parsear JSON de {url}: {e}")
            return resultados

        streams = data.get("streams", [])
        if not isinstance(streams, list):
            self.last_error = "campo streams nao e uma lista"
            return resultados

        # Limita ANTES de criar TorrentResult. Uma origem comprometida ou com
        # bug não pode nos fazer instanciar/deduplicar milhares de objetos.
        streams = streams[: settings.MAX_UPSTREAM_STREAMS]

        for stream in streams:
            try:
                torrent = self._parsear_stream(stream)
                if torrent:
                    resultados.append(torrent)
            except Exception as e:
                logger.error(f"[{self.name}] Erro ao processar stream: {e}")
                continue

        logger.info(f"[{self.name}] Encontrados {len(resultados)} torrents para '{stremio_id}'")
        return resultados

    def _parsear_stream(self, stream: dict) -> TorrentResult | None:
        """Converte um objeto stream do Stremio em TorrentResult.

        Streams sem `infoHash` (só com `url` direta) são recusados aqui.

        O ramo anterior alegava, em comentário, "gera um hash fictício baseado
        na URL para deduplicação" — mas o que o código fazia era atribuir
        info_hash = "". E _deduplicate descarta todo resultado com hash vazio
        (`if not info_hash: continue`). Ou seja: o TorrentResult era montado
        para ser jogado fora poucas linhas depois, com magnet="" e sem
        nenhuma chance de ser elegível a Real-Debrid.

        Recusar de imediato tem o mesmo efeito observável e deixa o custo e a
        intenção explícitos. Suportar url direta de verdade exigiria um campo
        próprio no modelo e validação de destino — mudança de escopo maior.
        """
        info_hash = normalize_info_hash(stream.get("infoHash"))
        if info_hash is None:
            return None

        magnet = f"magnet:?xt=urn:btih:{info_hash}"

        # Extrai título do stream
        titulo = stream.get("title") or stream.get("description") or stream.get("name") or "Sem título"
        hints = stream.get("behaviorHints")
        filename = hints.get("filename") if isinstance(hints, dict) else None
        metadata = " | ".join(
            part[:500] for part in (titulo, stream.get("name"), stream.get("description"), filename)
            if isinstance(part, str)
        )
        languages, dual, dubbed = release_audio(metadata)
        quality = self._detectar_qualidade(metadata)
        size = self._extrair_tamanho_titulo(metadata)
        seeds = re.search(r"(?:👥|seeders?\s*[:=]?)\s*(\d{1,8})\b", metadata, re.I)

        file_idx_raw = stream.get("fileIdx")
        file_idx = (
            file_idx_raw
            if isinstance(file_idx_raw, int)
            and not isinstance(file_idx_raw, bool)
            and file_idx_raw >= 0
            else None
        )
        sources = [
            source
            for source in stream.get("sources", [])[:30]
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
