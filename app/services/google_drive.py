"""Login Google (OAuth 2.0 com PKCE) para a biblioteca pessoal no Drive.

O que fica guardado é só o token de renovação, cifrado com a mesma chave
Fernet do restante das configurações privadas, e somente com o escopo de
leitura. Senha nunca passa por aqui. Nada disto aparece em URL ou em log:
a URL do manifest carrega apenas o identificador aleatório da configuração.
"""

from __future__ import annotations

import base64
import hashlib
import logging
import re
import secrets
import time
from collections.abc import Callable
from urllib.parse import urlencode

import httpx

from app.models.config import settings
from app.services.cache import cache
from app.services.configuration_store import ConfigurationCorruptError, open_json, seal_json

logger = logging.getLogger(__name__)

SCOPE = "https://www.googleapis.com/auth/drive.readonly"
AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
REVOKE_URL = "https://oauth2.googleapis.com/revoke"
ABOUT_URL = "https://www.googleapis.com/drive/v3/about?fields=user(emailAddress,displayName)"

STATE_PREFIX = "google_oauth_state:v1:"
CONNECTION_PREFIX = "drive_connection:v1:"
STATE_TTL_SECONDS = 600
CONNECTION_TTL_SECONDS = 365 * 24 * 3600
CONNECTION_ID_RE = re.compile(r"^[A-Za-z0-9_-]{32}$")
_STATE_RE = re.compile(r"^[A-Za-z0-9_-]{20,128}$")
_CODE_RE = re.compile(r"^[A-Za-z0-9_./~-]{10,2048}$")
HTTP_TIMEOUT_SECONDS = 10.0
ACCESS_TOKEN_MARGIN_SECONDS = 60


class DriveAuthError(Exception):
    """Falha no login Google. `message` é segura para mostrar ao usuário."""

    def __init__(self, message: str, *, revoked: bool = False) -> None:
        super().__init__(message)
        self.message = message
        self.revoked = revoked  # o Google disse que o token não vale mais


def _pkce_challenge(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


class GoogleDriveAuth:
    def __init__(self, client_factory: Callable[[], httpx.AsyncClient] | None = None) -> None:
        # follow_redirects desligado: os endpoints do Google não redirecionam.
        self._client_factory = client_factory or (
            lambda: httpx.AsyncClient(timeout=HTTP_TIMEOUT_SECONDS, follow_redirects=False)
        )
        self._access_tokens: dict[str, tuple[str, float]] = {}

    # ── configuração ──
    @staticmethod
    def is_configured() -> bool:
        return bool(
            settings.ENABLE_GOOGLE_DRIVE
            and settings.GOOGLE_OAUTH_CLIENT_ID
            and settings.GOOGLE_OAUTH_CLIENT_SECRET
        )

    @staticmethod
    def redirect_uri() -> str:
        return f"{settings.BASE_URL.rstrip('/')}/oauth/google/callback"

    # ── passo 1: URL de autorização ──
    async def begin(self) -> str:
        """Gera `state` e verificador PKCE (uso único, 10 min) e devolve a URL do Google."""
        if not self.is_configured():
            raise DriveAuthError("Login Google não está habilitado neste servidor.")
        state = secrets.token_urlsafe(32)
        verifier = secrets.token_urlsafe(64)
        await cache.set(STATE_PREFIX + state, {"verifier": verifier}, ttl=STATE_TTL_SECONDS)
        query = urlencode(
            {
                "client_id": settings.GOOGLE_OAUTH_CLIENT_ID,
                "redirect_uri": self.redirect_uri(),
                "response_type": "code",
                "scope": SCOPE,
                "access_type": "offline",  # devolve o token de renovação
                "prompt": "consent",  # garante o token de renovação em reconexões
                "include_granted_scopes": "false",
                "state": state,
                "code_challenge": _pkce_challenge(verifier),
                "code_challenge_method": "S256",
            }
        )
        return f"{AUTH_URL}?{query}"

    # ── passo 2: retorno do Google ──
    async def complete(self, state: str, code: str) -> str:
        """Troca o código pelo token de renovação e devolve o ID da conexão."""
        if not self.is_configured():
            raise DriveAuthError("Login Google não está habilitado neste servidor.")
        if not _STATE_RE.fullmatch(state or "") or not _CODE_RE.fullmatch(code or ""):
            raise DriveAuthError("Resposta de login inválida. Tente conectar de novo.")
        key = STATE_PREFIX + state
        record = await cache.get(key)
        # Uso único: apaga antes de qualquer outra coisa, inclusive se a troca falhar.
        await cache.delete(key)
        verifier = record.get("verifier") if isinstance(record, dict) else None
        if not isinstance(verifier, str):
            raise DriveAuthError("O login expirou ou já foi usado. Tente conectar de novo.")

        data = await self._token_request(
            {
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": self.redirect_uri(),
                "code_verifier": verifier,
            }
        )
        refresh = data.get("refresh_token")
        access = data.get("access_token")
        if not isinstance(refresh, str) or not refresh or not isinstance(access, str):
            # Acontece quando o app já tinha sido autorizado e o Google não reemitiu o token.
            raise DriveAuthError(
                "O Google não devolveu a permissão de acesso contínuo. Remova o acesso do "
                "Tupi Stream em myaccount.google.com/permissions e conecte de novo."
            )
        connection_id = secrets.token_urlsafe(24)
        await cache.set(
            CONNECTION_PREFIX + connection_id,
            {"version": 1, "ciphertext": seal_json({"refresh_token": refresh})},
            ttl=CONNECTION_TTL_SECONDS,
        )
        self._remember_access_token(connection_id, data)
        logger.info("[DRIVE] conexão criada (%s…)", connection_id[:4])
        return connection_id

    # ── token de acesso (curta duração) ──
    async def access_token(self, connection_id: str) -> str:
        """Token de acesso válido, renovando com o token de renovação quando preciso."""
        cached = self._access_tokens.get(connection_id)
        if cached and cached[1] > time.monotonic() + ACCESS_TOKEN_MARGIN_SECONDS:
            return cached[0]
        refresh = await self._load_refresh_token(connection_id)
        try:
            data = await self._token_request(
                {"grant_type": "refresh_token", "refresh_token": refresh}
            )
        except DriveAuthError as exc:
            if exc.revoked:
                await self._forget(connection_id)
            raise
        token = self._remember_access_token(connection_id, data)
        if token is None:
            raise DriveAuthError("O Google não devolveu um token de acesso.")
        return token

    def drop_access_token(self, connection_id: str) -> None:
        """Esquece o token de acesso em memória (o Google o recusou antes de expirar)."""
        self._access_tokens.pop(connection_id, None)

    async def status(self, connection_id: str) -> dict:
        """{'connected': bool, 'email': str|None}. Conexão revogada é apagada."""
        if not CONNECTION_ID_RE.fullmatch(connection_id or ""):
            return {"connected": False, "email": None}
        try:
            token = await self.access_token(connection_id)
        except DriveAuthError:
            return {"connected": False, "email": None}
        async with self._client_factory() as client:
            try:
                response = await client.get(
                    ABOUT_URL, headers={"Authorization": f"Bearer {token}"}
                )
            except httpx.HTTPError:
                # Rede instável não prova desconexão: informa conectado sem o e-mail.
                return {"connected": True, "email": None}
        if response.status_code in (401, 403):
            return {"connected": False, "email": None}
        email = None
        if response.status_code == 200:
            try:
                user = response.json().get("user") or {}
                value = user.get("emailAddress")
                email = value if isinstance(value, str) else None
            except ValueError:
                email = None
        return {"connected": True, "email": email}

    async def disconnect(self, connection_id: str) -> None:
        """Revoga o token no Google (melhor esforço) e apaga o registro. Idempotente."""
        if not CONNECTION_ID_RE.fullmatch(connection_id or ""):
            return
        try:
            refresh = await self._load_refresh_token(connection_id)
        except DriveAuthError:
            refresh = None
        if refresh:
            async with self._client_factory() as client:
                try:
                    await client.post(REVOKE_URL, data={"token": refresh})
                except httpx.HTTPError:
                    logger.warning("[DRIVE] não foi possível revogar no Google; registro apagado")
        await self._forget(connection_id)
        logger.info("[DRIVE] conexão removida (%s…)", connection_id[:4])

    # ── internos ──
    async def _load_refresh_token(self, connection_id: str) -> str:
        if not CONNECTION_ID_RE.fullmatch(connection_id or ""):
            raise DriveAuthError("Conexão com o Google inexistente ou expirada.")
        record = await cache.get(CONNECTION_PREFIX + connection_id)
        if not isinstance(record, dict) or not isinstance(record.get("ciphertext"), str):
            raise DriveAuthError("Conexão com o Google inexistente ou expirada.")
        try:
            refresh = open_json(record["ciphertext"]).get("refresh_token")
        except ConfigurationCorruptError as exc:
            raise DriveAuthError("Conexão com o Google inválida. Conecte de novo.") from exc
        if not isinstance(refresh, str) or not refresh:
            raise DriveAuthError("Conexão com o Google inválida. Conecte de novo.")
        return refresh

    async def _forget(self, connection_id: str) -> None:
        self._access_tokens.pop(connection_id, None)
        await cache.delete(CONNECTION_PREFIX + connection_id)

    def _remember_access_token(self, connection_id: str, data: dict) -> str | None:
        token = data.get("access_token")
        if not isinstance(token, str) or not token:
            return None
        expires = data.get("expires_in")
        seconds = expires if isinstance(expires, (int, float)) and expires > 0 else 300
        self._access_tokens[connection_id] = (token, time.monotonic() + float(seconds))
        return token

    async def _token_request(self, fields: dict[str, str]) -> dict:
        body = {
            **fields,
            "client_id": settings.GOOGLE_OAUTH_CLIENT_ID,
            "client_secret": settings.GOOGLE_OAUTH_CLIENT_SECRET,
        }
        async with self._client_factory() as client:
            try:
                response = await client.post(TOKEN_URL, data=body)
            except httpx.HTTPError as exc:
                # Só o tipo do erro: a mensagem do httpx pode citar a URL.
                logger.warning("[DRIVE] falha de rede no endpoint de token: %s", type(exc).__name__)
                raise DriveAuthError("Não foi possível falar com o Google. Tente de novo.") from exc
        try:
            data = response.json()
        except ValueError:
            data = {}
        if response.status_code != 200 or not isinstance(data, dict):
            code = data.get("error") if isinstance(data, dict) else None
            logger.warning("[DRIVE] endpoint de token recusou: HTTP %s %s", response.status_code, code)
            revoked = code == "invalid_grant"
            raise DriveAuthError(
                "A conexão com o Google foi revogada ou expirou. Conecte de novo."
                if revoked
                else "O Google recusou o login. Tente conectar de novo.",
                revoked=revoked,
            )
        return data


google_drive_auth = GoogleDriveAuth()
