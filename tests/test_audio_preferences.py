from unittest.mock import AsyncMock, patch

import pytest
from httpx import ASGITransport, AsyncClient

from app.audio import LANGUAGE_NAMES, release_audio
from app.main import app
from app.models.torrent import TorrentResult
from app.routes.configure import _build_config_html
from app.scrapers.brazuca_addon import BrazucaAddonScraper
from app.scrapers.yts import YTSScraper
from app.services.configuration_store import PrivateConfiguration
from app.services.labeler import build_stream_name, build_stream_title
from app.services.stream_aggregator import StreamAggregator, _sort_streams


def entry(tag, quality="1080p", letter="a", seeders=3):
    return TorrentResult(
        title=f"Exemplo {quality} {tag}",
        info_hash=letter * 40,
        source="Teste",
        magnet="",
        quality=quality,
        seeders=seeders,
    )


@pytest.mark.parametrize(
    "tag, languages, dual, dub",
    [
        ("Dublado", ["pt-br"], False, True),
        ("Dublada PT-BR", ["pt-br"], False, True),
        ("Nacional", ["pt-br"], False, False),
        ("Português", ["pt"], False, False),
        ("PT-PT", ["pt-pt"], False, False),
        ("Dual", [], True, False),
        ("Dual Áudio", [], True, False),
        ("Dual.Áudio.PT-BR.ENG", ["pt-br", "en"], True, False),
        ("DUAL ESP ENG", ["es", "en"], True, False),
        ("Dual 🇧🇷 🇺🇸", ["pt-br", "en"], True, False),
        ("Sem dublagem", [], False, False),
        ("Legendado PT-BR", [], False, False),
        ("Legendas em português", [], False, False),
        ("PT-BR Subs", [], False, False),
        ("Áudio Inglês / Legendas PT-BR", ["en"], False, False),
        ("Dublado em Espanhol", ["es"], False, True),
        ("Individual", [], False, False),
    ],
)
def test_audio_tags(tag, languages, dual, dub):
    assert release_audio(tag) == (languages, dual, dub)


def test_dub_precedes_resolution_but_not_dead():
    dead = entry("Dublado", "4K", seeders=0)
    dub = entry("Dublado", "720p")
    dual = entry("Dual PT-BR ENG", "1080p")
    en = entry("English", "4K")
    raw = [(i, False) for i in (dead, en, dual, dub)]
    assert [i for i, _ in _sort_streams(raw)] == [dub, dual, en, dead]
    assert _sort_streams(raw, "en")[0][0] is en
    assert _sort_streams(raw, "any")[0][0] is en
    assert "PT-BR" not in build_stream_name(entry("Dual"), False)


def test_dedup_keeps_language_and_codec_in_cached_results():
    a = entry("Longo sem informação de idioma ou codec no título")
    b = entry("Dual PT-BR ENG HEVC")
    with patch("app.services.stream_aggregator._build_scraper_list", return_value=[]):
        agg = StreamAggregator()
    (result,) = agg._deduplicate([a, b])
    parsed = TorrentResult.model_validate(result.model_dump())
    assert "Dual PT-BR/EN" in build_stream_name(parsed, False)
    assert "HEVC" in build_stream_title(parsed, False)


@pytest.mark.asyncio
async def test_yts_tags_not_mistaken_for_dubbing():
    scraper = YTSScraper()
    try:
        result = scraper._parsear_torrent(
            "Dual (2022)",
            {
                "hash": "a" * 40,
                "quality": "2160p",
                "type": "bluray",
                "video_codec": "x265",
                "audio_channels": "5.1",
                "bit_depth": 10,
                "seeds": 100,
                "size": "6.93 GB",
            },
            "en",
        )
        assert result.audio_languages == [] and not result.dual_audio
        assert build_stream_name(result, False) == "Tupi Stream • 4K"
        title = build_stream_title(result, False)
        assert "Filme EN • BluRay • HEVC • 5.1 • 10 bits" in title
        assert "👥 100 estim. • 6.93 GB • YTS" in title
        assert "HDR" not in title
    finally:
        await scraper.close()


@pytest.mark.asyncio
async def test_merged_stream_metadata():
    scraper = BrazucaAddonScraper()
    try:
        torrent = scraper._parsear_stream(
            {
                "name": "1080p • Dublado PT-BR",
                "description": "Exemplo\n👥 42 • 2.1 GB",
                "infoHash": "b" * 40,
                "behaviorHints": {"filename": "Filme.HDR10+.x265.DDP5.1.mkv"},
            }
        )
        assert build_stream_name(torrent, False) == "Tupi Stream • Dublado PT-BR • 1080p"
        details = build_stream_title(torrent, False)
        assert "HDR10+ • HEVC • DD+ • 5.1" in details
        assert "👥 42 estim. • 2.1 GB • Brazuca Torrents" in details
    finally:
        await scraper.close()


@pytest.mark.asyncio
async def test_language_per_install_including_legacy_and_rd():
    html = _build_config_html()
    assert 'id="preferred-audio"' in html and 'value="pt-br" selected' in html
    assert all(f'value="{code}"' in html for code in LANGUAGE_NAMES)
    cache = [entry("ENG", "4K", "a"), entry("Dublado", "1080p", "b")]
    with (
        patch("app.routes.stream.aggregator._get_cached_torrents", AsyncMock(return_value=cache)),
        patch(
            "app.routes.configurations.configuration_store.get",
            AsyncMock(return_value=PrivateConfiguration("test", False, ("archive",), "en")),
        ),
    ):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            for prefix, first in [
                ("/sources/archive", "b"),
                ("/audio/en/sources/archive", "a"),
                ("/audio/pt-br/sources/archive", "b"),
                ("/sources/archive", "b"),
                ("/config/" + "A" * 32, "a"),
            ]:
                manifest = await c.get(prefix + "/manifest.json")
                assert manifest.status_code == 200
                r = await c.get(prefix + "/stream/movie/tt1254207.json")
                assert r.status_code == 200
                assert r.json()["streams"][0]["infoHash"] == first * 40
            assert (await c.get("/audio/invalid/sources/archive/manifest.json")).status_code == 422
            assert (
                await c.get("/audio/invalid/sources/archive/stream/movie/tt1254207.json")
            ).status_code == 422
            assert (
                await c.post(
                    "/api/configurations",
                    json={"rd_token": "fake", "source_ids": ["yts"], "preferred_audio": "unknown"},
                )
            ).status_code == 422
