"""Etapa 4: cache de título/ano e cliente HTTP compartilhado de metadados."""

from unittest.mock import MagicMock, patch

from app.models.config import settings
from app.services.metadata import MetadataClient
from app.services.stream_aggregator import StreamAggregator


class _MemoryCache:
    def __init__(self):
        self.data = {}
        self.sets = []

    async def get(self, key):
        return self.data.get(key)

    async def set(self, key, value, ttl=None):
        self.sets.append((key, ttl))
        self.data[key] = value


def _resp(status_code: int, json_data: dict) -> MagicMock:
    r = MagicMock()
    r.status_code = status_code
    r.json.return_value = json_data
    return r


class _FakeHTTP:
    """Cliente httpx falso que registra chamadas e devolve respostas em ordem."""

    def __init__(self, respostas=None):
        self.respostas = list(respostas or [])
        self.calls = []
        self.closed = False

    @property
    def is_closed(self):
        return self.closed

    async def get(self, url):
        self.calls.append(url)
        if self.respostas:
            return self.respostas.pop(0)
        return _resp(404, {})

    async def aclose(self):
        self.closed = True


def _aggregator() -> StreamAggregator:
    with patch("app.services.stream_aggregator._build_scraper_list", return_value=[]):
        return StreamAggregator()


def _fake_httpx(respostas):
    criados = []

    def fabrica(*args, **kwargs):
        cliente = _FakeHTTP(respostas)
        criados.append(cliente)
        return cliente

    return patch("httpx.AsyncClient", fabrica), criados


class TestTitleCache:
    async def test_cacheia_titulo_resolvido_e_evita_rede(self, monkeypatch):
        monkeypatch.setattr(settings, "TMDB_API_KEY", "")
        monkeypatch.setattr(settings, "ENABLE_LOCAL_PANEL", False)
        memory = _MemoryCache()
        agg = _aggregator()
        cinemeta = _resp(200, {"meta": {"name": "Matrix", "year": "1999", "runtime": "136 min"}})
        patcher, _ = _fake_httpx([cinemeta])
        with patch("app.services.stream_aggregator.cache", memory), patcher:
            primeira = await agg._fetch_title("tt0133093", "movie", "r1", 5.0)
        await agg.close()

        assert primeira == ("Matrix", "Matrix")
        chave = "meta_title:v1:movie:tt0133093:sem-tmdb"
        assert memory.data[chave]["original"] == "Matrix"
        assert memory.data[chave]["year"] == 1999
        assert memory.data[chave]["panel"]["title"] == "Matrix"
        assert memory.data[chave]["panel"]["duration"] == 136 * 60

        # Segunda busca: outra instância, sem rede e com budget abaixo do mínimo.
        agg2 = _aggregator()
        with (
            patch("app.services.stream_aggregator.cache", memory),
            patch("httpx.AsyncClient", side_effect=AssertionError("nao deveria abrir rede")),
        ):
            segunda = await agg2._fetch_title("tt0133093", "movie", "r2", 0.1)
        await agg2.close()
        assert segunda == ("Matrix", "Matrix")

    async def test_titulo_nao_resolvido_nao_e_cacheado(self, monkeypatch):
        monkeypatch.setattr(settings, "TMDB_API_KEY", "")
        memory = _MemoryCache()
        agg = _aggregator()
        respostas = [_resp(404, {}), _resp(404, {}), _resp(404, {})]  # movie, series, OMDB
        patcher, criados = _fake_httpx(respostas)
        with patch("app.services.stream_aggregator.cache", memory), patcher:
            primeira = await agg._fetch_title("tt9999999", "movie", "r1", 5.0)
        assert primeira == ("tt9999999", "tt9999999")
        assert "meta_title:v1:movie:tt9999999:sem-tmdb" not in memory.data
        assert len(criados[0].calls) == 3

        # Sem cache, a próxima busca tenta a rede de novo.
        with patch("app.services.stream_aggregator.cache", memory):
            segunda = await agg._fetch_title("tt9999999", "movie", "r2", 5.0)
        assert segunda == ("tt9999999", "tt9999999")
        assert len(criados[0].calls) == 6
        await agg.close()

    async def test_chave_inclui_presenca_de_tmdb(self, monkeypatch):
        memory = _MemoryCache()
        monkeypatch.setattr(settings, "TMDB_API_KEY", "chave-teste")
        agg = _aggregator()
        cinemeta = _resp(200, {"meta": {"name": "Interstellar"}})
        tmdb = _resp(200, {"movie_results": [{"title": "Interestelar"}]})
        patcher, _ = _fake_httpx([cinemeta, tmdb])
        with patch("app.services.stream_aggregator.cache", memory), patcher:
            com_tmdb = await agg._fetch_title("tt0816692", "movie", "r1", 5.0)
        await agg.close()
        assert com_tmdb == ("Interstellar", "Interestelar")
        assert "meta_title:v1:movie:tt0816692:tmdb" in memory.data

        # Desligar a chave muda a chave do cache e não reaproveita o pt-BR antigo.
        monkeypatch.setattr(settings, "TMDB_API_KEY", "")
        agg2 = _aggregator()
        cinemeta2 = _resp(200, {"meta": {"name": "Interstellar"}})
        patcher2, _ = _fake_httpx([cinemeta2])
        with patch("app.services.stream_aggregator.cache", memory), patcher2:
            sem_tmdb = await agg2._fetch_title("tt0816692", "movie", "r2", 5.0)
        await agg2.close()
        assert sem_tmdb == ("Interstellar", "Interstellar")
        assert "meta_title:v1:movie:tt0816692:sem-tmdb" in memory.data

    async def test_cache_reidrata_panel_meta_quando_falta(self, monkeypatch):
        monkeypatch.setattr(settings, "TMDB_API_KEY", "")
        monkeypatch.setattr(settings, "ENABLE_LOCAL_PANEL", True)
        memory = _MemoryCache()
        agg = _aggregator()
        cinemeta = _resp(200, {"meta": {"name": "Matrix", "year": "1999", "runtime": "136 min"}})
        patcher, _ = _fake_httpx([cinemeta])
        with patch("app.services.stream_aggregator.cache", memory), patcher:
            await agg._fetch_title("tt0133093", "movie", "r1", 5.0)
        await agg.close()
        chave_painel = "panel-meta:movie:tt0133093"
        assert memory.data[chave_painel]["title"] == "Matrix"
        del memory.data[chave_painel]  # simula a expiração de 1 dia

        agg2 = _aggregator()
        with patch("app.services.stream_aggregator.cache", memory):
            await agg2._fetch_title("tt0133093", "movie", "r2", 0.1)
        await agg2.close()
        assert memory.data[chave_painel]["duration"] == 136 * 60


class TestFetchYearComCacheDeTitulo:
    async def test_ano_vem_do_cache_de_titulo_sem_nova_rede(self, monkeypatch):
        monkeypatch.setattr(settings, "TMDB_API_KEY", "")
        memory = _MemoryCache()
        agg = _aggregator()
        cinemeta = _resp(200, {"meta": {"name": "Matrix", "year": "1999", "runtime": "136 min"}})
        patcher, criados = _fake_httpx([cinemeta, _resp(404, {})])  # Cinemeta + OMDB
        with patch("app.services.stream_aggregator.cache", memory), patcher:
            await agg._fetch_title("tt0133093", "movie", "r1", 5.0)
            ano = await agg._fetch_year("tt0133093", "movie", 4.0)
        await agg.close()
        assert ano == 1999
        assert len(criados) == 1
        assert len(criados[0].calls) == 2
        assert memory.data["meta_year:v1:tt0133093"] == {"year": 1999}


class TestSharedMetadataClient:
    async def test_reutiliza_um_cliente_entre_buscas_e_fecha_no_close(self, monkeypatch):
        monkeypatch.setattr(settings, "TMDB_API_KEY", "")
        memory = _MemoryCache()
        agg = _aggregator()
        primeira = _resp(200, {"meta": {"name": "Matrix", "year": "1999"}})
        segunda = _resp(200, {"meta": {"name": "Constantine", "year": "2005"}})
        patcher, criados = _fake_httpx([primeira, _resp(404, {}), segunda, _resp(404, {})])
        with patch("app.services.stream_aggregator.cache", memory), patcher:
            a = await agg._fetch_title("tt0133093", "movie", "r1", 5.0)
            b = await agg._fetch_title("tt0360486", "movie", "r2", 5.0)
        assert a == ("Matrix", "Matrix")
        assert b == ("Constantine", "Constantine")
        assert len(criados) == 1
        assert len(criados[0].calls) == 4  # Cinemeta + OMDb por título
        assert criados[0].closed is False
        await agg.close()
        assert criados[0].closed is True
        assert agg._metadata._client is None

    async def test_cria_sob_demanda_e_reutiliza(self):
        criados = []

        def fabrica():
            cliente = _FakeHTTP()
            criados.append(cliente)
            return cliente

        meta = MetadataClient(factory=fabrica)
        assert criados == []
        async with meta.session() as primeiro:
            assert primeiro is criados[0]
        async with meta.session() as segundo:
            assert segundo is primeiro
        assert len(criados) == 1
        await meta.aclose()
        assert criados[0].closed is True

    async def test_recria_cliente_fechado_por_fora(self):
        criados = []

        def fabrica():
            cliente = _FakeHTTP()
            criados.append(cliente)
            return cliente

        meta = MetadataClient(factory=fabrica)
        async with meta.session() as primeiro:
            pass
        await primeiro.aclose()  # fechado por fora
        async with meta.session() as segundo:
            pass
        assert len(criados) == 2
        assert segundo is not primeiro
        await meta.aclose()

    async def test_aclose_sem_cliente_e_idempotente(self):
        meta = MetadataClient(factory=lambda: _FakeHTTP())
        await meta.aclose()
        async with meta.session() as cliente:
            pass
        await meta.aclose()
        await meta.aclose()
        assert cliente.closed is True
