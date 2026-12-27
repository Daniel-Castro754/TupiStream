"""URL pública: BASE_URL canônica nos links gerados e fallback pela requisição."""

from unittest.mock import AsyncMock, patch

import pytest
from httpx import ASGITransport, AsyncClient

from app.main import app
from app.models.config import DEFAULT_BASE_URL, settings
from app.public_url import configured_base_url
from app.routes import configurations as configurations_route

CONFIG_ID = "D" * 32


@pytest.fixture(autouse=True)
def _reset_config_rate_limit():
    configurations_route._config_create_limiter.clear()
    yield
    configurations_route._config_create_limiter.clear()


def _client(base_url="http://test"):
    return AsyncClient(transport=ASGITransport(app=app), base_url=base_url)


class TestConfiguredBaseUrl:
    @pytest.mark.parametrize(
        ("value", "expected"),
        [
            (DEFAULT_BASE_URL, None),
            (DEFAULT_BASE_URL + "/", None),
            ("", None),
            ("   ", None),
            ("https://tupi.example", "https://tupi.example"),
            ("https://tupi.example/", "https://tupi.example"),
            ("https://tupi.example/sub/", "https://tupi.example/sub"),
            ("http://192.168.0.10:8001", "http://192.168.0.10:8001"),
            ("tupi.example", None),
            ("ftp://tupi.example", None),
            ("https://usuario:senha@tupi.example", None),
            ("https://tupi.example/?x=1", None),
            ("https://tupi.example/#topo", None),
        ],
    )
    def test_normaliza_e_rejeita_valores_invalidos(self, monkeypatch, value, expected):
        monkeypatch.setattr(settings, "BASE_URL", value)
        assert configured_base_url() == expected


class TestManifestUrl:
    async def test_base_url_configurada_vira_a_url_do_manifest(self, monkeypatch):
        monkeypatch.setattr(settings, "BASE_URL", "https://publico.example/")
        with patch(
            "app.routes.configurations.configuration_store.create",
            AsyncMock(return_value=CONFIG_ID),
        ):
            async with _client() as client:
                response = await client.post(
                    "/api/configurations",
                    json={"rd_token": "token-de-teste", "source_ids": ["yts"]},
                )
        assert response.status_code == 201
        assert response.json()["manifest_url"] == (
            f"https://publico.example/config/{CONFIG_ID}/manifest.json"
        )

    async def test_sem_base_url_configurada_usa_o_host_da_requisicao(self, monkeypatch):
        monkeypatch.setattr(settings, "BASE_URL", DEFAULT_BASE_URL)
        with patch(
            "app.routes.configurations.configuration_store.create",
            AsyncMock(return_value=CONFIG_ID),
        ):
            async with _client("http://127.0.0.1:8000") as client:
                response = await client.post(
                    "/api/configurations",
                    json={"rd_token": "token-de-teste", "source_ids": ["yts"]},
                )
        assert response.status_code == 201
        assert response.json()["manifest_url"] == (
            f"http://127.0.0.1:8000/config/{CONFIG_ID}/manifest.json"
        )


class TestStreamBaseUrl:
    @staticmethod
    async def _capture(path, base_url="http://test"):
        captured: dict = {}

        async def fake_get_streams(**kwargs):
            captured.update(kwargs)
            return []

        with patch("app.routes.stream.aggregator") as mock_agg:
            mock_agg.get_streams = AsyncMock(side_effect=fake_get_streams)
            async with _client(base_url) as client:
                response = await client.get(path)
        assert response.status_code == 200
        return captured

    async def test_stream_usa_base_url_configurada(self, monkeypatch):
        monkeypatch.setattr(settings, "BASE_URL", "https://publico.example")
        captured = await self._capture("/stream/movie/tt1234567.json")
        assert captured["request_base_url"] == "https://publico.example"

    async def test_rota_com_fontes_usa_base_url_configurada(self, monkeypatch):
        monkeypatch.setattr(settings, "BASE_URL", "https://publico.example")
        captured = await self._capture("/sources/yts/stream/movie/tt1234567.json")
        assert captured["request_base_url"] == "https://publico.example"

    async def test_sem_base_url_configurada_deriva_da_requisicao(self, monkeypatch):
        monkeypatch.setattr(settings, "BASE_URL", DEFAULT_BASE_URL)
        captured = await self._capture("/stream/movie/tt1234567.json", "http://127.0.0.1:8000")
        assert captured["request_base_url"] == "http://127.0.0.1:8000"
