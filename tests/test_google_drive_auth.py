"""Login Google (OAuth + PKCE) e cofre do token de renovação — etapa 1 da biblioteca no Drive."""

import json
import logging
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from cryptography.fernet import Fernet
from httpx import ASGITransport, AsyncClient

from app.main import app
from app.models.config import settings
from app.services import google_drive
from app.services.cache import SQLiteCacheBackend
from app.services.configuration_store import ConfigurationStore, PrivateConfiguration
from app.services.google_drive import (
    CONNECTION_PREFIX,
    STATE_PREFIX,
    DriveAuthError,
    GoogleDriveAuth,
    _pkce_challenge,
)

REFRESH = "1//refresh-token-muito-secreto"
ACCESS = "ya29.access-token-secreto"
CODE = "4/0AX4XfWh-codigo-de-autorizacao"
CLIENT_SECRET = "segredo-do-cliente"


class FakeGoogle:
    """Responde os endpoints do Google e guarda o que foi enviado."""

    def __init__(self) -> None:
        self.token_status = 200
        self.token_body: dict = {
            "access_token": ACCESS,
            "refresh_token": REFRESH,
            "expires_in": 3599,
        }
        self.about_status = 200
        self.requests: list[httpx.Request] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        url = str(request.url)
        if url.startswith(google_drive.TOKEN_URL):
            return httpx.Response(self.token_status, json=self.token_body)
        if url.startswith(google_drive.REVOKE_URL):
            return httpx.Response(200)
        if url.startswith("https://www.googleapis.com/drive/v3/about"):
            return httpx.Response(
                self.about_status, json={"user": {"emailAddress": "pessoa@example.com"}}
            )
        return httpx.Response(404)

    def sent(self, prefix: str) -> list[httpx.Request]:
        return [r for r in self.requests if str(r.url).startswith(prefix)]


@pytest.fixture
async def env(tmp_path, monkeypatch):
    backend = SQLiteCacheBackend(str(tmp_path / "cache.db"))
    await backend.init()
    fake = FakeGoogle()
    auth = GoogleDriveAuth(
        client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(fake.handler))
    )
    store = ConfigurationStore()
    monkeypatch.setattr(settings, "CONFIG_ENCRYPTION_KEY", Fernet.generate_key().decode())
    monkeypatch.setattr(settings, "ENABLE_GOOGLE_DRIVE", True)
    monkeypatch.setattr(settings, "GOOGLE_OAUTH_CLIENT_ID", "cliente.apps.googleusercontent.com")
    monkeypatch.setattr(settings, "GOOGLE_OAUTH_CLIENT_SECRET", CLIENT_SECRET)
    monkeypatch.setattr(settings, "BASE_URL", "https://tupi.example")
    monkeypatch.setattr("app.services.google_drive.cache", backend)
    monkeypatch.setattr("app.services.configuration_store.cache", backend)
    monkeypatch.setattr("app.routes.drive_auth.google_drive_auth", auth)
    monkeypatch.setattr("app.routes.configurations.google_drive_auth", auth)
    monkeypatch.setattr("app.routes.configure.google_drive_auth", auth)
    monkeypatch.setattr("app.routes.configurations.configuration_store", store)
    try:
        yield auth, fake, backend, store
    finally:
        await backend.close()


def _client() -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


async def _start(auth: GoogleDriveAuth) -> tuple[str, dict]:
    url = await auth.begin()
    query = {k: v[0] for k, v in parse_qs(urlparse(url).query).items()}
    return query["state"], query


async def _connect(auth: GoogleDriveAuth) -> str:
    state, _ = await _start(auth)
    return await auth.complete(state, CODE)


class TestInicioDoLogin:
    @pytest.mark.asyncio
    async def test_url_usa_pkce_s256_escopo_leitura_e_acesso_offline(self, env):
        auth, _, backend, _ = env
        state, query = await _start(auth)

        assert query["scope"] == google_drive.SCOPE
        assert query["scope"].endswith("drive.readonly")
        assert query["code_challenge_method"] == "S256"
        assert query["access_type"] == "offline"
        assert query["redirect_uri"] == "https://tupi.example/oauth/google/callback"
        stored = await backend.get(STATE_PREFIX + state)
        assert query["code_challenge"] == _pkce_challenge(stored["verifier"])
        assert CLIENT_SECRET not in json.dumps(query)

    @pytest.mark.asyncio
    async def test_rota_start_redireciona_para_o_google(self, env):
        async with _client() as client:
            response = await client.get("/oauth/google/start", follow_redirects=False)

        assert response.status_code == 302
        assert response.headers["location"].startswith(google_drive.AUTH_URL)
        assert response.headers["cache-control"] == "no-store"

    @pytest.mark.asyncio
    async def test_sem_configuracao_start_devolve_503(self, env, monkeypatch):
        monkeypatch.setattr(settings, "GOOGLE_OAUTH_CLIENT_SECRET", "")
        async with _client() as client:
            response = await client.get("/oauth/google/start", follow_redirects=False)

        assert response.status_code == 503


class TestRetornoDoGoogle:
    @pytest.mark.asyncio
    async def test_troca_codigo_grava_cifrado_e_redireciona_com_fragmento(self, env):
        auth, fake, backend, _ = env
        state, _ = await _start(auth)
        verifier = (await backend.get(STATE_PREFIX + state))["verifier"]

        async with _client() as client:
            response = await client.get(
                "/oauth/google/callback",
                params={"code": CODE, "state": state},
                follow_redirects=False,
            )

        assert response.status_code == 302
        location = response.headers["location"]
        assert location.startswith("/configure#drive=")
        connection_id = location.split("=", 1)[1]
        assert len(connection_id) == 32
        assert response.headers["cache-control"] == "no-store"
        assert response.headers["referrer-policy"] == "no-referrer"
        # O PKCE vai na troca, e o segredo do cliente só no corpo POST.
        sent = fake.sent(google_drive.TOKEN_URL)[0]
        body = parse_qs(sent.content.decode())
        assert body["code_verifier"] == [verifier]
        assert body["grant_type"] == ["authorization_code"]
        # Registro cifrado em repouso.
        raw = await backend.get(CONNECTION_PREFIX + connection_id)
        assert REFRESH not in json.dumps(raw)
        assert ACCESS not in json.dumps(raw)

    @pytest.mark.asyncio
    async def test_state_e_de_uso_unico(self, env):
        auth, _, _, _ = env
        state, _ = await _start(auth)
        await auth.complete(state, CODE)

        with pytest.raises(DriveAuthError):
            await auth.complete(state, CODE)

    @pytest.mark.asyncio
    async def test_state_desconhecido_devolve_400(self, env):
        async with _client() as client:
            response = await client.get(
                "/oauth/google/callback",
                params={"code": CODE, "state": "x" * 43},
                follow_redirects=False,
            )

        assert response.status_code == 400
        assert "expirou" in response.text

    @pytest.mark.asyncio
    async def test_state_e_apagado_mesmo_quando_a_troca_falha(self, env):
        auth, fake, backend, _ = env
        fake.token_status = 400
        fake.token_body = {"error": "invalid_grant"}
        state, _ = await _start(auth)

        with pytest.raises(DriveAuthError):
            await auth.complete(state, CODE)

        assert await backend.get(STATE_PREFIX + state) is None

    @pytest.mark.asyncio
    async def test_usuario_negou_mostra_pagina_amigavel(self, env):
        async with _client() as client:
            response = await client.get(
                "/oauth/google/callback", params={"error": "access_denied"}
            )

        assert response.status_code == 400
        assert "não autorizou" in response.text

    @pytest.mark.asyncio
    async def test_texto_de_erro_do_google_nao_e_refletido(self, env):
        async with _client() as client:
            response = await client.get(
                "/oauth/google/callback", params={"error": "<script>alert(1)</script>"}
            )

        assert "<script>alert(1)" not in response.text

    @pytest.mark.asyncio
    async def test_sem_refresh_token_explica_como_reconectar(self, env):
        auth, fake, _, _ = env
        fake.token_body = {"access_token": ACCESS, "expires_in": 3599}
        state, _ = await _start(auth)

        with pytest.raises(DriveAuthError, match="permissions"):
            await auth.complete(state, CODE)

    @pytest.mark.asyncio
    async def test_falha_do_google_nao_vaza_detalhes(self, env):
        auth, fake, _, _ = env
        fake.token_status = 500
        fake.token_body = {"error": "interno", "detail": CLIENT_SECRET}
        state, _ = await _start(auth)
        async with _client() as client:
            response = await client.get(
                "/oauth/google/callback", params={"code": CODE, "state": state}
            )

        assert response.status_code == 400
        assert CLIENT_SECRET not in response.text
        assert CODE not in response.text


class TestStatusEDesconexao:
    @pytest.mark.asyncio
    async def test_status_conectado_traz_o_email(self, env):
        auth, _, _, _ = env
        connection_id = await _connect(auth)

        async with _client() as client:
            response = await client.post(
                "/api/drive/status", json={"connection_id": connection_id}
            )

        assert response.json() == {"connected": True, "email": "pessoa@example.com"}
        assert response.headers["cache-control"] == "no-store"

    @pytest.mark.asyncio
    async def test_invalid_grant_desconecta_e_apaga_o_registro(self, env):
        auth, fake, backend, _ = env
        connection_id = await _connect(auth)
        auth._access_tokens.clear()  # força renovar com o token de renovação
        fake.token_status = 400
        fake.token_body = {"error": "invalid_grant"}

        assert await auth.status(connection_id) == {"connected": False, "email": None}
        assert await backend.get(CONNECTION_PREFIX + connection_id) is None

    @pytest.mark.asyncio
    async def test_renova_o_token_de_acesso_expirado(self, env):
        auth, fake, _, _ = env
        connection_id = await _connect(auth)
        auth._access_tokens.clear()
        fake.token_body = {"access_token": "ya29.novo", "expires_in": 3599}

        assert await auth.access_token(connection_id) == "ya29.novo"
        refresh_call = fake.sent(google_drive.TOKEN_URL)[-1]
        assert parse_qs(refresh_call.content.decode())["refresh_token"] == [REFRESH]

    @pytest.mark.asyncio
    async def test_id_invalido_nao_conecta(self, env):
        auth, _, _, _ = env

        assert await auth.status("curto") == {"connected": False, "email": None}
        async with _client() as client:
            response = await client.post("/api/drive/status", json={"connection_id": "curto"})
        assert response.status_code == 422

    @pytest.mark.asyncio
    async def test_desconectar_revoga_apaga_e_e_idempotente(self, env):
        auth, fake, backend, _ = env
        connection_id = await _connect(auth)

        async with _client() as client:
            first = await client.post(
                "/api/drive/disconnect", json={"connection_id": connection_id}
            )
            second = await client.post(
                "/api/drive/disconnect", json={"connection_id": connection_id}
            )

        assert first.status_code == second.status_code == 200
        revokes = fake.sent(google_drive.REVOKE_URL)
        assert len(revokes) == 1
        assert parse_qs(revokes[0].content.decode())["token"] == [REFRESH]
        assert await backend.get(CONNECTION_PREFIX + connection_id) is None
        assert await auth.status(connection_id) == {"connected": False, "email": None}


class TestConfiguracaoComDrive:
    @pytest.mark.asyncio
    async def test_cria_configuracao_so_com_drive(self, env):
        auth, _, _, store = env
        connection_id = await _connect(auth)

        async with _client() as client:
            response = await client.post(
                "/api/configurations",
                json={"drive_connection_id": connection_id, "source_ids": ["yts"]},
            )

        assert response.status_code == 201
        config_id = response.json()["manifest_url"].split("/")[-2]
        loaded = await store.get(config_id)
        assert loaded.drive_connection_id == connection_id
        assert loaded.rd_token == ""

    @pytest.mark.asyncio
    async def test_sem_token_e_sem_drive_continua_invalido(self, env):
        async with _client() as client:
            response = await client.post("/api/configurations", json={"source_ids": ["yts"]})

        assert response.status_code == 422

    @pytest.mark.asyncio
    async def test_drive_inexistente_e_recusado(self, env):
        async with _client() as client:
            response = await client.post(
                "/api/configurations",
                json={"drive_connection_id": "A" * 32, "source_ids": ["yts"]},
            )

        assert response.status_code == 422
        assert "Conecte de novo" in response.json()["detail"]

    @pytest.mark.asyncio
    async def test_id_do_drive_com_formato_invalido_e_recusado(self, env):
        async with _client() as client:
            response = await client.post(
                "/api/configurations",
                json={"rd_token": "t", "drive_connection_id": "../x", "source_ids": ["yts"]},
            )

        assert response.status_code == 422

    @pytest.mark.asyncio
    async def test_configuracao_antiga_sem_drive_continua_valida(self, env):
        _, _, _, store = env
        config_id = await store.create(rd_token="tok", include_p2p=False, source_ids=("yts",))

        assert await store.get(config_id) == PrivateConfiguration("tok", False, ("yts",))


class TestSegredosForaDoLog:
    @pytest.mark.asyncio
    async def test_log_nao_contem_tokens_nem_codigo(self, env, caplog):
        auth, fake, _, _ = env
        caplog.set_level(logging.DEBUG)
        connection_id = await _connect(auth)
        await auth.status(connection_id)
        auth._access_tokens.clear()
        fake.token_status = 400
        fake.token_body = {"error": "invalid_grant"}
        await auth.status(connection_id)
        await auth.disconnect(connection_id)

        # Tokens, código e segredo do cliente não aparecem em nenhum log.
        for secret in (REFRESH, ACCESS, CODE, CLIENT_SECRET):
            assert secret not in caplog.text
        # O ID da conexão também não aparece nos logs do próprio serviço
        # (a chave de cache pode aparecer em DEBUG do backend, como nas demais configs).
        own = "\n".join(r.getMessage() for r in caplog.records if r.name.endswith("google_drive"))
        assert own and connection_id not in own


class TestCartaoNaPaginaDeConfiguracao:
    @pytest.mark.asyncio
    async def test_cartao_aparece_quando_configurado(self, env):
        async with _client() as client:
            response = await client.get("/configure")

        assert 'id="drive-card"' in response.text
        assert "/oauth/google/start" in response.text
        assert "__DRIVE_SECTION__" not in response.text

    @pytest.mark.asyncio
    async def test_cartao_fica_oculto_sem_configuracao(self, env, monkeypatch):
        monkeypatch.setattr(settings, "ENABLE_GOOGLE_DRIVE", False)
        async with _client() as client:
            response = await client.get("/configure")

        assert 'id="drive-card"' not in response.text
        assert "__DRIVE_SECTION__" not in response.text
