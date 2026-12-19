"""Fontes de vídeo direto (sem torrent): Internet Archive (vídeo) e Wikimedia Commons."""

import asyncio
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
        assert DIRECT_SOURCE_IDS == {"archivevideo", "commonsvideo", "youtube", "tmdbwatch"}
        assert not DIRECT_SOURCE_IDS & TORRENT_SOURCE_IDS
        selected = parse_source_ids("tmdbwatch,youtube,commonsvideo,yts,archivevideo")
        assert ordered_source_ids(selected) == [
            "yts", "archivevideo", "commonsvideo", "youtube", "tmdbwatch",
        ]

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


CANAL = "UC" + "a" * 22
CANAL_2 = "UC" + "b" * 22


class TestYouTube:
    def _provider(self, monkeypatch, items_por_canal, detalhes, canais=(CANAL,)):
        from app.models.config import settings
        from app.scrapers.youtube_video import YouTubeVideoProvider

        monkeypatch.setattr(settings, "YOUTUBE_API_KEY", "chave-secreta-de-teste")
        monkeypatch.setattr(settings, "YOUTUBE_CHANNEL_IDS", ",".join(canais))
        provider = YouTubeVideoProvider()

        async def fake_get(url, **kwargs):
            if "/search?" in url:
                canal = next(c for c in canais if c in url)
                return _response({"items": items_por_canal.get(canal, [])})
            return _response({"items": detalhes})

        provider._get = AsyncMock(side_effect=fake_get)
        return provider

    @staticmethod
    def _item(video_id, title, channel="Filmelier TV"):
        return {"id": {"videoId": video_id}, "snippet": {"title": title, "channelTitle": channel}}

    @staticmethod
    def _detail(video_id, duration="PT2H35M10S", definition="hd"):
        return {"id": video_id, "contentDetails": {"duration": duration, "definition": definition}}

    def test_parse_de_canais_e_duracao(self):
        from app.scrapers.youtube_video import duration_minutes, parse_channel_ids

        assert parse_channel_ids(f"{CANAL}, {CANAL},invalido,{CANAL_2}") == [CANAL, CANAL_2]
        assert len(parse_channel_ids(",".join("UC" + str(i) * 22 for i in range(9)))) == 5
        assert duration_minutes("PT2H35M10S") == pytest.approx(155 + 10 / 60)
        assert duration_minutes("PT45S") == pytest.approx(0.75)
        assert duration_minutes("P1D") is None and duration_minutes("") is None

    def test_sem_chave_ou_sem_canais_a_fonte_fica_indisponivel(self, monkeypatch):
        from app.models.config import settings
        from app.scrapers.youtube_video import YouTubeVideoProvider

        monkeypatch.setattr(settings, "YOUTUBE_API_KEY", "")
        monkeypatch.setattr(settings, "YOUTUBE_CHANNEL_IDS", CANAL)
        assert not YouTubeVideoProvider.is_configured()
        monkeypatch.setattr(settings, "YOUTUBE_API_KEY", "k")
        monkeypatch.setattr(settings, "YOUTUBE_CHANNEL_IDS", "nao-e-um-canal")
        assert not YouTubeVideoProvider.is_configured()
        monkeypatch.setattr(settings, "YOUTUBE_CHANNEL_IDS", CANAL)
        assert YouTubeVideoProvider.is_configured()

    def test_nao_instancia_sem_configuracao_e_aparece_indisponivel_na_tela(self, monkeypatch):
        from app.models.config import settings
        from app.services.stream_aggregator import _build_direct_list

        monkeypatch.setattr(settings, "YOUTUBE_API_KEY", "")
        assert all(p.name != "YouTube (canais licenciados)" for p in _build_direct_list())
        html = _build_config_html()
        assert 'data-source-id="youtube" disabled' in html

    @pytest.mark.asyncio
    async def test_aceita_titulo_ano_e_duracao_e_marca_dublado(self, monkeypatch):
        provider = self._provider(
            monkeypatch,
            {CANAL: [self._item("AAAAAAAAAAA", "Duna (2021) | Filme Completo Dublado")]},
            [self._detail("AAAAAAAAAAA")],
        )
        results = await provider.search_direct("Duna", "tt1160419", "movie", 2021)
        assert len(results) == 1
        r = results[0]
        assert (r.kind, r.target, r.dubbed, r.quality) == ("youtube", "AAAAAAAAAAA", True, "HD")
        assert r.audio_languages == ["pt-br"]
        assert r.title == "Duna" and "Filmelier TV" in r.source

    @pytest.mark.asyncio
    async def test_recusa_ano_titulo_e_duracao_errados(self, monkeypatch):
        provider = self._provider(
            monkeypatch,
            {CANAL: [
                self._item("AAAAAAAAAAA", "Duna (1984) Filme Completo"),   # outro ano
                self._item("BBBBBBBBBBB", "Duna 2021 Análise e Explicação"),  # outro título
                self._item("CCCCCCCCCCC", "Duna (2021) Trailer Oficial"),   # curto
                self._item("DDDDDDDDDDD", "Duna Filme Completo Dublado"),   # sem ano
            ]},
            [self._detail("CCCCCCCCCCC", duration="PT2M30S")],
        )
        assert await provider.search_direct("Duna", "tt1", "movie", 2021) == []

    @pytest.mark.asyncio
    async def test_varios_canais_sem_duplicar_e_sem_ano_nao_busca(self, monkeypatch):
        item = self._item("AAAAAAAAAAA", "Duna (2021) Filme Completo")
        provider = self._provider(
            monkeypatch, {CANAL: [item], CANAL_2: [item]}, [self._detail("AAAAAAAAAAA")],
            canais=(CANAL, CANAL_2),
        )
        assert len(await provider.search_direct("Duna", "tt1", "movie", 2021)) == 1
        provider._get.reset_mock()
        assert await provider.search_direct("Duna", "tt1", "movie", None) == []
        provider._get.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_chave_vai_em_cabecalho_e_nunca_na_url(self, monkeypatch):
        provider = self._provider(
            monkeypatch, {CANAL: [self._item("AAAAAAAAAAA", "Duna (2021)")]},
            [self._detail("AAAAAAAAAAA")],
        )
        await provider.search_direct("Duna", "tt1", "movie", 2021)
        assert provider.client.headers["X-Goog-Api-Key"] == "chave-secreta-de-teste"
        for call in provider._get.await_args_list:
            assert "chave-secreta" not in call.args[0] and "key=" not in call.args[0]

    @pytest.mark.asyncio
    async def test_cota_esgotada_pausa_a_fonte(self, monkeypatch):
        from app.scrapers.youtube_video import YouTubeVideoProvider  # noqa: F401

        provider = self._provider(monkeypatch, {}, [])

        async def bloqueado(url, **kwargs):
            provider.last_error = "HTTP 403: provável bloqueio anti-bot/Cloudflare"
            return None

        provider._get = AsyncMock(side_effect=bloqueado)
        assert await provider.search_direct("Duna", "tt1", "movie", 2021) == []
        assert provider.last_error == "YouTube: cota esgotada ou chave inválida"
        assert provider.rate_limited_until > 0

    def test_ytid_invalido_e_recusado(self, monkeypatch):
        provider = self._provider(monkeypatch, {}, [])
        ruim = DirectResult(kind="youtube", target="../../x", title="t", source="s")
        bom = DirectResult(kind="youtube", target="AAAAAAAAAAA", title="t", source="s")
        assert provider.validated([ruim, bom]) == [bom]

    @pytest.mark.asyncio
    async def test_dublado_vem_primeiro_e_cache_e_longo(self, monkeypatch):
        provider = self._provider(monkeypatch, {}, [])
        provider.search_direct = AsyncMock(return_value=[
            DirectResult(kind="youtube", target="AAAAAAAAAAA", title="Duna", source="s",
                         quality="HD", dubbed=False),
            DirectResult(kind="youtube", target="BBBBBBBBBBB", title="Duna", source="s",
                         quality="SD", dubbed=True, audio_languages=["pt-br"]),
        ])
        with (
            patch("app.services.stream_aggregator._build_scraper_list", return_value=[]),
            patch("app.services.stream_aggregator._build_direct_list", return_value=[provider]),
        ):
            aggregator = StreamAggregator()
        memory = _MemoryCache()
        ttls = {}
        original_set = memory.set

        async def record(key, value, ttl=None):
            ttls[key] = ttl
            await original_set(key, value, ttl)

        memory.set = record
        with (
            patch("app.services.stream_aggregator.cache", memory),
            patch.object(StreamAggregator, "_fetch_title", AsyncMock(return_value=("Duna", "Duna"))),
            patch.object(StreamAggregator, "_fetch_year", AsyncMock(return_value=2021)),
        ):
            streams = await aggregator.get_streams(
                "tt1160419", "movie", "req", selected_sources=frozenset({"youtube"})
            )
        assert [s.ytId for s in streams] == ["BBBBBBBBBBB", "AAAAAAAAAAA"]
        assert "Dublado" in streams[0].name and "Dublado" not in streams[1].name
        key = next(k for k in ttls if k.startswith("direct:v1:youtube:") and k.endswith(":tt1160419:movie"))
        assert ttls[key] == 24 * 3600
        assert "infoHash" not in streams[0].model_dump(exclude_none=True)


LINK = "https://www.themoviedb.org/movie/438631-dune/watch?locale=BR"


class TestTmdbWatch:
    def _provider(self, monkeypatch, find, providers):
        from app.models.config import settings
        from app.scrapers.tmdb_watch import TmdbWatchProvider

        monkeypatch.setattr(settings, "TMDB_ACCESS_TOKEN", "token-secreto-de-teste")
        monkeypatch.setattr(settings, "TMDB_WATCH_REGION", "BR")
        provider = TmdbWatchProvider()

        async def fake_get(url, **kwargs):
            return _response(find if "/find/" in url else providers)

        provider._get = AsyncMock(side_effect=fake_get)
        return provider

    FIND = {"movie_results": [{"id": 438631, "title": "Duna", "release_date": "2021-09-15"}]}

    def _region(self, **kinds):
        return {"results": {"BR": {"link": LINK, **kinds}, "US": {"link": "https://x", "free": []}}}

    @staticmethod
    def _p(name, priority=1):
        return {"provider_name": name, "display_priority": priority}

    @pytest.mark.asyncio
    async def test_lista_gratis_e_com_anuncios_e_atribui_o_justwatch(self, monkeypatch):
        provider = self._provider(monkeypatch, self.FIND, self._region(
            free=[self._p("Mercado Play", 2), self._p("Pluto TV", 1)],
            ads=[self._p("Plex", 1), self._p("Pluto TV", 1)],
            flatrate=[self._p("Netflix")], rent=[self._p("Apple TV")],
        ))
        results = await provider.search_direct("", "tt1160419", "movie", None)
        assert len(results) == 1
        r = results[0]
        assert (r.kind, r.target, r.title, r.year) == ("external", LINK, "Duna", 2021)
        assert "Grátis: Pluto TV, Mercado Play" in r.note
        assert "Com anúncios: Plex" in r.note and "Pluto TV" not in r.note.split("anúncios:")[1]
        assert "Netflix" not in r.note and "Apple" not in r.note
        assert "JustWatch" in r.note

    @pytest.mark.asyncio
    async def test_sem_gratis_na_regiao_ou_id_desconhecido_nao_mostra_nada(self, monkeypatch):
        so_assinatura = self._provider(
            monkeypatch, self.FIND, self._region(flatrate=[self._p("Netflix")])
        )
        assert await so_assinatura.search_direct("", "tt1160419", "movie", None) == []
        outra_regiao = self._provider(
            monkeypatch, self.FIND, {"results": {"US": {"link": "https://x", "free": [self._p("Tubi")]}}}
        )
        assert await outra_regiao.search_direct("", "tt1160419", "movie", None) == []
        desconhecido = self._provider(monkeypatch, {"movie_results": []}, {})
        assert await desconhecido.search_direct("", "tt1160419", "movie", None) == []
        assert desconhecido.last_error is None

    @pytest.mark.asyncio
    async def test_serie_usa_tv_e_id_invalido_nao_consulta(self, monkeypatch):
        provider = self._provider(
            monkeypatch,
            {"tv_results": [{"id": 1, "name": "Série", "first_air_date": "2019-01-01"}]},
            self._region(free=[self._p("Pluto TV")]),
        )
        assert len(await provider.search_direct("", "tt0944947", "series", None)) == 1
        urls = [c.args[0] for c in provider._get.await_args_list]
        assert any("/3/tv/1/watch/providers" in u for u in urls)
        provider._get.reset_mock()
        assert await provider.search_direct("", "../../x", "movie", None) == []
        provider._get.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_link_fora_do_tmdb_e_recusado(self, monkeypatch):
        provider = self._provider(monkeypatch, self.FIND, {"results": {"BR": {
            "link": "https://evil.example/watch", "free": [self._p("Pluto TV")]}}})
        assert await provider.search_direct("", "tt1160419", "movie", None) == []

    def test_token_vai_em_cabecalho_e_nunca_na_url(self, monkeypatch):
        provider = self._provider(monkeypatch, self.FIND, {})
        assert provider.client.headers["Authorization"] == "Bearer token-secreto-de-teste"

    @pytest.mark.asyncio
    async def test_token_nao_aparece_nas_urls_consultadas(self, monkeypatch):
        provider = self._provider(monkeypatch, self.FIND, self._region(free=[self._p("Pluto TV")]))
        await provider.search_direct("", "tt1160419", "movie", None)
        for call in provider._get.await_args_list:
            assert "token-secreto" not in call.args[0] and "api_key" not in call.args[0]

    def test_regiao_invalida_cai_para_br_e_sem_token_fica_indisponivel(self, monkeypatch):
        from app.models.config import settings
        from app.scrapers.tmdb_watch import TmdbWatchProvider

        monkeypatch.setattr(settings, "TMDB_ACCESS_TOKEN", "t")
        monkeypatch.setattr(settings, "TMDB_WATCH_REGION", "brasil; drop")
        assert TmdbWatchProvider().region == "BR"
        monkeypatch.setattr(settings, "TMDB_ACCESS_TOKEN", "")
        assert not TmdbWatchProvider.is_configured()

    @pytest.mark.asyncio
    async def test_agregador_nao_busca_titulo_nem_ano_e_formata_externalurl(self, monkeypatch):
        provider = self._provider(monkeypatch, self.FIND, self._region(free=[self._p("Pluto TV")]))
        with (
            patch("app.services.stream_aggregator._build_scraper_list", return_value=[]),
            patch("app.services.stream_aggregator._build_direct_list", return_value=[provider]),
        ):
            aggregator = StreamAggregator()
        fetch_title = AsyncMock(side_effect=AssertionError("não deveria buscar título"))
        fetch_year = AsyncMock(side_effect=AssertionError("não deveria buscar ano"))
        with (
            patch("app.services.stream_aggregator.cache", _MemoryCache()),
            patch.object(StreamAggregator, "_fetch_title", fetch_title),
            patch.object(StreamAggregator, "_fetch_year", fetch_year),
        ):
            streams = await aggregator.get_streams(
                "tt1160419", "movie", "req", selected_sources=frozenset({"tmdbwatch"})
            )
        assert len(streams) == 1
        dumped = streams[0].model_dump(exclude_none=True)
        assert dumped["externalUrl"] == LINK and "url" not in dumped
        assert "Grátis (BR)" in dumped["name"]
        assert "Abre no navegador" in dumped["title"] and "Pluto TV" in dumped["title"]

    @pytest.mark.asyncio
    async def test_fonte_por_titulo_pulada_sem_titulo_nao_cacheia_vazio(self, monkeypatch):
        yt = ArchiveVideoProvider()
        yt.search_direct = AsyncMock(return_value=[])
        with (
            patch("app.services.stream_aggregator._build_scraper_list", return_value=[]),
            patch("app.services.stream_aggregator._build_direct_list", return_value=[yt]),
        ):
            aggregator = StreamAggregator()
        memory = _MemoryCache()
        with (
            patch("app.services.stream_aggregator.cache", memory),
            patch.object(StreamAggregator, "_fetch_title", AsyncMock(return_value=("tt1", "tt1"))),
            patch.object(StreamAggregator, "_fetch_year", AsyncMock(return_value=2021)),
        ):
            await aggregator.get_streams(
                "tt1", "movie", "req", selected_sources=frozenset({"archivevideo"})
            )
        yt.search_direct.assert_not_awaited()
        assert not any(k.startswith("direct:") for k in memory.data)


class TestRevisaoDoPR:
    """Cobre os achados da revisão: prazo, saúde, close, cache, tarefa órfã, cota."""

    @staticmethod
    def _aggregator(*providers):
        with (
            patch("app.services.stream_aggregator._build_scraper_list", return_value=[]),
            patch("app.services.stream_aggregator._build_direct_list", return_value=list(providers)),
        ):
            return StreamAggregator()

    @staticmethod
    def _torrent():
        from app.models.torrent import TorrentResult

        return TorrentResult(
            title="Nosferatu 1922 1080p Dublado", info_hash="a" * 40,
            magnet="magnet:?xt=urn:btih:" + "a" * 40, quality="1080p", source="Teste",
        )

    @pytest.mark.asyncio
    async def test_provedor_lento_nao_atrasa_os_torrents(self, monkeypatch):
        import time

        from app.models.config import settings

        monkeypatch.setattr(settings, "REQUEST_BUDGET_SECONDS", 2.2)
        provider = ArchiveVideoProvider()

        async def trava(*args):
            await asyncio.sleep(30)

        provider.search_direct = trava
        aggregator = self._aggregator(provider)
        with (
            patch("app.services.stream_aggregator.cache", _MemoryCache()),
            patch.object(StreamAggregator, "_fetch_title", AsyncMock(return_value=("N", "N"))),
            patch.object(StreamAggregator, "_fetch_year", AsyncMock(return_value=1922)),
            patch.object(StreamAggregator, "_search_and_cache", AsyncMock(return_value=[self._torrent()])),
        ):
            t0 = time.monotonic()
            streams = await aggregator.get_streams(
                "tt0013442", "movie", "req", selected_sources=frozenset({"yts", "archivevideo"})
            )
            elapsed = time.monotonic() - t0
        assert elapsed < 3.0
        assert [bool(s.infoHash) for s in streams] == [True]
        assert aggregator.source_health[provider.name]["consecutive_failures"] == 1

    @pytest.mark.asyncio
    async def test_prazo_externo_corta_a_tarefa_direta_inteira(self, monkeypatch):
        import time

        from app.models.config import settings

        monkeypatch.setattr(settings, "REQUEST_BUDGET_SECONDS", 2.2)
        aggregator = self._aggregator(ArchiveVideoProvider())
        cancelada = {"sim": False}

        async def trava(*args, **kwargs):
            try:
                await asyncio.sleep(30)
            except asyncio.CancelledError:
                cancelada["sim"] = True
                raise

        with (
            patch.object(StreamAggregator, "_direct_streams", trava),
            patch.object(StreamAggregator, "_search_and_cache", AsyncMock(return_value=[self._torrent()])),
            patch("app.services.stream_aggregator.cache", _MemoryCache()),
        ):
            t0 = time.monotonic()
            streams = await aggregator.get_streams(
                "tt1", "movie", "req", selected_sources=frozenset({"yts", "archivevideo"})
            )
        assert time.monotonic() - t0 < 3.0
        assert len(streams) == 1 and cancelada["sim"]

    def test_health_inclui_fontes_diretas_e_marca_nao_configurada(self, monkeypatch):
        from app.models.config import settings

        monkeypatch.setattr(settings, "YOUTUBE_API_KEY", "")
        monkeypatch.setattr(settings, "TMDB_ACCESS_TOKEN", "")
        aggregator = self._aggregator(ArchiveVideoProvider())
        by_id = {item["id"]: item for item in aggregator.get_source_health()}
        assert {"archivevideo", "commonsvideo", "youtube", "tmdbwatch"} <= set(by_id)
        assert by_id["archivevideo"]["status"] == "not_checked"
        assert by_id["youtube"]["status"] == "not_configured"
        assert by_id["tmdbwatch"]["status"] == "not_configured"
        assert by_id["commonsvideo"]["enabled"] is True

    def test_health_reflete_a_telemetria_da_fonte_direta(self):
        provider = ArchiveVideoProvider()
        aggregator = self._aggregator(provider)
        aggregator._registrar_falha(
            aggregator.source_health[provider.name], "timeout", "unavailable"
        )
        item = next(i for i in aggregator.get_source_health() if i["id"] == "archivevideo")
        assert item["status"] == "unavailable" and item["last_error"] == "timeout"

    @pytest.mark.asyncio
    async def test_close_fecha_tambem_os_provedores_diretos(self):
        direto = ArchiveVideoProvider()
        direto.close = AsyncMock()
        aggregator = self._aggregator(direto)
        torrent_scraper = MagicMock()
        torrent_scraper.close = AsyncMock()
        aggregator.scrapers = [torrent_scraper]
        await aggregator.close()
        direto.close.assert_awaited_once()
        torrent_scraper.close.assert_awaited_once()

    def test_cache_muda_com_a_regiao_do_tmdb_e_com_os_canais_do_youtube(self, monkeypatch):
        from app.models.config import settings
        from app.scrapers.tmdb_watch import TmdbWatchProvider
        from app.scrapers.youtube_video import YouTubeVideoProvider

        monkeypatch.setattr(settings, "TMDB_ACCESS_TOKEN", "t")
        monkeypatch.setattr(settings, "YOUTUBE_API_KEY", "k")
        key = StreamAggregator._direct_cache_key

        monkeypatch.setattr(settings, "TMDB_WATCH_REGION", "BR")
        br = key(TmdbWatchProvider(), "tt1", "movie")
        monkeypatch.setattr(settings, "TMDB_WATCH_REGION", "PT")
        assert key(TmdbWatchProvider(), "tt1", "movie") != br
        assert br == "direct:v1:tmdbwatch:BR:tt1:movie"

        monkeypatch.setattr(settings, "YOUTUBE_CHANNEL_IDS", CANAL)
        a = key(YouTubeVideoProvider(), "tt1", "movie")
        monkeypatch.setattr(settings, "YOUTUBE_CHANNEL_IDS", CANAL_2)
        assert key(YouTubeVideoProvider(), "tt1", "movie") != a

        assert key(ArchiveVideoProvider(), "tt1", "movie") == "direct:v1:archivevideo:tt1:movie"

    @pytest.mark.asyncio
    async def test_excecao_depois_da_busca_cancela_a_tarefa_direta(self):
        # A falha acontece DEPOIS da busca de torrents, no laço de formatação:
        # é o caso que antes deixava a tarefa direta órfã.
        aggregator = self._aggregator(ArchiveVideoProvider())
        estado = {"cancelada": False, "iniciada": asyncio.Event()}

        async def longa(*args, **kwargs):
            estado["iniciada"].set()
            try:
                await asyncio.sleep(30)
            except asyncio.CancelledError:
                estado["cancelada"] = True
                raise

        async def busca(*args, **kwargs):
            await estado["iniciada"].wait()  # garante que a tarefa direta já começou
            return [self._torrent()]

        def quebra(*args, **kwargs):
            raise RuntimeError("falha inesperada")

        with (
            patch.object(StreamAggregator, "_direct_streams", longa),
            patch.object(StreamAggregator, "_search_and_cache", busca),
            patch("app.services.stream_aggregator._p2p_safe_for_request", quebra),
            patch("app.services.stream_aggregator.cache", _MemoryCache()),
            pytest.raises(RuntimeError),
        ):
            await aggregator.get_streams(
                "tt1", "movie", "req", selected_sources=frozenset({"yts", "archivevideo"})
            )
        await asyncio.sleep(0)
        assert estado["cancelada"]

    @pytest.mark.asyncio
    async def test_ano_fica_no_cache_como_dict_e_nao_repete_a_chamada(self):
        aggregator = self._aggregator()
        memory = _MemoryCache()
        chamadas = {"n": 0}

        class _Client:
            def __init__(self, *a, **k): ...
            async def __aenter__(self): return self
            async def __aexit__(self, *a): return False

            async def get(self, url):
                chamadas["n"] += 1
                resp = MagicMock(status_code=200)
                resp.json.return_value = {"meta": {"year": "2021"}}
                return resp

        with patch("app.services.stream_aggregator.cache", memory), patch("httpx.AsyncClient", _Client):
            assert await aggregator._fetch_year("tt1160419", "movie", 4.0) == 2021
            assert await aggregator._fetch_year("tt1160419", "movie", 4.0) == 2021
        assert chamadas["n"] == 1
        assert memory.data["meta_year:v1:tt1160419"] == {"year": 2021}

    @pytest.mark.asyncio
    async def test_cota_esgotada_vira_cooldown_persistido_e_a_fonte_e_pulada(self):
        import time

        provider = ArchiveVideoProvider()

        async def esgota(*args):
            provider.last_error = "YouTube: cota esgotada ou chave inválida"
            provider.rate_limited_until = time.monotonic() + 3600
            return []

        provider.search_direct = AsyncMock(side_effect=esgota)
        aggregator = self._aggregator(provider)
        memory = _MemoryCache()
        with (
            patch("app.services.stream_aggregator.cache", memory),
            patch.object(StreamAggregator, "_fetch_title", AsyncMock(return_value=("N", "N"))),
            patch.object(StreamAggregator, "_fetch_year", AsyncMock(return_value=1922)),
        ):
            for _ in range(2):
                await aggregator.get_streams(
                    "tt1", "movie", "req", selected_sources=frozenset({"archivevideo"})
                )
        assert provider.search_direct.await_count == 1  # a 2ª requisição pulou a fonte
        assert aggregator.source_health[provider.name]["skip_until"] > time.monotonic()
        snapshot = memory.data["source_health:v1"][provider.name]
        assert snapshot["skip_until_wall"] > time.time()
        assert not any(k.startswith("direct:") for k in memory.data)

    def test_titulo_exibido_do_youtube_e_o_do_filme(self):
        import app.scrapers.youtube_video as yt

        assert not hasattr(yt, "normalize_title_for_display")


class TestTituloDoStream:
    @pytest.mark.parametrize(
        "titulo",
        ["Nosferatu", "Nosferatu (1922)", "Nosferatu ( 1922)", "Nosferatu [1922]"],
    )
    def test_ano_aparece_uma_so_vez(self, titulo):
        from app.services.labeler import build_direct_title

        result = DirectResult(target="https://archive.org/x.mp4", title=titulo, source="s", year=1922)
        assert build_direct_title(result).splitlines()[-1] == "Nosferatu (1922)"

    def test_titulo_que_e_so_um_ano_nao_fica_vazio(self):
        from app.services.labeler import build_direct_title

        result = DirectResult(target="https://archive.org/x.mp4", title="(1984)", source="s", year=1984)
        assert build_direct_title(result).splitlines()[-1] == "(1984) (1984)"

    def test_sem_ano_mantem_o_titulo(self):
        from app.services.labeler import build_direct_title

        result = DirectResult(target="https://archive.org/x.mp4", title="Curta", source="s")
        assert build_direct_title(result).splitlines()[-1] == "Curta"
