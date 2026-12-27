"""Cliente HTTP compartilhado para metadados (Cinemeta, TMDB, OMDb).

Antes `_fetch_title` e `_fetch_year` abriam um `httpx.AsyncClient` novo a cada
chamada: handshake TLS e pool de conexões eram descartados em toda busca não
cacheada. Agora o agregador mantém um cliente só, criado no primeiro uso e
fechado no shutdown.
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager

import httpx

from app.models.config import settings
from app.scrapers.base import SCRAPER_TLS


def new_http_client() -> httpx.AsyncClient:
    """Cliente real reutilizado entre requisições de metadados."""
    return httpx.AsyncClient(
        timeout=settings.SCRAPER_TIMEOUT_SECONDS,
        verify=SCRAPER_TLS,
        follow_redirects=False,
        limits=httpx.Limits(max_connections=20, max_keepalive_connections=10),
    )


def _is_closed(client) -> bool:
    """Só considera fechado quando o cliente diz explicitamente `is_closed=True`.

    Fakes de teste podem não expor o atributo; tratá-los como abertos mantém
    os patches por `httpx.AsyncClient` funcionando.
    """
    return getattr(client, "is_closed", False) is True


class MetadataClient:
    """Um `AsyncClient` por agregador, criado sob demanda e reutilizado.

    O cliente nasce no primeiro uso (não no `__init__`): instâncias que nunca
    buscam metadados não abrem rede, e um patch em `httpx.AsyncClient` feito
    antes da primeira chamada continua interceptando a criação.
    """

    def __init__(self, factory=None) -> None:
        self._factory = factory or new_http_client
        self._client = None
        self._lock = asyncio.Lock()

    async def _get_or_create(self):
        client = self._client
        if client is not None and not _is_closed(client):
            return client
        async with self._lock:
            client = self._client
            if client is None or _is_closed(client):
                client = self._factory()
                self._client = client
            return client

    @asynccontextmanager
    async def session(self):
        """Entrega o cliente compartilhado em um bloco `async with` sem fechá-lo.

        Mantém o formato que `_fetch_title`/`_fetch_year` já usavam; quem fecha
        o pool e as conexões é `aclose()`, no shutdown do agregador.
        """
        yield await self._get_or_create()

    async def aclose(self) -> None:
        client, self._client = self._client, None
        if client is not None and not _is_closed(client):
            await client.aclose()
