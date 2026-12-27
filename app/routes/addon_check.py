"""Verificação da URL de instalação de um addon Stremio antes de salvar a configuração."""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, Field

from app.http_security import require_same_origin
from app.models.config import settings
from app.services.user_addons import AddonError, addon_client, parse_addon_url

router = APIRouter()

_PRIVATE_HEADERS = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}
_checks = asyncio.Semaphore(4)  # a rota faz o servidor buscar uma URL: não vira disparador


class CheckRequest(BaseModel):
    url: str = Field(min_length=1, max_length=600)


@router.post("/api/addons/check")
async def addon_check(payload: CheckRequest, response: Response, request: Request) -> dict:
    require_same_origin(request)
    response.headers.update(_PRIVATE_HEADERS)
    if not settings.ENABLE_USER_ADDONS:
        raise HTTPException(status_code=404, detail="Addons próprios não estão habilitados.")
    try:
        ref = parse_addon_url(payload.url)
    except AddonError as exc:
        return {"ok": False, "error": exc.message}
    if _checks.locked():
        return {"ok": False, "error": "Muitas verificações em andamento. Tente de novo."}
    async with _checks:
        try:
            info = await asyncio.wait_for(addon_client.manifest(ref), timeout=15)
        except TimeoutError:
            return {"ok": False, "error": "O addon demorou para responder."}
        except AddonError as exc:
            return {"ok": False, "error": exc.message}
    return {"ok": True, "name": info["name"], "types": info["types"]}
