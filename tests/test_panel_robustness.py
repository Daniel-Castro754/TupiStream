"""Robustez do painel local e das settings.

- PanelState.load nunca derruba a requisição por arquivo ausente, ilegível ou
  corrompido; o arquivo inválido é afastado e o estado vazio assume.
- Leitura em cache por (caminho, mtime, tamanho) evita reler o JSON a cada
  /stream com o painel local ativo.
- Settings ignora variável desconhecida no .env em vez de impedir o boot.
"""

import logging
import os
from pathlib import Path

import pytest
from pydantic import ValidationError
from starlette.requests import Request

from app.models.config import Settings, settings
from app.routes import panel as panel_routes
from app.services.panel import PanelState, Preferences


def _profiles_path(tmp_path: Path) -> Path:
    return tmp_path / "playback-profiles.json"


@pytest.fixture
def panel_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "CACHE_DB_PATH", str(tmp_path / "cache.db"))
    return tmp_path


class TestPanelStateLoad:
    def test_arquivo_ausente_devolve_estado_vazio(self, panel_dir):
        assert PanelState.load() == PanelState()

    def test_arquivo_corrompido_nao_levanta_e_e_afastado(self, panel_dir, caplog):
        path = _profiles_path(panel_dir)
        path.write_bytes(b"{isto-nao-e-json")
        with caplog.at_level(logging.WARNING, logger="app.services.panel"):
            state = PanelState.load()
        assert state == PanelState()
        assert not path.exists()
        backup = path.with_name(path.name + ".corrupt")
        assert backup.read_bytes() == b"{isto-nao-e-json"
        assert "inválido" in caplog.text

    def test_json_valido_com_estrutura_invalida_tambem_e_afastado(self, panel_dir):
        path = _profiles_path(panel_dir)
        path.write_text('{"profiles": {"PC": {"limit": 999}}}', encoding="utf-8")
        assert PanelState.load() == PanelState()
        assert not path.exists()
        assert path.with_name(path.name + ".corrupt").exists()

    def test_arquivo_ilegivel_como_diretorio_devolve_estado_vazio(self, panel_dir):
        path = _profiles_path(panel_dir)
        path.mkdir()
        assert PanelState.load() == PanelState()

    def test_save_e_load_fazem_roundtrip(self, panel_dir):
        state = PanelState(profiles={"PC": Preferences(limit=2)}, pc="PC")
        state.save()
        loaded = PanelState.load()
        assert loaded.pc == "PC"
        assert loaded.profiles["PC"].limit == 2

    def test_load_usa_cache_quando_arquivo_nao_muda(self, panel_dir, monkeypatch):
        PanelState(profiles={"PC": Preferences(limit=2)}, pc="PC").save()
        first = PanelState.load()
        assert first.pc == "PC"

        def falha_se_ler(*_args, **_kwargs):
            raise AssertionError("não deveria reler o arquivo com o cache válido")

        monkeypatch.setattr(Path, "read_bytes", falha_se_ler)
        second = PanelState.load()
        assert second.pc == "PC"
        # O objeto devolvido é uma cópia: mutar não contamina o cache.
        first.profiles.clear()
        assert "PC" in PanelState.load().profiles

    def test_load_rele_quando_arquivo_muda(self, panel_dir):
        path = _profiles_path(panel_dir)
        PanelState(profiles={"PC": Preferences(limit=2)}, pc="PC").save()
        assert PanelState.load().pc == "PC"

        novo = PanelState(profiles={"TV": Preferences(limit=1)}, tv="TV")
        path.write_bytes(novo.model_dump_json().encode())
        bump = path.stat().st_mtime_ns + 5_000_000_000
        os.utime(path, ns=(bump, bump))

        lido = PanelState.load()
        assert lido.tv == "TV"
        assert lido.profiles["TV"].limit == 1

    def test_painel_local_nao_quebra_com_arquivo_corrompido(self, panel_dir, monkeypatch):
        monkeypatch.setattr(settings, "ENABLE_LOCAL_PANEL", True)
        _profiles_path(panel_dir).write_bytes(b"corrompido")
        request = Request(
            {
                "type": "http",
                "client": ("127.0.0.1", 1),
                "server": ("127.0.0.1", 8000),
                "headers": [],
                "path": "/",
            }
        )
        assert panel_routes.selected_profile(request) is None


class TestSettingsExtra:
    def test_variavel_desconhecida_no_dotenv_nao_derruba(self, tmp_path, monkeypatch):
        monkeypatch.delenv("PORT", raising=False)
        monkeypatch.delenv("BASE_URL", raising=False)
        env_file = tmp_path / ".env"
        env_file.write_text(
            "PORT=8123\nVARIAVEL_EXTRA=1\nBASE_URL=https://exemplo.example\n",
            encoding="utf-8",
        )
        loaded = Settings(_env_file=str(env_file))
        assert loaded.PORT == 8123
        assert loaded.BASE_URL == "https://exemplo.example"

    def test_variavel_desconhecida_no_ambiente_nao_derruba(self, monkeypatch):
        monkeypatch.setenv("VARIAVEL_EXTRA_DO_AMBIENTE", "1")
        assert Settings(_env_file=None).PORT == 8000

    def test_valor_invalido_de_variavel_conhecida_continua_falhando(self, tmp_path):
        env_file = tmp_path / ".env"
        env_file.write_text("PORT=nao-e-numero\n", encoding="utf-8")
        with pytest.raises(ValidationError):
            Settings(_env_file=str(env_file))
