"""Limite de taxa em memória por chave (janela deslizante).

O addon roda em um único processo (cache, single-flight e painel vivem em
memória): um limitador local resolve sem dependência nova. Atrás de proxy
reverso todos os clientes chegam com o IP do proxy e o teto passa a valer para
a instância inteira, o que continua sendo proteção melhor que nenhuma.
"""

from __future__ import annotations

import time
from collections import deque


class SlidingWindowLimiter:
    """Permite até `limit` eventos por chave dentro de `window_seconds`."""

    def __init__(self, *, max_keys: int = 4096) -> None:
        self._max_keys = max(1, int(max_keys))
        self._hits: dict[str, deque[float]] = {}

    def reserve(
        self,
        key: str,
        *,
        limit: int,
        window_seconds: float,
        now: float | None = None,
    ) -> float | None:
        """Registra um evento se houver vaga.

        Retorna None quando permitido, ou os segundos até a próxima vaga.
        `limit <= 0` ou `window_seconds <= 0` desliga o limite.
        """
        if limit <= 0 or window_seconds <= 0:
            return None
        current = time.monotonic() if now is None else now
        cutoff = current - window_seconds

        if key not in self._hits and len(self._hits) >= self._max_keys:
            self._drop_stale(cutoff)
            while len(self._hits) >= self._max_keys:
                self._hits.pop(next(iter(self._hits)))

        hits = self._hits.setdefault(key, deque())
        while hits and hits[0] <= cutoff:
            hits.popleft()
        if len(hits) >= limit:
            return max(0.001, hits[0] + window_seconds - current)
        hits.append(current)
        return None

    def _drop_stale(self, cutoff: float) -> None:
        for stale in [
            stale_key for stale_key, hits in self._hits.items() if not hits or hits[-1] <= cutoff
        ]:
            del self._hits[stale]

    def clear(self) -> None:
        self._hits.clear()
