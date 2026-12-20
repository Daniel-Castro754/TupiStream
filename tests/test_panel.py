"""Regressions for the local panel, JSON display and per-device preferences."""

import time
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import FastAPI
from pydantic import ValidationError
from starlette.requests import Request

from app.models.config import settings
from app.models.torrent import StreamResult, TorrentResult
from app.routes import configure, panel
from app.services.formatter import Formatter
from app.services.panel import (
    IDS,
    PanelState,
    Preferences,
    accepts,
    accepts_link,
    display,
    rank_torrents,
)
from app.services.stream_aggregator import StreamAggregator, cache

MODEL = {
    "name": '{stream.type::=p2p::and::stream.seeders::>0["P2P {stream.seeders}"||"Sem dados"]}',
    "description": (
        "{stream.title::title} {stream.seasonEpisode::join(' ')}\n"
        "{stream.languages::in('pt-br')[\"{stream.languages::join('/')::replace('pt-br','BR')}\"||\"\"]}\n"
        "{addon.name}"
    ),
}


def torrent(title="Teste Dublado PT-BR", q="1080p", seeds=8, key="a"):
    return TorrentResult.from_index(title, key * 40, "BeTor", seeds, quality=q, size_bytes=1024**3)


def test_formatter_round_trip_and_conditional_lines():
    fmt = Formatter.model_validate(MODEL)
    assert Formatter.model_validate_json(fmt.model_dump_json()).model_dump() == MODEL
    p = Preferences(custom=True, formatter=fmt)
    item = torrent()
    assert display(p, item, {"title": "teste"}, "p2p", 7, 1) == (
        "P2P 8",
        "Teste T07 E01\nBR\nTupi Stream",
    )
    assert fmt.format({"stream.title": "{addon.name}", "addon.name": "Tupi Stream"}) == (
        "Sem dados",
        "{Addon.Name}\nTupi Stream",
    )


@pytest.mark.parametrize(
    "name", ["{missing}", "{stream.title::eval}", "{stream.seeders", " ", "x" * 8193]
)
def test_invalid_formatters_rejected(name):
    with pytest.raises(ValidationError):
        Formatter(name=name, description="ok")


@pytest.mark.parametrize(
    "bad",
    [
        {"custom": True},
        {"priority": ["seed"] * 5},
        {"limit": 31},
        {"source": [0]},
        {"res": ["720p"]},
        {"unknown": "false"},
    ],
)
def test_invalid_preferences_rejected(bad):
    with pytest.raises(ValidationError):
        Preferences(**bad)


def test_strict_dubbed_audio_and_video_rules():
    p = Preferences(audio="dub", res=["1080p"], maxSize=2, minSeeds=2, unknown=False)
    assert accepts(p, torrent())
    assert not accepts(p, torrent("Teste Dublado"))
    assert not accepts(p, torrent("Teste Dual PT-BR EN"))
    assert not accepts(p, torrent(q="720p"))
    assert not accepts(p, torrent(seeds=None))
    assert not accepts(p, torrent(seeds=1))
    assert not accepts(p, torrent().model_copy(update={"size": "2.5 GB"}))
    assert accepts_link(p, StreamResult(name="1080p", title="Teste Dublado PT-BR 900 MB"))
    assert not accepts_link(p, StreamResult(name="1080p", title="Teste Dublado 900 MB"))


def test_sort_order():
    items = [torrent(seeds=4), torrent(q="720p", seeds=40, key="b")]
    assert rank_torrents(Preferences(), items, "") == items
    by_seed = Preferences(priority=["seed", "q", "audio", "src", "size"])
    assert rank_torrents(by_seed, items, "") == items[::-1]


async def test_filter_before_limit_and_backup(monkeypatch):
    monkeypatch.setattr(settings, "ENABLE_PUBLIC_DRIVE", False)
    monkeypatch.setattr(cache, "get", AsyncMock(return_value={"title": "Exemplo"}))
    aggregator = StreamAggregator()
    cached = AsyncMock(side_effect=[[torrent(q="720p")], [torrent(key="b")]])
    monkeypatch.setattr(aggregator, "_get_cached_torrents", cached)
    source = [2] * len(IDS)
    source[IDS.index("indexbr")] = 0
    source[IDS.index("yts")] = 1
    p = Preferences(source=source, backup=1, limit=1, res=["1080p"])
    results = await aggregator._get_streams_core(
        "tt1234567", "movie", "test", t_start=time.monotonic(), preferences=p
    )
    assert [s.infoHash for s in results] == ["b" * 40]
    assert "Exemplo" in results[0].title
    assert "sources=indexbr:panel-raw" in cached.await_args_list[0].args[0]
    assert "sources=yts:panel-raw" in cached.await_args_list[1].args[0]


async def test_local_api_and_independent_targets(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "CACHE_DB_PATH", str(tmp_path / "cache.db"))
    monkeypatch.setattr(settings, "ENABLE_LOCAL_PANEL", True)
    monkeypatch.setattr(settings, "PANEL_TV_PORT", 8001)
    app = FastAPI()
    app.include_router(configure.router)
    app.include_router(panel.router)
    host = "http://127.0.0.1:8000"
    transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 43210))
    headers = {"X-TupiStream": "panel-v2", "Origin": host}
    state = {
        "profiles": {"PC": {}, "TV": {"limit": 2, "custom": True, "formatter": MODEL}},
        "pc": "PC",
        "tv": "TV",
    }
    async with httpx.AsyncClient(transport=transport, base_url=host) as client:
        assert "/panel/assets/panel.js" in (await client.get("/configure")).text
        assert (await client.get("/panel/state")).status_code == 403
        client.headers.update(headers)
        assert (await client.post("/panel/state", json=state)).status_code == 200
        preview = await client.post(
            "/panel/preview", json={"formatter": MODEL, "rows": [{"addon.name": "Tupi Stream"}]}
        )
        assert preview.json() == [["Sem dados", "Tupi Stream"]]
        assert (await client.post("/panel/state", json={"pc": "missing"})).status_code == 422
        assert (await client.post("/panel/state", content=b"x" * 524289)).status_code == 413
        resp = await client.get("/panel/state")
        assert resp.json()["state"]["profiles"]["TV"]["formatter"] == MODEL
        assert [s["id"] for s in resp.json()["sources"]] == IDS
        assert (
            await client.get("/panel/state", headers={"Host": "example.org"})
        ).status_code == 404
        assert (
            await client.post("/panel/state", json={}, headers={"Origin": "https://example.org"})
        ).status_code == 403
        assert (await client.get("http://192.0.2.1:8001/panel/state")).status_code == 404
    assert PanelState.load().pc == "PC"
    pc = Request(
        {
            "type": "http",
            "client": ("127.0.0.1", 1),
            "server": ("127.0.0.1", 8000),
            "headers": [],
            "path": "/",
        }
    )
    tv = Request({"type": "http", "client": ("192.0.2.2", 1), "server": ("192.0.2.1", 8001)})
    assert panel.selected_profile(pc).limit == 30
    assert panel.selected_profile(tv).limit == 2
    monkeypatch.setattr(settings, "ENABLE_LOCAL_PANEL", False)
    assert panel.selected_profile(tv) is None
    assert not panel.local(pc)
