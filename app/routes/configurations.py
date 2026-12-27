"""Criação e consumo de configurações privadas sem credencial na URL."""

import math
from typing import Annotated

from fastapi import APIRouter, HTTPException, Path, Request, Response, status
from pydantic import BaseModel, Field

from app.audio import DEFAULT_AUDIO, AudioPreference
from app.http_security import require_same_origin
from app.models.config import settings
from app.public_url import public_base_url
from app.routes.stream import (
    ContentType,
    StreamIdPath,
    _get_selected_streams,
    parse_selected_sources,
    proteger_resposta_com_token,
)
from app.services.configuration_store import (
    MAX_ADDON_URLS,
    MAX_MEGA_LINKS,
    ConfigurationCorruptError,
    ConfigurationNotFoundError,
    PrivateConfiguration,
    configuration_store,
)
from app.services.google_drive import google_drive_auth
from app.services.mega import MegaError, parse_folder_link
from app.services.rate_limit import SlidingWindowLimiter
from app.services.stream_aggregator import ALL_SOURCE_IDS, ordered_source_ids
from app.services.user_addons import AddonError, parse_addon_url

router = APIRouter()
ConfigurationIdPath = Annotated[
    str, Path(min_length=32, max_length=32, pattern=r"^[A-Za-z0-9_-]+$")
]

# Sem autenticação, cada POST cria uma linha com TTL de um ano no SQLite.
# O teto por IP evita que uma página ou script consiga encher o cache.
_config_create_limiter = SlidingWindowLimiter()


def _client_key(request: Request) -> str:
    return request.client.host if request.client else "desconhecido"


class CreateConfigurationRequest(BaseModel):
    # Pode ficar vazio quando há uma conexão com o Drive (biblioteca pessoal).
    rd_token: str = Field(default="", max_length=256)
    drive_connection_id: str | None = Field(
        default=None, min_length=32, max_length=32, pattern=r"^[A-Za-z0-9_-]+$"
    )
    # Links de pastas compartilhadas do Mega (a chave de leitura vai dentro do link).
    mega_links: list[str] = Field(default_factory=list, max_length=MAX_MEGA_LINKS)
    # URLs de instalação de addons Stremio do usuário (a chave dele vai dentro da URL).
    addon_urls: list[str] = Field(default_factory=list, max_length=MAX_ADDON_URLS)
    include_p2p: bool = False
    source_ids: list[str] = Field(min_length=1, max_length=len(ALL_SOURCE_IDS))
    preferred_audio: AudioPreference = DEFAULT_AUDIO


class CreateConfigurationResponse(BaseModel):
    config_id: str
    manifest_url: str
    expires_in_seconds: int


async def _load_configuration(config_id: str) -> PrivateConfiguration:
    try:
        return await configuration_store.get(config_id)
    except ConfigurationNotFoundError as exc:
        raise HTTPException(
            status_code=404, detail="Configuração inexistente ou expirada."
        ) from exc
    except ConfigurationCorruptError as exc:
        raise HTTPException(
            status_code=500, detail="Configuração privada inválida. Gere uma nova."
        ) from exc


def _validated_mega_links(raw: list[str]) -> tuple[str, ...]:
    """Links normalizados e sem repetição. Nunca repete o link em mensagem de erro."""
    cleaned = [link.strip() for link in raw if link.strip()]
    if not cleaned:
        return ()
    if not settings.ENABLE_MEGA:
        raise HTTPException(status_code=422, detail="Mega não está habilitado neste servidor.")
    unique: dict[str, str] = {}
    for link in cleaned:
        try:
            parsed = parse_folder_link(link)
        except MegaError as exc:
            raise HTTPException(status_code=422, detail=exc.message) from None
        unique.setdefault(parsed.fingerprint, link)
    return tuple(unique.values())


def _validated_addon_urls(raw: list[str]) -> tuple[str, ...]:
    """URLs normalizadas (stremio:// vira https://) e sem repetição; nunca ecoa a URL."""
    cleaned = [url.strip() for url in raw if url.strip()]
    if not cleaned:
        return ()
    if not settings.ENABLE_USER_ADDONS:
        raise HTTPException(
            status_code=422, detail="Addons próprios não estão habilitados neste servidor."
        )
    unique: dict[str, str] = {}
    for url in cleaned:
        try:
            ref = parse_addon_url(url)
        except AddonError as exc:
            raise HTTPException(status_code=422, detail=exc.message) from None
        unique.setdefault(ref.fingerprint, "https://" + url.split("://", 1)[1])
    return tuple(unique.values())


@router.post(
    "/api/configurations",
    response_model=CreateConfigurationResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_configuration(
    payload: CreateConfigurationRequest, request: Request, response: Response
) -> CreateConfigurationResponse:
    require_same_origin(request)
    espera = _config_create_limiter.reserve(
        _client_key(request),
        limit=settings.CONFIG_CREATE_LIMIT,
        window_seconds=settings.CONFIG_CREATE_WINDOW_SECONDS,
    )
    if espera is not None:
        raise HTTPException(
            status_code=429,
            detail="Muitas configurações criadas em pouco tempo. Tente novamente em instantes.",
            headers={
                "Retry-After": str(max(1, math.ceil(espera))),
                "Cache-Control": "no-store",
            },
        )
    token = payload.rd_token.strip()
    mega_links = _validated_mega_links(payload.mega_links)
    addon_urls = _validated_addon_urls(payload.addon_urls)
    if not token and not payload.drive_connection_id and not mega_links and not addon_urls:
        raise HTTPException(status_code=422, detail="Token Real-Debrid vazio.")
    if payload.drive_connection_id:
        connection = await google_drive_auth.status(payload.drive_connection_id)
        if not connection["connected"]:
            raise HTTPException(
                status_code=422,
                detail="Conexão com o Google inexistente ou expirada. Conecte de novo.",
            )
    selected = parse_selected_sources(",".join(payload.source_ids))
    source_ids = tuple(ordered_source_ids(selected))
    config_id = await configuration_store.create(
        rd_token=token,
        include_p2p=payload.include_p2p,
        source_ids=source_ids,
        preferred_audio=payload.preferred_audio,
        drive_connection_id=payload.drive_connection_id,
        mega_links=mega_links,
        addon_urls=addon_urls,
    )
    proteger_resposta_com_token(response)
    base_url = public_base_url(request)
    return CreateConfigurationResponse(
        config_id=config_id,
        manifest_url=f"{base_url}/config/{config_id}/manifest.json",
        expires_in_seconds=settings.CONFIG_TTL_SECONDS,
    )


@router.get("/config/{config_id}/manifest.json")
async def configured_manifest(config_id: ConfigurationIdPath, response: Response):
    from app.manifest import get_manifest

    await _load_configuration(config_id)
    proteger_resposta_com_token(response)
    return get_manifest()


@router.get("/config/{config_id}/stream/{type}/{id}.json")
async def configured_streams(
    config_id: ConfigurationIdPath,
    type: ContentType,
    id: StreamIdPath,
    request: Request,
    response: Response,
) -> dict:
    private = await _load_configuration(config_id)
    proteger_resposta_com_token(response)
    return await _get_selected_streams(
        source_ids=",".join(private.source_ids),
        rd_token=private.rd_token,
        rd_config_id=config_id,
        content_type=type,
        stremio_id=id,
        request=request,
        response=None,
        include_p2p=private.include_p2p,
        preferred_audio=private.preferred_audio,
        drive_connection_id=private.drive_connection_id,
        mega_links=private.mega_links,
        addon_urls=private.addon_urls,
    )
