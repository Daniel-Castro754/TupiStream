"""Proteções HTTP de borda: validação de Host, CORS explícito e origem de POSTs.

Três ameaças concretas motivam este módulo:

1. DNS rebinding: uma página em domínio do atacante que resolve para 127.0.0.1
   chega ao servidor local com Host/Origin do domínio dele. Validar o Host
   contra uma lista explícita (loopback, IP literal, BASE_URL e ALLOWED_HOSTS)
   corta esse caminho.
2. CSRF nas rotas POST: /api/* são chamadas pela própria página /configure.
   O navegador manda Origin e Sec-Fetch-Site; exigimos que apontem para a mesma
   origem do Host. Ferramentas sem navegador (curl, apps nativos, testes) não
   mandam esses cabeçalhos e continuam passando.
3. CORS: o Stremio Web precisa ler as respostas do addon, mas o curinga "*"
   deixava qualquer site chamar as rotas POST do servidor local. A lista agora
   é explícita (CORS_ALLOW_ORIGINS) e nunca aceita "*".
"""

from __future__ import annotations

import ipaddress
from urllib.parse import urlsplit

from fastapi import HTTPException, Request
from starlette.responses import JSONResponse

from app.models.config import settings

# Loopback e nomes usados pela suíte de testes (TestClient/ASGITransport).
ALWAYS_ALLOWED_HOSTNAMES = frozenset({"localhost", "testserver", "test"})
_DEFAULT_PORTS = {"http": 80, "https": 443}


def _split_csv(value: str | None) -> list[str]:
    return [part.strip() for part in (value or "").split(",") if part.strip()]


def _host_from_header(header: str) -> tuple[str, int | None]:
    """(hostname, porta explícita) de um cabeçalho Host; ("", None) se inválido."""
    value = (header or "").strip()
    # Host não carrega userinfo, path, query nem espaços. "@" e "/" são
    # recusados antes do parse para "host@evil" não passar por engano.
    if not value or any(char in value for char in "/\\@? \t"):
        return "", None
    try:
        parts = urlsplit(f"//{value}")
        hostname = (parts.hostname or "").lower().rstrip(".")
        port = parts.port
    except ValueError:
        return "", None
    if not hostname:
        return "", None
    if port in (80, 443):
        port = None
    return hostname, port


def _origin_parts(origin: str) -> tuple[str, int | None] | None:
    """(hostname, porta efetiva) de uma origem http(s); None se inválida.

    A porta padrão do esquema vira None para que "https://site" e
    "https://site:443" comparem iguais, como o navegador normaliza.
    """
    value = (origin or "").strip()
    if (
        not value
        or value.lower() == "null"
        or any(char.isspace() for char in value)
        or "," in value
    ):
        return None
    try:
        parts = urlsplit(value)
        port = parts.port
    except ValueError:
        return None
    if parts.scheme not in _DEFAULT_PORTS or not parts.hostname:
        return None
    if parts.username is not None or parts.password is not None:
        return None
    if parts.path not in ("", "/") or parts.query or parts.fragment:
        return None
    hostname = parts.hostname.lower().rstrip(".")
    effective_port = port if port is not None else _DEFAULT_PORTS[parts.scheme]
    if effective_port == _DEFAULT_PORTS[parts.scheme]:
        effective_port = None
    return hostname, effective_port


def cors_origins() -> list[str]:
    """Origens permitidas no CORS: lista explícita, sem curinga nem "null"."""
    origins: list[str] = []
    for item in _split_csv(getattr(settings, "CORS_ALLOW_ORIGINS", "")):
        parsed = _origin_parts(item)
        if parsed is None:
            continue
        hostname, port = parsed
        scheme = urlsplit(item).scheme.lower()
        host_for_url = f"[{hostname}]" if ":" in hostname else hostname
        origin = f"{scheme}://{host_for_url}" + (f":{port}" if port else "")
        if origin not in origins:
            origins.append(origin)
    return origins


def _is_ip_literal(hostname: str) -> bool:
    try:
        ipaddress.ip_address(hostname)
    except ValueError:
        return False
    return True


def _allowed_host_patterns() -> set[str]:
    patterns = {pattern.lower().rstrip(".") for pattern in _split_csv(settings.ALLOWED_HOSTS)}
    try:
        base_host = (urlsplit(settings.BASE_URL or "").hostname or "").lower().rstrip(".")
    except ValueError:
        base_host = ""
    if base_host:
        patterns.add(base_host)
    return patterns


def host_allowed(header_value: str) -> bool:
    """True quando o cabeçalho Host pode ser atendido por esta instância."""
    hostname, _port = _host_from_header(header_value)
    if not hostname:
        return False
    patterns = _allowed_host_patterns()
    if "*" in patterns:
        return True
    if hostname in ALWAYS_ALLOWED_HOSTNAMES or _is_ip_literal(hostname):
        return True
    for pattern in patterns:
        if not pattern:
            continue
        if pattern.startswith("*."):
            suffix = pattern[1:]  # ".dominio"
            if hostname.endswith(suffix) and hostname != pattern[2:]:
                return True
            continue
        pattern_host, _pattern_port = _host_from_header(pattern)
        if pattern_host and hostname == pattern_host:
            return True
    return False


class HostValidationMiddleware:
    """Recusa Host fora de loopback, IP literal, BASE_URL e ALLOWED_HOSTS."""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        host_value = ""
        for name, value in scope.get("headers") or ():
            if name == b"host":
                host_value = value.decode("latin-1")
                break
        if host_allowed(host_value):
            await self.app(scope, receive, send)
            return
        response = JSONResponse(
            {"detail": "Host não permitido. Defina BASE_URL ou ALLOWED_HOSTS."},
            status_code=400,
            headers={"Cache-Control": "no-store"},
        )
        await response(scope, receive, send)


def require_same_origin(request: Request) -> None:
    """Bloqueia POST de navegador vindo de outra origem (rotas /api/* sem cookie).

    Sem cookies, o risco não é roubar sessão: é um site qualquer disparar
    operações no servidor da vítima (criar configurações, pedir verificações).
    O navegador manda Origin e Sec-Fetch-Site em POST de fetch; exigimos que
    apontem para a mesma origem do Host.
    """
    site = (request.headers.get("sec-fetch-site") or "").strip().lower()
    if site and site not in ("same-origin", "none"):
        raise HTTPException(status_code=403, detail="Origem não permitida.")
    origin = request.headers.get("origin")
    if origin is None:
        return
    origin_parts = _origin_parts(origin)
    host_parts = _host_from_header(request.headers.get("host") or "")
    if origin_parts is None or not host_parts[0] or origin_parts != host_parts:
        raise HTTPException(status_code=403, detail="Origem não permitida.")
