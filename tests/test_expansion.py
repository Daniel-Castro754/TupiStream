import json
import time
from unittest.mock import AsyncMock, patch

import pytest

from app.models.torrent import TorrentResult
from app.scrapers.betor import BeTorScraper, _build
from app.scrapers.torrentscsv import TorrentsCSVScraper
from app.scrapers.torrentsdb import TorrentsDBScraper
from app.services.labeler import build_stream_title
from app.services.stream_aggregator import ScrapeOutcome, StreamAggregator, _sort_streams

TT = "tt1234567"
H = "a" * 40


def result(n, **kw):
    return TorrentResult.from_index("Exemplo Dublado", H, "Fonte", n, **kw)


def test_availability():
    strong = result(17, quality="720p")
    weak = result(1, quality="1080p")
    unknown = result(None, quality="4K")
    dead = result(0)
    stale = result(200, measured=int(time.time()) - 86401, quality="720p")
    other = TorrentResult.from_index("English", "b" * 40, "Fonte", 200)
    entries = [dead, stale, weak, unknown, other, strong]
    assert [s for s, _ in _sort_streams([(s, False) for s in entries])] == [
        strong,
        weak,
        unknown,
        stale,
        other,
        dead,
    ]
    assert "histórico" in build_stream_title(stale, False)
    assert "estim." in build_stream_title(strong, False)
    assert "👥" not in build_stream_title(unknown, False)
    assert _sort_streams([(strong, True), (weak, True)])[0][0] == weak
    with patch("app.services.stream_aggregator.settings.RANK_BY_AVAILABILITY", False):
        assert _sort_streams([(strong, False), (weak, False)])[0][0] == weak


def test_dedup_preserves_distinct_files_and_latest_observation():
    now = int(time.time())
    old = result(60, measured=now - 500, file_idx=1)
    recent = TorrentResult.from_index("Dublado", H, "Índice", 3, measured=now - 60, file_idx=1)
    second = result(12, file_idx=2)
    for pair in ([old, recent], [recent, old]):
        r, s, u = StreamAggregator._deduplicate(None, [*pair, second, result(None)])
        assert (r.seeders, r.seed_source, r.seed_measured_at) == (3, "Índice", now - 60)
        assert (r.file_idx, s.file_idx, u.file_idx) == (1, 2, None)
    [only] = StreamAggregator._deduplicate(None, [result(None), second])
    assert only.file_idx == 2


async def test_csv_requires_title_year_and_hash():
    scraper = TorrentsCSVScraper()
    items = [
        dict(
            name=name,
            seeders=10,
            infohash=H,
            size_bytes=2**30,
            scraped_date=int(time.time()) - 100000,
        )
        for name in [
            "Exemplo (2014) Dublado",
            "Exemplo 2 2014",
            "Exemplo 1999",
            "Exemplo 2014 S01E01",
            "Exemplo 2014 Trailer",
        ]
    ]
    items.append(dict(items[0], infohash="invalid"))
    scraper._get_bytes_limited = AsyncMock(return_value=json.dumps({"torrents": items}))
    try:
        assert not await scraper.search(TT, TT, "movie")
        assert not await scraper.search("Exemplo", TT, "series", year=2014)
        [r] = await scraper.search("Exemplo", TT, "movie", year=2014)
        assert r.size == "1.00 GB" and r.seed_age_class() == 2 and r.audio_languages == ["pt-br"]
        assert "q=Exemplo+2014" in scraper._get_bytes_limited.await_args.args[0]
        assert "size=30" in scraper._get_bytes_limited.await_args.args[0]
    finally:
        await scraper.close()


async def test_db_ptbr_before_limit_and_file_selection():
    scraper = TorrentsDBScraper()
    movie = dict(title="Exemplo 2014 Dublado 1080p\n👤 16 💾 2.77 GB", infoHash=H, fileIdx=1)
    rows = [dict(title="Movie", infoHash=f"{i:040x}") for i in range(104)]
    ep = dict(
        movie, title="Serie S01\n📅 S01E01 👤 7", behaviorHints={"filename": "Serie.S01E01.mkv"}
    )
    wrong = dict(ep, behaviorHints={"filename": "Serie.S01E02.mkv"})
    scraper._get_bytes_limited = AsyncMock(
        side_effect=[
            json.dumps({"streams": [*rows, movie]}).encode(),
            json.dumps(
                {"streams": [wrong, dict(ep, fileIdx=True), dict(ep, fileIdx=None), ep]}
            ).encode(),
            "invalid",
        ]
    )
    try:
        results = await scraper.search("", TT, "movie")
        t = results[0]
        assert len(results) == 100 and t.info_hash == H and t.seeders == 16
        assert t.size == "2.77 GB" and t.audio_languages == ["pt-br"]
        [r] = await scraper.search("", TT, "series", 1, 1)
        assert r.title == "Serie.S01E01.mkv" and r.file_idx == 1
        assert not await scraper.search("", TT, "movie") and scraper.last_error
    finally:
        await scraper.close()


async def test_catalog_atomic_and_exact(tmp_path):
    scraper = BeTorScraper()
    path = scraper.path = tmp_path / "index.db"
    movie = dict(
        imdb_id=TT,
        magnet_uri="magnet:?xt=urn:btih:" + H,
        torrent_name="Filme 2024",
        languages=["pt"],
        torrent_num_seeds=30,
    )
    show = dict(
        movie,
        item_type="tv",
        torrent_name="Serie.S01E02",
        torrent_files=["Serie.S01E02.mkv"],
        magnet_uri="magnet:?xt=urn:btih:" + "b" * 40,
    )
    raw = tmp_path / "feed.json"
    raw.write_text(
        json.dumps(
            [movie, show, dict(movie, torrent_is_dead=True), dict(show, torrent_name="Serie.S01")]
        )
    )
    try:
        _build(path, raw, "v1", 4)
        [r] = await scraper.search("", TT, "movie")
        assert r.audio_languages == ["pt"]
        assert not await scraper.search("Serie", TT, "series", 1, 1)
        assert not await scraper.search("", TT, "series", 1, 2)
        assert len(await scraper.search("Serie", TT, "series", 1, 2)) == 1
        with pytest.raises(ValueError):
            _build(path, raw, "v2", 5)
        assert scraper._metadata()[0] == "v1"
        scraper._get_bytes_limited = AsyncMock(
            return_value=json.dumps(
                {
                    "download_url": "https://download.betor.top.invalid/items/test.json",
                    "items_total": 4,
                    "generated_at": "2026-12-20T00:00:00",
                }
            )
        )
        scraper.path = tmp_path / "empty.db"
        with pytest.raises(ValueError):
            await scraper.refresh()
    finally:
        await scraper.close()


@pytest.mark.parametrize("seeds, rounds", [(1, 2), (5, 1), (None, 2)])
async def test_expand_only_when_needed(seeds, rounds):
    scraper = TorrentsDBScraper()
    with (
        patch("app.services.stream_aggregator._build_scraper_list", return_value=[scraper]),
        patch("app.services.stream_aggregator._build_direct_list", return_value=[]),
    ):
        agg = StreamAggregator()
    agg._get_cached_torrents = AsyncMock(return_value=None)
    agg._cachear_busca = AsyncMock()
    agg._fetch_title = AsyncMock(return_value=("Exemplo", "Exemplo"))
    base = [
        TorrentResult.from_index("Exemplo Dublado", f"{i:040x}", "Fonte", seeds) for i in range(3)
    ]
    agg._run_scrapers = AsyncMock(side_effect=[ScrapeOutcome(torrents=base), ScrapeOutcome()])
    try:
        await agg._search_and_cache(
            cache_key="t",
            imdb_id=TT,
            type="movie",
            req_id="t",
            t_start=time.monotonic(),
            season=None,
            episode=None,
            selected_sources=frozenset({"indexbr", "torrentsdb"}),
        )
        assert agg._run_scrapers.await_count == rounds
        assert agg._run_scrapers.await_args_list[0].kwargs["selected_sources"] == {"indexbr"}
        if rounds == 2:
            assert agg._run_scrapers.await_args.kwargs["selected_sources"] == {"torrentsdb"}
            assert agg._run_scrapers.await_args.args[5] <= 2.5
    finally:
        await agg.close()


async def test_catalog_rejects_mislabeled_remake():
    scraper = BeTorScraper()
    with (
        patch("app.services.stream_aggregator._build_scraper_list", return_value=[scraper]),
        patch("app.services.stream_aggregator._build_direct_list", return_value=[]),
    ):
        agg = StreamAggregator()
    agg._fetch_year = AsyncMock(return_value=1968)
    agg._persist_health = AsyncMock()
    scraper.search = AsyncMock(
        return_value=[
            TorrentResult.from_index("Night.of.the.Living.Dead.2026.1080p", H, "BeTor", 40),
            TorrentResult.from_index("Night.of.the.Living.Dead.1968.1080p", "b" * 40, "BeTor", 12),
        ]
    )
    try:
        outcome = await agg._run_scrapers(
            "Night of the Living Dead", "tt0063350", "movie", "t", "br", 3
        )
        assert [x.info_hash for x in outcome.torrents] == ["b" * 40]
    finally:
        await agg.close()
