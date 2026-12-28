"""Design dos cartões em linhas, exemplo do projeto e paridade com o painel."""

import itertools
import json
import shutil
import subprocess

import httpx
import pytest
from fastapi import FastAPI
from pydantic import ValidationError

from app.models.config import settings
from app.models.torrent import TorrentResult
from app.routes import panel
from app.services.formatter import Design, Formatter
from app.services.panel import PanelState, Preferences, display, fields_for

EXAMPLE = json.loads(panel.EXAMPLE.read_text(encoding="utf-8"))
MOVIE = {"title": "Interestelar", "year": 2014}
OLD = {"name": "{addon.name}", "description": "{stream.title}\n{stream.size}"}


def torrent(title="Interestelar 2014 4K HDR Dublado PT-BR", q="4K", seeds=80):
    return TorrentResult.from_index(
        title, "a" * 40, "Índice BR", seeds, quality=q, size_bytes=1024**3
    )


def design(*lines, name="{addon.name}"):
    return Design.model_validate({"version": 1, "name": name, "lines": list(lines)})


def fields(t, meta=MOVIE, kind="p2p", season=None, episode=None):
    return fields_for(t, meta, kind, season, episode)


def test_example_renders_icon_cards():
    p = Preferences(custom=True, formatter=EXAMPLE)
    name, text = display(p, torrent(), MOVIE, "p2p", None, None)
    lines = text.split("\n")
    assert name == "Tupi Stream 4K HDR"
    assert lines[0] == "🎬 Interestelar (2014)"
    assert lines[1] == "🌎 Português (Brasil) · Dublado"
    assert lines[2].startswith("💾 1") and "80 seeders" in lines[2]
    assert lines[3:] == ["📡 Índice BR", "🔥 Muitos seeders"]
    _, episode = display(p, torrent(seeds=2), {"title": "Rick e Morty"}, "p2p", 7, 1)
    assert episode.startswith("🎬 Rick e Morty T07 E01\n")
    assert "Muitos seeders" not in episode


def test_empty_lines_and_loose_separators_disappear():
    d = design(
        {"icon": "👥", "text": "{stream.seedersLabel}"},
        {"icon": "💾", "text": "{stream.seedersLabel} · {stream.size} · {stream.edition}"},
        {"text": "Só debrid", "when": "stream.type::=debrid"},
    )
    t = torrent(seeds=None)
    assert d.format(fields(t))[1] == f"💾 {t.size}"
    assert d.format(fields(t, kind="debrid"))[1].endswith("\nSó debrid")


def test_provider_text_is_never_evaluated_and_stays_on_one_line():
    d = design({"icon": "🎬", "text": "{stream.title}"}, name="{stream.title}")
    raw = "{addon.name}\n<b>A | B</b>"
    assert d.format({"stream.title": raw}) == (
        "{addon.name} <b>A | B</b>",
        "🎬 {addon.name} <b>A | B</b>",
    )


@pytest.mark.parametrize(
    "bad",
    [
        {"version": 2},
        {"css": "x"},
        {"name": " "},
        {"name": "{missing}"},
        {"lines": [{"text": "ok"}] * 13},
        {"lines": [{"text": ""}]},
        {"lines": [{"text": "a\nb"}]},
        {"lines": [{"text": "ok", "html": "x"}]},
        {"lines": [{"text": "ok", "icon": "{addon.name}"}]},
        {"lines": [{"text": "ok", "icon": "x" * 17}]},
        {"lines": [{"text": "ok", "when": "missing"}]},
        {"lines": [{"text": "ok", "when": "{stream.size}"}]},
        {"lines": [{"text": "ok", "when": ""}]},
    ],
)
def test_invalid_designs_rejected(bad):
    with pytest.raises(ValidationError):
        Preferences(custom=True, formatter={**EXAMPLE, **bad})


async def test_api_keeps_both_formats_and_points_to_the_line(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "CACHE_DB_PATH", str(tmp_path / "cache.db"))
    monkeypatch.setattr(settings, "ENABLE_LOCAL_PANEL", True)
    app = FastAPI()
    app.include_router(panel.router)
    host = "http://127.0.0.1:8000"
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 43210)),
        base_url=host,
        headers={"X-TupiStream": "panel-v2", "Origin": host},
    ) as client:
        state = {
            "profiles": {
                "Novo": {"custom": True, "formatter": EXAMPLE},
                "Antigo": {"custom": True, "formatter": OLD},
            }
        }
        assert (await client.post("/panel/state", json=state)).status_code == 200
        assert (await client.get("/panel/state")).json()["display_example"] == EXAMPLE
        bad = {**EXAMPLE, "lines": [{"text": "ok"}, {"text": "{missing}"}]}
        resp = await client.post("/panel/preview", json={"formatter": bad, "rows": [{}]})
        assert resp.status_code == 422
        assert "formatter.linha 2.text" in resp.json()["detail"]
    saved = PanelState.load().profiles
    assert isinstance(saved["Novo"].formatter, Design)
    assert isinstance(saved["Antigo"].formatter, Formatter)
    assert saved["Antigo"].formatter.model_dump() == OLD


def run_panel_js(checks):
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js é necessário para testar o painel.")
    source = (panel.STATIC / "panel.js").read_text(encoding="utf-8")
    start, end = source.index("const BLOCKS = ["), source.index("function designEditor(")
    result = subprocess.run(
        [node], input=source[start:end] + checks, text=True, encoding="utf-8",
        capture_output=True, check=False,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_editor_shortcuts_are_valid_on_the_server():
    data = run_panel_js("console.log(JSON.stringify({ BLOCKS, CONDITIONS, MAX_LINES }));")
    for _, code in data["BLOCKS"]:
        design({"text": code})
    for _, expr in data["CONDITIONS"]:
        design({"text": "ok", "when": expr})
    assert data["MAX_LINES"] == 12


def test_browser_validation_round_trip():
    given = [EXAMPLE, OLD, {"version": 1, "name": "x", "lines": [{"icon": "", "text": "y", "when": None}]}]
    bad = [None, [], {"schema": "tupistream-preview/2"}, {"name": "x"}, {**EXAMPLE, "css": ""},
           {**EXAMPLE, "version": "1"}, {**EXAMPLE, "lines": [{"text": ""}]}]
    out = run_panel_js(
        f"const good = {json.dumps(given)}, bad = {json.dumps(bad)};"
        "const rejects = (m) => { try { validateFormat(m); return false; } catch (e) { return !(e instanceof TypeError); } };"
        "console.log(JSON.stringify({ good: good.map(validateFormat), bad: bad.map(rejects) }));"
    )
    assert out["good"] == [EXAMPLE, OLD, {"version": 1, "name": "x", "lines": [{"text": "y"}]}]
    assert out["bad"] == [True] * len(bad)


def test_exported_manual_controls_match_what_the_app_receives():
    keys = ("compact", "showName", "showSize", "showSeeds", "showSource", "showTech", "showFile")
    options = [dict(zip(keys, v, strict=True)) for v in itertools.product((True, False), repeat=7)]
    models = run_panel_js(f"console.log(JSON.stringify({json.dumps(options)}.map(manualDesign)));")
    cases = [
        (torrent(), MOVIE, "p2p", None, None),
        (torrent(seeds=None), {"title": "Interestelar"}, "debrid", None, None),
        (torrent("Rick.and.Morty.S07E01.1080p.WEB-DL", "1080p", 1), {"title": "Rick e Morty"}, "p2p", 7, 1),
    ]
    for option, model in zip(options, models, strict=True):
        manual = Preferences(**option)
        custom = Preferences(custom=True, formatter=model)
        for case in cases:
            assert display(custom, *case) == display(manual, *case), option
