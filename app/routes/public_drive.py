"""Catálogo opcional e independente para vídeos públicos sem código IMDb."""

from html import escape
from pathlib import Path

from fastapi import APIRouter, HTTPException
from fastapi.responses import HTMLResponse

from app.manifest import get_manifest
from app.models.config import settings
from app.services.public_drive import PublicVideo, videos

router = APIRouter(prefix="/drive-publico")


def _entries():
    if not settings.ENABLE_PUBLIC_DRIVE or not Path(settings.PUBLIC_DRIVE_PATH).is_file():
        raise HTTPException(404, "Catálogo desativado")
    return videos()


def _meta(video: PublicVideo):
    return {
        "id": "tupidrive:" + video.id,
        "type": "movie",
        "name": video.name.rsplit(".", 1)[0],
        "description": (video.folder + " · " if video.folder else "") + "Abrir no Google Drive",
        "behaviorHints": {"defaultVideoId": "tupidrive:" + video.id},
    }


def _one(id: str):
    for video in _entries():
        if "tupidrive:" + video.id == id:
            return video
    raise HTTPException(404, "Vídeo não encontrado")


@router.get("/manifest.json")
async def manifest():
    _entries()
    return {
        "id": "community.tupi.publicdrive",
        "name": "Tupi Stream • Drive",
        "version": get_manifest()["version"],
        "resources": ["catalog", "meta", "stream"],
        "types": ["movie"],
        "idPrefixes": ["tupidrive:"],
        "catalogs": [{"type": "movie", "id": "tupidrive", "name": "Tupi Stream • Drive"}],
    }


@router.get("/catalog/movie/tupidrive.json")
async def catalog():
    return {"metas": [_meta(v) for v in _entries()]}


@router.get("/meta/movie/{id}.json")
async def meta(id: str):
    return {"meta": _meta(_one(id))}


@router.get("/stream/movie/{id}.json")
async def stream(id: str):
    return {"streams": [_one(id).stream().model_dump(exclude_none=True)]}


@router.get("", response_class=HTMLResponse)
async def directory():
    entries = _entries()
    rows = "".join(
        f'<li><a href="{v.viewer}" rel="noreferrer">{escape(v.name)}</a> <small>{escape(v.folder)}</small></li>'
        for v in sorted(entries, key=lambda v: v.name.casefold())
    )
    return f"""<!doctype html><html lang="pt-BR"><meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <title>Drive público · Tupi Stream</title>
    <style>body{{font:17px/1.5 system-ui;color:#def;background:#0b2020;max-width:860px;margin:4% auto;padding:1rem}}
    a{{color:#82e6bb}}li{{padding:.7em 0;border-bottom:1px solid #264545}}ul{{list-style:none;padding:0}}
    small{{color:#a8bfbd}}h1{{margin-bottom:0}}input{{font:inherit;padding:.6em;width:90%}}</style>
    <h1>Tupi Stream · Drive público</h1><p>{len(entries)} vídeos. Cada link abre o visualizador do Google Drive.</p>
    <p>Para adicionar esta coleção como catálogo separado, copie o endereço do
    <a href="/drive-publico/manifest.json">manifesto</a>.</p>
    <input type="search" placeholder="Buscar título ou pasta" aria-label="Buscar título ou pasta">
    <ul>{rows}</ul><script>document.querySelector('input').oninput=e=>{{
    for(const row of document.querySelectorAll('li'))row.hidden=!row.textContent.toLowerCase().includes(e.target.value.toLowerCase())
    }}</script></html>"""
