"""Base das fontes que entregam vídeo direto, sem torrent."""

from __future__ import annotations

import logging
import re
from abc import abstractmethod

from app.models.direct import DirectResult
from app.models.torrent import TorrentResult
from app.scrapers.base import BaseScraper

logger = logging.getLogger(__name__)

YEAR_TOLERANCE = 1
_YOUTUBE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
_YEAR_RE = re.compile(r"(?<!\d)(1[89]\d{2}|20\d{2})(?!\d)")


def parse_year(value: object) -> int | None:
    """Primeiro ano de 4 dígitos de um texto como "1922" ou "2008–2013"."""
    match = _YEAR_RE.search(str(value or ""))
    return int(match.group(1)) if match else None


def year_matches(candidate: int | None, wanted: int | None) -> bool:
    """
    Exige ano conhecido dos dois lados.

    Estas fontes têm só o título. Sem o ano, "Nosferatu" (1922) apareceria
    para o filme de 2024. Na dúvida, não mostra nada.
    """
    if candidate is None or wanted is None:
        return False
    return abs(candidate - wanted) <= YEAR_TOLERANCE


class DirectProvider(BaseScraper):
    """
    Fonte que devolve `DirectResult` em vez de `TorrentResult`.

    Herda de BaseScraper para manter timeout, retry, limite de requisições,
    proteção de redirect/SSRF e a lista de hosts permitidos. O agregador
    trata estas fontes por um caminho próprio: sem Real-Debrid, sem P2P e sem
    deduplicação por info_hash.
    """

    SUPPORTED_TYPES = ("movie",)
    #: Rótulo mostrado na tela de configuração.
    kind_label: str = "Vídeo direto"
    #: TTL do cache de resultados (None = padrão do servidor). Fontes com cota
    #: baixa, como o YouTube, guardam por mais tempo.
    #: False quando a fonte localiza o título pelo ID IMDb e dispensa título e ano.
    NEEDS_TITLE_YEAR: bool = True
    cache_ttl: int | None = None
    negative_cache_ttl: int | None = None

    def cache_scope(self) -> str:
        """Parte da configuração que muda o resultado e, por isso, a chave de cache."""
        return ""

    @classmethod
    def is_configured(cls) -> bool:
        """False quando a fonte precisa de configuração do servidor que falta."""
        return True

    async def search(
        self,
        query: str,
        imdb_id: str,
        type: str,
        season: int | None = None,
        episode: int | None = None,
    ) -> list[TorrentResult]:
        """Provedores diretos nunca devolvem torrents."""
        return []

    @abstractmethod
    async def search_direct(
        self, query: str, imdb_id: str, type: str, year: int | None
    ) -> list[DirectResult]:
        """Busca opções de reprodução para o título."""

    def is_valid_result(self, result: DirectResult) -> bool:
        """Recusa destino fora dos hosts declarados pela fonte."""
        if result.kind == "youtube":
            return bool(_YOUTUBE_ID_RE.fullmatch(result.target))
        if not result.target.startswith("https://"):
            return False
        return self._url_permitida(result.target)

    def validated(self, results: list[DirectResult]) -> list[DirectResult]:
        kept = [r for r in results if self.is_valid_result(r)]
        dropped = len(results) - len(kept)
        if dropped:
            logger.warning(f"{self._log_prefix()} {dropped} resultado(s) com destino recusado")
        return kept
