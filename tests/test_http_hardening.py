"""Hardening HTTP: Host, CORS explícito, origem em POST e rate limit."""

from unittest.mock import AsyncMock, patch

import pytest
from httpx import ASGITransport, AsyncClient

from app.http_security import cors_origins, host_allowed
from app.main import app
from app.models.config import settings
from app.routes import configurations as configurations_route
from app.services.rate_limit import SlidingWindowLimiter

CONFIG_ID = "B" * 32
DUMMY_TOKEN = "dummy-token-para-teste"


@pytest.fixture(autouse=True)
def _reset_config_rate_limit():
    configurations_route._config_create_limiter.clear()
    yield
    configurations_route._config_create_limiter.clear()


def _client(base_url="http://test", **kwargs):
    return AsyncClient(transport=ASGITransport(app=app), base_url=base_url, **kwargs)


class TestCorsAllowlist:
    def test_lista_explicita_sem_curinga_nem_null(self, monkeypatch):
        monkeypatch.setattr(
            settings,
            "CORS_ALLOW_ORIGINS",
            "https://web.stremio.com/, *, null, https://Example.com:443, "
            "http://localhost:8000, javascript:alert(1), https://site.example/rota",
        )
        assert cors_origins() == [
            "https://web.stremio.com",
            "https://example.com",
            "http://localhost:8000",
        ]

    async def test_origem_permitida_recebe_header(self):
        async with _client() as client:
            response = await client.get("/health", headers={"Origin": "https://web.stremio.com"})
        assert response.status_code == 200
        assert response.headers.get("access-control-allow-origin") == "https://web.stremio.com"

    async def test_origem_desconhecida_nao_recebe_header(self):
        async with _client() as client:
            response = await client.get(
                "/health", headers={"Origin": "https://site-qualquer.example"}
            )
        assert response.status_code == 200
        assert "access-control-allow-origin" not in response.headers

    async def test_preflight_de_origem_desconhecida_e_recusado(self):
        async with _client() as client:
            response = await client.options(
                "/api/configurations",
                headers={
                    "Origin": "https://site-qualquer.example",
                    "Access-Control-Request-Method": "POST",
                    "Access-Control-Request-Headers": "content-type",
                },
            )
        assert response.status_code == 400
        assert "access-control-allow-origin" not in response.headers

    async def test_preflight_do_stremio_web_e_aceito(self):
        async with _client() as client:
            response = await client.options(
                "/api/configurations",
                headers={
                    "Origin": "https://web.stremio.com",
                    "Access-Control-Request-Method": "POST",
                    "Access-Control-Request-Headers": "content-type",
                },
            )
        assert response.status_code == 200
        assert response.headers["access-control-allow-origin"] == "https://web.stremio.com"


class TestHostValidation:
    async def test_host_desconhecido_e_recusado(self):
        async with _client(base_url="https://site-atacante.example") as client:
            response = await client.get("/health")
        assert response.status_code == 400
        assert "Host" in response.json()["detail"]

    @pytest.mark.parametrize(
        "base_url",
        [
            "http://127.0.0.1:8000",
            "http://localhost:8000",
            "http://[::1]:8000",
            "http://testserver",
            "http://test",
        ],
    )
    async def test_loopback_ip_literal_e_hosts_de_teste_sao_aceitos(self, base_url):
        async with _client(base_url=base_url) as client:
            response = await client.get("/health")
        assert response.status_code == 200

    async def test_host_do_base_url_e_aceito(self, monkeypatch):
        monkeypatch.setattr(settings, "BASE_URL", "https://tupi.meudominio.example")
        async with _client(base_url="https://tupi.meudominio.example") as client:
            response = await client.get("/health")
        assert response.status_code == 200

    async def test_allowed_hosts_exato_e_curinga_de_subdominio(self, monkeypatch):
        monkeypatch.setattr(settings, "ALLOWED_HOSTS", "meu-addon.railway.app,*.up.railway.app")
        async with _client(base_url="https://meu-addon.railway.app") as client:
            assert (await client.get("/health")).status_code == 200
        async with _client(base_url="https://app-123.up.railway.app") as client:
            assert (await client.get("/health")).status_code == 200
        async with _client(base_url="https://up.railway.app") as client:
            assert (await client.get("/health")).status_code == 400
        async with _client(base_url="https://outro.example") as client:
            assert (await client.get("/health")).status_code == 400

    async def test_curinga_geral_desliga_a_checagem(self, monkeypatch):
        monkeypatch.setattr(settings, "ALLOWED_HOSTS", "*")
        async with _client(base_url="https://qualquer.example") as client:
            assert (await client.get("/health")).status_code == 200

    def test_host_malformado_e_recusado(self):
        assert host_allowed("") is False
        assert host_allowed("evil.example@127.0.0.1:8000") is False
        assert host_allowed("127.0.0.1:8000/caminho") is False
        assert host_allowed("localhost:8000") is True


class TestPostOriginGuard:
    @staticmethod
    async def _post_config(client, headers=None):
        return await client.post(
            "/api/configurations",
            json={"rd_token": DUMMY_TOKEN, "source_ids": ["yts"]},
            headers=headers or {},
        )

    @pytest.mark.parametrize(
        "headers",
        [
            {"Origin": "https://site-qualquer.example"},
            {"Origin": "http://test:9999"},
            {"Origin": "null"},
            {"Sec-Fetch-Site": "cross-site"},
            {"Sec-Fetch-Site": "same-site", "Origin": "http://test"},
        ],
    )
    async def test_origem_cruzada_e_recusada_sem_chamar_o_store(self, headers):
        with patch(
            "app.routes.configurations.configuration_store.create",
            AsyncMock(return_value=CONFIG_ID),
        ) as create:
            async with _client() as client:
                response = await self._post_config(client, headers)
        assert response.status_code == 403
        create.assert_not_awaited()

    @pytest.mark.parametrize(
        "headers",
        [
            {},
            {"Origin": "http://test"},
            {"Sec-Fetch-Site": "same-origin", "Origin": "http://test"},
            {"Sec-Fetch-Site": "none"},
        ],
    )
    async def test_mesma_origem_ou_cliente_sem_navegador_passa(self, headers):
        with patch(
            "app.routes.configurations.configuration_store.create",
            AsyncMock(return_value=CONFIG_ID),
        ):
            async with _client() as client:
                response = await self._post_config(client, headers)
        assert response.status_code == 201

    @pytest.mark.parametrize(
        ("path", "body"),
        [
            ("/api/addons/check", {"url": "https://addon.example/manifest.json"}),
            (
                "/api/mega/check",
                {"link": "https://mega.nz/folder/aaaaaaaa#AAAAAAAAAAAAAAAAAAAAAA"},
            ),
            ("/api/drive/status", {"connection_id": "C" * 32}),
            ("/api/drive/disconnect", {"connection_id": "C" * 32}),
        ],
    )
    async def test_outras_rotas_post_recusam_origem_cruzada(self, path, body):
        async with _client() as client:
            response = await client.post(
                path, json=body, headers={"Origin": "https://site-qualquer.example"}
            )
        assert response.status_code == 403


class TestConfigurationRateLimit:
    async def test_teto_por_ip_devolve_429_com_retry_after(self, monkeypatch):
        monkeypatch.setattr(settings, "CONFIG_CREATE_LIMIT", 2)
        monkeypatch.setattr(settings, "CONFIG_CREATE_WINDOW_SECONDS", 60)
        with patch(
            "app.routes.configurations.configuration_store.create",
            AsyncMock(return_value=CONFIG_ID),
        ) as create:
            async with _client() as client:
                first = await TestPostOriginGuard._post_config(client)
                second = await TestPostOriginGuard._post_config(client)
                blocked = await TestPostOriginGuard._post_config(client)
        assert [first.status_code, second.status_code, blocked.status_code] == [201, 201, 429]
        assert int(blocked.headers["retry-after"]) >= 1
        assert blocked.headers["cache-control"] == "no-store"
        assert "access-control-allow-origin" not in blocked.headers
        assert create.await_count == 2

    async def test_limite_e_por_ip(self, monkeypatch):
        monkeypatch.setattr(settings, "CONFIG_CREATE_LIMIT", 1)
        monkeypatch.setattr(settings, "CONFIG_CREATE_WINDOW_SECONDS", 60)
        with patch(
            "app.routes.configurations.configuration_store.create",
            AsyncMock(return_value=CONFIG_ID),
        ):
            async with _client() as client:
                first = await TestPostOriginGuard._post_config(client)
                blocked = await TestPostOriginGuard._post_config(client)
            async with AsyncClient(
                transport=ASGITransport(app=app, client=("10.0.0.2", 1234)),
                base_url="http://test",
            ) as outro:
                outro_ip = await TestPostOriginGuard._post_config(outro)
        assert [first.status_code, blocked.status_code, outro_ip.status_code] == [201, 429, 201]


class TestSlidingWindowLimiter:
    def test_permite_ate_o_limite_e_informa_espera(self):
        limiter = SlidingWindowLimiter()
        assert limiter.reserve("ip", limit=2, window_seconds=10, now=100.0) is None
        assert limiter.reserve("ip", limit=2, window_seconds=10, now=101.0) is None
        espera = limiter.reserve("ip", limit=2, window_seconds=10, now=103.0)
        assert espera == pytest.approx(7.0)
        assert limiter.reserve("ip", limit=2, window_seconds=10, now=109.9) is not None
        assert limiter.reserve("ip", limit=2, window_seconds=10, now=110.0) is None
        assert limiter.reserve("outro", limit=2, window_seconds=10, now=110.0) is None

    def test_limite_zero_desliga(self):
        limiter = SlidingWindowLimiter()
        for _ in range(5):
            assert limiter.reserve("ip", limit=0, window_seconds=60, now=1.0) is None

    def test_memoria_limitada_por_chaves(self):
        limiter = SlidingWindowLimiter(max_keys=2)
        limiter.reserve("a", limit=5, window_seconds=60, now=0.0)
        limiter.reserve("b", limit=5, window_seconds=60, now=0.0)
        limiter.reserve("c", limit=5, window_seconds=60, now=1.0)
        assert len(limiter._hits) <= 2
