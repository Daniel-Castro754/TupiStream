"""Management is opt-in, local to the PC and never exposed by the TV listener."""

import json
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.models.config import settings
from app.routes.configure import _get_scraper_entries
from app.services import source_manifest
from app.services.formatter import Display
from app.services.panel import IDS, PanelState

router = APIRouter()
STATIC = Path(__file__).resolve().parents[1] / "panel"
EXAMPLE = STATIC.with_name("data") / "display-example.json"
LOOPBACK = {"127.0.0.1", "::1"}


def local(request: Request):
    server = request.scope.get("server")
    return bool(
        settings.ENABLE_LOCAL_PANEL
        and request.client
        and request.client.host in LOOPBACK
        and server
        and server[0] in LOOPBACK
        and request.url.hostname in (*LOOPBACK, "localhost")
    )


def selected_profile(request: Request):
    if not settings.ENABLE_LOCAL_PANEL:
        return None
    server = request.scope.get("server")
    tv = bool(server and server[1] == settings.PANEL_TV_PORT)
    if not tv and not local(request):
        return None
    state = PanelState.load()
    return state.profiles.get(state.tv if tv else state.pc)


def check(request):
    if not local(request):
        raise HTTPException(404)
    origin = request.headers.get("origin")
    if (
        request.headers.get("sec-fetch-site", "same-origin") != "same-origin"
        or (origin and origin != str(request.base_url).rstrip("/"))
        or request.headers.get("x-tupistream") != "panel-v2"
        or (request.method == "POST" and not origin)
    ):
        raise HTTPException(403)


def where(loc):
    """Caminho do erro legível: ``lines, 1`` vira ``linha 2``."""
    parts = []
    for item in loc:
        if isinstance(item, int) and parts and parts[-1] == "lines":
            parts[-1] = f"linha {item + 1}"
        elif item not in ("design", "modelo"):
            parts.append(str(item))
    return ".".join(parts)


async def read(request, model):
    check(request)
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > 524288:
            raise HTTPException(413)
        body.extend(chunk)
    try:
        return model.model_validate_json(body)
    except ValidationError as exc:
        error = exc.errors(include_input=False, include_url=False)[0]
        raise HTTPException(
            422,
            "Confira o formato de "
            + where(error["loc"])
            + ". "
            + error["msg"].removeprefix("Value error, ")[:140],
        ) from None


@router.get("/panel/assets/{filename}")
async def asset(filename: str, request: Request):
    if not local(request) or filename not in {
        "panel.css",
        "panel.js",
        "figtree.woff2",
        "barlow.woff2",
        "logo.jpg",
    }:
        raise HTTPException(404)
    return FileResponse(STATIC / filename)


@router.get("/panel/state")
async def state(request: Request, response: Response):
    check(request)
    response.headers["Cache-Control"] = "no-store"
    active, inactive = _get_scraper_entries()
    catalog = {s["id"]: s for s in active + inactive}
    return {
        "state": PanelState.load(),
        "sources": [catalog[k] for k in IDS],
        "display_example": json.loads(EXAMPLE.read_text(encoding="utf-8")),
    }


@router.post("/panel/state")
async def save(request: Request):
    data = await read(request, PanelState)
    data.save()
    return {"ok": True}


class Sample(BaseModel):
    formatter: Display
    rows: list[dict] = Field(max_length=40)


@router.post("/panel/preview")
async def preview(request: Request):
    sample = await read(request, Sample)
    return [sample.formatter.format(fields) for fields in sample.rows]


class ManifestAction(BaseModel):
    model_config = ConfigDict(extra="forbid")


@router.get("/panel/manifest")
async def manifest_state(request: Request, response: Response):
    check(request)
    response.headers["Cache-Control"] = "no-store"
    return source_manifest.status()


@router.post("/panel/manifest/refresh")
async def manifest_refresh(request: Request, response: Response):
    await read(request, ManifestAction)
    response.headers["Cache-Control"] = "no-store"
    await source_manifest.refresh_remote()
    return source_manifest.status()


@router.post("/panel/manifest/approve")
async def manifest_approve(request: Request, response: Response):
    from app.routes.stream import aggregator

    await read(request, ManifestAction)
    response.headers["Cache-Control"] = "no-store"
    try:
        source_manifest.approve_pending()
    except source_manifest.ManifestError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    await aggregator.apply_manifest()
    return {"ok": True, **source_manifest.status()}


@router.post("/panel/manifest/discard")
async def manifest_discard(request: Request, response: Response):
    await read(request, ManifestAction)
    response.headers["Cache-Control"] = "no-store"
    source_manifest.discard_pending()
    return {"ok": True, **source_manifest.status()}
