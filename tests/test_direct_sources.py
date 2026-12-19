"""Fontes de vídeo direto (sem torrent): Internet Archive (vídeo) e Wikimedia Commons."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.models.direct import DirectResult
from app.models.torrent import StreamResult
from app.routes.configure import _build_config_html
from app.scrapers.archive_video import (
    ArchiveVideoProvider,
    best_mp4,
    format_size,
    quality_from_height,
)
from app.scrapers.commons_video import CommonsVideoProvider, split_file_title
from app.scrapers.direct_base import parse_year, year_matches
from app.services.stream_aggregator import (
    DIRECT_SOURCE_IDS,
    TORRENT_SOURCE_IDS,
    StreamAggregator,
    ordered_source_ids,
    parse_source_ids,
)


def _response(payload):
    response = MagicMock()
    response.json.return_value = payload
    return response


class _MemoryCache:
    def __init__(self):
        self.data = {}

    async def get(self, key):
        return self.data.get(key)

    async def set(self, key, value, ttl=None):
        self.data[key] = value


class TestHelpers:
    def test_parse_year(self):
        assert parse_year("1922") == 1922
        assert parse_year("2008–2013") == 2008
        assert parse_year("sem ano") is None
        assert parse_year(None) is None

    def test_year_matches_exige_os_dois_anos(self):
        assert year_matches(1922, 1922)
        assert year_matches(1923, 1922)
        assert not year_matches(2024, 1922)
        assert not year_matches(None, 1922)
        assert not year_matches(1922, None)

    def test_best_mp4_escolhe_o_maior_e_ignora_extras(self):
        files = [
            {"name": "filme.mp4", "size": "500"},
            {"name": "filme_hd.mp4", "size": "900", "height": "720"},
            {"name": "filme_trailer.mp4", "size": "9999"},
            {"name": "filme.mkv", "size": "99999"},
            {"name": "sub/pasta.mp4", "size": "99999"},
            {"name": "vazio.mp4", "size": "0"},
        ]
        assert best_mp4(files)["name"] == "filme_hd.mp4"
        assert best_mp4([{"name": "x.mkv", "size": "1"}]) is None
        assert best_mp4("lixo") is None

    def test_quality_from_height_e_size(self):
        assert quality_from_height("1080") == "1080p"
        assert quality_from_height("720") == "720p"
        assert quality_from_height("360") == "360p"
        assert quality_from_height(None) == "Desconhecida"
        assert format_size(1536 * 1024 * 1024) == "1.5 GB"
        assert format_size("nada") is None

    def test_split_file_title(self):
        assert split_file_title("File:Nosferatu (1922).webm") == ("Nosferatu", 1922)
        assert split_file_title("File:A_Trip_to_the_Moon.ogv") == ("A Trip to the Moon", None)
        assert split_file_title("File:Metropolis 1927.mp4") == ("Metropolis", 1927)


class TestArchiveVideo:
    def _provider(self, search_docs, metadata_files):
        provider = ArchiveVideoProvider()
        responses = {
            "advancedsearch": _response({"response": {"docs": search_docs}}),
            "metadata": _response({"files": metadata_files}),
        }

        async def fake_get(url, **kwargs):
            return responses["advancedsearch" if "advancedsearch" in url else "metadata"]

        provider._get = AsyncMock(side_effect=fake_get)
        return provider

    @pytest.mark.asyncio
    async def test_devolve_mp4_direto_do_archive(self):
        provider = self._provider(
            [{"identifier": "nosferatu", "title": "Nosferatu", "year": "1922"}],
            [{"name": "Nosferatu.mp4", "size": "1048576", "height": "480"}],
        )
        results = await provider.search_direct("Nosferatu", "tt0013442", "movie", 1922)
        assert len(results) == 1
        assert results[0].target == "https://archive.org/download/nosferatu/Nosferatu.mp4"
        assert results[0].kind == "url"
        assert results[0].quality == "480p"
        assert results[0].license == "Domínio público"
        search_url = provider._get.await_args_list[0].args[0]
        assert "year%3A%5B1921%20TO%201923%5D" in search_url

    @pytest.mark.asyncio
    async def test_licenca_creative_commons(self):
        provider = self._provider(
            [{
                "identifier": "cc-film", "title": "Curta", "year": "2010",
                "licenseurl": "https://creativecommons.org/licenses/by/4.0/",
            }],
            [{"name": "curta.mp4", "size": "10"}],
        )
        results = await provider.search_direct("Curta", "tt1", "movie", 2010)
        assert results[0].license == "Creative Commons"

    @pytest.mark.asyncio
    async def test_recusa_titulo_diferente_e_ano_diferente(self):
        provider = self._provider(
            [
                {"identifier": "a", "title": "Nosferatu: Remake", "year": "1922"},
                {"identifier": "b", "title": "Nosferatu", "year": "2024"},
                {"identifier": "c", "title": "Nosferatu", "year": ""},
            ],
            [{"name": "x.mp4", "size": "10"}],
        )
        assert await provider.search_direct("Nosferatu", "tt1", "movie", 1922) == []

    @pytest.mark.asyncio
    async def test_titulo_exato_alem_dos_primeiros_resultados_ainda_e_achado(self):
        # Regressão medida na API real: 43 itens de "Nosferatu" 1922, ordenados
        # por downloads; o título exato não estava entre os 8 primeiros.
        ruido = [
            {"identifier": f"ruido-{i}", "title": f"Nosferatu: edição {i}", "year": "1922"}
            for i in range(20)
        ]
        alvo = {"identifier": "turner_video_10", "title": "Nosferatu", "year": 1922}
        provider = self._provider(ruido + [alvo], [{"name": "10.mp4", "size": "9", "height": "1080"}])
        results = await provider.search_direct("Nosferatu", "tt1", "movie", 1922)
        assert [r.target for r in results] == ["https://archive.org/download/turner_video_10/10.mp4"]
        assert "rows=50" in provider._get.await_args_list[0].args[0]

    @pytest.mark.asyncio
    async def test_sem_ano_ou_serie_nao_busca(self):
        provider = self._provider([], [])
        assert await provider.search_direct("Nosferatu", "tt1", "movie", None) == []
        assert await provider.search_direct("Nosferatu", "tt1", "series", 1922) == []
        provider._get.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_item_sem_mp4_e_descartado_e_erro_de_um_item_nao_derruba_os_outros(self):
        provider = self._provider(
            [
                {"identifier": "sem-mp4", "title": "Nosferatu", "year": "1922"},
                {"identifier": "bom", "title": "Nosferatu", "year": "1922"},
            ],
            [],
        )
        calls = {"n": 0}

        async def fake_get(url, **kwargs):
            if "advancedsearch" in url:
                return _response({"response": {"docs": [
                    {"identifier": "sem-mp4", "title": "Nosferatu", "year": "1922"},
                    {"identifier": "bom", "title": "Nosferatu", "year": "1922"},
                ]}})
            calls["n"] += 1
            if "sem-mp4" in url:
                return _response({"files": [{"name": "x.mkv", "size": "9"}]})
            return _response({"files": [{"name": "bom.mp4", "size": "9"}]})

        provider._get = AsyncMock(side_effect=fake_get)
        results = await provider.search_direct("Nosferatu", "tt1", "movie", 1922)
        assert [r.target.rsplit("/", 1)[-1] for r in results] == ["bom.mp4"]

    @pytest.mark.asyncio
    async def test_falha_de_rede_registra_erro_sem_resultado(self):
        provider = ArchiveVideoProvider()
        provider._get = AsyncMock(return_value=None)
        assert await provider.search_direct("Nosferatu", "tt1", "movie", 1922) == []

    def test_host_do_destino_e_validado(self):
        provider = ArchiveVideoProvider()
        ok = DirectResult(target="https://ia800.us.archive.org/x.mp4", title="t", source="s")
        evil = DirectResult(target="https://archive.org.evil.example/x.mp4", title="t", source="s")
        http = DirectResult(target="http://archive.org/x.mp4", title="t", source="s")
        userinfo = DirectResult(target="https://archive.org@evil.example/x.mp4", title="t", source="s")
        assert provider.validated([ok, evil, http, userinfo]) == [ok]


class TestCommonsVideo:
    def _page(self, title, mime="video/webm", url="https://upload.wikimedia.org/a.webm", date=""):
        return {
            "title": title,
            "imageinfo": [{
                "url": url, "mime": mime, "size": 2048, "height": 720,
                "extmetadata": {
                    "DateTimeOriginal": {"value": date},
                    "LicenseShortName": {"value": "Public domain"},
                },
            }],
        }

    def _provider(self, pages):
        provider = CommonsVideoProvider()
        provider._get = AsyncMock(return_value=_response({"query": {"pages": pages}}))
        return provider

    @pytest.mark.asyncio
    async def test_aceita_titulo_e_ano_do_nome_do_arquivo(self):
        provider = self._provider({"1": self._page("File:Nosferatu (1922).webm")})
        results = await provider.search_direct("Nosferatu", "tt1", "movie", 1922)
        assert len(results) == 1
        assert results[0].target.startswith("https://upload.wikimedia.org/")
        assert results[0].license == "Public domain"
        assert results[0].quality == "720p"

    @pytest.mark.asyncio
    async def test_ano_pode_vir_do_metadado(self):
        provider = self._provider({"1": self._page("File:Nosferatu.webm", date="1922-03-04")})
        assert len(await provider.search_direct("Nosferatu", "tt1", "movie", 1922)) == 1

    @pytest.mark.asyncio
    async def test_recusa_ano_titulo_e_mime_errados(self):
        provider = self._provider({
            "1": self._page("File:Nosferatu (2024).webm"),
            "2": self._page("File:Nosferatu making of (1922).webm"),
            "3": self._page("File:Nosferatu (1922).pdf", mime="application/pdf"),
            "4": self._page("File:Nosferatu.webm"),  # sem ano em lugar nenhum
        })
        assert await provider.search_direct("Nosferatu", "tt1", "movie", 1922) == []

    @pytest.mark.asyncio
    async def test_prefere_mp4_a_webm(self):
        provider = self._provider({
            "1": self._page("File:Nosferatu (1922).webm", url="https://upload.wikimedia.org/a.webm"),
            "2": self._page("File:Nosferatu (1922).mp4", mime="video/mp4",
                            url="https://upload.wikimedia.org/a.mp4"),
        })
        results = await provider.search_direct("Nosferatu", "tt1", "movie", 1922)
        assert [r.target.rsplit(".", 1)[-1] for r in results] == ["mp4", "webm"]

    @pytest.mark.asyncio
    async def test_descarta_destino_fora_da_wikimedia(self):
        provider = self._provider({
            "1": self._page("File:Nosferatu (1922).webm", url="https://evil.example/a.webm"),
        })
        assert await provider.search_direct("Nosferatu", "tt1", "movie", 1922) == []

    @pytest.mark.asyncio
    async def test_busca_sem_resultado_nao_e_erro(self):
        provider = CommonsVideoProvider()
        provider._get = AsyncMock(return_value=_response({"batchcomplete": ""}))
        assert await provider.search_direct("Nada", "tt1", "movie", 1922) == []
        assert provider.last_error is None

    def test_user_agent_identifica_o_cliente(self):
        assert CommonsVideoProvider().client.headers["User-Agent"].startswith("TupiStream/")


class TestRegistry:
    def test_ids_diretos_e_de_torrent_nao_se_misturam(self):
        assert DIRECT_SOURCE_IDS == {"archivevideo", "commonsvideo"}
        assert not DIRECT_SOURCE_IDS & TORRENT_SOURCE_IDS
        selected = parse_source_ids("commonsvideo,yts,archivevideo")
        assert ordered_source_ids(selected) == ["yts", "archivevideo", "commonsvideo"]

    def test_fontes_diretas_aparecem_desmarcadas_na_configuracao(self):
        html = _build_config_html()
        for source_id in DIRECT_SOURCE_IDS:
            tag = f'data-source-id="{source_id}"'
            assert tag in html
            assert f'{tag} checked' not in html
        assert 'data-source-id="yts" checked' in html

    def test_stream_result_serializa_yt_e_external_sem_campos_vazios(self):
        yt = StreamResult(name="n", title="t", ytId="dQw4w9WgXcQ").model_dump(exclude_none=True)
        ext = StreamResult(name="n", title="t", externalUrl="https://x/y").model_dump(exclude_none=True)
        assert yt["ytId"] == "dQw4w9WgXcQ" and "url" not in yt and "infoHash" not in yt
        assert ext["externalUrl"] == "https://x/y"


class TestAggregatorDirect:
    def _aggregator(self, provider):
        with (
            patch("app.services.stream_aggregator._build_scraper_list", return_value=[]),
            patch("app.services.stream_aggregator._build_direct_list", return_value=[provider]),
        ):
            return StreamAggregator()

    def _patches(self, memory, title=("Nosferatu", "Nosferatu"), year=1922):
        return (
            patch("app.services.stream_aggregator.cache", memory),
            patch.object(StreamAggregator, "_fetch_title", AsyncMock(return_value=title)),
            patch.object(StreamAggregator, "_fetch_year", AsyncMock(return_value=year)),
        )

    @pytest.mark.asyncio
    async def test_so_fonte_direta_selecionada_nao_roda_a_busca_de_torrents(self):
        provider = ArchiveVideoProvider()
        provider.search_direct = AsyncMock(return_value=[
            DirectResult(target="https://archive.org/download/n/n.mp4", title="Nosferatu",
                         source=provider.name, quality="480p", year=1922, license="Domínio público"),
        ])
        aggregator = self._aggregator(provider)
        memory = _MemoryCache()
        p1, p2, p3 = self._patches(memory)
        with p1, p2, p3, patch.object(
            StreamAggregator, "_search_and_cache", AsyncMock(side_effect=AssertionError)
        ):
            streams = await aggregator.get_streams(
                "tt0013442", "movie", "req", selected_sources=frozenset({"archivevideo"})
            )
        assert len(streams) == 1
        dumped = streams[0].model_dump(exclude_none=True)
        assert dumped["url"] == "https://archive.org/download/n/n.mp4"
        assert "infoHash" not in dumped
        assert "Domínio público" in dumped["name"] and "480p" in dumped["name"]
        assert "Nosferatu (1922)" in dumped["title"]

    @pytest.mark.asyncio
    async def test_segunda_busca_usa_cache(self):
        provider = ArchiveVideoProvider()
        provider.search_direct = AsyncMock(return_value=[
            DirectResult(target="https://archive.org/download/n/n.mp4", title="N", source="s"),
        ])
        aggregator = self._aggregator(provider)
        memory = _MemoryCache()
        p1, p2, p3 = self._patches(memory)
        with p1, p2, p3:
            for _ in range(2):
                streams = await aggregator.get_streams(
                    "tt0013442", "movie", "req", selected_sources=frozenset({"archivevideo"})
                )
                assert len(streams) == 1
        provider.search_direct.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_sem_selecao_ou_sem_ano_nao_busca(self):
        provider = ArchiveVideoProvider()
        provider.search_direct = AsyncMock(return_value=[])
        aggregator = self._aggregator(provider)
        memory = _MemoryCache()
        p1, p2, p3 = self._patches(memory, year=None)
        with p1, p2, p3, patch.object(
            StreamAggregator, "_search_and_cache", AsyncMock(return_value=[])
        ):
            nao_selecionada = await aggregator.get_streams(
                "tt1", "movie", "req", selected_sources=frozenset({"yts"})
            )
            sem_ano = await aggregator.get_streams(
                "tt1", "movie", "req", selected_sources=frozenset({"archivevideo"})
            )
        assert nao_selecionada == [] and sem_ano == []
        provider.search_direct.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_falha_nao_e_cacheada_e_abre_o_circuit_breaker(self):
        provider = ArchiveVideoProvider()

        async def falha(*args):
            provider.last_error = "timeout"
            return []

        provider.search_direct = falha
        aggregator = self._aggregator(provider)
        memory = _MemoryCache()
        p1, p2, p3 = self._patches(memory)
        with p1, p2, p3:
            for _ in range(3):
                assert await aggregator.get_streams(
                    "tt1", "movie", "req", selected_sources=frozenset({"archivevideo"})
                ) == []
        assert not any(k.startswith("direct:") for k in memory.data)
        assert aggregator.source_health[provider.name]["skip_until"] is not None

    @pytest.mark.asyncio
    async def test_direto_nao_toma_lugar_de_p2p_e_vai_depois(self):
        from app.models.torrent import TorrentResult

        provider = ArchiveVideoProvider()
        provider.search_direct = AsyncMock(return_value=[
            DirectResult(target="https://archive.org/download/n/n.mp4", title="N", source="s"),
        ])
        aggregator = self._aggregator(provider)
        torrent = TorrentResult(
            title="Nosferatu 1922 1080p Dublado", info_hash="a" * 40,
            magnet="magnet:?xt=urn:btih:" + "a" * 40, quality="1080p", source="Teste",
        )
        memory = _MemoryCache()
        p1, p2, p3 = self._patches(memory)
        with p1, p2, p3, patch.object(
            StreamAggregator, "_search_and_cache", AsyncMock(return_value=[torrent])
        ):
            streams = await aggregator.get_streams(
                "tt0013442", "movie", "req",
                selected_sources=frozenset({"yts", "archivevideo"}),
            )
        assert [bool(s.infoHash) for s in streams] == [True, False]
        assert streams[1].url

    @pytest.mark.asyncio
    async def test_marcar_fonte_direta_nao_muda_a_chave_do_cache_de_torrents(self):
        provider = ArchiveVideoProvider()
        provider.search_direct = AsyncMock(return_value=[])
        aggregator = self._aggregator(provider)
        keys = []

        async def fake_cached(key, req_id):
            keys.append(key)
            return []

        p1, p2, p3 = self._patches(_MemoryCache())
        with p1, p2, p3, patch.object(aggregator, "_get_cached_torrents", fake_cached):
            await aggregator.get_streams(
                "tt1", "movie", "req", selected_sources=frozenset({"yts"})
            )
            await aggregator.get_streams(
                "tt1", "movie", "req", selected_sources=frozenset({"yts", "archivevideo"})
            )
        assert keys[0] == keys[1] and keys[0].endswith("sources=yts")
