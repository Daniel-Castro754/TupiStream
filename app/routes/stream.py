import asyncio
import logging
import re
import time
import uuid
import weakref
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Path, Request, Response
from fastapi.responses import RedirectResponse

from app.audio import DEFAULT_AUDIO, AudioPreference
from app.models.config import settings
from app.public_url import public_base_url
from app.routes.panel import selected_profile
from app.scrapers.base import set_req_id
from app.services.cache import CacheWriteError, cache
from app.services.configuration_store import (
    ConfigurationCorruptError,
    ConfigurationNotFoundError,
    configuration_store,
)
from app.services.real_debrid import (
    EstadoPlayback,
    RealDebridPlaybackNotReadyError,
    RealDebridResolveError,
    RealDebridService,
    RealDebridTimeoutError,
)
from app.services.stream_aggregator import (
    PLAY_SESSION_TTL_SECONDS,
    SearchBusyError,
    StreamAggregator,
    parse_source_ids,
)

logger = logging.getLogger(__name__)
router = APIRouter()

ContentType = Literal["movie", "series"]
TokenPath = Annotated[str, Path(min_length=1, max_length=256)]
StreamIdPath = Annotated[str, Path(min_length=9, max_length=64)]
PlayIdPath = Annotated[str, Path(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9-]+$")]
SourceIdsPath = Annotated[
    str, Path(min_length=1, max_length=240, pattern=r"^[a-z0-9,-]+$")
]
_MOVIE_ID_RE = re.compile(r"^tt[0-9]{7,10}$")
_SERIES_ID_RE = re.compile(r"^tt[0-9]{7,10}:[0-9]{1,4}:[0-9]{1,4}$")

PLAY_NOT_READY_RETRY_AFTER_SECONDS = 2
# Retry mais conservador no 504: enquanto o fluxo RD nao for idempotente
# (o retry recomeca no addMagnet), convidar a repetir rapido multiplica
# torrent na conta do usuario.
PLAY_TIMEOUT_RETRY_AFTER_SECONDS = 5
# resolved_url e guardada na mesma play session.
# Por isso o TTL precisa ficar alinhado ao TTL da sessao para nao encurta-la.
PLAY_RESOLVED_URL_TTL_SECONDS = PLAY_SESSION_TTL_SECONDS

def proteger_resposta_com_token(response: Response) -> None:
    """
    Headers para respostas cuja URL carrega o token Real-Debrid no caminho.

    O que isso resolve:
      Cache-Control  impede que proxy ou browser guardem a resposta.
      Referrer-Policy impede que o caminho — com o token — seja enviado como
                     Referer numa navegacao que parta dali.
      X-Robots-Tag   impede indexacao, caso a URL vaze publicamente.

    O que isso NAO resolve, e vale ser explicito:
      O token continua no caminho da URL. Log de acesso do proxy, historico
      do navegador e a URL guardada pelo Stremio seguem expostos — header de
      resposta nao alcanca nada disso. A correcao de verdade e tirar o token
      da rota, o que quebra toda URL ja instalada e por isso e decisao de
      produto, nao de implementacao.
    """
    response.headers["Cache-Control"] = "no-store, private"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-Robots-Tag"] = "noindex, nofollow"


# Instancia global do agregador.
aggregator = StreamAggregator()


async def _get_streams_with_capacity(request, **kwargs):
    """Traduz saturação interna para um 503 curto e explícito."""
    try:
        preferences=selected_profile(request)
        if preferences is not None:
            kwargs["preferences"]=preferences
        return await aggregator.get_streams(**kwargs)
    except SearchBusyError as exc:
        raise HTTPException(
            status_code=503,
            detail="Muitas buscas em andamento. Tente novamente em instantes.",
            headers={"Retry-After": str(settings.SEARCH_RETRY_AFTER_SECONDS)},
        ) from exc


class _PlayLocks:
    """
    Um lock por play_id, sem crescimento ilimitado.

    Sem lock, HEAD e GET concorrentes — padrao comum de player, e a propria
    docstring de /play descreve — leem `resolved_url` como ausente e executam
    o fluxo Real-Debrid os DOIS. Medido: addMagnet=2 sem lock, 1 com lock.

    WeakValueDictionary porque cada busca com token RD cria uma play session
    POR TORRENT: com dict comum, 5000 play_ids deixariam 5000 locks mortos na
    memoria. Medido: 0 entradas vivas apos 5000 ids.

    Contrato de uso: quem chama `obter()` PRECISA segurar a referencia numa
    variavel local durante todo o `async with`. E ela que mantem a entrada
    viva e garante que um concorrente pegue o MESMO objeto — soltar entre o
    lookup e o uso criaria um lock novo e quebraria a exclusao mutua.
    """

    def __init__(self) -> None:
        self._locks: weakref.WeakValueDictionary[str, asyncio.Lock] = (
            weakref.WeakValueDictionary()
        )
        self._guard = asyncio.Lock()

    async def obter(self, play_id: str) -> asyncio.Lock:
        async with self._guard:
            lock = self._locks.get(play_id)
            if lock is None:
                lock = asyncio.Lock()
                self._locks[play_id] = lock
            return lock


_play_locks = _PlayLocks()


def _ttl_restante_da_sessao(session_data: dict) -> int:
    """
    TTL que resta desde a CRIACAO da sessao, nao 30 min a partir de agora.

    `cache.set` faz INSERT OR REPLACE e regrava `created_at`, entao gravar
    com o TTL cheio reinicia a janela de 30 minutos. Com um cliente
    insistindo em retry, a sessao — e o token Real-Debrid em texto puro
    dentro dela — sobreviveria indefinidamente.

    Sessao antiga sem `created_at` cai no TTL cheio: sem a referencia nao
    da para calcular, e encurtar arbitrariamente seria pior.
    """
    criada_em = session_data.get("created_at")
    if not isinstance(criada_em, (int, float)):
        return PLAY_SESSION_TTL_SECONDS
    restante = PLAY_SESSION_TTL_SECONDS - (time.time() - criada_em)
    return max(1, round(restante))


async def _persistir_progresso(
    play_key: str, session_data: dict, estado: EstadoPlayback, req_id: str
) -> None:
    """
    Grava na sessao o que o fluxo RD ja conseguiu, mesmo quando ele falha.

    E isto que torna o retry barato: sem o rd_torrent_id gravado, a proxima
    tentativa recomeca no addMagnet e o RD cria mais um torrent na conta.
    """
    if estado.rd_torrent_id is None:
        return
    if (
        session_data.get("rd_torrent_id") == estado.rd_torrent_id
        and session_data.get("selected_file_id") == estado.selected_file_id
    ):
        return

    session_data["rd_torrent_id"] = estado.rd_torrent_id
    session_data["selected_file_id"] = estado.selected_file_id
    try:
        await cache.set(
            play_key, session_data, ttl=_ttl_restante_da_sessao(session_data)
        )
        logger.info(
            f"[{req_id}] [PLAY] progresso salvo "
            f"(torrent={estado.rd_torrent_id}, arquivo={estado.selected_file_id})"
        )
    except CacheWriteError as exc:
        # Best-effort: o proximo retry so vai pagar o addMagnet de novo.
        logger.warning(f"[{req_id}] [PLAY] progresso nao persistido: {exc}")


def parse_selected_sources(raw: str) -> frozenset[str]:
    try:
        return parse_source_ids(raw)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def _play_ref(play_id: str) -> str:
    """Reduz o identificador nos logs para evitar ruido desnecessario."""
    return play_id[:8]


def _request_base_url(request: Request) -> str:
    """Base pública dos links gerados: BASE_URL configurada ou a da requisição."""
    return public_base_url(request)


def _validate_stream_id(content_type: ContentType, raw_id: str) -> None:
    """Rejeita antes de tocar cache, Cinemeta, scrapers ou Real-Debrid."""
    value = raw_id.removesuffix(".json")
    pattern = _MOVIE_ID_RE if content_type == "movie" else _SERIES_ID_RE
    if not pattern.fullmatch(value):
        expected = "tt1234567" if content_type == "movie" else "tt1234567:1:5"
        raise HTTPException(
            status_code=422,
            detail=f"ID invalido para {content_type}. Formato esperado: {expected}",
        )


def _parse_stremio_id(id: str) -> tuple[str, int | None, int | None]:
    """
    Extrai imdb_id, season e episode do id do Stremio.

    Formato de série: imdb_id:season:episode (ex: tt1234567:1:5).
    Formato de filme: só o imdb_id.

    Antes, o código só fazia id.split(":")[0], descartando season/episode
    por completo — todo pedido de série virava uma busca genérica pelo
    título do show, sem filtrar pelo episódio certo.
    """
    raw = id.replace(".json", "")
    partes = raw.split(":")
    imdb_id = partes[0]
    season: int | None = None
    episode: int | None = None
    if len(partes) >= 3:
        try:
            season = int(partes[1])
            episode = int(partes[2])
        except ValueError:
            season = None
            episode = None
    return imdb_id, season, episode


async def _get_selected_streams(
    *,
    source_ids: str,
    rd_token: str | None,
    rd_config_id: str | None = None,
    content_type: ContentType,
    stremio_id: str,
    request: Request,
    response: Response | None,
    include_p2p: bool,
    preferred_audio: AudioPreference = DEFAULT_AUDIO,
    drive_connection_id: str | None = None,
    mega_links: tuple[str, ...] = (),
    addon_urls: tuple[str, ...] = (),
) -> dict:
    selected = parse_selected_sources(source_ids)
    if response is not None and rd_token:
        proteger_resposta_com_token(response)
    _validate_stream_id(content_type, stremio_id)
    req_id = uuid.uuid4().hex[:8]
    set_req_id(req_id)
    t0 = time.monotonic()
    imdb_id, season, episode = _parse_stremio_id(stremio_id)
    token = rd_token if rd_token and rd_token.lower() != "none" else None

    streams = await _get_streams_with_capacity(
        request,
        imdb_id=imdb_id,
        stremio_id=stremio_id.replace(".json", ""),
        type=content_type,
        req_id=req_id,
        rd_token=token,
        rd_config_id=rd_config_id,
        include_p2p=include_p2p,
        request_base_url=_request_base_url(request),
        season=season,
        episode=episode,
        selected_sources=selected,
        preferred_audio=preferred_audio,
        drive_connection_id=drive_connection_id,
        mega_links=mega_links,
        addon_urls=addon_urls,
    )
    elapsed = (time.monotonic() - t0) * 1000
    logger.info(
        f"[{req_id}] [STREAM SELECTED] {content_type}/{imdb_id} -> "
        f"{len(streams)} resultados, fontes={','.join(sorted(selected))} "
        f"({elapsed:.0f}ms)"
    )
    return {"streams": [stream.model_dump(exclude_none=True) for stream in streams]}


# Apenas os dois links P2P canônicos de 1.3.0. Preservar seleções
# personalizadas, URLs com idioma explícito e configurações Real-Debrid.
_LEGACY_BR_PRESETS = frozenset({
    "apache,comando,brazuca,yts,archive",
    "apache,comando,hdr,micoleao,brazuca,yts,archive,torrentgalaxy,1337x,rutracker",
})


_BR_PRESET_SETS = {frozenset(p.split(",")) | {"micoleao", "indexbr"} for p in _LEGACY_BR_PRESETS}


@router.get("/audio/{preferred_audio}/sources/{source_ids}/stream/{type}/{id}.json")
@router.get("/sources/{source_ids}/stream/{type}/{id}.json")
async def get_streams_selected(
    source_ids: SourceIdsPath,
    type: ContentType,
    id: StreamIdPath,
    request: Request,
    preferred_audio: AudioPreference = DEFAULT_AUDIO,
) -> dict:
    if (
        settings.UPGRADE_LEGACY_BR_PRESETS
        and preferred_audio == DEFAULT_AUDIO
        and "preferred_audio" not in request.path_params
        and source_ids in _LEGACY_BR_PRESETS
    ):
        source_ids += ",indexbr"
        if "micoleao" not in source_ids.split(","):
            source_ids += ",micoleao"
    # A página de 1.3.1 gera /audio/pt-br mesmo para a seleção padrão.
    if (
        settings.UPGRADE_LEGACY_BR_PRESETS
        and preferred_audio == DEFAULT_AUDIO
        and frozenset(source_ids.split(",")) in _BR_PRESET_SETS
    ):
        for flag, source in (
            ("ENABLE_TORRENTSCSV", "torrentscsv"),
            ("ENABLE_TORRENTSDB", "torrentsdb"),
            ("ENABLE_BETOR", "betor"),
        ):
            if getattr(settings, flag):
                source_ids += "," + source
    return await _get_selected_streams(
        source_ids=source_ids,
        preferred_audio=preferred_audio,
        rd_token=None,
        content_type=type,
        stremio_id=id,
        request=request,
        response=None,
        include_p2p=False,
    )


@router.get("/sources/{source_ids}/hybrid/{rd_token}/stream/{type}/{id}.json")
async def get_streams_selected_hybrid(
    source_ids: SourceIdsPath,
    rd_token: TokenPath,
    type: ContentType,
    id: StreamIdPath,
    request: Request,
    response: Response,
) -> dict:
    return await _get_selected_streams(
        source_ids=source_ids,
        rd_token=rd_token,
        content_type=type,
        stremio_id=id,
        request=request,
        response=response,
        include_p2p=True,
    )


@router.get("/sources/{source_ids}/{rd_token}/stream/{type}/{id}.json")
async def get_streams_selected_with_rd(
    source_ids: SourceIdsPath,
    rd_token: TokenPath,
    type: ContentType,
    id: StreamIdPath,
    request: Request,
    response: Response,
) -> dict:
    return await _get_selected_streams(
        source_ids=source_ids,
        rd_token=rd_token,
        content_type=type,
        stremio_id=id,
        request=request,
        response=response,
        include_p2p=False,
    )


@router.get("/{rd_token}/stream/{type}/{id}.json")
async def get_streams_with_rd(
    rd_token: TokenPath,
    type: ContentType,
    id: StreamIdPath,
    request: Request,
    response: Response,
) -> dict:
    """
    Endpoint de streams com token RD no path.

    Compatibilidade atual:
      O token continua no path do manifest/stream. Este modulo nunca registra
      o token em logs manuais; o risco residual fica nos access logs da infra.
    """
    proteger_resposta_com_token(response)
    _validate_stream_id(type, id)
    req_id = uuid.uuid4().hex[:8]
    set_req_id(req_id)
    t0 = time.monotonic()
    imdb_id, season, episode = _parse_stremio_id(id)
    token = rd_token if rd_token.lower() != "none" else None

    streams = await _get_streams_with_capacity(
        request,
        imdb_id=imdb_id,
        stremio_id=id.replace(".json", ""),
        type=type,
        req_id=req_id,
        rd_token=token,
        include_p2p=False,
        request_base_url=_request_base_url(request),
        season=season,
        episode=episode,
    )

    elapsed = (time.monotonic() - t0) * 1000
    logger.info(
        f"[{req_id}] [STREAM] {type}/{imdb_id} -> {len(streams)} resultados ({elapsed:.0f}ms)"
    )
    return {"streams": [stream.model_dump(exclude_none=True) for stream in streams]}


@router.get("/hybrid/{rd_token}/stream/{type}/{id}.json")
async def get_streams_hybrid(
    rd_token: TokenPath,
    type: ContentType,
    id: StreamIdPath,
    request: Request,
    response: Response,
) -> dict:
    """Endpoint híbrido: resultados Real-Debrid e P2P na mesma busca."""
    proteger_resposta_com_token(response)
    _validate_stream_id(type, id)
    req_id = uuid.uuid4().hex[:8]
    set_req_id(req_id)
    t0 = time.monotonic()
    imdb_id, season, episode = _parse_stremio_id(id)
    token = rd_token if rd_token.lower() != "none" else None

    streams = await _get_streams_with_capacity(
        request,
        imdb_id=imdb_id,
        stremio_id=id.replace(".json", ""),
        type=type,
        req_id=req_id,
        rd_token=token,
        include_p2p=True,
        request_base_url=_request_base_url(request),
        season=season,
        episode=episode,
    )

    elapsed = (time.monotonic() - t0) * 1000
    logger.info(
        f"[{req_id}] [STREAM HYBRID] {type}/{imdb_id} -> "
        f"{len(streams)} resultados ({elapsed:.0f}ms)"
    )
    return {"streams": [stream.model_dump(exclude_none=True) for stream in streams]}


@router.get("/stream/{type}/{id}.json")
async def get_streams(type: ContentType, id: StreamIdPath, request: Request) -> dict:
    """Endpoint de streams sem token RD."""
    _validate_stream_id(type, id)
    req_id = uuid.uuid4().hex[:8]
    set_req_id(req_id)
    t0 = time.monotonic()
    imdb_id, season, episode = _parse_stremio_id(id)

    streams = await _get_streams_with_capacity(
        request,
        imdb_id=imdb_id,
        stremio_id=id.replace(".json", ""),
        type=type,
        req_id=req_id,
        rd_token=None,
        request_base_url=_request_base_url(request),
        season=season,
        episode=episode,
    )

    elapsed = (time.monotonic() - t0) * 1000
    logger.info(
        f"[{req_id}] [STREAM] {type}/{imdb_id} -> {len(streams)} resultados ({elapsed:.0f}ms)"
    )
    return {"streams": [stream.model_dump(exclude_none=True) for stream in streams]}


@router.api_route("/play/{play_id}", methods=["GET", "HEAD"])
async def play_stream(play_id: PlayIdPath, request: Request):
    """
    Serializa por play_id e delega.

    O lock precisa envolver ler-a-sessao / checar-resolved_url / resolver /
    gravar. Sem ele, HEAD e GET concorrentes leem `resolved_url` como ausente
    e executam o fluxo RD os dois — criando dois torrents para um clique.
    """
    # Referencia forte durante todo o `async with`: e ela que garante que o
    # concorrente pegue o MESMO lock (ver _PlayLocks).
    lock = await _play_locks.obter(play_id)
    async with lock:
        return await _resolver_play(play_id, request)


async def _resolver_play(play_id: str, request: Request):
    """
    Resolve a sessao de playback e redireciona para o link HTTP do RD.

    Aceita GET e HEAD:
      Alguns clientes (Stremio, players de video) fazem HEAD antes do GET
      para validar que a URL e alcancavel. Sem suporte a HEAD, o servidor
      retornava 405 e o cliente abortava com ERR_OPENING_MEDIA.

    Cache de URL resolvida:
      Apos resolver via RD, a URL e guardada na mesma play session.
      Como o cache reutiliza a mesma chave `play:{id}`, o TTL da resolved_url
      fica alinhado ao TTL da propria sessao para nao encurta-la.
      Se o cliente fizer HEAD seguido de GET (padrao comum), o segundo
      request reutiliza a URL ja resolvida sem repetir o fluxo RD.

    Fluxo atual:
      - usa a play session criada em /stream sem pre-checagem do RD
      - tenta o fluxo lazy addMagnet -> selectFiles -> info -> unrestrict/link
      - se o torrent ainda nao estiver pronto, faz retries curtos e retorna 503 temporario
      - continua multi-use com TTL curto

    Escolha de status:
      - sucesso continua em 302
      - "nao pronto" usa 503 + Retry-After, e nao 409, porque representa
        indisponibilidade temporaria e nao depende de suporte especifico do
        cliente a um codigo de conflito
      - falha operacional continua em 502
    """
    t0 = time.monotonic()
    method = request.method
    play_key = f"play:{play_id}"
    play_ref = _play_ref(play_id)
    session_data, session_status = await cache.get_with_status(play_key)
    if not session_data:
        if session_status == "expired":
            logger.warning(f"[PLAY] {method} 404 sessao expirada {play_ref} (TTL excedido)")
            raise HTTPException(
                status_code=404,
                detail="Sessao de playback expirada. Gere um novo stream.",
            )
        logger.warning(
            f"[PLAY] {method} 404 sessao inexistente {play_ref} "
            "(play_id invalido ou nunca criado)"
        )
        raise HTTPException(
            status_code=404,
            detail="Sessao de playback inexistente. Gere um novo stream.",
        )

    if not isinstance(session_data, dict):
        logger.error(
            f"[PLAY] {method} 500 sessao corrompida {play_ref} "
            f"(tipo={type(session_data).__name__})"
        )
        raise HTTPException(status_code=500, detail="Sessao de playback corrompida")

    req_id = session_data.get("req_id", play_ref)

    # Reutiliza URL ja resolvida se disponivel (evita re-resolve no HEAD+GET)
    cached_url = session_data.get("resolved_url")
    if cached_url:
        elapsed = (time.monotonic() - t0) * 1000
        logger.info(f"[{req_id}] [PLAY] {method} 302 (cached) {play_ref} ({elapsed:.0f}ms)")
        return RedirectResponse(url=cached_url, status_code=302)

    rd_token = session_data.get("rd_token")
    rd_config_id = session_data.get("rd_config_id")
    if rd_config_id and not rd_token:
        try:
            private = await configuration_store.get(rd_config_id)
            rd_token = private.rd_token
        except ConfigurationNotFoundError as exc:
            raise HTTPException(
                status_code=410,
                detail="Configuração de reprodução expirada. Gere uma nova instalação.",
            ) from exc
        except ConfigurationCorruptError as exc:
            raise HTTPException(
                status_code=500,
                detail="Configuração privada inválida. Gere uma nova instalação.",
            ) from exc
    magnet = session_data.get("magnet")
    type_ = session_data.get("type", "movie")
    stremio_id = session_data.get("stremio_id", "")

    missing_fields = [
        field_name
        for field_name, value in {
            "rd_token": rd_token,
            "magnet": magnet,
        }.items()
        if not value
    ]
    if missing_fields:
        logger.error(
            f"[{req_id}] [PLAY] {method} 500 sessao corrompida {play_ref} "
            f"(faltando: {', '.join(missing_fields)})"
        )
        raise HTTPException(status_code=500, detail="Sessao de playback corrompida")

    logger.info(f"[{req_id}] [PLAY] {method} Inicio {play_ref}")

    rd = RealDebridService(rd_token, req_id=req_id, play_ref=play_ref)
    prazo = asyncio.get_running_loop().time() + settings.PLAYBACK_BUDGET_SECONDS
    # Retoma o que uma tentativa anterior ja tiver conseguido.
    estado = EstadoPlayback(
        rd_torrent_id=session_data.get("rd_torrent_id"),
        selected_file_id=session_data.get("selected_file_id"),
    )
    if estado.rd_torrent_id:
        logger.info(
            f"[{req_id}] [PLAY] {method} retomando {play_ref} "
            f"(torrent={estado.rd_torrent_id})"
        )
    try:
        try:
            stream_url = await rd.get_stream_url(
                magnet=magnet,
                type=type_,
                stremio_id=stremio_id,
                deadline=prazo,
                estado=estado,
            )
        except RealDebridTimeoutError as exc:
            # 504 e nao 502: o upstream nao respondeu a tempo, nao falhou.
            # 503 continua reservado para "torrent ainda nao pronto".
            elapsed = (time.monotonic() - t0) * 1000
            logger.error(
                f"[{req_id}] [PLAY] {method} 504 deadline de playback "
                f"({settings.PLAYBACK_BUDGET_SECONDS}s) {play_ref} ({elapsed:.0f}ms)"
            )
            raise HTTPException(
                status_code=504,
                detail="Tempo esgotado ao resolver o playback. Tente novamente.",
                headers={
                    "Retry-After": str(PLAY_TIMEOUT_RETRY_AFTER_SECONDS),
                    "Cache-Control": "no-store",
                },
            ) from exc
        except RealDebridPlaybackNotReadyError as exc:
            elapsed = (time.monotonic() - t0) * 1000
            logger.warning(
                f"[{req_id}] [PLAY] {method} 503 nao pronto {play_ref} ({elapsed:.0f}ms)"
            )
            raise HTTPException(
                status_code=503,
                detail=str(exc),
                headers={
                    "Retry-After": str(PLAY_NOT_READY_RETRY_AFTER_SECONDS),
                    "Cache-Control": "no-store",
                },
            ) from exc
        except RealDebridResolveError as exc:
            elapsed = (time.monotonic() - t0) * 1000
            logger.error(
                f"[{req_id}] [PLAY] {method} 502 falha operacional "
                f"{play_ref} ({elapsed:.0f}ms)"
            )
            raise HTTPException(status_code=502, detail=str(exc)) from exc

        # Guarda URL resolvida na session para reuso (HEAD+GET, retries).
        # Best-effort: se falhar, o redirect desta requisicao continua valido;
        # o proximo acesso apenas paga o fluxo RD de novo.
        session_data["resolved_url"] = stream_url
        session_data["rd_torrent_id"] = estado.rd_torrent_id
        session_data["selected_file_id"] = estado.selected_file_id
        try:
            await cache.set(
                play_key, session_data, ttl=_ttl_restante_da_sessao(session_data)
            )
        except CacheWriteError as exc:
            logger.warning(
                f"[{req_id}] [PLAY] {method} nao foi possivel cachear a URL "
                f"resolvida de {play_ref}: {exc}"
            )

        elapsed = (time.monotonic() - t0) * 1000
        logger.info(f"[{req_id}] [PLAY] {method} 302 redirect {play_ref} ({elapsed:.0f}ms)")
        return RedirectResponse(url=stream_url, status_code=302)
    finally:
        # Persiste o progresso ANTES de fechar, e em finally: o caminho que
        # mais importa e justamente o de falha (503/504), onde o retry vem
        # logo depois.
        await _persistir_progresso(play_key, session_data, estado, req_id)
        await rd.close()
