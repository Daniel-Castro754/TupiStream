from unittest.mock import AsyncMock, MagicMock

import pytest

from app.models.torrent import TorrentResult
from app.scrapers.apache_torrent import ApacheTorrentScraper
from app.scrapers.comando_filmes import ComandoFilmesScraper

SCRAPER_CLASSES = [ApacheTorrentScraper, ComandoFilmesScraper]


@pytest.mark.parametrize("scraper_cls", SCRAPER_CLASSES)
class TestDeteccaoDeQualidade:
    def test_4k(self, scraper_cls):
        s = scraper_cls()
        assert s._detectar_qualidade("Filme.2026.4K.HDR") == "4K"

    def test_2160p_tambem_conta_como_4k(self, scraper_cls):
        s = scraper_cls()
        assert s._detectar_qualidade("Filme.2026.2160p") == "4K"

    def test_1080p(self, scraper_cls):
        s = scraper_cls()
        assert s._detectar_qualidade("Filme.2026.1080p.WEB-DL") == "1080p"

    def test_720p(self, scraper_cls):
        s = scraper_cls()
        assert s._detectar_qualidade("Filme.2026.720p") == "720p"

    def test_480p(self, scraper_cls):
        s = scraper_cls()
        assert s._detectar_qualidade("Filme.2026.480p") == "480p"

    def test_sem_qualidade_reconhecida(self, scraper_cls):
        s = scraper_cls()
        assert s._detectar_qualidade("Filme Sem Info Nenhuma") == "Desconhecida"

    def test_prioriza_4k_sobre_outras_tags_presentes(self, scraper_cls):
        s = scraper_cls()
        # título malformado com duas tags — 4K deve vencer por checagem em ordem
        assert s._detectar_qualidade("Filme 4K 1080p Remux") == "4K"


@pytest.mark.parametrize("scraper_cls", SCRAPER_CLASSES)
class TestDeteccaoDeDublado:
    @pytest.mark.parametrize("tag", ["DUBLADO", "DUBLADA", "Dublado PT-BR", "DUBLADOS", "Dublada (PT-BR)"])
    def test_reconhece_tags_pt_br(self, scraper_cls, tag):
        assert TorrentResult(source=scraper_cls.name, info_hash="a"*40, magnet="", quality="1080p", title=f"Filme.2026.1080p.{tag}").dubbed is True

    def test_titulo_sem_tag_ptbr_e_false(self, scraper_cls):
        assert TorrentResult(source=scraper_cls.name, info_hash="a"*40, magnet="", quality="1080p", title="Movie.2026.1080p.ENGLISH").dubbed is False

    def test_case_insensitive(self, scraper_cls):
        assert TorrentResult(source=scraper_cls.name, info_hash="a"*40, magnet="", quality="1080p", title="filme.2026.dublado").dubbed is True


@pytest.mark.parametrize("scraper_cls", SCRAPER_CLASSES)
class TestExtracaoDeTamanho:
    def test_extrai_gb(self, scraper_cls):
        s = scraper_cls()
        soup = _soup("<div>Tamanho: 4.5 GB — Qualidade: 1080p</div>")
        assert s._extrair_tamanho(soup) == "4.5 GB"

    def test_extrai_mb(self, scraper_cls):
        s = scraper_cls()
        soup = _soup("<div>Tamanho: 700 MB</div>")
        assert s._extrair_tamanho(soup) == "700 MB"

    def test_extrai_com_virgula_decimal(self, scraper_cls):
        s = scraper_cls()
        soup = _soup("<div>Tamanho: 4,5 GB</div>")
        assert s._extrair_tamanho(soup) == "4,5 GB"

    def test_sem_tamanho_na_pagina_retorna_none(self, scraper_cls):
        s = scraper_cls()
        soup = _soup("<div>Sem informação de tamanho aqui</div>")
        assert s._extrair_tamanho(soup) is None


def _soup(html: str):
    from bs4 import BeautifulSoup
    return BeautifulSoup(html, "html.parser")


@pytest.mark.parametrize("scraper_cls", SCRAPER_CLASSES)
class TestExtracaoDeMagnet:
    def test_encontra_magnet_direto(self, scraper_cls):
        s = scraper_cls()
        soup = _soup('<a href="magnet:?xt=urn:btih:abc123">baixar</a>')
        assert s._magnet_links(soup)[0]["href"] == "magnet:?xt=urn:btih:abc123"

    def test_ignora_torrent_sem_magnet(self, scraper_cls):
        s = scraper_cls()
        soup = _soup('<a href="/download/filme.torrent">baixar .torrent</a>')
        assert s._magnet_links(soup) == []

    def test_sem_link_nenhum_retorna_none(self, scraper_cls):
        s = scraper_cls()
        soup = _soup("<div>nada aqui</div>")
        assert s._magnet_links(soup) == []

    def test_preserva_todas_as_variantes(self, scraper_cls):
        s = scraper_cls()
        soup = _soup(
            '<a href="magnet:?xt=urn:btih:primeiro">1</a>'
            '<a href="magnet:?xt=urn:btih:segundo">2</a>'
        )
        assert [a["href"] for a in s._magnet_links(soup)] == [
            "magnet:?xt=urn:btih:primeiro", "magnet:?xt=urn:btih:segundo"
        ]


@pytest.mark.parametrize("scraper_cls", SCRAPER_CLASSES)
class TestExtrairTorrentPaginaCompleta:
    """Testa _extrair_torrent com uma página de post realista (HTML completo),
    em vez de mockar a extração inteira como os testes de mais alto nível já
    fazem."""

    def _pagina_completa(self, titulo: str, info_hash: str) -> str:
        return f"""
        <html>
          <body>
            <h1>{titulo}</h1>
            <div class="post-content">
              <p>Tamanho: 4.2 GB</p>
              <a href="magnet:?xt=urn:btih:{info_hash}&dn={titulo}">Baixar via Magnet</a>
            </div>
          </body>
        </html>
        """

    @pytest.mark.asyncio
    async def test_extrai_torrent_com_titulo_hash_qualidade_e_tamanho(self, scraper_cls):
        s = scraper_cls()
        info_hash = "a" * 40
        response = MagicMock()
        response.text = self._pagina_completa("Filme Teste 2026 1080p Dublado", info_hash)

        import unittest.mock as um
        with um.patch.object(s, "_get", AsyncMock(return_value=response)):
            torrents = await s._extrair_torrents("https://site.com/filme-teste/")

        [torrent] = torrents
        assert torrent.title == "Filme Teste 2026 1080p Dublado"
        assert torrent.info_hash == info_hash
        assert torrent.quality == "1080p"
        assert torrent.dubbed is True
        assert torrent.size == "4.2 GB"
        await s.close()

    @pytest.mark.asyncio
    async def test_sem_magnet_na_pagina_retorna_none(self, scraper_cls):
        s = scraper_cls()
        response = MagicMock()
        response.text = "<html><body><h1>Filme Sem Magnet</h1></body></html>"

        import unittest.mock as um
        with um.patch.object(s, "_get", AsyncMock(return_value=response)):
            torrents = await s._extrair_torrents("https://site.com/filme/")

        assert torrents == []
        await s.close()

    @pytest.mark.asyncio
    async def test_get_falha_retorna_none(self, scraper_cls):
        s = scraper_cls()
        import unittest.mock as um
        with um.patch.object(s, "_get", AsyncMock(return_value=None)):
            torrents = await s._extrair_torrents("https://site.com/filme/")

        assert torrents == []
        await s.close()

    @pytest.mark.asyncio
    async def test_sem_titulo_usa_slug_da_url(self, scraper_cls):
        s = scraper_cls()
        info_hash = "b" * 40
        response = MagicMock()
        response.text = (
            f'<html><body><a href="magnet:?xt=urn:btih:{info_hash}">baixar</a></body></html>'
        )

        import unittest.mock as um
        with um.patch.object(s, "_get", AsyncMock(return_value=response)):
            torrents = await s._extrair_torrents("https://site.com/meu-filme-incrivel/pagina")

        [torrent] = torrents
        assert torrent.title == "meu-filme-incrivel"
        await s.close()
