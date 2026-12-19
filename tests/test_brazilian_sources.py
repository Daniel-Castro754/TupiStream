import json
import time
from unittest.mock import AsyncMock, patch

import httpx
import pytest

from app.models.torrent import TorrentResult
from app.scrapers.apache_torrent import ApacheTorrentScraper
from app.scrapers.brazuca_addon import BrazucaAddonScraper
from app.scrapers.comando_filmes import ComandoFilmesScraper
from app.scrapers.hdr_torrent import HDRTorrentScraper
from app.scrapers.index_br import IndexBrScraper
from app.scrapers.micoleao import MicoLeaoScraper
from app.services.stream_aggregator import ScrapeOutcome, StreamAggregator, _sort_streams


def _item(**updates):
    return {
        "title": "Exemplo 2024 2160p HDR HEVC DUAL 5.1 (brazilian, eng)",
        "audio": ["Português", "Inglês"],
        "imdb": "https://www.imdb.com/title/tt1234567/",
        "seed_count": 12,
        "size": "4.6 GB",
        "info_hash": "a" * 40,
        "magnet_link": "magnet:?xt=urn:btih:" + "a" * 40,
        **updates,
    }


@pytest.mark.asyncio
async def test_indice_exige_identidade_hash_e_audio():
    scraper = IndexBrScraper()
    items = [
        None, _item(imdb="tt12345678"), _item(imdb=""),
        _item(imdb="https://example.org/title/tt1234567/"),
        _item(info_hash="b" * 40), _item(magnet_link="https://example.org/"),
        _item(title="Exemplo DUAL (eng, spa)", audio=["English", "Espanhol"]),
        _item(title="Exemplo 4K ENG Legendas PT-BR", audio=["Inglês"]),
        _item(title="Exemplo Dual Áudio", audio=["Português", "Inglês"]),
        _item(),
    ]
    scraper._get_bytes_limited = AsyncMock(return_value=json.dumps({"results": items}))
    try:
        [br] = await scraper.search("Exemplo", "tt1234567", "movie")
        assert br.audio_languages == ["pt-br", "en"]
        assert br.dual_audio and not br.dubbed
        assert br.seeders == 12 and br.size == "4.6 GB" and br.quality == "4K"
        assert "HEVC" in br.media_tags and "HDR" in br.media_tags
        assert scraper._get_bytes_limited.await_count == 1
        assert "q=tt1234567" in scraper._get_bytes_limited.await_args.args[0]
    finally:
        await scraper.close()


@pytest.mark.asyncio
async def test_indice_serie_exige_episodio_exato():
    scraper = IndexBrScraper()
    items = [_item(title=f"Exemplo {t} Dublado") for t in ("S01", "S01E01", "S01E02")]
    scraper._get_bytes_limited = AsyncMock(return_value=json.dumps({"results": items}))
    try:
        [br] = await scraper.search("Exemplo", "tt1234567", "series", 1, 2)
        assert "S01E02" in br.title
    finally:
        await scraper.close()


@pytest.mark.asyncio
async def test_micoleao_usa_imdb_recusa_outra_obra_e_distingue_dual():
    scraper = MicoLeaoScraper()
    scraper._get = AsyncMock(return_value=httpx.Response(200, json={"streams": [
        {"metaId": "tt1234567", "title": "BluRay 720p | 674 MB | Dublado", "infoHash": "a" * 40},
        {"metaId": "tt1234567", "title": "1080p | Dual Áudio", "infoHash": "b" * 40, "sources": None},
        {"metaId": "tt1234568", "title": "Dublado", "infoHash": "c" * 40},
        {"type": "series", "infoHash": "d" * 40},
    ]}))
    try:
        assert await scraper.search("Exemplo", "tt1234567", "series", 1, 2) == []
        dub, dual = await scraper.search("Exemplo", "tt1234567", "movie")
        scraper._get.assert_awaited_once_with(
            scraper.base_url + "/stream/movie/tt1234567.json", retries=0
        )
        assert dub.dubbed and dub.audio_languages == ["pt-br"]
        assert dual.dual_audio and not dual.dubbed and not dual.audio_languages
        assert _sort_streams([(dual, False), (dub, False)])[0][0] == dub
    finally:
        await scraper.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("cls", [ApacheTorrentScraper, ComandoFilmesScraper, HDRTorrentScraper])
async def test_variantes_por_link_sem_transferir_dublagem(cls):
    scraper = cls()
    html = f"""
        <h1>Exemplo 2024 4K Dublado</h1>
        <a href="magnet:?xt=urn:btih:bad">inválido</a>
        <a href="magnet:?xt=urn:btih:{'a'*40}&dn=Exemplo.2024.4K.ENG">Legendado</a>
        <a href="magnet:?xt=urn:btih:{'b'*40}&dn=Exemplo.2024.1080p">Dublado 2 GB</a>
        <a href="magnet:?xt=urn:btih:{'b'*40}">Repetido</a>
        <a href="magnet:?xt=urn:btih:{'d'*40}&dn=Outro.Filme.2022">Dublado</a>
        <a href="magnet:?xt=urn:btih:{'m'*32}">Dual PT-BR 720p</a>
    """
    scraper._get = AsyncMock(return_value=httpx.Response(200, text=html))
    try:
        original, dub, dual = await scraper._buscar_posts(
            [scraper.base_url + "/exemplo/"], "Exemplo", None, None,
        )
        assert not original.dubbed and "pt-br" not in original.audio_languages
        assert dub.dubbed and dub.quality == "1080p" and dub.size == "2 GB"
        assert dual.quality == "720p" and dual.dual_audio and len(dual.info_hash) == 40
        assert "pt-br" in dual.audio_languages and dual.size is None
    finally:
        await scraper.close()


@pytest.mark.asyncio
async def test_brazuca_respeita_retry_after_na_primeira_resposta():
    scraper = BrazucaAddonScraper()
    with patch("app.services.stream_aggregator._build_scraper_list", return_value=[scraper]):
        agg = StreamAggregator()
    scraper.client.get = AsyncMock(return_value=httpx.Response(429, headers={"Retry-After": "86400"}))
    agg._persist_health = AsyncMock()
    try:
        a = await agg._run_scrapers("Exemplo", "tt1234567", "movie", "one", "br", 5)
        b = await agg._run_scrapers("Outro", "tt1234568", "movie", "two", "br", 5)
        assert a.failed_sources == b.cooling_sources == 1
        assert agg.source_health[scraper.name]["skip_until"] - time.monotonic() > 86390
        assert scraper.client.get.await_count == 1
    finally:
        await scraper.close()


@pytest.mark.asyncio
async def test_resultados_estrangeiros_nao_encerram_busca_br():
    with patch("app.services.stream_aggregator._build_scraper_list", return_value=[]):
        agg = StreamAggregator()
    items = [
        TorrentResult(title="Exemplo ENG", info_hash=str(i)*40, magnet="", quality="4K", source="Teste")
        for i in range(4)
    ]
    agg._fetch_title = AsyncMock(return_value=("Example", "Exemplo"))
    agg._get_cached_torrents = AsyncMock(return_value=None)
    agg._gravar_best_effort = AsyncMock()
    agg._run_scrapers = AsyncMock(side_effect=[
        ScrapeOutcome(torrents=items, ok_sources=1, failed_sources=1), ScrapeOutcome(ok_sources=1),
    ])
    await agg._search_and_cache(
        cache_key="teste", imdb_id="tt1234567", type="movie", req_id="req",
        t_start=time.monotonic(), season=None, episode=None, selected_sources=None,
    )
    assert agg._run_scrapers.await_count == 2
    assert agg._run_scrapers.await_args.kwargs["skip_query_independent"]
    assert agg._gravar_best_effort.await_args.args[2] <= 300
    assert not ScrapeOutcome(ok_sources=1, cooling_sources=1).confiavel
