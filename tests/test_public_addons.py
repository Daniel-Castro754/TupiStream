"""Catálogo curado de addons públicos, integração no agregador e checagem."""

import json
import os
from unittest.mock import AsyncMock, patch

from app.models.config import settings
from app.services import public_addons
from app.services.public_addons import (
    PublicAddon,
    approved_urls,
    enabled_urls,
    load_catalog,
)
from app.services.stream_aggregator import StreamAggregator
from app.services.user_addons import AddonError, parse_addon_url
from app.tools import public_addons_check, source_watch

ENTRY = PublicAddon(
    id="pub",
    name="Publico",
    url="https://pub.example/manifest.json",
    approved=True,
)
PENDING = PublicAddon(
    id="pendente",
    name="Pendente",
    url="https://pendente.example/manifest.json",
    approved=False,
)


class TestCatalogo:
    def test_catalogo_do_repositorio_e_valido(self):
        entries = load_catalog()
        assert entries, "catálogo não deveria estar vazio"
        ids = [entry.id for entry in entries]
        assert len(ids) == len(set(ids))
        for entry in entries:
            parse_addon_url(entry.url)  # levanta se inválido
            assert isinstance(entry.approved, bool)
            assert set(entry.types) <= {"movie", "series"}
        assert "mediafusion" in ids
        aprovados = approved_urls()
        assert len(aprovados) <= public_addons.MAX_PUBLIC_ADDONS
        assert set(aprovados) <= {entry.url for entry in entries if entry.approved}

    def test_parse_rejeita_entrada_invalida_e_aceita_aprovada(self, tmp_path):
        catalogo = tmp_path / "addons.json"
        catalogo.write_text(
            json.dumps(
                {
                    "version": 1,
                    "addons": [
                        {
                            "id": "bom",
                            "name": "Bom",
                            "url": "https://bom.example/manifest.json",
                            "approved": True,
                            "types": ["movie", "anime"],
                        },
                        {"id": "http", "name": "Http", "url": "http://x.example/manifest.json"},
                        {"id": "local", "name": "Local", "url": "https://127.0.0.1/manifest.json"},
                        {"id": "bom", "name": "Dup", "url": "https://dup.example/manifest.json"},
                        {"id": "sem-nome", "url": "https://x.example/manifest.json"},
                        {
                            "id": "string-aprovado",
                            "name": "Str",
                            "url": "https://str.example/manifest.json",
                            "approved": "true",
                        },
                    ],
                }
            ),
            encoding="utf-8",
        )
        entries = load_catalog(catalogo)
        assert [e.id for e in entries] == ["bom", "string-aprovado"]
        assert entries[0].approved is True
        assert entries[0].types == ("movie",)
        assert entries[1].approved is False

        catalogo.write_text(
            json.dumps(
                {
                    "addons": [
                        {"id": "novo", "name": "Novo", "url": "https://novo.example/manifest.json"}
                    ]
                }
            ),
            encoding="utf-8",
        )
        bump = catalogo.stat().st_mtime_ns + 5_000_000_000
        os.utime(catalogo, ns=(bump, bump))
        assert [e.id for e in load_catalog(catalogo)] == ["novo"]

    def test_json_invalido_ou_ausente_vira_lista_vazia(self, tmp_path):
        assert load_catalog(tmp_path / "nao-existe.json") == []
        ruim = tmp_path / "ruim.json"
        ruim.write_text("{nao-json", encoding="utf-8")
        assert load_catalog(ruim) == []

    def test_enabled_urls_respeita_a_flag_global(self, monkeypatch):
        monkeypatch.setattr(settings, "ENABLE_PUBLIC_ADDONS", False)
        assert enabled_urls() == ()
        monkeypatch.setattr(settings, "ENABLE_PUBLIC_ADDONS", True)
        assert enabled_urls() == approved_urls()


class TestAgregadorComAddonsPublicos:
    async def test_combina_addons_do_usuario_com_publicos(self, monkeypatch):
        monkeypatch.setattr(settings, "ENABLE_USER_ADDONS", True)
        capturado: dict = {}

        async def fake_personal(*args, **kwargs):
            capturado["addon_urls"] = args[9]
            return []

        async def fake_core(*args, **kwargs):
            tarefa = kwargs.get("drive_task")
            if tarefa is not None:
                await tarefa
            return []

        with (
            patch("app.services.stream_aggregator._build_scraper_list", return_value=[]),
            patch("app.services.stream_aggregator._build_direct_list", return_value=[]),
        ):
            aggregator = StreamAggregator()
        with (
            patch.object(StreamAggregator, "_personal_streams", side_effect=fake_personal),
            patch.object(StreamAggregator, "_get_streams_core", side_effect=fake_core),
            patch(
                "app.services.stream_aggregator.public_addon_urls",
                return_value=("https://pub.example/manifest.json",),
            ),
        ):
            await aggregator.get_streams(
                "tt1234567",
                "movie",
                "req",
                addon_urls=("https://user.example/manifest.json",),
                request_base_url="https://tupi.example",
            )
        assert capturado["addon_urls"] == (
            "https://user.example/manifest.json",
            "https://pub.example/manifest.json",
        )

    async def test_addons_do_usuario_desligados_saem_e_publicos_ficam(self, monkeypatch):
        monkeypatch.setattr(settings, "ENABLE_USER_ADDONS", False)
        capturado: dict = {}

        async def fake_personal(*args, **kwargs):
            capturado["addon_urls"] = args[9]
            return []

        async def fake_core(*args, **kwargs):
            tarefa = kwargs.get("drive_task")
            if tarefa is not None:
                await tarefa
            return []

        with (
            patch("app.services.stream_aggregator._build_scraper_list", return_value=[]),
            patch("app.services.stream_aggregator._build_direct_list", return_value=[]),
        ):
            aggregator = StreamAggregator()
        with (
            patch.object(StreamAggregator, "_personal_streams", side_effect=fake_personal),
            patch.object(StreamAggregator, "_get_streams_core", side_effect=fake_core),
            patch(
                "app.services.stream_aggregator.public_addon_urls",
                return_value=("https://pub.example/manifest.json",),
            ),
        ):
            await aggregator.get_streams(
                "tt1234567",
                "movie",
                "req",
                addon_urls=("https://user.example/manifest.json",),
                request_base_url="https://tupi.example",
            )
        assert capturado["addon_urls"] == ("https://pub.example/manifest.json",)

    async def test_sem_addons_nao_cria_tarefa_pessoal(self, monkeypatch):
        monkeypatch.setattr(settings, "ENABLE_USER_ADDONS", False)

        async def fake_core(*args, **kwargs):
            assert kwargs.get("drive_task") is None
            return []

        with (
            patch("app.services.stream_aggregator._build_scraper_list", return_value=[]),
            patch("app.services.stream_aggregator._build_direct_list", return_value=[]),
        ):
            aggregator = StreamAggregator()
        with (
            patch.object(StreamAggregator, "_personal_streams", AsyncMock()) as personal,
            patch.object(StreamAggregator, "_get_streams_core", side_effect=fake_core),
            patch("app.services.stream_aggregator.public_addon_urls", return_value=()),
        ):
            await aggregator.get_streams("tt1234567", "movie", "req")
        personal.assert_not_awaited()


class _FakeAddonClient:
    def __init__(self, *, streams=None, manifest_error=None, stream_error=None, data=None):
        self.streams = streams
        self.manifest_error = manifest_error
        self.stream_error = stream_error
        self.data = data

    async def manifest(self, ref):
        if self.manifest_error is not None:
            raise self.manifest_error
        return {"name": "Pub", "types": ["movie"]}

    async def get_json(self, ref, path, timeout):
        if self.stream_error is not None:
            raise self.stream_error
        if self.data is not None:
            return self.data
        return {"streams": list(self.streams or [])}


class TestCheckDeAddonsPublicos:
    async def test_ok_conta_streams_e_limpa_nome(self):
        client = _FakeAddonClient(streams=[{"name": "a"}, {"name": "b"}])
        row = await public_addons_check.check_addon(ENTRY, client=client)
        assert row["id"] == "addon:pub"
        assert row["status"] == "ok"
        assert row["count"] == 2
        assert row["origin"] == "pub.example"
        assert row["name"] == "Pub"
        assert row["error"] is None

    async def test_vazio_e_empty(self):
        row = await public_addons_check.check_addon(ENTRY, client=_FakeAddonClient(streams=[]))
        assert row["status"] == "empty"
        assert row["count"] == 0

    async def test_erro_em_aprovado_vira_error_sem_citar_url(self):
        erro = AddonError("O addon respondeu HTTP 502.", status=502)
        row = await public_addons_check.check_addon(
            ENTRY, client=_FakeAddonClient(manifest_error=erro)
        )
        assert row["status"] == "error"
        assert "502" in row["error"]
        assert ENTRY.url not in row["error"]

    async def test_erro_em_nao_aprovado_vira_pending_e_nao_abre_issue(self):
        erro = AddonError("O addon respondeu HTTP 403.", status=502)
        row = await public_addons_check.check_addon(
            PENDING, client=_FakeAddonClient(stream_error=erro)
        )
        assert row["status"] == "pending"
        assert source_watch.failed_results({"results": [row]}) == []

    async def test_resposta_sem_lista_de_streams_e_erro(self):
        row = await public_addons_check.check_addon(
            ENTRY, client=_FakeAddonClient(data={"nada": True})
        )
        assert row["status"] == "error"
        assert "streams" in row["error"]

    async def test_run_check_junta_resultados(self):
        report = await public_addons_check.run_check(
            [ENTRY, PENDING], client=_FakeAddonClient(streams=[])
        )
        assert report["generated_at"]
        assert [row["status"] for row in report["results"]] == ["empty", "empty"]


class TestRelatoriosCombinados:
    def test_merge_reports_e_failed_count_com_dois_relatorios(self, tmp_path, capsys):
        fontes = {
            "generated_at": "t1",
            "results": [
                {"id": "yts", "status": "ok", "count": 1, "elapsed_ms": 5},
                {
                    "id": "eztv",
                    "status": "timeout",
                    "count": 0,
                    "elapsed_ms": 100,
                    "error": "lento",
                },
            ],
        }
        addons = {
            "generated_at": "t2",
            "results": [
                {"id": "addon:pub", "status": "ok", "count": 3, "elapsed_ms": 7},
                {"id": "addon:pendente", "status": "pending", "count": 0, "elapsed_ms": 7},
            ],
        }
        merged = source_watch.merge_reports([fontes, addons])
        assert merged["generated_at"] == "t1"
        assert [r["id"] for r in merged["results"]] == [
            "yts",
            "eztv",
            "addon:pub",
            "addon:pendente",
        ]
        assert [r["id"] for r in source_watch.failed_results(merged)] == ["eztv"]

        r1 = tmp_path / "f.json"
        r2 = tmp_path / "a.json"
        r1.write_text(json.dumps(fontes), encoding="utf-8")
        r2.write_text(json.dumps(addons), encoding="utf-8")
        assert source_watch.main(["--report", str(r1), "--report", str(r2), "--failed-count"]) == 0
        assert capsys.readouterr().out.strip() == "1"
        markdown = source_watch.render_markdown(merged)
        assert "pendente de aprovação" in markdown
        assert "| addon:pub | ok | 3 |" in markdown

    def test_cli_public_addons_check_grava_json(self, tmp_path, monkeypatch, capsys):
        report = {
            "generated_at": "agora",
            "results": [{"id": "addon:pub", "status": "ok", "count": 1, "elapsed_ms": 3}],
        }
        monkeypatch.setattr(public_addons_check, "run_check", AsyncMock(return_value=report))
        destino = tmp_path / "public-addons.json"
        assert public_addons_check.main(["--json", str(destino)]) == 0
        assert json.loads(destino.read_text(encoding="utf-8"))["results"][0]["status"] == "ok"

    def test_cli_public_addons_check_falha_com_aprovado_quebrado(self, monkeypatch):
        report = {
            "generated_at": "agora",
            "results": [{"id": "addon:pub", "status": "error", "count": 0, "elapsed_ms": 3}],
        }
        monkeypatch.setattr(public_addons_check, "run_check", AsyncMock(return_value=report))
        assert public_addons_check.main([]) == 1
