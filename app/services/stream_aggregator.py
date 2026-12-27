import asyncio
import hashlib
import logging
import re
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from urllib.parse import parse_qs, urlsplit

from app.audio import DEFAULT_AUDIO, AudioPreference, preference_rank
from app.episode_matching import matches_explicit_episode
from app.media_tags import release_tags
from app.models.config import settings
from app.models.direct import DirectResult
from app.models.torrent import StreamResult, TorrentResult
from app.scrapers.apache_torrent import ApacheTorrentScraper
from app.scrapers.apibay import ApibayScraper
from app.scrapers.archive_org import ArchiveOrgScraper
from app.scrapers.archive_video import ArchiveVideoProvider
from app.scrapers.base import BaseScraper, set_req_id
from app.scrapers.betor import BeTorScraper
from app.scrapers.brazuca_addon import BrazucaAddonScraper
from app.scrapers.comando_filmes import ComandoFilmesScraper
from app.scrapers.commons_video import CommonsVideoProvider
from app.scrapers.direct_base import DirectProvider, parse_year
from app.scrapers.eztv import EZTVScraper
from app.scrapers.hdr_torrent import HDRTorrentScraper
from app.scrapers.index_br import IndexBrScraper
from app.scrapers.micoleao import MicoLeaoScraper
from app.scrapers.relevance import _anos_divergem
from app.scrapers.rutracker import RuTrackerScraper
from app.scrapers.tmdb_watch import TmdbWatchProvider
from app.scrapers.torrent_1337x import Torrent1337xScraper
from app.scrapers.torrent_galaxy import TorrentGalaxyScraper
from app.scrapers.torrentscsv import TorrentsCSVScraper
from app.scrapers.torrentsdb import TorrentsDBScraper
from app.scrapers.torznab import TorznabScraper
from app.scrapers.youtube_video import YouTubeVideoProvider
from app.scrapers.yts import YTSScraper
from app.services import source_manifest
from app.services.cache import CacheWriteError, cache
from app.services.configuration_store import MAX_ADDON_URLS
from app.services.drive_library import (
    DriveLibraryError,
    drive_library,
    library_result,
    playback_hints,
    to_result,
)
from app.services.drive_playback import make_play_token
from app.services.labeler import (
    build_direct_name,
    build_direct_title,
    build_stream_name,
    build_stream_title,
    quality_label,
)
from app.services.mega import MegaError, mega_library, parse_folder_link
from app.services.mega_playback import make_play_token as make_mega_token
from app.services.metadata import MetadataClient
from app.services.panel import IDS, Preferences, accepts_link, display, rank_torrents
from app.services.public_addons import MAX_PUBLIC_ADDONS
from app.services.public_addons import enabled_urls as public_addon_urls
from app.services.public_drive import matches as public_drive_matches
from app.services.source_trust import source_trust
from app.services.user_addons import AddonError, user_addons

logger = logging.getLogger(__name__)

# Ordem de prioridade das qualidades (menor = melhor)
QUALITY_ORDER: dict[str, int] = {
    "4K": 0,
    "4K HDR": 0,
    "4K DolbyVision": 0,
    "2160p": 0,
    "HD": 2,
    "SD": 3,
    "1080p": 1,
    "720p": 2,
    "480p": 3,
    "Desconhecida": 4,
}

MAX_P2P_SOURCES = 30


def _p2p_sources(torrent: TorrentResult) -> list[str]:
    """Preserva sources da origem e trackers `tr=` do magnet, sem duplicatas."""
    candidates = list(torrent.sources)
    try:
        trackers = parse_qs(urlsplit(torrent.magnet).query).get("tr", [])
    except ValueError:
        trackers = []
    candidates.extend(f"tracker:{tracker}" for tracker in trackers)

    result: list[str] = []
    for source in candidates:
        if not isinstance(source, str):
            continue
        if not source.startswith(("tracker:http://", "tracker:https://", "tracker:udp://", "dht:")):
            continue
        if source not in result:
            result.append(source)
        if len(result) >= MAX_P2P_SOURCES:
            break
    return result


def _p2p_safe_for_request(
    torrent: TorrentResult,
    content_type: str,
    season: int | None,
    episode: int | None,
) -> bool:
    """
    Evita servir o episódio errado no modo P2P.

    Sem `fileIdx`, a especificação do Stremio escolhe o MAIOR arquivo do
    torrent. Isso é correto para release de episódio único e incorreto para
    pacote de temporada. RD pode selecionar o arquivo; P2P não pode.
    """
    if content_type != "series":
        return True
    if torrent.file_idx is not None:
        return True
    if season is None or episode is None:
        return False
    return matches_explicit_episode(torrent.title, season, episode)


# ── Scraper Registry ──
SCRAPER_REGISTRY: list[tuple[str, type[BaseScraper]]] = [
    ("ENABLE_APACHE_TORRENT", ApacheTorrentScraper),
    ("ENABLE_COMANDO_FILMES", ComandoFilmesScraper),
    ("ENABLE_HDR_TORRENT",    HDRTorrentScraper),
    ("ENABLE_INDEX_BR",       IndexBrScraper),
    ("ENABLE_MICOLEAO",       MicoLeaoScraper),
    ("ENABLE_BRAZUCA",        BrazucaAddonScraper),
    ("ENABLE_YTS",            YTSScraper),
    ("ENABLE_ARCHIVE_ORG",    ArchiveOrgScraper),
    ("ENABLE_TORRENT_GALAXY", TorrentGalaxyScraper),
    ("ENABLE_1337X",          Torrent1337xScraper),
    ("ENABLE_RUTRACKER",      RuTrackerScraper),
    ("ENABLE_TORRENTSCSV",   TorrentsCSVScraper),
    ("ENABLE_TORRENTSDB",    TorrentsDBScraper),
    ("ENABLE_BETOR",          BeTorScraper),
    # Conectores por API JSON (opt-in): séries pelo IMDb e catálogo geral.
    ("ENABLE_EZTV",           EZTVScraper),
    ("ENABLE_TPB",            ApibayScraper),
    # Torznab/Newznab genérico com endpoints configurados pelo administrador.
    ("ENABLE_TORZNAB",        TorznabScraper),
]

# Fontes que entregam vídeo direto (sem torrent). Têm registry próprio porque
# o agregador as trata por outro caminho: sem Real-Debrid, sem P2P e sem hash.
DIRECT_REGISTRY: list[tuple[str, type[DirectProvider]]] = [
    ("ENABLE_ARCHIVE_VIDEO", ArchiveVideoProvider),
    ("ENABLE_COMMONS_VIDEO", CommonsVideoProvider),
    ("ENABLE_YOUTUBE", YouTubeVideoProvider),
    ("ENABLE_TMDB_WATCH", TmdbWatchProvider),
]

SOURCE_ID_BY_FLAG: dict[str, str] = {
    "ENABLE_APACHE_TORRENT": "apache",
    "ENABLE_COMANDO_FILMES": "comando",
    "ENABLE_HDR_TORRENT": "hdr",
    "ENABLE_INDEX_BR": "indexbr",
    "ENABLE_MICOLEAO": "micoleao",
    "ENABLE_BRAZUCA": "brazuca",
    "ENABLE_YTS": "yts",
    "ENABLE_ARCHIVE_ORG": "archive",
    "ENABLE_TORRENT_GALAXY": "torrentgalaxy",
    "ENABLE_1337X": "1337x",
    "ENABLE_RUTRACKER": "rutracker",
    "ENABLE_TORRENTSCSV": "torrentscsv",
    "ENABLE_TORRENTSDB": "torrentsdb",
    "ENABLE_BETOR": "betor",
    "ENABLE_EZTV": "eztv",
    "ENABLE_TPB": "tpb",
    "ENABLE_TORZNAB": "torznab",
    "ENABLE_ARCHIVE_VIDEO": "archivevideo",
    "ENABLE_COMMONS_VIDEO": "commonsvideo",
    "ENABLE_YOUTUBE": "youtube",
    "ENABLE_TMDB_WATCH": "tmdbwatch",
}
ALL_REGISTRY: list[tuple[str, type[BaseScraper]]] = [*SCRAPER_REGISTRY, *DIRECT_REGISTRY]
SOURCE_ID_BY_CLASS = {
    scraper_cls: SOURCE_ID_BY_FLAG[flag_name]
    for flag_name, scraper_cls in ALL_REGISTRY
}
SOURCE_FLAG_BY_ID = {source_id: flag for flag, source_id in SOURCE_ID_BY_FLAG.items()}
ALL_SOURCE_IDS = frozenset(SOURCE_FLAG_BY_ID)
DIRECT_SOURCE_IDS = frozenset(SOURCE_ID_BY_FLAG[flag] for flag, _ in DIRECT_REGISTRY)
TORRENT_SOURCE_IDS = ALL_SOURCE_IDS - DIRECT_SOURCE_IDS
MAX_DIRECT_STREAMS = 5
MAX_PERSONAL_ADDON_STREAMS = 30
DIRECT_DEADLINE_MARGIN_SECONDS = 0.3
DIRECT_CACHE_VERSION = "v1"


def parse_source_ids(raw: str) -> frozenset[str]:
    """Valida e normaliza a seleção transportada no caminho do manifest."""
    values = [part.strip().lower() for part in raw.split(",") if part.strip()]
    if not values:
        raise ValueError("selecione pelo menos uma fonte")
    unknown = sorted(set(values) - ALL_SOURCE_IDS)
    if unknown:
        raise ValueError(f"fontes desconhecidas: {', '.join(unknown)}")
    return frozenset(values)


def ordered_source_ids(selected: frozenset[str]) -> list[str]:
    """Ordem canônica do registry para URL, cache e testes reproduzíveis."""
    return [
        SOURCE_ID_BY_FLAG[flag]
        for flag, _ in ALL_REGISTRY
        if SOURCE_ID_BY_FLAG[flag] in selected
    ]

# ── Circuit breaker por fonte ──
# Depois de N falhas seguidas (erro/indisponível — não conta "vazio", que é
# uma busca normal sem resultado), a fonte fica em cooldown: os próximos
# requests pulam ela direto em vez de pagar o timeout inteiro de novo.
# Sem isso, uma fonte fora do ar consome ~SCRAPER_TIMEOUT_SECONDS do budget
# de TODO request, atrasando as fontes saudáveis por nada.
CIRCUIT_BREAKER_FAILURE_THRESHOLD = 3
CIRCUIT_BREAKER_COOLDOWN_SECONDS = 300  # 5 min — reavalia periodicamente

# ── Persistência da telemetria de saúde ──
# consecutive_failures/status/skip_until viviam só em memória — zeravam a
# cada restart do container (comum em Railway/Render), perdendo o estado
# "essa fonte tá quebrada" bem na hora que mais serviria. Persistimos um
# snapshot no cache já existente (SQLite/Redis) e recarregamos no startup.
HEALTH_CACHE_KEY = "source_health:v1"
HEALTH_CACHE_TTL_SECONDS = 7 * 24 * 3600  # 7 dias — é só telemetria/diagnóstico


@dataclass(frozen=True)
class ScrapeOutcome:
    """
    Resultado de uma rodada de scrapers, com o diagnostico que o chamador
    precisa para decidir se aquele resultado pode ir para o cache.

    Antes `_run_scrapers` devolvia so `list[TorrentResult]`, e uma lista
    vazia era ambigua — podia significar qualquer um destes:

      1. as fontes responderam bem e o conteudo nao existe nelas;
      2. todas as fontes falharam (erro, timeout, bloqueio anti-bot);
      3. todas estavam em cooldown do circuit breaker;
      4. o budget acabou antes de chegar a roda-las.

    `get_streams` gravava `[]` no cache com o TTL padrao nos quatro casos.
    Ou seja: uma indisponibilidade temporaria — ou uma unica requisicao
    lenta que estourou o budget — congelava o conteudo como "nao existe"
    por uma hora inteira.

    So o caso 1 e informacao. Os outros tres sao ausencia de informacao.
    """

    torrents: list[TorrentResult] = field(default_factory=list)
    ok_sources: int = 0        # responderam sem erro (com ou sem resultado)
    failed_sources: int = 0    # erro, timeout ou indisponivel
    skipped_sources: int = 0   # circuit breaker aberto, ou nao usa texto
    cooling_sources: int = 0
    ran: bool = True           # False = nem chegou a executar

    @property
    def confiavel(self) -> bool:
        """Falhas ou pausas de fontes selecionadas deixam a busca incompleta."""
        return self.ran and self.ok_sources > 0 and not (self.failed_sources or self.cooling_sources)

    def combinar(self, outra: "ScrapeOutcome", torrents: list[TorrentResult]) -> "ScrapeOutcome":
        """Soma o diagnostico de duas rodadas sobre uma lista ja deduplicada."""
        return ScrapeOutcome(
            torrents=torrents,
            ok_sources=self.ok_sources + outra.ok_sources,
            failed_sources=self.failed_sources + outra.failed_sources,
            skipped_sources=self.skipped_sources + outra.skipped_sources,
            cooling_sources=self.cooling_sources + outra.cooling_sources,
            ran=self.ran or outra.ran,
        )


def _binge_group(torrent: TorrentResult, canal: str) -> str:
    """
    Grupo de binge estavel entre episodios.

    Era `f"rd-{info_hash[:8]}"` — unico por torrent, entao NUNCA casava com
    o episodio seguinte e o proposito do campo simplesmente nao acontecia.
    O bingeGroup existe para o Stremio reusar o MESMO tipo de stream ao
    avancar na serie; se o identificador muda a cada episodio, nao ha o que
    reusar.

    Qualidade e idioma sao o que o usuario quer manter constante ao
    maratonar, e sao estaveis entre episodios.
    """
    # Mantém o grupo PT-BR das instalações anteriores.
    idioma = "-".join(sorted(code.replace("-", "") for code in torrent.audio_languages)) or "orig"
    qualidade = torrent.quality.lower().replace(" ", "") or "desconhecida"
    return f"brstreams-{canal}-{qualidade}-{idioma}"


def _build_scraper_list() -> list[BaseScraper]:
    """Instancia APENAS os scrapers habilitados por feature flag."""
    active: list[BaseScraper] = []
    for flag_name, scraper_cls in SCRAPER_REGISTRY:
        enabled = getattr(settings, flag_name, False)
        if enabled:
            scraper = scraper_cls()
            active.append(scraper)
            logger.info(f"[REGISTRY] ✅ {scraper.name} ({scraper.stability})")
        else:
            logger.info(f"[REGISTRY] ❌ {scraper_cls.__name__} desativado ({flag_name}=false)")
    return active


def _build_direct_list() -> list[DirectProvider]:
    """Instancia apenas os provedores de vídeo direto habilitados."""
    active: list[DirectProvider] = []
    for flag_name, provider_cls in DIRECT_REGISTRY:
        if getattr(settings, flag_name, False) and provider_cls.is_configured():
            provider = provider_cls()
            active.append(provider)
            logger.info(f"[REGISTRY] ✅ {provider.name} ({provider.stability}) [direto]")
        else:
            logger.info(f"[REGISTRY] ❌ {provider_cls.__name__} desativado ({flag_name}=false)")
    return active


def _quality_score(quality: str) -> int:
    return QUALITY_ORDER.get(quality, 4)


def _is_confirmed_dead(torrent: TorrentResult) -> bool:
    """
    True apenas quando a fonte CONFIRMOU 0 seeders (ex: API da YTS).
    seeders=None significa "fonte não informa contagem" (a maioria dos
    scrapers via scraping de página) — isso não é sinal de torrent morto,
    então não pode ser penalizado como se fosse.
    """
    return torrent.seeders == 0 and torrent.seed_age_class() != 2


def _is_cross_verified(torrent: TorrentResult) -> bool:
    """True quando o mesmo hash foi encontrado em 2+ fontes na deduplicação."""
    return " + " in torrent.source


def _availability(torrent: TorrentResult) -> int:
    if torrent.seeders is None or torrent.seed_age_class() == 2:
        return 2
    if torrent.seeders == 0:
        return 3
    return 0 if torrent.seeders >= 5 else 1


def _sort_streams(
    results: list[tuple[TorrentResult, bool]], preferred_audio: AudioPreference = DEFAULT_AUDIO
) -> list[tuple[TorrentResult, bool]]:
    """Mantém o idioma e dá preferência a pares disponíveis dentro dele."""
    if settings.RANK_BY_AVAILABILITY:
        def rank(item):
            torrent, rd = item
            audio = preference_rank(torrent.audio_languages, torrent.dubbed, preferred_audio)
            band = 0 if rd else _availability(torrent)
            return (
                not rd, band == 3, max(1, audio), band, audio,
                _quality_score(quality_label(torrent) or "Desconhecida"),
                torrent.seed_age_class() if not rd else 0,
                not _is_cross_verified(torrent),
                -(torrent.seeders or 0) if not rd and band < 2 else 0,
                -source_trust.score_for_source(torrent.source),
            )
        return sorted(results, key=rank)

    return sorted(results, key=lambda item: (
        not item[1],
        _is_confirmed_dead(item[0]),
        preference_rank(item[0].audio_languages, item[0].dubbed, preferred_audio),
        _quality_score(quality_label(item[0]) or "Desconhecida"),
        not _is_cross_verified(item[0]),
        -(item[0].seeders or 0),
        -source_trust.score_for_source(item[0].source),
    ))


# Budget mínimo para cada etapa, em segundos.
# Se o budget restante for menor que estes valores, a etapa é ignorada.
MIN_BUDGET_TITLE_FETCH = 2.0   # fetch de título Cinemeta/TMDB
MAX_BUDGET_TITLE_FETCH = 4.0   # teto do fetch de título (não consome mais que isso)
MIN_BUDGET_SCRAPERS = 1.0      # rodada de scrapers
PLAY_SESSION_TTL_SECONDS = 1800  # 30 min — cobre delay, reload e navegacao entre conteudos
STREAM_CACHE_VERSION = "v7"  # disponibilidade, arquivo e proveniência
SOURCE_CACHE_VERSION = "v1"  # cache por fonte (composto pela seleção)
TITLE_CACHE_VERSION = "v1"
TITLE_CACHE_TTL_SECONDS = 30 * 86400  # título e ano de uma obra praticamente não mudam


class SearchBusyError(RuntimeError):
    """Todos os slots globais de busca estão ocupados."""


class StreamAggregator:
    """Agrega resultados de múltiplos scrapers e integra com Real-Debrid"""

    def __init__(self) -> None:
        self._builtin_scrapers: list[BaseScraper] = _build_scraper_list()
        self._manifest_scrapers: list[BaseScraper] = source_manifest.active_scrapers()
        self._registrar_manifestos()
        self.scrapers: list[BaseScraper] = [*self._builtin_scrapers, *self._manifest_scrapers]
        self.direct_providers: list[DirectProvider] = _build_direct_list()
        self._inflight: dict[str, asyncio.Task[list[TorrentResult]]] = {}
        self._inflight_guard = asyncio.Lock()
        # Revalidações em segundo plano do cache por fonte (stale-while-revalidate)
        self._refresh_tasks: set[asyncio.Task] = set()
        self._revalidando: set[str] = set()
        self._search_slots = asyncio.Semaphore(max(1, settings.MAX_CONCURRENT_SEARCHES))
        # Cliente HTTP único para Cinemeta/TMDB/OMDb (fechado no close()).
        self._metadata = MetadataClient()
        self.source_health: dict[str, dict] = {
            scraper.name: {
                "status": "not_checked",
                "last_count": None,
                "last_error": None,
                "last_elapsed_ms": None,
                "last_checked_at": None,
                "consecutive_failures": 0,
                "skip_until": None,
            }
            for scraper in [*self.scrapers, *self.direct_providers]
        }

    def _registrar_manifestos(self) -> None:
        """Mapeia as classes do manifesto para os ids (filtro por seleção)."""
        for scraper in self._manifest_scrapers:
            source_id = getattr(scraper, "source_id", "")
            if source_id:
                SOURCE_ID_BY_CLASS[type(scraper)] = source_id

    async def apply_manifest(self) -> None:
        """Recarrega as fontes declarativas após aprovar um manifesto."""
        antigos, self._manifest_scrapers = (
            self._manifest_scrapers,
            source_manifest.active_scrapers(),
        )
        self._registrar_manifestos()
        self.scrapers = [*self._builtin_scrapers, *self._manifest_scrapers]
        for scraper in antigos:
            try:
                await scraper.close()
            except Exception:
                pass

    async def restore_health_from_cache(self) -> None:
        """
        Recarrega o snapshot de saúde salvo antes do último restart.

        skip_until é armazenado como timestamp monotonic (sem época fixa,
        só vale dentro do processo que o criou) — por isso persistimos e
        recarregamos como skip_until_wall (time.time(), com época real) e
        convertemos de volta pra um novo valor monotonic ancorado no
        processo atual, com o cooldown restante recalculado.
        """
        try:
            salvo = await cache.get(HEALTH_CACHE_KEY)
        except Exception as e:
            logger.warning(f"[HEALTH] Falha ao carregar telemetria persistida: {e}")
            return

        if not isinstance(salvo, dict):
            return

        agora_wall = time.time()
        restaurados = 0
        for name, entry in salvo.items():
            if name not in self.source_health or not isinstance(entry, dict):
                continue

            health = self.source_health[name]
            health.update(
                status=entry.get("status", health.get("status")),
                last_count=entry.get("last_count"),
                last_error=entry.get("last_error"),
                last_elapsed_ms=entry.get("last_elapsed_ms"),
                last_checked_at=entry.get("last_checked_at"),
                consecutive_failures=entry.get("consecutive_failures", 0),
            )

            skip_until_wall = entry.get("skip_until_wall")
            if skip_until_wall:
                restante = skip_until_wall - agora_wall
                if restante > 0:
                    health["skip_until"] = time.monotonic() + restante
                    logger.info(
                        f"[HEALTH] {name} ainda em cooldown após restart "
                        f"({restante:.0f}s restantes)"
                    )
            restaurados += 1

        if restaurados:
            logger.info(f"[HEALTH] Telemetria restaurada para {restaurados} fonte(s)")

    async def _persist_health(self) -> None:
        """Salva um snapshot de source_health no cache pra sobreviver a restart."""
        agora_monotonic = time.monotonic()
        agora_wall = time.time()
        snapshot: dict[str, dict] = {}

        for name, health in self.source_health.items():
            entry = dict(health)
            skip_until = entry.pop("skip_until", None)
            entry["skip_until_wall"] = (
                agora_wall + (skip_until - agora_monotonic) if skip_until else None
            )
            snapshot[name] = entry

        try:
            await cache.set(HEALTH_CACHE_KEY, snapshot, ttl=HEALTH_CACHE_TTL_SECONDS)
        except Exception as e:
            logger.warning(f"[HEALTH] Falha ao persistir telemetria: {e}")

    def _budget_remaining(self, t_start: float) -> float:
        elapsed = time.monotonic() - t_start
        return max(0.0, settings.REQUEST_BUDGET_SECONDS - elapsed)

    def _budget_para_scrapers(self, t_start: float) -> float:
        """
        Budget restante menos a margem reservada para fechar a resposta.

        Depois dos scrapers ainda e preciso ordenar, serializar os
        StreamResult e gravar as play sessions. Sem reservar nada, os
        scrapers podiam consumir ate o ultimo milissegundo do budget.
        """
        return max(0.0, self._budget_remaining(t_start) - settings.BUDGET_RESERVE_SECONDS)

    @staticmethod
    def _title_cache_key(imdb_id: str, type: str) -> str:
        """A presença de TMDB_API_KEY muda o pt-BR, então entra na chave."""
        tmdb = "tmdb" if settings.TMDB_API_KEY else "sem-tmdb"
        return f"meta_title:{TITLE_CACHE_VERSION}:{type}:{imdb_id}:{tmdb}"

    @staticmethod
    async def _ler_cache(chave: str) -> list | dict | None:
        try:
            return await cache.get(chave)
        except Exception:
            return None

    @staticmethod
    def _titulos_do_cache(entrada: object, imdb_id: str) -> tuple[str, str] | None:
        """(original, ptbr) válidos de uma entrada de cache, ou None."""
        if not isinstance(entrada, dict):
            return None
        original, ptbr = entrada.get("original"), entrada.get("ptbr")
        if not isinstance(original, str) or not isinstance(ptbr, str):
            return None
        if not original or not ptbr or (original == imdb_id and ptbr == imdb_id):
            return None
        return original, ptbr

    async def _reidratar_panel_meta(
        self, type: str, imdb_id: str, payload: dict, req_id: str
    ) -> None:
        """panel-meta expira em 1 dia e o título fica 30: regrava se tiver faltado."""
        chave = f"panel-meta:{type}:{imdb_id}"
        if await self._ler_cache(chave) is None:
            await self._gravar_best_effort(chave, payload, 86400, req_id)

    async def _fetch_title(
        self, imdb_id: str, type: str, req_id: str, budget: float
    ) -> tuple[str, str]:
        """
        Busca título original e PT-BR usando fontes gratuitas.
        Prioridade:
          1. Cache local (30 dias) — evita repetir Cinemeta/TMDB/OMDb a cada busca
          2. Se TMDB_API_KEY configurada → TMDB (título PT-BR confiável)
          3. Cinemeta (meta.name — pode vir em PT-BR para conteúdo brasileiro)
          4. OMDB (fallback — título original na maioria dos casos)
        Budget-aware: usa min(budget, MAX_BUDGET_TITLE_FETCH) como timeout
        agregado (timeout_at). Se budget < MIN_BUDGET_TITLE_FETCH, retorna
        fallback imediatamente, salvo quando o cache já tem título resolvido.
        """
        titulo_original = imdb_id
        titulo_ptbr = imdb_id
        ano: int | None = None
        panel_payload: dict | None = None
        cache_key = self._title_cache_key(imdb_id, type)

        entrada = await self._ler_cache(cache_key)
        cacheado = self._titulos_do_cache(entrada, imdb_id)
        if cacheado is not None:
            titulo_original, titulo_ptbr = cacheado
            if settings.ENABLE_LOCAL_PANEL and isinstance(entrada, dict):
                painel = entrada.get("panel")
                if isinstance(painel, dict):
                    await self._reidratar_panel_meta(type, imdb_id, painel, req_id)
            logger.debug(
                f"[{req_id}] [_fetch_title] cache: original={titulo_original!r} "
                f"ptbr={titulo_ptbr!r}"
            )
            return titulo_original, titulo_ptbr

        if budget < MIN_BUDGET_TITLE_FETCH:
            logger.warning(
                f"[{req_id}] [_fetch_title] Budget insuficiente ({budget:.1f}s) — usando fallback"
            )
            return titulo_original, titulo_ptbr

        timeout = min(budget, MAX_BUDGET_TITLE_FETCH)

        # O cliente agora é compartilhado (self._metadata) e fica aberto entre
        # chamadas. O teto do bloco continua sendo o timeout_at abaixo, que
        # corta a etapa inteira; o timeout por operação do cliente é só uma
        # proteção adicional.
        prazo = asyncio.get_running_loop().time() + timeout

        try:
            async with (
                asyncio.timeout_at(prazo),
                self._metadata.session() as client,
            ):
                # Cinemeta — título principal (pode vir em PT-BR)
                # dict.fromkeys remove duplicata preservando a ordem: com
                # type="movie" a lista era ["movie", "movie", "series"] e a
                # MESMA URL era pedida duas vezes se a primeira falhasse —
                # uma ida de rede jogada fora dentro de um budget de 4s.
                for content_type in dict.fromkeys([type, "movie", "series"]):
                    r = await client.get(
                        f"https://v3-cinemeta.strem.io/meta/{content_type}/{imdb_id}.json"
                    )
                    if r.status_code == 200:
                        data = r.json()
                        meta = data.get("meta", {})
                        nome = meta.get("name", "")
                        ano_meta = parse_year(meta.get("year") or meta.get("releaseInfo"))
                        if ano is None and ano_meta is not None:
                            ano = ano_meta
                        if isinstance(nome, str) and nome:
                            runtime = re.fullmatch(r"(\d{1,4}) min", str(meta.get("runtime", "")))
                            # Guardado no cache de título mesmo com o painel
                            # desligado: se ele for ativado depois, o cache
                            # continua tendo o que o panel-meta precisa.
                            panel_payload = {
                                "title": nome[:200],
                                "year": parse_year(meta.get("year")),
                                "duration": int(runtime[1]) * 60
                                if runtime and type == "movie"
                                else None,
                            }
                            if settings.ENABLE_LOCAL_PANEL:
                                await self._gravar_best_effort(
                                    f"panel-meta:{type}:{imdb_id}",
                                    panel_payload,
                                    86400,
                                    req_id,
                                )
                        if content_type == "movie" and (
                            settings.ENABLE_TORRENTSCSV or settings.ENABLE_TORRENTSDB or settings.ENABLE_BETOR
                        ):
                            year = parse_year(meta.get("year") or meta.get("releaseInfo"))
                            if year:
                                await self._gravar_best_effort(
                                    f"meta_year:v1:{imdb_id}", {"year": year}, 30 * 86400, req_id
                                )
                        if nome:
                            titulo_original = nome
                            titulo_ptbr = nome
                            break

                # TMDB — título PT-BR (só se API key configurada)
                if settings.TMDB_API_KEY:
                    try:
                        r_tmdb = await client.get(
                            f"https://api.themoviedb.org/3/find/{imdb_id}"
                            f"?external_source=imdb_id&language=pt-BR"
                            f"&api_key={settings.TMDB_API_KEY}"
                        )
                        if r_tmdb.status_code == 200:
                            data_tmdb = r_tmdb.json()
                            resultados = (
                                data_tmdb.get("movie_results")
                                or data_tmdb.get("tv_results")
                                or []
                            )
                            if resultados:
                                nome_ptbr = (
                                    resultados[0].get("title")
                                    or resultados[0].get("name")
                                    or ""
                                )
                                if nome_ptbr:
                                    titulo_ptbr = nome_ptbr
                        elif r_tmdb.status_code == 401:
                            logger.warning(
                                f"[{req_id}] [_fetch_title] TMDB 401 — API key inválida, ignorando"
                            )
                    except Exception as e:
                        logger.warning(f"[{req_id}] [_fetch_title] TMDB falhou: {e}")

                # OMDB — fallback para título (API key pública)
                if titulo_ptbr == imdb_id or titulo_ptbr == titulo_original:
                    try:
                        r_omdb = await client.get(
                            f"https://omdbapi.com/?i={imdb_id}&apikey=trilogy"
                        )
                        if r_omdb.status_code == 200:
                            data_omdb = r_omdb.json()
                            nome_omdb = data_omdb.get("Title", "")
                            if nome_omdb:
                                # OMDB retorna título original na maioria dos casos
                                if titulo_original == imdb_id:
                                    titulo_original = nome_omdb
                                # Se ainda não temos PT-BR diferente, usa o do OMDB
                                if titulo_ptbr == imdb_id:
                                    titulo_ptbr = nome_omdb
                    except Exception as e:
                        logger.warning(f"[{req_id}] [_fetch_title] OMDB falhou: {e}")

        except TimeoutError:
            # Parcial sobrevive: o `return` fica FORA do bloco e as variaveis
            # ja atribuidas permanecem. Se o Cinemeta respondeu antes de o
            # OMDb travar, o titulo dele chega ao chamador.
            logger.warning(
                f"[{req_id}] [_fetch_title] deadline de {timeout:.1f}s esgotado "
                f"— seguindo com original={titulo_original!r}"
            )
        except Exception as e:
            logger.warning(f"[{req_id}] [_fetch_title] Erro ({timeout:.1f}s timeout): {e}")
            titulo_ptbr = titulo_original

        # Garante que nunca retorna imdb_id como título se temos algo melhor
        if titulo_ptbr == imdb_id and titulo_original != imdb_id:
            titulo_ptbr = titulo_original

        # Só cacheia título resolvido: falha/timeout total continua tentando
        # de novo na próxima busca, como antes.
        if titulo_original != imdb_id or titulo_ptbr != imdb_id:
            await self._gravar_best_effort(
                cache_key,
                {
                    "original": titulo_original[:300],
                    "ptbr": titulo_ptbr[:300],
                    "year": ano,
                    "panel": panel_payload,
                },
                TITLE_CACHE_TTL_SECONDS,
                req_id,
            )

        logger.info(
            f"[{req_id}] Títulos: original='{titulo_original}' ptbr='{titulo_ptbr}'"
        )
        return titulo_original, titulo_ptbr

    async def _singleflight(
        self,
        cache_key: str,
        factory: Callable[[], Awaitable[list[TorrentResult]]],
    ) -> list[TorrentResult]:
        """
        Compartilha uma única Task entre requests simultâneos da mesma chave.

        Um lock + rechecagem de cache não basta: quando o resultado não pode
        ser cacheado (falha total das fontes), cada waiter faria a mesma busca
        em sequência. A Task compartilha inclusive resultado vazio/erro.

        `shield` impede que o cancelamento de um cliente cancele a busca que
        outros clientes aguardam. A Task continua e pode preencher o cache.
        """
        async with self._inflight_guard:
            task = self._inflight.get(cache_key)
            if task is None:
                task = asyncio.create_task(factory())
                self._inflight[cache_key] = task
                logger.info(f"[SINGLEFLIGHT] nova busca compartilhada: {cache_key}")
            else:
                logger.info(f"[SINGLEFLIGHT] aguardando busca existente: {cache_key}")

        try:
            return await asyncio.shield(task)
        finally:
            if task.done():
                async with self._inflight_guard:
                    if self._inflight.get(cache_key) is task:
                        self._inflight.pop(cache_key, None)

    async def _acquire_search_slot(self, req_id: str) -> None:
        try:
            await asyncio.wait_for(
                self._search_slots.acquire(),
                timeout=settings.SEARCH_QUEUE_TIMEOUT_SECONDS,
            )
        except TimeoutError as exc:
            logger.warning(
                f"[{req_id}] [CAPACITY] todos os "
                f"{settings.MAX_CONCURRENT_SEARCHES} slots de busca ocupados"
            )
            raise SearchBusyError("Capacidade de busca temporariamente esgotada") from exc

    async def _search_and_cache(
        self,
        *,
        cache_key: str,
        imdb_id: str,
        type: str,
        req_id: str,
        t_start: float,
        season: int | None,
        episode: int | None,
        selected_sources: frozenset[str] | None,
        raw: bool = False,
    ) -> list[TorrentResult]:
        await self._acquire_search_slot(req_id)
        try:
            # Uma Task pode ter aguardado o semáforo enquanto outra instância
            # preenchia o cache. Rechecagem barata antes do fan-out externo.
            cached = await self._get_cached_torrents(cache_key, req_id)
            if cached is not None:
                return cached

            remaining = self._budget_remaining(t_start)
            titulo_original, titulo_ptbr = await self._fetch_title(
                imdb_id, type, req_id, remaining
            )

            titulo_resolvido = titulo_original != imdb_id or titulo_ptbr != imdb_id
            if not titulo_resolvido:
                logger.warning(
                    f"[{req_id}] Titulo nao resolvido — buscando pelo imdb_id. "
                    "Vazio resultante nao sera cacheado."
                )

            remaining = self._budget_para_scrapers(t_start)
            expansion = frozenset(
                SOURCE_ID_BY_CLASS[s.__class__] for s in self.scrapers
                if isinstance(s, (TorrentsCSVScraper, TorrentsDBScraper))
                and type in s.SUPPORTED_TYPES
            )
            if selected_sources is not None:
                expansion &= selected_sources
            first = selected_sources
            if expansion:
                base_ids = TORRENT_SOURCE_IDS | source_manifest.enabled_source_ids()
                first = (base_ids if first is None else first) - expansion
                remaining -= min(2.5, remaining / 2)
            if remaining > MIN_BUDGET_SCRAPERS and first != frozenset():
                resultado = await self._run_scrapers(
                    titulo_ptbr,
                    imdb_id,
                    type,
                    req_id,
                    "ptbr",
                    remaining,
                    raw=raw,
                    original_title=titulo_original,
                    season=season,
                    episode=episode,
                    selected_sources=first,
                )
            else:
                logger.warning(
                    f"[{req_id}] Budget esgotado antes dos scrapers ({remaining:.1f}s)"
                )
                resultado = ScrapeOutcome(ran=False)

            remaining = self._budget_para_scrapers(t_start)
            strong = sum("pt-br" in t.audio_languages and _availability(t) == 0
                         for t in resultado.torrents)
            if expansion and (raw or strong < 3) and remaining > 0.1:
                # Um release do Índice BR, já validado por IMDb, pode trazer o
                # título local que falta no Cinemeta mesmo sem chave do TMDB.
                local_title = titulo_ptbr
                if local_title == titulo_original:
                    for t in resultado.torrents:
                        if "Índice BR" not in t.source.split(" + "):
                            continue
                        match = re.match(r"^(.{2,150}?)\s+[\[(]?(?:19|20)\d{2}\b", t.title)
                        if match:
                            local_title = match[1]
                            break
                extra = await self._run_scrapers(
                    local_title, imdb_id, type, req_id, "expansion", min(remaining, 2.5),
                    season=season, episode=episode, selected_sources=expansion,
                    original_title=titulo_original, raw=raw,
                )
                resultado = resultado.combinar(
                    extra, (resultado.torrents + extra.torrents) if raw else self._deduplicate(resultado.torrents + extra.torrents)
                )
                remaining = self._budget_para_scrapers(t_start)
            # Muitos resultados estrangeiros não devem encerrar a busca brasileira.
            n_br = sum("pt-br" in t.audio_languages for t in resultado.torrents)
            if (
                n_br < 3
                and titulo_original != titulo_ptbr
                and remaining > MIN_BUDGET_SCRAPERS
            ):
                logger.info(
                    f"[{req_id}] Poucos resultados PT-BR ({n_br}), "
                    f"segunda rodada (budget={remaining:.1f}s)..."
                )
                extras = await self._run_scrapers(
                    titulo_original,
                    imdb_id,
                    type,
                    req_id,
                    "original",
                    remaining,
                    season=season,
                    episode=episode,
                    skip_query_independent=True, raw=raw,
                    selected_sources=first,
                )
                resultado = resultado.combinar(
                    extras,
                    (resultado.torrents + extras.torrents) if raw else self._deduplicate(resultado.torrents + extras.torrents),
                )
            elif n_br < 3 and titulo_original != titulo_ptbr:
                logger.warning(
                    f"[{req_id}] Budget insuficiente para segunda rodada ({remaining:.1f}s)"
                )

            await self._cachear_busca(
                cache_key,
                resultado,
                req_id,
                permitir_cache_negativo=titulo_resolvido,
            )
            return resultado.torrents
        finally:
            self._search_slots.release()

    async def get_streams(
        self,
        imdb_id: str,
        type: str,
        req_id: str,
        stremio_id: str | None = None,
        rd_token: str | None = None,
        rd_config_id: str | None = None,
        include_p2p: bool = False,
        request_base_url: str | None = None,
        season: int | None = None,
        episode: int | None = None,
        selected_sources: frozenset[str] | None = None,
        preferred_audio: AudioPreference = DEFAULT_AUDIO,
        preferences: Preferences | None = None,
        drive_connection_id: str | None = None,
        mega_links: tuple[str, ...] = (),
        addon_urls: tuple[str, ...] = (),
    ) -> list[StreamResult]:
        """
        Busca streams em todos os scrapers e formata para o Stremio.

        Budget total real — cada etapa consulta o budget restante:
          1. _fetch_title: limitado a MAX_BUDGET_TITLE_FETCH (4s)
          2. scrapers ptbr: budget restante
          3. scrapers original: só se budget > MIN_BUDGET_SCRAPERS

        season/episode:
          Para séries, identificam o episódio pedido (extraídos do id do
          Stremio, formato imdb:season:episode). Usados para: (1) compor a
          chave de cache por episódio — sem isso, todo episódio de uma
          série reaproveitava o cache de qualquer outro episódio já
          buscado; e (2) repassar aos scrapers para busca/filtragem
          específica de episódio.

        Real-Debrid:
          - não há mais pré-checagem via instantAvailability
          - se houver token RD e magnet válido, o addon cria play session
            e delega a resolução real para /play no clique
          - include_p2p=True mantém também uma opção P2P para cada torrent
          - sem token, o retorno é sempre P2P
        """
        t_start = time.monotonic()
        # As fontes diretas rodam em paralelo com a busca de torrents. Se
        # qualquer coisa falhar depois, a tarefa é cancelada: não fica órfã
        # gastando cota de API sem ninguém para aguardá-la.
        direct_task: asyncio.Task[list[StreamResult]] | None = None
        if selected_sources and selected_sources & DIRECT_SOURCE_IDS:
            direct_task = asyncio.create_task(
                self._direct_streams(imdb_id, type, req_id, t_start, selected_sources)
            )
        # Biblioteca pessoal (Google Drive e pastas do Mega): só quando a
        # configuração tem uma conexão ou um link. Também roda em paralelo e
        # também é cancelada em caso de erro.
        drive_task: asyncio.Task[list[StreamResult]] | None = None
        # Addons do usuário só com ENABLE_USER_ADDONS; os públicos curados só
        # com ENABLE_PUBLIC_ADDONS (enabled_urls já devolve vazio se desligado).
        addons_ativos = tuple(addon_urls) if settings.ENABLE_USER_ADDONS else ()
        addons_ativos += public_addon_urls()
        if (
            drive_connection_id
            or (mega_links and settings.ENABLE_MEGA)
            or addons_ativos
        ):
            drive_task = asyncio.create_task(
                self._personal_streams(
                    drive_connection_id, mega_links, imdb_id, type, season, episode,
                    req_id, t_start, request_base_url, addons_ativos,
                )
            )
        try:
            return await self._get_streams_core(
                imdb_id, type, req_id, stremio_id, rd_token, rd_config_id,
                include_p2p, request_base_url, season, episode, selected_sources,
                preferred_audio, t_start=t_start, direct_task=direct_task,
                drive_task=drive_task, preferences=preferences,
            )
        except BaseException:
            for task in (direct_task, drive_task):
                if task is not None and not task.done():
                    task.cancel()
            raise

    async def _get_streams_core(
        self,
        imdb_id: str,
        type: str,
        req_id: str,
        stremio_id: str | None = None,
        rd_token: str | None = None,
        rd_config_id: str | None = None,
        include_p2p: bool = False,
        request_base_url: str | None = None,
        season: int | None = None,
        episode: int | None = None,
        selected_sources: frozenset[str] | None = None,
        preferred_audio: AudioPreference = DEFAULT_AUDIO,
        t_start: float | None = None,
        direct_task: asyncio.Task[list[StreamResult]] | None = None,
        drive_task: asyncio.Task[list[StreamResult]] | None = None,
        preferences: Preferences | None = None,
    ) -> list[StreamResult]:
        """Corpo de get_streams; ver a docstring dele."""
        assert t_start is not None
        logger.info(
            f"[{req_id}] Início: {type}/{imdb_id} "
            f"(season={season}, episode={episode}, budget={settings.REQUEST_BUDGET_SECONDS}s)"
        )

        async def catalog(selected_sources):
            cache_key = f"streams:{STREAM_CACHE_VERSION}:{imdb_id}:{type}"
            if season is not None and episode is not None:
                cache_key = f"{cache_key}:{season}:{episode}"
            # A chave do cache de torrents ignora as fontes diretas: marcar ou
            # desmarcar o Internet Archive (vídeo) não deve invalidar a busca P2P.
            torrent_selected = (
                selected_sources & TORRENT_SOURCE_IDS if selected_sources is not None else None
            )
            if torrent_selected is not None:
                ordered = ordered_source_ids(torrent_selected)
                manifest_in = sorted(i for i in torrent_selected if i not in ALL_SOURCE_IDS)
                source_key = ",".join([*ordered, *manifest_in]) or "none"
                cache_key = f"{cache_key}:sources={source_key}"
            manifest_tag = source_manifest.cache_tag()
            if manifest_tag:
                cache_key += f":mf={manifest_tag}"
            if preferences:
                cache_key += ":panel-raw-v1"
            if (torrent_selected is None or "betor" in torrent_selected) and settings.ENABLE_BETOR:
                for scraper in self.scrapers:
                    if isinstance(scraper, BeTorScraper):
                        # Não reutilizar resultados anteriores à validação de identidade.
                        cache_key += ":betor=v2-" + scraper.catalog_status.get("generation", "pending")
            if torrent_selected is not None and not torrent_selected:
                torrent_results: list[TorrentResult] | None = []
            else:
                torrent_results = await self._get_cached_torrents(cache_key, req_id)
            if torrent_results is None:
                torrent_results = await self._singleflight(
                    cache_key,
                    lambda: self._search_and_cache(
                        cache_key=cache_key,
                        imdb_id=imdb_id,
                        type=type,
                        req_id=req_id,
                        t_start=t_start,
                        season=season,
                        episode=episode,
                        selected_sources=torrent_selected, raw=preferences is not None,
                    ),
                )
            return torrent_results

        meta = {}
        if preferences:
            # Manifesto só entra em links sem seleção explícita de fontes.
            available = (
                TORRENT_SOURCE_IDS | source_manifest.enabled_source_ids()
                if selected_sources is None
                else selected_sources
            )
            # Fontes novas fora da lista fixa do painel (ex.: eztv, tpb) não
            # têm coluna no perfil; quando habilitadas, entram como primárias.
            habilitadas = {
                SOURCE_ID_BY_CLASS[s.__class__]
                for s in self.scrapers
                if s.__class__ in SOURCE_ID_BY_CLASS
            }
            extras = (available & habilitadas) - frozenset(IDS)
            primary = (preferences.sources(0) & available) | extras
            reserve = preferences.sources(1) & available
            candidates = await catalog(primary)
            favorite = next((scraper.name for flag, scraper in SCRAPER_REGISTRY
                             if SOURCE_ID_BY_FLAG[flag] == IDS[preferences.favorite]), "")

            def apply_profile(items):
                safe = [t for t in items if rd_token or _p2p_safe_for_request(t,type,season,episode)]
                if preferences.dedup:
                    safe = self._deduplicate(safe)
                return rank_torrents(preferences,safe,favorite)

            torrent_results = apply_profile(candidates)
            if reserve and len(torrent_results) < preferences.backup and self._budget_para_scrapers(t_start)>MIN_BUDGET_SCRAPERS:
                backups = await catalog(reserve)
                torrent_results = apply_profile(candidates + backups)
            meta = await cache.get(f"panel-meta:{type}:{imdb_id}") or {}
        else:
            torrent_results = await catalog(selected_sources)

        # Ordena os torrents uma vez. No modo híbrido, cada torrent elegível
        # pode gerar duas opções: uma via RD e outra via P2P.
        pares = [(torrent, bool(rd_token and torrent.magnet)) for torrent in torrent_results]
        torrents_ordenados = torrent_results if preferences else [torrent for torrent, _ in _sort_streams(pares, preferred_audio)]

        max_streams = max(1, settings.MAX_STREAMS_PER_REQUEST)
        # No modo híbrido cada torrent pode virar duas entradas (RD + P2P).
        if preferences:
            max_streams = min(max_streams,preferences.limit)
        # Limitar torrents ANTES do loop também limita play sessions/SQLite.
        max_torrents = max_streams // 2 if rd_token and include_p2p else max_streams
        max_torrents = max(1, max_torrents)
        if len(torrents_ordenados) > max_torrents:
            logger.info(
                f"[{req_id}] [LIMIT] {len(torrents_ordenados)} torrents ranqueados; "
                f"processando os {max_torrents} primeiros"
            )
            torrents_ordenados = torrents_ordenados[:max_torrents]

        rd_streams: list[StreamResult] = []
        p2p_streams: list[StreamResult] = []
        play_sessions_count = 0
        p2p_suppressed_count = 0

        def format_item(torrent, **kwargs):
            result = self._formatar_stream(torrent=torrent, **kwargs)
            if preferences:
                kind = "p2p" if result.infoHash else "debrid"
                result.name,result.title=display(preferences,torrent,meta,kind,season,episode)
            return result

        for torrent in torrents_ordenados:
            p2p_safe = _p2p_safe_for_request(torrent, type, season, episode)
            sessao_gravada = False
            play_id = ""

            if rd_token and torrent.magnet:
                play_id = str(uuid.uuid4())
                session_data = {
                    "magnet": torrent.magnet,
                    "info_hash": torrent.info_hash,
                    "imdb_id": imdb_id,
                    "stremio_id": stremio_id or imdb_id,
                    "type": type,
                    "req_id": req_id,
                    "created_at": time.time(),
                    "play_session_ttl": PLAY_SESSION_TTL_SECONDS,
                }
                if rd_config_id:
                    session_data["rd_config_id"] = rd_config_id
                else:
                    # Compatibilidade com instalações antigas cujo próprio
                    # token ainda está no caminho do manifest.
                    session_data["rd_token"] = rd_token
                try:
                    await cache.set(
                        f"play:{play_id}",
                        session_data,
                        ttl=PLAY_SESSION_TTL_SECONDS,
                    )
                    sessao_gravada = True
                except CacheWriteError as exc:
                    # Escrita obrigatória: sem a sessão no cache, /play
                    # devolveria 404 no clique. Oferecer o link seria pior
                    # que não oferecer — cai no fallback P2P abaixo.
                    logger.error(
                        f"[{req_id}] [PLAY SESSION] falha ao gravar "
                        f"{play_id[:8]}: {exc} — stream RD omitido para "
                        f"'{torrent.title[:40]}'"
                    )

            if sessao_gravada:
                base = request_base_url or settings.BASE_URL
                rd_streams.append(
                    format_item(
                        torrent=torrent,
                        has_play_url=True,
                        stream_url=f"{base}/play/{play_id}",
                    )
                )
                play_sessions_count += 1

                if include_p2p and p2p_safe:
                    p2p_streams.append(
                        format_item(
                            torrent=torrent,
                            has_play_url=False,
                            p2p_label=True,
                        )
                    )
                elif include_p2p:
                    p2p_suppressed_count += 1
            elif p2p_safe:
                # Sem token, ou quando uma fonte não trouxe magnet, mantém o
                # fallback P2P existente somente quando o arquivo é inequívoco.
                p2p_streams.append(
                    format_item(
                        torrent=torrent,
                        has_play_url=False,
                    )
                )
            else:
                p2p_suppressed_count += 1

        # RD primeiro para preservar a experiência premium; P2P vem abaixo.
        streams = (rd_streams + p2p_streams)[:max_streams]

        # Vídeo direto vem depois: nunca toma o lugar de um stream P2P/RD.
        direct_count = 0
        if direct_task is not None:
            # Prazo: o que resta do orçamento. Uma fonte direta lenta nunca
            # segura os torrents que já estão prontos.
            prazo = max(0.05, self._budget_para_scrapers(t_start))
            try:
                direct_streams = await asyncio.wait_for(direct_task, timeout=prazo)
            except TimeoutError:
                logger.warning(
                    f"[{req_id}] [DIRECT] prazo de {prazo:.1f}s esgotado — seguindo só com torrents"
                )
                direct_streams = []
            except Exception as exc:
                logger.warning(f"[{req_id}] [DIRECT] falhou: {exc}")
                direct_streams = []
            if preferences:
                direct_streams = [s for s in direct_streams if accepts_link(preferences,s)]
            streams = streams + direct_streams
            direct_count = len(direct_streams)

        # O visualizador externo nunca substitui uma opção de reprodução direta.
        if settings.ENABLE_PUBLIC_DRIVE:
            external = public_drive_matches(imdb_id, type, season, episode)
            if preferences:
                external = [s for s in external if accepts_link(preferences,s)]
            streams[1:1] = external

        # Os arquivos do próprio usuário vão no topo: são o que ele quer ver.
        drive_count = 0
        if drive_task is not None:
            prazo = max(0.05, self._budget_para_scrapers(t_start))
            try:
                drive_streams = await asyncio.wait_for(drive_task, timeout=prazo)
            except TimeoutError:
                logger.warning(f"[{req_id}] [DRIVE] prazo esgotado — seguindo sem a biblioteca")
                drive_streams = []
            except Exception as exc:
                logger.warning(f"[{req_id}] [DRIVE] falhou: {exc.__class__.__name__}")
                drive_streams = []
            if preferences:
                drive_streams = [s for s in drive_streams if accepts_link(preferences,s)]
            streams = drive_streams + streams
            drive_count = len(drive_streams)

        if preferences:
            streams = streams[:max_streams]
        elapsed_total = (time.monotonic() - t_start) * 1000
        logger.info(
            f"[{req_id}] Concluído: {len(streams)} streams "
            f"({len(rd_streams)} RD, {len(p2p_streams)} P2P, {direct_count} diretos, {drive_count} Drive), "
            f"{play_sessions_count} play sessions, "
            f"{p2p_suppressed_count} P2P ambiguos omitidos, {elapsed_total:.0f}ms"
        )

        return streams

    async def _fetch_year(self, imdb_id: str, type: str, budget: float) -> int | None:
        """Ano de lançamento pelo Cinemeta, com cache longo (o ano não muda)."""
        key = f"meta_year:v1:{imdb_id}"
        cached = await self._ler_cache(key)
        year_cached = cached.get("year") if isinstance(cached, dict) else None
        if isinstance(year_cached, int) and not isinstance(year_cached, bool):
            return year_cached

        # O título resolvido há pouco já trouxe o ano do mesmo JSON do Cinemeta.
        titulo = await self._ler_cache(self._title_cache_key(imdb_id, type))
        ano_titulo = titulo.get("year") if isinstance(titulo, dict) else None
        if isinstance(ano_titulo, int) and not isinstance(ano_titulo, bool):
            await self._gravar_best_effort(key, {"year": ano_titulo}, 30 * 86400, "-")
            return ano_titulo

        if budget < 1.0:
            return None
        try:
            async with (
                asyncio.timeout(min(budget, MAX_BUDGET_TITLE_FETCH)),
                self._metadata.session() as client,
            ):
                r = await client.get(f"https://v3-cinemeta.strem.io/meta/{type}/{imdb_id}.json")
            if r.status_code != 200:
                return None
            meta = r.json().get("meta", {})
            year = parse_year(meta.get("year") or meta.get("releaseInfo"))
        except Exception as exc:
            logger.warning(f"[DIRECT] ano indisponível para {imdb_id}: {exc}")
            return None
        if year is not None:
            await self._gravar_best_effort(key, {"year": year}, 30 * 86400, "-")
        return year

    async def _personal_streams(
        self,
        connection_id: str | None,
        mega_links: tuple[str, ...],
        imdb_id: str,
        type: str,
        season: int | None,
        episode: int | None,
        req_id: str,
        t_start: float,
        request_base_url: str | None,
        addon_urls: tuple[str, ...] = (),
    ) -> list[StreamResult]:
        """Fontes pessoais: arquivos do Drive e do Mega que casam com o título e os
        addons Stremio do próprio usuário. Cada uma falha sozinha.

        Com a URL base do servidor, o arquivo toca no próprio Stremio pelo proxy
        (`/drive/play/...` ou `/mega/play/...`). O Drive, sem ela, abre no navegador.
        """
        set_req_id(req_id)
        budget = self._budget_para_scrapers(t_start)
        if budget <= MIN_BUDGET_SCRAPERS:
            return []
        want_files = bool(connection_id) or bool(
            mega_links and settings.ENABLE_MEGA and request_base_url
        )
        addon_task: asyncio.Task[list[StreamResult]] | None = None
        if addon_urls:
            stremio_id = imdb_id
            if type == "series" and season is not None and episode is not None:
                stremio_id = f"{imdb_id}:{season}:{episode}"
            # Começa já: os addons não esperam a resolução do título.
            addon_task = asyncio.create_task(
                self._addon_streams(
                    addon_urls,
                    type,
                    imdb_id,
                    stremio_id,
                    req_id,
                    max_urls=MAX_ADDON_URLS + MAX_PUBLIC_ADDONS,
                )
            )
        try:
            file_jobs = []
            if want_files:
                query = await self._library_query(imdb_id, type, season, episode, req_id, t_start)
                if query is not None:
                    if connection_id:
                        file_jobs.append(
                            self._drive_streams(connection_id, query, req_id, request_base_url)
                        )
                    if mega_links and settings.ENABLE_MEGA and request_base_url:
                        file_jobs.append(
                            self._mega_streams(mega_links, query, req_id, request_base_url)
                        )
            groups = await asyncio.gather(*file_jobs)
            # Arquivos do próprio usuário primeiro; depois os addons dele.
            if addon_task is not None:
                groups = [*groups, await addon_task]
        except BaseException:
            if addon_task is not None and not addon_task.done():
                addon_task.cancel()
            raise
        return [stream for group in groups for stream in group]

    async def _library_query(
        self,
        imdb_id: str,
        type: str,
        season: int | None,
        episode: int | None,
        req_id: str,
        t_start: float,
    ) -> dict | None:
        budget = self._budget_para_scrapers(t_start)
        titulo_original, titulo_ptbr = await self._fetch_title(
            imdb_id, type, req_id, min(budget, MAX_BUDGET_TITLE_FETCH + 1.0)
        )
        if titulo_original == imdb_id and titulo_ptbr == imdb_id:
            logger.warning(f"[{req_id}] [BIBLIOTECA] título não resolvido — biblioteca pulada")
            return None
        year = None
        if type == "movie":
            year = await self._fetch_year(
                imdb_id, type, min(self._budget_para_scrapers(t_start), MAX_BUDGET_TITLE_FETCH)
            )
        return {
            "titles": list(dict.fromkeys([titulo_original, titulo_ptbr])),
            "year": year,
            "type": type,
            "season": season,
            "episode": episode,
        }

    async def _addon_streams(
        self,
        urls: tuple[str, ...],
        type: str,
        imdb_id: str,
        stremio_id: str,
        req_id: str,
        max_urls: int = MAX_ADDON_URLS,
    ) -> list[StreamResult]:
        async def one(raw: str) -> list[StreamResult]:
            try:
                return await user_addons.streams(
                    raw, type=type, stremio_id=stremio_id, imdb_id=imdb_id
                )
            except AddonError as exc:
                # A mensagem nunca cita a URL (ela traz as chaves do usuário).
                logger.warning(f"[{req_id}] [ADDON] addon indisponível: {exc.message}")
                return []
            except Exception as exc:  # um addon com defeito não derruba os demais
                logger.warning(f"[{req_id}] [ADDON] erro inesperado: {exc.__class__.__name__}")
                return []

        groups = await asyncio.gather(*(one(url) for url in urls[:max_urls]))
        return [stream for group in groups for stream in group][:MAX_PERSONAL_ADDON_STREAMS]

    async def _drive_streams(
        self, connection_id: str, query: dict, req_id: str, request_base_url: str | None
    ) -> list[StreamResult]:
        try:
            found = await drive_library.find(connection_id, **query)
        except DriveLibraryError as exc:
            # Mensagem sem nomes de arquivo nem credenciais.
            logger.warning(f"[{req_id}] [DRIVE] biblioteca indisponível: {exc}")
            return []
        streams: list[StreamResult] = []
        for entry in found:
            play_url = (
                f"{request_base_url.rstrip('/')}/drive/play/{make_play_token(connection_id, entry.id)}"
                if request_base_url
                else None
            )
            result = to_result(entry, play_url)
            if result is None:
                continue
            stream = self._formatar_direto(result)
            if play_url:
                stream.behaviorHints = playback_hints(entry)
            streams.append(stream)
        return streams

    async def _mega_streams(
        self, links: tuple[str, ...], query: dict, req_id: str, request_base_url: str
    ) -> list[StreamResult]:
        async def one(raw: str) -> list[StreamResult]:
            try:
                link = parse_folder_link(raw)
                found = await mega_library.find(link, **query)
            except MegaError as exc:
                # A mensagem nunca cita o link nem nomes de arquivo.
                logger.warning(f"[{req_id}] [MEGA] pasta indisponível: {exc.message}")
                return []
            out: list[StreamResult] = []
            for entry, node_key, folder in found:
                if not entry.size:
                    continue  # sem tamanho não há como atender Range
                token = make_mega_token(folder, entry.id, node_key, entry.size)
                play_url = f"{request_base_url.rstrip('/')}/mega/play/{token}"
                result = library_result(entry, play_url, "url", "Mega")
                stream = self._formatar_direto(result)
                stream.behaviorHints = playback_hints(entry, binge="tupi-mega")
                out.append(stream)
            return out

        groups = await asyncio.gather(*(one(link) for link in links))
        return [stream for group in groups for stream in group]

    @staticmethod
    def _direct_cache_key(provider: DirectProvider, imdb_id: str, type: str) -> str:
        """A chave inclui a configuração que muda o resultado (região, canais)."""
        source_id = SOURCE_ID_BY_CLASS[provider.__class__]
        scope = provider.cache_scope()
        scope_part = f":{scope}" if scope else ""
        return f"direct:{DIRECT_CACHE_VERSION}:{source_id}{scope_part}:{imdb_id}:{type}"

    async def _direct_streams(
        self,
        imdb_id: str,
        type: str,
        req_id: str,
        t_start: float,
        selected: frozenset[str],
    ) -> list[StreamResult]:
        """Busca nas fontes de vídeo direto selecionadas e formata para o Stremio."""
        set_req_id(req_id)
        providers = [
            p
            for p in self.direct_providers
            if SOURCE_ID_BY_CLASS.get(p.__class__) in selected
            and type in p.SUPPORTED_TYPES
        ]
        if not providers:
            return []

        found: list[DirectResult] = []
        pending: list[DirectProvider] = []
        for provider in providers:
            try:
                cached = await cache.get(self._direct_cache_key(provider, imdb_id, type))
            except Exception:
                cached = None
            if isinstance(cached, list):
                try:
                    found.extend(DirectResult.model_validate(item) for item in cached)
                    continue
                except ValueError:
                    pass  # registro antigo/corrompido: busca de novo
            pending.append(provider)

        agora = time.monotonic()
        pending = [
            p
            for p in pending
            if not (self.source_health.get(p.name, {}).get("skip_until") or 0) > agora
        ]
        budget = self._budget_para_scrapers(t_start)
        if pending and budget > MIN_BUDGET_SCRAPERS:
            found.extend(await self._run_direct(pending, imdb_id, type, req_id, budget))

        results = sorted(
            {r.target: r for r in found}.values(),
            key=lambda r: (not r.dubbed, _quality_score(r.quality), r.title),
        )[:MAX_DIRECT_STREAMS]
        return [self._formatar_direto(r) for r in results]

    async def _run_direct(
        self,
        providers: list[DirectProvider],
        imdb_id: str,
        type: str,
        req_id: str,
        budget: float,
    ) -> list[DirectResult]:
        # Só busca título e ano quando alguma fonte precisa deles. As que usam
        # o ID IMDb direto (ex.: TMDB) não dependem do Cinemeta.
        loop = asyncio.get_running_loop()
        # Prazo interno um pouco ANTES do externo (`wait_for` em get_streams):
        # assim a falha de uma fonte lenta é registrada e o circuit breaker
        # pode abrir. Se o corte externo viesse primeiro, a fonte seria
        # cancelada sem deixar rastro e todo pedido pagaria a espera de novo.
        deadline = loop.time() + max(0.0, budget - DIRECT_DEADLINE_MARGIN_SECONDS)

        def restante() -> float:
            return max(0.0, deadline - loop.time())

        queries: list[str] = []
        year: int | None = None
        if any(p.NEEDS_TITLE_YEAR for p in providers):
            titulo_original, titulo_ptbr = await self._fetch_title(
                imdb_id, type, req_id, min(restante(), MAX_BUDGET_TITLE_FETCH + 1.0)
            )
            if titulo_original == imdb_id and titulo_ptbr == imdb_id:
                logger.warning(f"[{req_id}] [DIRECT] título não resolvido — fontes por título puladas")
            else:
                year = await self._fetch_year(imdb_id, type, min(restante(), MAX_BUDGET_TITLE_FETCH))
                if year is None:
                    logger.warning(f"[{req_id}] [DIRECT] ano não resolvido — fontes por título puladas")
                else:
                    queries = list(dict.fromkeys([titulo_original, titulo_ptbr]))
        title_ready = bool(queries) and year is not None
        timeout = min(settings.SCRAPER_TIMEOUT_SECONDS + 2.0, restante())

        async def run(
            provider: DirectProvider,
        ) -> tuple[DirectProvider, list[DirectResult] | Exception | None, float]:
            set_req_id(req_id)
            if provider.NEEDS_TITLE_YEAR and not title_ready:
                return provider, None, 0.0  # pulada: não é falha nem "vazio"
            provider.last_error = None
            t0 = time.monotonic()
            collected: list[DirectResult] = []
            try:
                async with asyncio.timeout(timeout):
                    for query in (queries if provider.NEEDS_TITLE_YEAR else [""]):
                        collected.extend(
                            await provider.search_direct(query, imdb_id, type, year)
                        )
                        if provider.last_error:
                            break
                return provider, collected, (time.monotonic() - t0) * 1000
            except Exception as exc:  # TimeoutError incluído
                provider.last_error = str(exc) or exc.__class__.__name__
                return provider, exc, (time.monotonic() - t0) * 1000

        outcomes = await asyncio.gather(*(run(p) for p in providers))

        todos: list[DirectResult] = []
        for provider, resultado, elapsed_ms in outcomes:
            if resultado is None:
                continue  # pulada: sem telemetria e, principalmente, sem cache
            health = self.source_health.setdefault(provider.name, {})
            health.update(last_elapsed_ms=round(elapsed_ms), last_checked_at=time.time())
            key = self._direct_cache_key(provider, imdb_id, type)
            if isinstance(resultado, Exception):
                source_trust.record(provider.name, "error", elapsed_ms=elapsed_ms, results=0)
                self._registrar_falha(
                    health, str(resultado) or resultado.__class__.__name__, nome=provider.name
                )
                logger.warning(f"[{req_id}] [DIRECT] [{provider.name}] FALHOU: {resultado}")
                continue
            # Prazo de limite/cota da origem vira cooldown, como nos scrapers;
            # health.skip_until é persistido e sobrevive a um reinício.
            until = getattr(provider, "rate_limited_until", 0.0)
            if isinstance(until, (int, float)) and until > time.monotonic():
                source_trust.record(provider.name, "error", elapsed_ms=elapsed_ms, results=0)
                self._registrar_falha(
                    health,
                    provider.last_error or "limite de requisições",
                    "unavailable",
                    nome=provider.name,
                )
                health["skip_until"] = max(health.get("skip_until") or 0.0, until)
                logger.warning(f"[{req_id}] [DIRECT] [{provider.name}] em limite/cota — pausada")
                continue
            erro = provider.last_error
            if not resultado and erro:
                source_trust.record(provider.name, "error", elapsed_ms=elapsed_ms, results=0)
                self._registrar_falha(health, erro, status="unavailable", nome=provider.name)
                logger.warning(f"[{req_id}] [DIRECT] [{provider.name}] INDISPONÍVEL: {erro}")
                continue
            health.update(
                status="ok" if resultado else "empty",
                last_count=len(resultado),
                last_error=None,
                consecutive_failures=0,
                skip_until=None,
            )
            source_trust.record(
                provider.name,
                "ok" if resultado else "empty",
                elapsed_ms=elapsed_ms,
                results=len(resultado),
            )
            unique = list({r.target: r for r in resultado}.values())
            ttl = (
                (provider.cache_ttl or settings.CACHE_TTL)
                if unique
                else (provider.negative_cache_ttl or settings.NEGATIVE_CACHE_TTL_SECONDS)
            )
            await self._gravar_best_effort(
                key, [r.model_dump() for r in unique], ttl, req_id
            )
            todos.extend(unique)
        await self._persist_health()
        return todos

    @staticmethod
    def _formatar_direto(result: DirectResult) -> StreamResult:
        fields: dict = {}
        if result.kind == "youtube":
            fields["ytId"] = result.target
        elif result.kind == "external":
            fields["externalUrl"] = result.target
        else:
            fields["url"] = result.target
        return StreamResult(
            name=build_direct_name(result),
            title=build_direct_title(result),
            **fields,
        )

    @staticmethod
    def _source_cache_ttls() -> tuple[int, int]:
        if not settings.PER_SOURCE_CACHE_ENABLED:
            return 0, 0
        fresh = max(0, int(settings.SOURCE_CACHE_TTL_SECONDS))
        if fresh <= 0:
            return 0, 0
        return fresh, max(0, int(settings.SOURCE_CACHE_STALE_SECONDS))

    @staticmethod
    def _source_cache_key(
        scraper: BaseScraper,
        imdb_id: str,
        type: str,
        season: int | None,
        episode: int | None,
        query: str,
        original_title: str | None,
    ) -> str | None:
        source_id = (
            SOURCE_ID_BY_CLASS.get(scraper.__class__)
            or getattr(scraper, "source_id", "")
            or scraper.name
        )
        if not source_id:
            return None
        base = f"src:{SOURCE_CACHE_VERSION}:{source_id}:{imdb_id}:{type}"
        if season is not None and episode is not None:
            base = f"{base}:{season}:{episode}"
        if getattr(scraper, "source_id", ""):
            # Fonte declarativa: mudar o manifesto invalida o cache dela.
            tag = source_manifest.cache_tag()
            if tag:
                base = f"{base}:mf={tag}"
        digest = hashlib.sha256(
            f"{query}\x00{original_title or ''}".encode("utf-8", "surrogatepass")
        ).hexdigest()[:12]
        return f"{base}:q={digest}"

    @staticmethod
    async def _ler_cache_fonte(
        chave: str, req_id: str
    ) -> tuple[str, list[TorrentResult]] | None:
        try:
            payload = await cache.get(chave)
        except Exception:
            return None
        if not isinstance(payload, dict):
            return None
        resultados = payload.get("results")
        fresh_until = payload.get("fresh_until")
        stale_until = payload.get("stale_until")
        if not isinstance(resultados, list):
            return None
        if not isinstance(fresh_until, (int, float)) or not isinstance(stale_until, (int, float)):
            return None
        agora = time.time()
        if agora > stale_until:
            return None
        estado = "fresh" if agora <= fresh_until else "stale"
        try:
            torrents = [TorrentResult(**item) for item in resultados if isinstance(item, dict)]
        except Exception:
            return None
        logger.debug(f"[{req_id}] [CACHE FONTE] {estado}: {chave}")
        return estado, torrents

    async def _gravar_cache_fonte(
        self, chave: str | None, torrents: list[TorrentResult], req_id: str
    ) -> None:
        if not chave:
            return
        fresh, stale = self._source_cache_ttls()
        if fresh <= 0:
            return
        if not torrents:
            fresh = min(fresh, settings.NEGATIVE_CACHE_TTL_SECONDS)
        agora = time.time()
        payload = {
            "fresh_until": agora + fresh,
            "stale_until": agora + fresh + stale,
            "results": [t.model_dump() for t in torrents],
        }
        try:
            await cache.set(chave, payload, ttl=int(fresh + stale))
        except CacheWriteError as exc:
            logger.debug(f"[{req_id}] [CACHE FONTE] não gravado {chave}: {exc}")

    async def _executar_scraper(
        self,
        scraper: BaseScraper,
        query: str,
        imdb_id: str,
        type: str,
        budget: float,
        season: int | None,
        episode: int | None,
        original_title: str | None,
    ) -> tuple[list[TorrentResult] | Exception, float, str | None]:
        """Executa um scraper com timeout efetivo e as regras específicas de cada fonte."""
        timeout = min(settings.SCRAPER_TIMEOUT_SECONDS + 2.0, budget)
        t0 = time.monotonic()
        try:
            async with asyncio.timeout(timeout):
                if isinstance(scraper, TorrentsCSVScraper) and type == "movie":
                    year = await self._fetch_year(imdb_id, type, timeout)
                    if not year:
                        result = []
                        scraper.last_error = "Ano indisponível para Torrents-CSV"
                    else:
                        result = await scraper.search(query, imdb_id, type, year=year)
                        if (
                            not result
                            and not scraper.last_error
                            and original_title
                            and original_title != query
                        ):
                            result = await scraper.search(
                                original_title, imdb_id, type, year=year
                            )
                elif isinstance(scraper, BeTorScraper):
                    result = await scraper.search(
                        query, imdb_id, type, season=season, episode=episode,
                        original_title=original_title,
                    )
                else:
                    result = await scraper.search(
                        query, imdb_id, type, season=season, episode=episode
                    )
                if type == "movie" and isinstance(scraper, (TorrentsDBScraper, BeTorScraper)):
                    # A origem pode associar ao IMDb certo um remake de outro ano.
                    # Budget zero permite apenas ler o ano já resolvido pelo Cinemeta.
                    year = await self._fetch_year(imdb_id, type, 0)
                    if year:
                        result = [t for t in result if not _anos_divergem(str(year), t.title)]
            elapsed = (time.monotonic() - t0) * 1000
            return result, elapsed, scraper.last_error
        except TimeoutError:
            elapsed = (time.monotonic() - t0) * 1000
            error = TimeoutError(f"Timeout ({elapsed:.0f}ms, budget={budget:.1f}s)")
            scraper.last_error = str(error)
            return error, elapsed, scraper.last_error
        except Exception as exc:
            elapsed = (time.monotonic() - t0) * 1000
            scraper.last_error = str(exc)
            return exc, elapsed, scraper.last_error

    def _agendar_revalidacao_fonte(
        self,
        scraper: BaseScraper,
        chave: str,
        query: str,
        imdb_id: str,
        type: str,
        req_id: str,
        budget: float,
        season: int | None,
        episode: int | None,
        original_title: str | None,
    ) -> None:
        if chave in self._revalidando:
            return
        self._revalidando.add(chave)
        tarefa = asyncio.create_task(
            self._revalidar_fonte(
                scraper, chave, query, imdb_id, type, req_id, budget,
                season, episode, original_title,
            )
        )
        self._refresh_tasks.add(tarefa)

        def _fim(task: asyncio.Task) -> None:
            self._revalidando.discard(chave)
            self._refresh_tasks.discard(task)
            if not task.cancelled() and task.exception() is not None:
                logger.warning(
                    "[CACHE FONTE] revalidação falhou: %s", type(task.exception()).__name__
                )

        tarefa.add_done_callback(_fim)

    async def _revalidar_fonte(
        self,
        scraper: BaseScraper,
        chave: str,
        query: str,
        imdb_id: str,
        type: str,
        req_id: str,
        budget: float,
        season: int | None,
        episode: int | None,
        original_title: str | None,
    ) -> None:
        """Revalida em segundo plano uma fonte cujo cache venceu (stale)."""
        set_req_id(req_id)
        scraper.last_error = None
        resultado, elapsed_ms, erro = await self._executar_scraper(
            scraper, query, imdb_id, type, max(budget, 1.0), season, episode, original_title
        )
        health = self.source_health.setdefault(scraper.name, {})
        health.update(last_elapsed_ms=round(elapsed_ms), last_checked_at=time.time())
        if isinstance(resultado, Exception):
            source_trust.record(scraper.name, "error", elapsed_ms=elapsed_ms, results=0)
            self._registrar_falha(health, str(resultado), nome=scraper.name)
        elif not resultado and erro:
            source_trust.record(scraper.name, "error", elapsed_ms=elapsed_ms, results=0)
            self._registrar_falha(health, erro, status="unavailable", nome=scraper.name)
        else:
            health.update(
                status="ok" if resultado else "empty",
                last_count=len(resultado),
                last_error=None,
                consecutive_failures=0,
                skip_until=None,
            )
            source_trust.record(
                scraper.name,
                "ok" if resultado else "empty",
                elapsed_ms=elapsed_ms,
                results=len(resultado),
            )
            await self._gravar_cache_fonte(chave, resultado, req_id)
            logger.info(
                f"[{req_id}] [CACHE FONTE] revalidado {scraper.name}: "
                f"{len(resultado)} resultados"
            )
        await source_trust.persist()
        await self._persist_health()

    async def _run_scrapers(
        self, query: str, imdb_id: str, type: str,
        req_id: str, label: str, budget: float,
        season: int | None = None, episode: int | None = None,
        skip_query_independent: bool = False,
        original_title: str | None = None,
        raw: bool = False,
        selected_sources: frozenset[str] | None = None,
    ) -> ScrapeOutcome:
        """
        Executa scrapers em paralelo e registra a saúde da última consulta.

        skip_query_independent=True pula fontes com USES_TEXT_QUERY=False
        (ex: YTS, Brazuca — buscam só por imdb_id/season/episode). Usado na
        segunda rodada (título original): rodar essas fontes de novo com um
        texto de busca diferente não muda o resultado, então re-executá-las
        só desperdiça tempo de rede sem chance de achar algo novo.

        Circuit breaker: fontes com CIRCUIT_BREAKER_FAILURE_THRESHOLD falhas
        seguidas (erro ou indisponível — "vazio" não conta, é busca normal
        sem resultado) entram em cooldown e são puladas nas próximas
        chamadas até CIRCUIT_BREAKER_COOLDOWN_SECONDS se passarem. Isso evita
        pagar o timeout inteiro de uma fonte fora do ar em todo request.
        """
        if not self.scrapers:
            logger.warning(f"[{req_id}] Nenhum scraper ativo!")
            return ScrapeOutcome(ran=False)

        agora = time.monotonic()
        scrapers_a_rodar: list[BaseScraper] = []
        pulados = 0
        em_pausa = 0
        for scraper in self.scrapers:
            if type not in getattr(scraper.__class__, "SUPPORTED_TYPES", ("movie", "series")):
                pulados += 1
                continue
            if selected_sources is not None:
                source_id = SOURCE_ID_BY_CLASS.get(scraper.__class__)
                if source_id not in selected_sources:
                    pulados += 1
                    logger.debug(
                        f"[{req_id}] [{label}] [{scraper.name}] pulado — "
                        "não selecionado pelo usuário"
                    )
                    continue
            if skip_query_independent and not scraper.USES_TEXT_QUERY:
                pulados += 1
                logger.debug(
                    f"[{req_id}] [{label}] [{scraper.name}] pulado — não depende "
                    f"do texto de busca, já rodou na primeira rodada"
                )
                continue

            health = self.source_health.setdefault(scraper.name, {})
            skip_until = health.get("skip_until")
            if skip_until and agora < skip_until:
                pulados += 1
                em_pausa += 1
                logger.info(
                    f"[{req_id}] [{label}] [{scraper.name}] pulado — circuit breaker "
                    f"aberto (volta em {skip_until - agora:.0f}s)"
                )
                continue
            if source_trust.should_skip_for_budget(scraper.name, budget):
                pulados += 1
                logger.info(
                    f"[{req_id}] [{label}] [{scraper.name}] pulado — trust baixo "
                    f"({source_trust.score(scraper.name):.0f}) com budget curto ({budget:.1f}s)"
                )
                continue
            scrapers_a_rodar.append(scraper)

        if not scrapers_a_rodar:
            logger.warning(
                f"[{req_id}] Nenhuma fonte selecionada e disponível para esta rodada"
            )
            return ScrapeOutcome(ran=False, skipped_sources=pulados, cooling_sources=em_pausa)

        # Cache por fonte: resultado fresco ou vencido (stale) é servido na
        # hora; o vencido agenda revalidação em segundo plano; só as fontes
        # sem cache entram na rodada de rede.
        fontes_cache: list[tuple[BaseScraper, list[TorrentResult], str]] = []
        para_rodar: list[BaseScraper] = []
        chaves: dict[BaseScraper, str | None] = {}
        cache_ativo = self._source_cache_ttls()[0] > 0
        for scraper in scrapers_a_rodar:
            chave = (
                self._source_cache_key(
                    scraper, imdb_id, type, season, episode, query, original_title
                )
                if cache_ativo
                else None
            )
            chaves[scraper] = chave
            lido = await self._ler_cache_fonte(chave, req_id) if chave else None
            if lido is None:
                para_rodar.append(scraper)
                continue
            estado_cache, torrents = lido
            fontes_cache.append((scraper, torrents, estado_cache))
            if estado_cache == "stale":
                self._agendar_revalidacao_fonte(
                    scraper, chave, query, imdb_id, type, req_id, budget,
                    season, episode, original_title,
                )

        async def _timed_search(scraper: BaseScraper):
            set_req_id(req_id)
            scraper.last_error = None
            resultado, elapsed, erro = await self._executar_scraper(
                scraper, query, imdb_id, type, budget, season, episode, original_title
            )
            return scraper, resultado, elapsed, erro

        resultados = await asyncio.gather(*[_timed_search(s) for s in para_rodar])

        todos: list[TorrentResult] = []
        fontes_ok = 0
        fontes_com_falha = 0
        for scraper, torrents, estado_cache in fontes_cache:
            fontes_ok += 1
            todos.extend(torrents)
            logger.info(
                f"[{req_id}] [{label}] [{scraper.name}] cache {estado_cache}: "
                f"{len(torrents)} resultados"
            )
        for scraper, resultado, elapsed_ms, erro in resultados:
            health = self.source_health.setdefault(scraper.name, {})
            health.update(
                last_elapsed_ms=round(elapsed_ms),
                last_checked_at=time.time(),
            )

            # A tarefa filha tem seu próprio contexto de erro. O prazo de um
            # HTTP 429, por outro lado, é compartilhado por toda a origem.
            until = getattr(scraper, "rate_limited_until", 0.0)
            if isinstance(until, (int, float)) and until > time.monotonic():
                fontes_com_falha += 1
                source_trust.record(scraper.name, "error", elapsed_ms=elapsed_ms, results=0)
                self._registrar_falha(
                    health, "HTTP 429: limite de requisições", "unavailable", nome=scraper.name
                )
                health["skip_until"] = until
                if isinstance(resultado, list):
                    todos.extend(resultado)
                continue

            if isinstance(resultado, Exception):
                fontes_com_falha += 1
                source_trust.record(scraper.name, "error", elapsed_ms=elapsed_ms, results=0)
                self._registrar_falha(health, str(resultado), nome=scraper.name)
                logger.warning(
                    f"[{req_id}] [{label}] [{scraper.name}] FALHOU: "
                    f"{resultado} ({elapsed_ms:.0f}ms) "
                    f"[falhas seguidas: {health['consecutive_failures']}]"
                )
                if health.get("skip_until"):
                    logger.warning(
                        f"[{req_id}] [{label}] [{scraper.name}] circuit breaker ABERTO "
                        f"— pausado por {CIRCUIT_BREAKER_COOLDOWN_SECONDS}s"
                    )
                continue

            count = len(resultado)
            if count == 0 and erro:
                fontes_com_falha += 1
                source_trust.record(scraper.name, "error", elapsed_ms=elapsed_ms, results=0)
                self._registrar_falha(health, erro, status="unavailable", nome=scraper.name)
                logger.warning(
                    f"[{req_id}] [{label}] [{scraper.name}] INDISPONÍVEL: "
                    f"{erro} ({elapsed_ms:.0f}ms) "
                    f"[falhas seguidas: {health['consecutive_failures']}]"
                )
                if health.get("skip_until"):
                    logger.warning(
                        f"[{req_id}] [{label}] [{scraper.name}] circuit breaker ABERTO "
                        f"— pausado por {CIRCUIT_BREAKER_COOLDOWN_SECONDS}s"
                    )
            else:
                # Sucesso real (com ou sem resultado) — zera o contador de
                # falhas e fecha o circuit breaker se estava aberto.
                fontes_ok += 1
                health.update(
                    status="ok" if count else "empty",
                    last_count=count,
                    last_error=None,
                    consecutive_failures=0,
                    skip_until=None,
                )
                source_trust.record(
                    scraper.name,
                    "ok" if count else "empty",
                    elapsed_ms=elapsed_ms,
                    results=count,
                )
                await self._gravar_cache_fonte(chaves.get(scraper), resultado, req_id)
                logger.info(
                    f"[{req_id}] [{label}] [{scraper.name}] "
                    f"{count} resultados ({elapsed_ms:.0f}ms)"
                )
            todos.extend(resultado)

        await source_trust.persist()
        await self._persist_health()
        return ScrapeOutcome(
            torrents=todos if raw else self._deduplicate(todos),
            ok_sources=fontes_ok,
            failed_sources=fontes_com_falha,
            skipped_sources=pulados,
            cooling_sources=em_pausa,
        )

    async def _gravar_best_effort(
        self, chave: str, payload: list | dict, ttl: int | None, req_id: str
    ) -> bool:
        """
        Grava no cache tolerando falha.

        O cache de busca é best-effort: se a escrita falhar, a resposta desta
        requisição continua correta — só não vai ser reaproveitada. Bem
        diferente da play session, onde a escrita é obrigatória.
        """
        try:
            if ttl is None:
                await cache.set(chave, payload)
            else:
                await cache.set(chave, payload, ttl=ttl)
            return True
        except CacheWriteError as exc:
            logger.warning(
                f"[{req_id}] [CACHE] resultado de {chave} não foi gravado ({exc}) "
                "— a resposta desta requisição não é afetada"
            )
            return False

    async def _cachear_busca(
        self,
        cache_key: str,
        resultado: ScrapeOutcome,
        req_id: str,
        *,
        permitir_cache_negativo: bool = True,
    ) -> None:
        """
        Decide se — e por quanto tempo — o resultado da busca vai para o cache.

        Regra: vazio só é cacheável quando alguma fonte respondeu bem. Se
        todas falharam, estavam em cooldown ou nem chegaram a rodar, gravar
        `[]` transformaria uma indisponibilidade de segundos num "esse
        conteúdo não existe" de uma hora — e o próximo request nem tentaria
        de novo, porque acharia cache válido.
        """
        payload = [t.model_dump() for t in resultado.torrents]

        if resultado.torrents:
            ttl = None
            if (resultado.failed_sources or resultado.cooling_sources) and not any(
                "pt-br" in t.audio_languages for t in resultado.torrents
            ):
                ttl = min(settings.CACHE_TTL, 300)
            if await self._gravar_best_effort(cache_key, payload, ttl, req_id):
                logger.info(f"[{req_id}] [CACHE SET] {cache_key} → {len(payload)} torrents")
            return

        if resultado.confiavel and not permitir_cache_negativo:
            logger.warning(
                f"[{req_id}] [CACHE SKIP] {cache_key} -> vazio, mas a busca foi "
                "feita pelo imdb_id porque o titulo nao resolveu. Isso nao prova "
                "ausencia de conteudo — nao cacheado."
            )
            return

        if resultado.confiavel:
            ttl = settings.NEGATIVE_CACHE_TTL_SECONDS
            if await self._gravar_best_effort(cache_key, payload, ttl, req_id):
                logger.info(
                    f"[{req_id}] [CACHE SET] {cache_key} → vazio confirmado por "
                    f"{resultado.ok_sources} fonte(s), TTL curto de {ttl}s"
                )
            return

        logger.warning(
            f"[{req_id}] [CACHE SKIP] {cache_key} → vazio sem nenhuma fonte saudável "
            f"({resultado.failed_sources} falharam, {resultado.skipped_sources} puladas, "
            f"executou={resultado.ran}) — não cacheado para não congelar indisponibilidade"
        )

    def _registrar_falha(
        self, health: dict, erro: str, status: str = "error", *, nome: str | None = None
    ) -> None:
        """Incrementa o contador de falhas seguidas e abre o circuit breaker
        (define skip_until) quando o limite é atingido. O limiar é ajustado
        pelo trust score da fonte (confiável tolera mais falhas; histórico
        ruim abre antes); sem `nome`, vale o limiar base.

        `status` distingue os dois modos de falha que _run_scrapers já separa
        nos logs mas nunca conseguia refletir no /health:
          - "error":       o scraper levantou exceção ou estourou o timeout
          - "unavailable": retornou vazio tendo registrado erro de transporte

        Antes o valor era derivado do próprio health:
            "error" if health.get("status") != "unavailable" else "unavailable"
        Como nada em lugar nenhum jamais atribuía "unavailable", a condição
        era sempre verdadeira e o status era sempre "error" — o ramo
        "unavailable" era inalcançável e o /health nunca mostrava esse estado.
        """
        falhas = health.get("consecutive_failures", 0) + 1
        health.update(
            status=status,
            last_count=0,
            last_error=erro,
            consecutive_failures=falhas,
        )
        limite = source_trust.breaker_threshold(nome, CIRCUIT_BREAKER_FAILURE_THRESHOLD)
        if falhas >= limite:
            health["skip_until"] = time.monotonic() + CIRCUIT_BREAKER_COOLDOWN_SECONDS

    def _deduplicate(self, results: list[TorrentResult]) -> list[TorrentResult]:
        """
        Remove hashes repetidos, preserva os nomes de todas as fontes e
        reconcilia os metadados entre os duplicados.

        Antes, ao mesclar um hash repetido, os campos quality/dubbed/title
        ficavam travados no que o PRIMEIRO scraper a achar aquele hash
        tinha detectado — mesmo que outra fonte tivesse identificado a
        qualidade corretamente (a primeira só tinha "Desconhecida"),
        confirmado áudio dublado, ou trazido um release name mais
        descritivo. Isso jogava fora sinal que já tínhamos em mãos.
        """
        # Um hash pode conter vários arquivos. Só completar um índice
        # ausente quando existir exatamente uma opção para aquele hash.
        indices: dict[str, set[int]] = {}
        for candidate in results:
            if candidate.file_idx is not None:
                indices.setdefault(candidate.info_hash, set()).add(candidate.file_idx)
        by_hash: dict[tuple[str, int | None], TorrentResult] = {}
        for torrent in results:
            info_hash = torrent.info_hash.lower().strip()
            if not info_hash:
                continue

            options = indices.get(info_hash, set())
            idx = torrent.file_idx
            if idx is None and len(options) == 1:
                idx = next(iter(options))
            key = (info_hash, idx)
            existing = by_hash.get(key)
            if existing is None:
                # Guarda com o hash JA normalizado. Antes a normalizacao valia
                # so para a CHAVE do dicionario, e o objeto seguia com o hash
                # original — espacos e maiusculas vazavam para o campo infoHash
                # entregue ao Stremio e para os logs.
                by_hash[key] = (
                    torrent
                    if torrent.info_hash == info_hash
                    else torrent.model_copy(update={"info_hash": info_hash})
                )
                continue

            sources = [part.strip() for part in existing.source.split(" + ") if part.strip()]
            for source in [part.strip() for part in torrent.source.split(" + ") if part.strip()]:
                if source not in sources:
                    sources.append(source)

            updates: dict = {"source": " + ".join(sources)}
            updates["audio_languages"] = list(dict.fromkeys(
                existing.audio_languages + torrent.audio_languages
            ))
            languages = updates["audio_languages"]
            if "pt" in languages and ("pt-br" in languages or "pt-pt" in languages):
                languages.remove("pt")
            updates["explicit_br"] = existing.explicit_br or torrent.explicit_br
            updates["dual_audio"] = existing.dual_audio or torrent.dual_audio
            updates["movie_language"] = existing.movie_language or torrent.movie_language
            updates["media_tags"] = list(dict.fromkeys(
                existing.media_tags + torrent.media_tags
                + release_tags(existing.title) + release_tags(torrent.title)
            ))
            if existing.file_idx is None and torrent.file_idx is not None:
                updates["file_idx"] = torrent.file_idx
            merged_sources = list(existing.sources)
            for peer_source in torrent.sources:
                if peer_source not in merged_sources:
                    merged_sources.append(peer_source)
            if merged_sources != existing.sources:
                updates["sources"] = merged_sources[:MAX_P2P_SOURCES]
            if existing.size is None and torrent.size is not None:
                updates["size"] = torrent.size
            # A mesma rede não ganha pares por aparecer em outro índice.
            measured = [t for t in (existing, torrent) if t.seeders is not None]
            if measured:
                best = min(measured, key=lambda t: (
                    t.seed_age_class(), -(t.seed_measured_at or 0), -t.seeders,
                ))
                for field_name in ("seeders", "seed_source", "seed_measured_at",
                                   "seed_collected_at", "seed_record_updated"):
                    updates[field_name] = getattr(best, field_name)

            # "Desconhecida" perde para qualquer qualidade identificada por
            # outra fonte.
            if existing.quality == "Desconhecida" and torrent.quality != "Desconhecida":
                updates["quality"] = torrent.quality

            # Preserva a indicação de dublagem mesmo se o título mais longo não a trouxer.
            if torrent.dubbed and not existing.dubbed:
                updates["dubbed"] = True

            # Título nitidamente mais longo costuma carregar mais info de
            # release (grupo, tags de áudio/vídeo) — só troca com folga
            # (>20%) pra não ficar trocando por diferenças triviais.
            if len(torrent.title.strip()) > len(existing.title.strip()) * 1.2:
                updates["title"] = torrent.title

            by_hash[key] = existing.model_copy(update=updates)

        return list(by_hash.values())

    def get_source_health(self) -> list[dict]:
        """Retorna disponibilidade administrativa e saúde operacional."""
        agora = time.monotonic()
        by_name = {s.name: s for s in [*self.scrapers, *self.direct_providers]}
        items: list[dict] = []
        for flag_name, scraper_cls in ALL_REGISTRY:
            enabled = bool(getattr(settings, flag_name, False))
            name = scraper_cls.name
            source_id = SOURCE_ID_BY_FLAG[flag_name]
            instance = by_name.get(name)
            urls = [scraper_cls.base_url, *getattr(scraper_cls, "_fallback_urls", [])]
            configured_origins = {
                BaseScraper._origin(url) for url in urls if BaseScraper._origin(url)
            }
            active_origin = BaseScraper._origin(
                instance.base_url if instance is not None else scraper_cls.base_url
            )
            is_configured = getattr(scraper_cls, "is_configured", None)
            if enabled and callable(is_configured) and not is_configured():
                # Habilitada pelo administrador, mas falta chave/token no servidor.
                data = {
                    "id": source_id,
                    "source": name,
                    "flag": flag_name,
                    "enabled": True,
                    "status": "not_configured",
                    "last_count": None,
                    "last_error": "Falta configuração no servidor (chave ou token)",
                    "last_elapsed_ms": None,
                    "last_checked_at": None,
                    "consecutive_failures": 0,
                    "cooldown_remaining_seconds": 0,
                    "active_origin": active_origin,
                    "configured_mirrors": len(configured_origins),
                }
            elif enabled:
                data = dict(self.source_health.get(name, {"status": "not_checked"}))
                data.update(
                    id=source_id,
                    source=name,
                    flag=flag_name,
                    enabled=True,
                    active_origin=active_origin,
                    configured_mirrors=len(configured_origins),
                )
                skip_until = data.pop("skip_until", None)
                remaining = max(0, round(skip_until - agora)) if skip_until else 0
                data["cooldown_remaining_seconds"] = remaining
                if remaining:
                    data["status_before_cooldown"] = data.get("status", "error")
                    data["status"] = "cooldown"
            else:
                data = {
                    "id": source_id,
                    "source": name,
                    "flag": flag_name,
                    "enabled": False,
                    "status": "disabled",
                    "last_count": None,
                    "last_error": None,
                    "last_elapsed_ms": None,
                    "last_checked_at": None,
                    "consecutive_failures": 0,
                    "cooldown_remaining_seconds": 0,
                    "active_origin": active_origin,
                    "configured_mirrors": len(configured_origins),
                }
            if isinstance(instance, BeTorScraper):
                data["catalog"] = dict(instance.catalog_status)
            data["trust"] = source_trust.snapshot(name)
            items.append(data)
        for scraper in self._manifest_scrapers:
            source_id = getattr(scraper, "source_id", "")
            data = dict(self.source_health.get(scraper.name, {"status": "not_checked"}))
            data.setdefault("last_count", None)
            data.setdefault("last_error", None)
            data.setdefault("last_elapsed_ms", None)
            data.setdefault("last_checked_at", None)
            data.setdefault("consecutive_failures", 0)
            origens = {
                BaseScraper._origin(url)
                for url in [scraper.base_url, *getattr(scraper, "_fallback_urls", [])]
                if BaseScraper._origin(url)
            }
            data.update(
                id=source_id,
                source=scraper.name,
                flag="manifest",
                enabled=True,
                manifest=True,
                active_origin=BaseScraper._origin(scraper.base_url),
                configured_mirrors=len(origens),
            )
            skip_until = data.pop("skip_until", None)
            remaining = max(0, round(skip_until - agora)) if skip_until else 0
            data["cooldown_remaining_seconds"] = remaining
            if remaining:
                data["status_before_cooldown"] = data.get("status", "error")
                data["status"] = "cooldown"
            data["trust"] = source_trust.snapshot(scraper.name)
            items.append(data)
        return items

    async def _get_cached_torrents(self, cache_key: str, req_id: str) -> list[TorrentResult] | None:
        dados = await cache.get(cache_key)
        if dados is None:
            logger.info(f"[{req_id}] [CACHE MISS] {cache_key}")
            return None

        logger.info(f"[{req_id}] [CACHE HIT] {cache_key}")
        try:
            return [TorrentResult(**item) for item in dados]
        except Exception as e:
            logger.error(f"[{req_id}] [CACHE] Erro ao deserializar: {e}")
            return None

    def _formatar_stream(
        self,
        torrent: TorrentResult,
        has_play_url: bool,
        stream_url: str | None = None,
        p2p_label: bool = False,
    ) -> StreamResult:
        """
        Formata TorrentResult para StreamResult.

        Exclusão mútua explícita:
          stream_url presente -> url preenchida, infoHash OMITIDO
          stream_url ausente  -> infoHash preenchido, url OMITIDO
          Nunca os dois ao mesmo tempo.

        O parâmetro `tem_rd` saiu: ele só era passado como True junto com
        `stream_url`, e nesse caminho a função retorna antes de consultá-lo.
        O ramo `notWebReady` que ele controlava era inalcançável em produção
        — só um teste o mantinha vivo. A flag foi para onde ela sempre quis
        estar: no stream do Real-Debrid, que resolve para um link HTTP que
        frequentemente é MKV e não toca em navegador.
        """
        if stream_url:
            return StreamResult(
                name=build_stream_name(torrent, has_play_url=True),
                title=build_stream_title(torrent, has_play_url=True),
                url=stream_url,
                behaviorHints={
                    "bingeGroup": _binge_group(torrent, "rd"),
                    "notWebReady": True,
                },
            )

        behavior: dict = {"bingeGroup": _binge_group(torrent, "p2p")}

        return StreamResult(
            name=build_stream_name(torrent, has_play_url, p2p=p2p_label),
            title=build_stream_title(torrent, has_play_url, p2p=p2p_label),
            infoHash=torrent.info_hash,
            fileIdx=torrent.file_idx,
            sources=_p2p_sources(torrent) or None,
            behaviorHints=behavior,
        )

    async def close(self) -> None:
        for tarefa in list(self._refresh_tasks):
            tarefa.cancel()
        if self._refresh_tasks:
            await asyncio.gather(*list(self._refresh_tasks), return_exceptions=True)
        self._refresh_tasks.clear()
        self._revalidando.clear()
        try:
            await self._metadata.aclose()
        finally:
            for scraper in [*self.scrapers, *self.direct_providers]:
                await scraper.close()
