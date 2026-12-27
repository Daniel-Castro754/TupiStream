"""Trust score por fonte: taxa de sucesso, latência e rendimento.

O score (0-100) combina taxa de sucesso (60%), latência EWMA (20%) e
rendimento médio por busca bem-sucedida (20%), puxado para 50 (neutro) quando
há poucas amostras. Ele alimenta:

  - o desempate na ordenação dos resultados (fonte mais confiável primeiro);
  - o limiar do circuit breaker (fonte confiável tolera mais falhas; fonte com
    histórico ruim abre antes);
  - o roteamento com budget curto (fonte com histórico ruim é pulada para não
    segurar a resposta);
  - o `/health` (score e contadores por fonte).

O estado vive em memória e é persistido no cache para sobreviver a restart.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass

from app.models.config import settings
from app.services.cache import cache

logger = logging.getLogger(__name__)

TRUST_CACHE_KEY = "source_trust:v1"
TRUST_CACHE_TTL_SECONDS = 30 * 24 * 3600
NEUTRAL_SCORE = 50.0
MIN_SAMPLE = 5
LOW_TRUST_SCORE = 35.0
TIGHT_BUDGET_SECONDS = 3.0
LATENCY_FAST_MS = 300.0
LATENCY_SLOW_MS = 8000.0
YIELD_FULL = 10.0
MAX_ENTRIES = 256


@dataclass
class SourceStats:
    calls: int = 0
    successes: int = 0
    failures: int = 0
    empty: int = 0
    total_results: int = 0
    avg_latency_ms: float = 0.0
    updated_at: float = 0.0

    def to_dict(self) -> dict:
        return {
            "calls": self.calls,
            "successes": self.successes,
            "failures": self.failures,
            "empty": self.empty,
            "total_results": self.total_results,
            "avg_latency_ms": self.avg_latency_ms,
            "updated_at": self.updated_at,
        }

    @classmethod
    def from_dict(cls, data: object) -> SourceStats | None:
        if not isinstance(data, dict):
            return None

        def inteiro(campo: str) -> int:
            valor = data.get(campo, 0)
            return valor if isinstance(valor, int) and not isinstance(valor, bool) else 0

        latencia = data.get("avg_latency_ms", 0.0)
        if not isinstance(latencia, (int, float)) or isinstance(latencia, bool):
            latencia = 0.0
        atualizado = data.get("updated_at", 0.0)
        if not isinstance(atualizado, (int, float)) or isinstance(atualizado, bool):
            atualizado = 0.0
        return cls(
            calls=max(0, inteiro("calls")),
            successes=max(0, inteiro("successes")),
            failures=max(0, inteiro("failures")),
            empty=max(0, inteiro("empty")),
            total_results=max(0, inteiro("total_results")),
            avg_latency_ms=max(0.0, float(latencia)),
            updated_at=max(0.0, float(atualizado)),
        )


def score_of(stats: SourceStats | None) -> float:
    """Score 0-100; sem amostras (ou poucas) fica próximo do neutro 50."""
    if stats is None or stats.calls <= 0:
        return NEUTRAL_SCORE
    taxa_sucesso = stats.successes / stats.calls
    if stats.avg_latency_ms <= 0:
        latencia = 0.5
    else:
        latencia = 1.0 - (stats.avg_latency_ms - LATENCY_FAST_MS) / (
            LATENCY_SLOW_MS - LATENCY_FAST_MS
        )
        latencia = max(0.0, min(1.0, latencia))
    rendimento = min(1.0, (stats.total_results / max(1, stats.successes)) / YIELD_FULL)
    bruto = 100.0 * (0.6 * taxa_sucesso + 0.2 * latencia + 0.2 * rendimento)
    confianca = min(1.0, stats.calls / MIN_SAMPLE)
    return round(NEUTRAL_SCORE + (bruto - NEUTRAL_SCORE) * confianca, 1)


class SourceTrust:
    """Estatísticas por nome de fonte (o mesmo texto usado em `TorrentResult.source`)."""

    def __init__(self) -> None:
        self._stats: dict[str, SourceStats] = {}
        self._dirty = False

    def record(self, name: str, outcome: str, *, elapsed_ms: float = 0.0, results: int = 0) -> None:
        if not settings.SOURCE_TRUST_ENABLED or not name:
            return
        stats = self._stats.get(name)
        if stats is None:
            if len(self._stats) >= MAX_ENTRIES:
                return
            stats = SourceStats()
            self._stats[name] = stats
        stats.calls += 1
        stats.updated_at = time.time()
        if outcome == "error":
            stats.failures += 1
        else:
            stats.successes += 1
            quantidade = max(0, int(results))
            if outcome == "empty" or quantidade == 0:
                stats.empty += 1
            else:
                stats.total_results += quantidade
        if elapsed_ms and elapsed_ms > 0:
            amostra = min(float(elapsed_ms), 60000.0)
            alpha = 0.3 if stats.avg_latency_ms > 0 else 1.0
            stats.avg_latency_ms = stats.avg_latency_ms * (1 - alpha) + amostra * alpha
        self._dirty = True

    def score(self, name: str) -> float:
        return score_of(self._stats.get(name))

    def score_for_source(self, source: str) -> float:
        """Maior score entre as fontes que compõem `source` ("A + B")."""
        partes = [parte.strip() for parte in (source or "").split(" + ") if parte.strip()]
        if not partes:
            return NEUTRAL_SCORE
        return max(self.score(parte) for parte in partes)

    def snapshot(self, name: str) -> dict:
        stats = self._stats.get(name)
        if stats is None:
            return {
                "score": NEUTRAL_SCORE,
                "calls": 0,
                "successes": 0,
                "failures": 0,
                "empty": 0,
                "avg_latency_ms": 0.0,
                "avg_results": 0.0,
            }
        return {
            "score": score_of(stats),
            "calls": stats.calls,
            "successes": stats.successes,
            "failures": stats.failures,
            "empty": stats.empty,
            "avg_latency_ms": round(stats.avg_latency_ms, 1),
            "avg_results": round(stats.total_results / max(1, stats.successes), 2),
        }

    def breaker_threshold(self, name: str | None, base: int) -> int:
        """Limiar de falhas do circuit breaker ajustado pela confiança (2..base+2).

        Sem amostra mínima (MIN_SAMPLE), vale o limiar base: duas falhas
        seguidas ainda não provam que a fonte é ruim.
        """
        if not settings.SOURCE_TRUST_ENABLED or not name:
            return base
        stats = self._stats.get(name)
        if stats is None or stats.calls < MIN_SAMPLE:
            return base
        ajuste = round((score_of(stats) - NEUTRAL_SCORE) / 25.0)
        return max(2, min(base + 2, base + ajuste))

    def should_skip_for_budget(self, name: str, budget: float) -> bool:
        """Pula fonte com histórico ruim quando o budget restante é curto."""
        if not settings.SOURCE_TRUST_ENABLED or budget > TIGHT_BUDGET_SECONDS:
            return False
        stats = self._stats.get(name)
        return bool(stats and stats.calls >= MIN_SAMPLE and score_of(stats) < LOW_TRUST_SCORE)

    async def persist(self) -> None:
        if not self._dirty:
            return
        payload = {name: stats.to_dict() for name, stats in self._stats.items()}
        try:
            await cache.set(TRUST_CACHE_KEY, payload, ttl=TRUST_CACHE_TTL_SECONDS)
            self._dirty = False
        except Exception as exc:
            logger.warning("[TRUST] falha ao persistir: %s", type(exc).__name__)

    async def restore(self) -> None:
        try:
            payload = await cache.get(TRUST_CACHE_KEY)
        except Exception:
            return
        if not isinstance(payload, dict):
            return
        for name, data in list(payload.items())[:MAX_ENTRIES]:
            stats = SourceStats.from_dict(data)
            if stats is not None and isinstance(name, str) and name:
                self._stats[name] = stats

    def clear(self) -> None:
        self._stats.clear()
        self._dirty = False


source_trust = SourceTrust()
