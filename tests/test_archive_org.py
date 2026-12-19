import asyncio
import hashlib
from unittest.mock import AsyncMock, MagicMock, patch
from urllib.parse import parse_qs, urlsplit

import pytest

from app.scrapers.archive_org import ArchiveOrgScraper, _main_video
from app.scrapers.bencode import parse_torrent


def _bstr(s: bytes) -> bytes:
    return str(len(s)).encode() + b":" + s


def _build_test_torrent(
    announce: bytes = b"udp://tracker.example.com:80",
    announce_list: list[list[bytes]] | None = None,
    name: bytes = b"filme.teste.mp4",
) -> tuple[bytes, bytes]:
    """Monta um .torrent bencode válido à mão e retorna (bytes, bytes_do_info)."""
    info = (
        b"d"
        + _bstr(b"length") + b"i123e"
        + _bstr(b"name") + _bstr(name)
        + _bstr(b"piece length") + b"i16384e"
        + _bstr(b"pieces") + _bstr(b"A" * 20)
        + b"e"
    )

    body = _bstr(b"announce") + _bstr(announce)

    if announce_list is not None:
        lista = b"l"
        for grupo in announce_list:
            lista += b"l" + b"".join(_bstr(u) for u in grupo) + b"e"
        lista += b"e"
        body += _bstr(b"announce-list") + lista

    body += _bstr(b"info") + info

    torrent = b"d" + body + b"e"
    return torrent, info


class TestBencodeParseTorrent:
    def test_extrai_info_hash_correto(self):
        torrent_bytes, info_bytes = _build_test_torrent()
        esperado = hashlib.sha1(info_bytes).hexdigest()

        top, info_hash = parse_torrent(torrent_bytes)

        assert info_hash == esperado
        assert top[b"announce"] == b"udp://tracker.example.com:80"

    def test_extrai_announce_list(self):
        torrent_bytes, _ = _build_test_torrent(
            announce_list=[[b"udp://tracker1.example.com:80"], [b"udp://tracker2.example.com:80"]]
        )

        top, info_hash = parse_torrent(torrent_bytes)

        assert info_hash is not None
        assert top[b"announce-list"] == [
            [b"udp://tracker1.example.com:80"],
            [b"udp://tracker2.example.com:80"],
        ]

    def test_dados_invalidos_nao_estouram_excecao_incomum(self):
        top, info_hash = parse_torrent(b"nao e bencode valido")
        assert info_hash is None
        assert top == {}

    def test_dict_sem_chave_info_retorna_hash_none(self):
        torrent = b"d" + _bstr(b"announce") + _bstr(b"udp://x") + b"e"
        top, info_hash = parse_torrent(torrent)
        assert info_hash is None
        assert top[b"announce"] == b"udp://x"


@pytest.mark.parametrize("name", [
    b"Sintel_Documentary_by_Ali.avi", b"filme.y4m.xz", b"trailer.MP4", b"filme.iso",
])
def test_recusa_extra_ou_formato_inadequado(name):
    assert _main_video({b"files": [
        {b"path": [b"clip.mp4"], b"length": 100},
        {b"path": [name], b"length": 500},
    ]}) is None


def test_indice_original_do_video_em_subpasta():
    info = {b"files": [
        {b"path": [b"cover.jpg"], b"length": 100},
        {b"path": [b"data", b"FILME.MKV"], b"length": 500},
        {b"path": [b"extras.mp4"], b"length": 20},
    ]}
    assert _main_video(info) == (1, 500)


class TestArchiveOrgScraper:
    @pytest.mark.parametrize("partial", [True, False])
    async def test_prazo_interno_preserva_prontos_e_cancela_pendentes(self, partial):
        scraper = ArchiveOrgScraper()
        scraper.SEARCH_SECONDS = .15
        response = MagicMock()
        response.json.return_value = {"response": {"docs": [
            {"identifier": item, "title": "Sintel"} for item in ("rapido", "lento")
        ]}}
        closed = asyncio.Event()
        ready = MagicMock()

        async def extract(identifier, title):
            if identifier == "rapido":
                return ready if partial else None
            try:
                await asyncio.Event().wait()
            finally:
                closed.set()

        try:
            with (
                patch.object(scraper, "_get", AsyncMock(return_value=response)),
                patch.object(scraper, "_extrair_torrent", extract),
            ):
                results = await scraper.search("Sintel", "tt1727587", "movie")
            assert closed.is_set()
            assert results == ([ready] if partial else [])
            assert bool(scraper.last_error) == (not partial)
        finally:
            await scraper.close()

    async def test_filtra_torrent_e_licencas_com_url_completa(self):
        scraper = ArchiveOrgScraper()
        response = MagicMock()
        response.json.return_value = {"response": {"docs": []}}
        try:
            with patch.object(scraper, "_get", AsyncMock(return_value=response)) as get:
                assert await scraper.search('Filme "A"', "tt1254207", "movie") == []
            params = parse_qs(urlsplit(get.await_args.args[0]).query)
            query = params["q"][0]
            assert r'title:("Filme \"A\"")' in query
            assert 'format:"Archive BitTorrent"' in query
            assert r'http\:\/\/creativecommons.org\/*' in query
            assert r'https\:\/\/creativecommons.org\/*' in query
            assert params["sort[]"] == ["downloads desc"]
            assert scraper.last_error is None
        finally:
            await scraper.close()

    @pytest.mark.parametrize("data", [
        {"error": "[BACKEND_ERROR]", "response": {"docs": []}},
        {"response": {"docs": None}},
        [],
    ])
    async def test_erro_em_http_200_nao_conta_como_vazio(self, data):
        scraper = ArchiveOrgScraper()
        response = MagicMock()
        response.json.return_value = data
        try:
            with patch.object(scraper, "_get", AsyncMock(return_value=response)):
                assert await scraper.search("Filme", "tt1254207", "movie") == []
            assert scraper.last_error
        finally:
            await scraper.close()

    async def test_json_invalido_marca_erro(self):
        scraper = ArchiveOrgScraper()
        response = MagicMock()
        response.json.side_effect = ValueError("JSON inválido")
        try:
            with patch.object(scraper, "_get", AsyncMock(return_value=response)):
                assert await scraper.search("Filme", "tt1254207", "movie") == []
            assert scraper.last_error
        finally:
            await scraper.close()

    @pytest.mark.asyncio
    async def test_filme_busca_e_monta_magnet_com_trackers(self):
        scraper = ArchiveOrgScraper()
        torrent_bytes, info_bytes = _build_test_torrent(
            announce_list=[[b"udp://tracker1.example.com:80"]]
        )
        esperado_hash = hashlib.sha1(info_bytes).hexdigest()

        search_response = MagicMock()
        search_response.json.return_value = {
            "response": {
                "docs": [{"identifier": "night_of_the_living_dead_1968", "title": "Night of the Living Dead"}]
            }
        }
        with (
            patch.object(scraper, "_get", AsyncMock(return_value=search_response)) as search_get,
            patch.object(
                scraper, "_get_bytes_limited", AsyncMock(return_value=torrent_bytes)
            ) as limited_get,
        ):
            resultados = await scraper.search(
                "Night of the Living Dead", "tt0063350", "movie"
            )

        limited_get.assert_awaited_once()
        search_url = search_get.await_args.args[0]
        assert "licenseurl" in search_url
        assert "year%3A%5B%2A%20TO%201930%5D" in search_url

        assert len(resultados) == 1
        torrent = resultados[0]
        assert torrent.info_hash == esperado_hash
        assert torrent.source == "Internet Archive"
        assert f"urn:btih:{esperado_hash}" in torrent.magnet
        assert "tr=udp" in torrent.magnet
        await scraper.close()

    @pytest.mark.asyncio
    async def test_serie_retorna_vazio(self):
        """IA não separa por episódio de forma confiável — escopo só filme por ora."""
        scraper = ArchiveOrgScraper()
        resultados = await scraper.search("Show", "tt1234567", "series", season=1, episode=2)
        assert resultados == []
        await scraper.close()

    @pytest.mark.asyncio
    async def test_titulo_irrelevante_e_descartado(self):
        scraper = ArchiveOrgScraper()
        search_response = MagicMock()
        search_response.json.return_value = {
            "response": {"docs": [{"identifier": "algo_sem_relacao", "title": "Completamente Sem Relação"}]}
        }

        with patch.object(scraper, "_get", AsyncMock(return_value=search_response)) as get_mock:
            resultados = await scraper.search("Interstellar", "tt0816692", "movie")

        assert resultados == []
        # Só chamou a busca — não tentou baixar torrent de um item irrelevante.
        assert get_mock.await_count == 1
        await scraper.close()

    @pytest.mark.asyncio
    async def test_titulo_apenas_parcial_e_descartado(self):
        """Evita que Matrix aceite Matrix Reloaded ou vídeos sobre a franquia."""
        scraper = ArchiveOrgScraper()
        search_response = MagicMock()
        search_response.json.return_value = {
            "response": {
                "docs": [
                    {"identifier": "matrix_reloaded", "title": "Matrix Reloaded"},
                    {"identifier": "making_the_matrix", "title": "Making The Matrix"},
                ]
            }
        }

        with patch.object(scraper, "_get", AsyncMock(return_value=search_response)):
            with patch.object(scraper, "_extrair_torrent", AsyncMock()) as extrair:
                resultados = await scraper.search("Matrix", "tt0133093", "movie")

        assert resultados == []
        extrair.assert_not_awaited()
        await scraper.close()

    @pytest.mark.asyncio
    async def test_busca_sem_resposta_retorna_vazio(self):
        scraper = ArchiveOrgScraper()
        with patch.object(scraper, "_get", AsyncMock(return_value=None)):
            resultados = await scraper.search("Qualquer", "tt0000000", "movie")
        assert resultados == []
        await scraper.close()
