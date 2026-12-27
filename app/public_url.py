"""URL pública canônica do addon para os links gerados pelo servidor.

Os links de manifest (`/config/{id}/manifest.json`) e de reprodução
(`/play/{id}`, `/drive/play/{token}`, `/mega/play/{token}`) saem do servidor
prontos para o cliente. Antes eles eram sempre derivados de `request.base_url`,
que depende do cabeçalho Host e do esquema enxergado pelo uvicorn: atrás de um
proxy TLS (Railway, Render, nginx) sem cabeçalhos encaminhados confiáveis isso
vira `http://`, e o Host vem de quem chamou. `BASE_URL`, quando configurada
com algo diferente do padrão local, passa a ser a fonte canônica. Sem ela,
mantém-se o comportamento de derivar da requisição (localhost, IP da TV na
rede local e testes continuam funcionando).
"""

from __future__ import annotations

from urllib.parse import urlsplit

from fastapi import Request

from app.models.config import DEFAULT_BASE_URL, settings


def _clean(value: str | None) -> str:
    return (value or "").strip().rstrip("/")


def configured_base_url() -> str | None:
    """`BASE_URL` válida e diferente do padrão local; None quando não definida."""
    value = _clean(settings.BASE_URL)
    if not value or value == DEFAULT_BASE_URL:
        return None
    try:
        parts = urlsplit(value)
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return None
    if parts.username is not None or parts.password is not None or parts.query or parts.fragment:
        return None
    return value


def public_base_url(request: Request) -> str:
    """Base pública dos links gerados: BASE_URL configurada ou a da requisição."""
    return configured_base_url() or str(request.base_url).rstrip("/")
