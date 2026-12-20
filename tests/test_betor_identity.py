import json
import time
from unittest.mock import AsyncMock, patch

import pytest

from app.models.config import settings
from app.scrapers.betor import BeTorScraper, _build
from app.services.stream_aggregator import StreamAggregator


def release(imdb_id, name, number, seeds=20, *, movie=False):
    return dict(
        imdb_id=imdb_id,
        item_type="movie" if movie else "tv",
        magnet_uri=f"magnet:?xt=urn:btih:{number:040x}",
        torrent_name=name,
        torrent_files=[name + ".mkv"],
        torrent_num_seeds=seeds,
    )


@pytest.fixture
async def catalog(tmp_path):
    scraper = BeTorScraper()
    scraper.path = tmp_path / "releases.db"
    dragon = "A Casa do Dragão S03E01 WEB-DL 1080p x265 DUAL 5.1"
    superman = "Minhas Aventuras com o Superman S03E01 WEB-DL 1080p x264 DUAL 5.1"
    rows = [
        release("tt2861424", dragon, 1, 31),
        release("tt11198330", dragon, 1, 31),
        release("tt2861424", superman, 2),
        release("tt2861424", "Rick and Morty The Anime S03E01", 3),
        release("tt2861424", "Outra Serie S03E01 Rick and Morty", 4),
        release("tt2861424", "[Grupo] Rick.&.Morty.(2013).S03E01.1080p", 5, 1),
        release("tt2861424", "Rick e Morty 3x02", 6),
        release("tt11198330", "House.of.the.Dragon.S03E01", 7),
        release("tt11198330", "Lioness.S03E01", 8),
        release("tt1234567", "Outro.Filme.2026.1080p", 9, movie=True),
        release("tt1234568", "Outro.Filme.2026.1080p", 9, movie=True),
        release("tt1234567", "Tradução local 2026 1080p", 10, movie=True),
    ]
    dump = tmp_path / "items.json"
    dump.write_text(json.dumps(rows), encoding="utf8")
    _build(scraper.path, dump, "test", len(rows))
    try:
        yield scraper
    finally:
        await scraper.close()


async def test_same_episode_other_show_rejected_before_limit(catalog, monkeypatch):
    monkeypatch.setattr(settings, "MAX_UPSTREAM_STREAMS", 1)
    [item] = await catalog.search("Rick and Morty", "tt2861424", "series", 3, 1)
    assert item.info_hash == f"{5:040x}"
    [second] = await catalog.search("Rick and Morty", "tt2861424", "series", 3, 2)
    assert second.info_hash == f"{6:040x}"
    assert not await catalog.search("tt2861424", "tt2861424", "series", 3, 1)


async def test_original_and_localized_titles_reach_catalog_before_cache(catalog):
    with (
        patch("app.services.stream_aggregator._build_scraper_list", return_value=[catalog]),
        patch("app.services.stream_aggregator._build_direct_list", return_value=[]),
    ):
        agg = StreamAggregator()
    agg._fetch_title = AsyncMock(return_value=("House of the Dragon", "A Casa do Dragao"))
    agg._get_cached_torrents = AsyncMock(return_value=None)
    agg._cachear_busca = AsyncMock()
    agg._persist_health = AsyncMock()
    try:
        items = await agg._search_and_cache(
            cache_key="test",
            imdb_id="tt11198330",
            type="series",
            req_id="test",
            t_start=time.monotonic(),
            season=3,
            episode=1,
            selected_sources=frozenset({"betor"}),
        )
        assert {item.info_hash for item in items} == {f"{1:040x}", f"{7:040x}"}
        assert agg._cachear_busca.await_args.args[1].torrents == items
    finally:
        await agg.close()


async def test_shared_movie_hash_needs_matching_title(catalog):
    [local] = await catalog.search("Original", "tt1234567", "movie")
    assert local.info_hash == f"{10:040x}"
    [other] = await catalog.search("Outro Filme", "tt1234568", "movie")
    assert other.info_hash == f"{9:040x}"
