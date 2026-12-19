"""Biblioteca pessoal no Drive — etapa 2: índice, casamento de nomes e integração."""

import asyncio
import logging
from unittest.mock import AsyncMock, patch

import httpx
import pytest

from app.models.torrent import TorrentResult
from app.services.drive_library import (
    FILES_URL,
    DriveFile,
    DriveLibrary,
    DriveLibraryError,
    match_library,
    title_part,
    to_result,
)
from app.services.google_drive import DriveAuthError
from app.services.stream_aggregator import StreamAggregator

CONN = "A" * 32
FILE_ID = "1AbCdEfGhIjKlMnOpQrStUvWxYz"


def f(name, *, folders=(), size=2 * 1024**3, height=None, id=None):
    return DriveFile(
        id=id or FILE_ID, name=name, size=size, height=height, folders=tuple(folders)
    )


def movie(files, titles=("The Matrix",), year=1999):
    return match_library(files, titles=list(titles), year=year, type="movie")


def show(files, season, episode, titles=("Breaking Bad",)):
    return match_library(
        files, titles=list(titles), year=None, type="series", season=season, episode=episode
    )


class TestLeituraDoNome:
    @pytest.mark.parametrize(
        ("name", "expected"),
        [
            ("The.Matrix.1999.1080p.BluRay.x264-GRP.mkv", ("the matrix", 1999)),
            ("1917 (2019) 1080p.mkv", ("1917", 2019)),
            ("S01E02.mkv", ("", None)),
            ("Nosferatu (1922).mp4", ("nosferatu", 1922)),
            ("Cidade de Deus.2002.Dublado.mkv", ("cidade de deus", 2002)),
            ("Interestelar [2014] 4K.mkv", ("interestelar", 2014)),
            ("Breaking Bad - S01E01 - Pilot.mkv", ("breaking bad", None)),
        ],
    )
    def test_titulo_e_ano(self, name, expected):
        assert title_part(name) == expected


class TestCasamentoDeFilmes:
    def test_titulo_exato_e_ano_certo(self):
        found = movie([f("The.Matrix.1999.1080p.mkv")])
        assert [x.name for x in found] == ["The.Matrix.1999.1080p.mkv"]

    def test_remake_com_ano_diferente_nao_casa(self):
        assert movie([f("Nosferatu.2024.mkv")], titles=("Nosferatu",), year=1922) == []

    def test_sem_ano_no_nome_aceita_mas_depois_dos_com_ano(self):
        sem_ano = f("The Matrix.mkv", id="B" * 12)
        com_ano = f("The Matrix 1999.mkv", id="C" * 12)
        found = movie([sem_ano, com_ano])
        assert [x.id for x in found] == [com_ano.id, sem_ano.id]

    def test_titulo_parcial_ou_sequencia_nao_casa(self):
        files = [f("The Matrix Reloaded 2003.mkv"), f("Matrix.1999.mkv"), f("Neo.mkv")]
        assert movie(files) == []

    def test_titulo_ptbr_tambem_casa(self):
        found = movie([f("Cidade de Deus 2002.mkv")], titles=("City of God", "Cidade de Deus"), year=2002)
        assert len(found) == 1

    def test_pasta_nomeia_o_filme(self):
        found = movie([f("video.mkv", folders=("The Matrix (1999)", "Filmes"))])
        assert len(found) == 1

    def test_ano_da_pasta_mae_nao_data_o_filme(self):
        # "Natal 2019" não nomeia a obra, então não pode rejeitar um filme de 1990.
        files = [f("Home Alone.mkv", folders=("Natal 2019",))]
        assert movie(files, titles=("Home Alone",), year=1990)

    def test_extras_e_episodios_ficam_de_fora(self):
        files = [
            f("The Matrix 1999 trailer.mkv"),
            f("The Matrix 1999 sample.mkv"),
            f("The Matrix S01E01 1999.mkv"),
        ]
        assert movie(files) == []

    def test_sem_ano_esperado_nao_mostra_nada(self):
        assert movie([f("The Matrix.mkv")], year=None) == []

    def test_ordena_por_resolucao_e_tamanho(self):
        small = f("The Matrix 1999 720p.mkv", id="D" * 12, height=720, size=1)
        big = f("The Matrix 1999 4k.mkv", id="E" * 12, height=2160, size=1)
        assert [x.id for x in movie([small, big])] == [big.id, small.id]


class TestCasamentoDeSeries:
    def test_episodio_explicito_com_titulo_no_arquivo(self):
        files = [f("Breaking Bad - S01E02.mkv"), f("Breaking Bad - S01E03.mkv", id="B" * 12)]
        assert [x.name for x in show(files, 1, 2)] == ["Breaking Bad - S01E02.mkv"]

    def test_titulo_vem_da_pasta_quando_o_arquivo_so_tem_o_episodio(self):
        files = [f("S02E05.mkv", folders=("Temporada 2", "Breaking Bad"))]
        assert len(show(files, 2, 5)) == 1

    def test_pasta_de_temporada_mais_episodio_solto(self):
        files = [f("E07 - Titulo.mkv", folders=("Season 3", "Breaking Bad"))]
        assert len(show(files, 3, 7)) == 1

    def test_outra_serie_ou_episodio_nao_casa(self):
        files = [
            f("Better Call Saul S01E02.mkv"),
            f("Breaking Bad S01E02.mkv", id="B" * 12),
        ]
        assert show(files, 1, 3) == []
        assert [x.id for x in show(files, 1, 2)] == ["B" * 12]

    def test_ano_nao_conta_em_series(self):
        assert len(show([f("Breaking Bad 2008 S01E01.mkv")], 1, 1)) == 1

    def test_pasta_da_serie_sem_marcador_de_episodio_nao_casa(self):
        assert show([f("Extras.mkv", folders=("Breaking Bad",))], 1, 1) == []


class TestResultado:
    def test_abre_no_drive_com_rotulo_da_biblioteca(self):
        entry = f("Filme.1999.Dublado.1080p.mkv", folders=("Filmes",), height=1080)
        result = to_result(entry)
        assert result.kind == "external"
        assert result.target == f"https://drive.google.com/file/d/{FILE_ID}/view"
        assert result.license == "Minha biblioteca"
        assert result.quality == "1080p"
        assert result.dubbed is True
        assert result.size == "2.0 GB"
        assert result.source == "Google Drive · Filmes"

    def test_id_malformado_e_descartado(self):
        assert to_result(f("x.mkv", id="../../etc")) is None


# ── índice (Drive simulado) ──


class FakeAuth:
    def __init__(self):
        self.tokens_requested = 0
        self.dropped = 0
        self.fail = False

    async def access_token(self, connection_id):
        if self.fail:
            raise DriveAuthError("revogada")
        self.tokens_requested += 1
        return f"tok-{self.tokens_requested}"

    def drop_access_token(self, connection_id):
        self.dropped += 1


class FakeDrive:
    def __init__(self):
        self.requests: list[httpx.Request] = []
        self.unauthorized_once = False
        self.status = 200
        self.delay = 0.0
        self.videos = [
            {"id": "V1" * 6, "name": "S01E01.mkv", "size": "100", "parents": ["F2"],
             "videoMediaMetadata": {"width": 1920, "height": 1080}},
            {"id": "V2" * 6, "name": "Filme.1999.mkv", "parents": []},
        ]
        self.folders = [
            {"id": "F2", "name": "Temporada 1", "parents": ["F1"]},
            {"id": "F1", "name": "Breaking Bad", "parents": ["ROOT"]},
        ]

    async def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.unauthorized_once:
            self.unauthorized_once = False
            return httpx.Response(401)
        if self.status != 200:
            return httpx.Response(self.status)
        query = request.url.params["q"]
        items = self.folders if "vnd.google-apps.folder" in query else self.videos
        token = request.url.params.get("pageToken")
        if len(items) > 1 and token is None:
            return httpx.Response(200, json={"files": items[:1], "nextPageToken": "p2"})
        if token == "p2":
            return httpx.Response(200, json={"files": items[1:]})
        return httpx.Response(200, json={"files": items})


def make_library(drive: FakeDrive, auth: FakeAuth | None = None):
    return DriveLibrary(
        client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(drive.handler)),
        auth=auth or FakeAuth(),
    )


class TestIndice:
    @pytest.mark.asyncio
    async def test_monta_com_paginas_e_caminho_de_pastas(self):
        drive = FakeDrive()
        library = make_library(drive)
        index = await library.index(CONN)

        by_name = {e.name: e for e in index}
        assert by_name["S01E01.mkv"].folders == ("Temporada 1", "Breaking Bad")
        assert by_name["S01E01.mkv"].height == 1080
        assert by_name["S01E01.mkv"].size == 100
        assert by_name["Filme.1999.mkv"].folders == ()
        # Duas páginas de vídeos e duas de pastas.
        assert len(drive.requests) == 4
        assert all(str(r.url).startswith(FILES_URL) for r in drive.requests)
        assert all(r.headers["authorization"].startswith("Bearer tok-") for r in drive.requests)

    @pytest.mark.asyncio
    async def test_indice_fica_em_memoria_por_um_tempo(self):
        drive = FakeDrive()
        library = make_library(drive)
        await library.index(CONN)
        calls = len(drive.requests)
        await library.index(CONN)
        assert len(drive.requests) == calls

    @pytest.mark.asyncio
    async def test_pedidos_simultaneos_montam_uma_vez(self):
        drive = FakeDrive()
        drive.delay = 0.05
        library = make_library(drive)
        await asyncio.gather(*(library.index(CONN) for _ in range(5)))
        assert len(drive.requests) == 4

    @pytest.mark.asyncio
    async def test_prazo_estourado_nao_cancela_a_montagem(self):
        drive = FakeDrive()
        drive.delay = 0.1
        library = make_library(drive)
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(library.index(CONN), timeout=0.05)
        await asyncio.sleep(0.6)
        calls = len(drive.requests)
        index = await library.index(CONN)  # já pronto: sem novas chamadas
        assert len(index) == 2
        assert len(drive.requests) == calls

    @pytest.mark.asyncio
    async def test_401_renova_o_token_e_tenta_de_novo(self):
        drive = FakeDrive()
        drive.unauthorized_once = True
        auth = FakeAuth()
        library = make_library(drive, auth)
        assert len(await library.index(CONN)) == 2
        assert auth.dropped == 1

    @pytest.mark.asyncio
    async def test_erro_do_drive_nao_fica_em_cache(self):
        drive = FakeDrive()
        drive.status = 500
        library = make_library(drive)
        with pytest.raises(DriveLibraryError, match="HTTP 500"):
            await library.index(CONN)
        drive.status = 200
        assert len(await library.index(CONN)) == 2

    @pytest.mark.asyncio
    async def test_conexao_revogada_vira_erro_da_biblioteca(self):
        auth = FakeAuth()
        auth.fail = True
        library = make_library(FakeDrive(), auth)
        with pytest.raises(DriveLibraryError):
            await library.index(CONN)

    @pytest.mark.asyncio
    async def test_forget_apaga_o_indice(self):
        drive = FakeDrive()
        library = make_library(drive)
        await library.index(CONN)
        library.forget(CONN)
        calls = len(drive.requests)
        await library.index(CONN)
        assert len(drive.requests) > calls

    @pytest.mark.asyncio
    async def test_log_nao_contem_nomes_de_arquivo(self, caplog):
        caplog.set_level(logging.DEBUG)
        library = make_library(FakeDrive())
        await library.index(CONN)
        await library.find(CONN, titles=["Breaking Bad"], year=None, type="series", season=1, episode=1)
        assert "S01E01" not in caplog.text
        assert "Breaking Bad" not in caplog.text


# ── integração com o agregador ──


class _MemoryCache:
    def __init__(self):
        self.data = {}

    async def get(self, key):
        return self.data.get(key)

    async def set(self, key, value, ttl=None):
        self.data[key] = value

    async def delete(self, key):
        self.data.pop(key, None)


def _torrent():
    return TorrentResult(
        title="The Matrix 1999 1080p", info_hash="a" * 40,
        magnet="magnet:?xt=urn:btih:" + "a" * 40, quality="1080p", source="Teste",
    )


def _aggregator():
    with (
        patch("app.services.stream_aggregator._build_scraper_list", return_value=[]),
        patch("app.services.stream_aggregator._build_direct_list", return_value=[]),
    ):
        return StreamAggregator()


class TestAgregador:
    @pytest.mark.asyncio
    async def test_arquivo_do_drive_vem_antes_dos_torrents(self):
        aggregator = _aggregator()
        library = make_library(FakeDrive())
        library._indexes.clear()
        drive_files = [f("The Matrix 1999.mkv", folders=("Filmes",), height=1080)]
        library.index = AsyncMock(return_value=drive_files)
        with (
            patch("app.services.stream_aggregator.drive_library", library),
            patch("app.services.stream_aggregator.cache", _MemoryCache()),
            patch.object(StreamAggregator, "_fetch_title", AsyncMock(return_value=("The Matrix", "Matrix"))),
            patch.object(StreamAggregator, "_fetch_year", AsyncMock(return_value=1999)),
            patch.object(StreamAggregator, "_search_and_cache", AsyncMock(return_value=[_torrent()])),
        ):
            streams = await aggregator.get_streams(
                "tt0133093", "movie", "req", drive_connection_id=CONN
            )
        assert streams[0].externalUrl == f"https://drive.google.com/file/d/{FILE_ID}/view"
        assert "Minha biblioteca" in streams[0].name
        assert streams[1].infoHash is not None

    @pytest.mark.asyncio
    async def test_sem_conexao_o_drive_nao_e_consultado(self):
        aggregator = _aggregator()
        library = AsyncMock()
        with (
            patch("app.services.stream_aggregator.drive_library", library),
            patch("app.services.stream_aggregator.cache", _MemoryCache()),
            patch.object(StreamAggregator, "_fetch_title", AsyncMock(return_value=("The Matrix", "Matrix"))),
            patch.object(StreamAggregator, "_fetch_year", AsyncMock(return_value=1999)),
            patch.object(StreamAggregator, "_search_and_cache", AsyncMock(return_value=[_torrent()])),
        ):
            streams = await aggregator.get_streams("tt0133093", "movie", "req")
        library.find.assert_not_called()
        assert [s.externalUrl for s in streams] == [None]

    @pytest.mark.asyncio
    async def test_falha_do_drive_nao_derruba_os_torrents(self):
        aggregator = _aggregator()
        library = AsyncMock()
        library.find.side_effect = DriveLibraryError("Drive respondeu HTTP 500")
        with (
            patch("app.services.stream_aggregator.drive_library", library),
            patch("app.services.stream_aggregator.cache", _MemoryCache()),
            patch.object(StreamAggregator, "_fetch_title", AsyncMock(return_value=("The Matrix", "Matrix"))),
            patch.object(StreamAggregator, "_fetch_year", AsyncMock(return_value=1999)),
            patch.object(StreamAggregator, "_search_and_cache", AsyncMock(return_value=[_torrent()])),
        ):
            streams = await aggregator.get_streams(
                "tt0133093", "movie", "req", drive_connection_id=CONN
            )
        assert len(streams) == 1 and streams[0].infoHash

    @pytest.mark.asyncio
    async def test_drive_lento_nao_atrasa_os_torrents(self, monkeypatch):
        import time

        from app.models.config import settings

        monkeypatch.setattr(settings, "REQUEST_BUDGET_SECONDS", 2.2)
        aggregator = _aggregator()
        library = AsyncMock()

        async def trava(*args, **kwargs):
            await asyncio.sleep(30)

        library.find.side_effect = trava
        with (
            patch("app.services.stream_aggregator.drive_library", library),
            patch("app.services.stream_aggregator.cache", _MemoryCache()),
            patch.object(StreamAggregator, "_fetch_title", AsyncMock(return_value=("The Matrix", "Matrix"))),
            patch.object(StreamAggregator, "_fetch_year", AsyncMock(return_value=1999)),
            patch.object(StreamAggregator, "_search_and_cache", AsyncMock(return_value=[_torrent()])),
        ):
            t0 = time.monotonic()
            streams = await aggregator.get_streams(
                "tt0133093", "movie", "req", drive_connection_id=CONN
            )
        assert time.monotonic() - t0 < 3.5
        assert len(streams) == 1 and streams[0].infoHash

    @pytest.mark.asyncio
    async def test_serie_usa_temporada_e_episodio(self):
        aggregator = _aggregator()
        library = AsyncMock()
        library.find.return_value = []
        with (
            patch("app.services.stream_aggregator.drive_library", library),
            patch("app.services.stream_aggregator.cache", _MemoryCache()),
            patch.object(StreamAggregator, "_fetch_title", AsyncMock(return_value=("Breaking Bad", "Breaking Bad"))),
            patch.object(StreamAggregator, "_search_and_cache", AsyncMock(return_value=[])),
        ):
            await aggregator.get_streams(
                "tt0903747", "series", "req", season=2, episode=5, drive_connection_id=CONN
            )
        kwargs = library.find.await_args.kwargs
        assert (kwargs["season"], kwargs["episode"], kwargs["type"]) == (2, 5, "series")
        assert kwargs["year"] is None

    @pytest.mark.asyncio
    async def test_configuracao_repassa_a_conexao_ao_agregador(self):
        from httpx import ASGITransport, AsyncClient

        from app.main import app
        from app.services.configuration_store import PrivateConfiguration

        private = PrivateConfiguration("", False, ("yts",), "any", CONN)
        with (
            patch("app.routes.configurations.configuration_store.get", AsyncMock(return_value=private)),
            patch("app.routes.stream.aggregator.get_streams", AsyncMock(return_value=[])) as get_streams,
        ):
            async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
                response = await client.get(f"/config/{'B' * 32}/stream/movie/tt0133093.json")
        assert response.status_code == 200
        assert get_streams.await_args.kwargs["drive_connection_id"] == CONN
