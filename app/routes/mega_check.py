"""Verificação de um link de pasta do Mega antes de salvar a configuração."""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, Field

from app.http_security import require_same_origin
from app.models.config import settings
from app.services.mega import MegaError, mega_library, parse_folder_link

router = APIRouter()

_PRIVATE_HEADERS = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}
_checks = asyncio.Semaphore(4)  # a rota chama a API do Mega: não deixa virar disparador


class CheckRequest(BaseModel):
    link: str = Field(min_length=1, max_length=300)


@router.post("/api/mega/check")
async def mega_check(payload: CheckRequest, response: Response, request: Request) -> dict:
    require_same_origin(request)
    response.headers.update(_PRIVATE_HEADERS)
    if not settings.ENABLE_MEGA:
        raise HTTPException(status_code=404, detail="Mega não está habilitado neste servidor.")
    try:
        link = parse_folder_link(payload.link)
    except MegaError as exc:
        return {"ok": False, "error": exc.message}
    if _checks.locked():
        return {"ok": False, "error": "Muitas verificações em andamento. Tente de novo."}
    async with _checks:
        try:
            index = await asyncio.wait_for(mega_library.index(link), timeout=20)
        except TimeoutError:
            return {"ok": False, "error": "O Mega demorou para responder. Tente de novo."}
        except MegaError as exc:
            return {"ok": False, "error": exc.message}
    return {"ok": True, "videos": len(index.files)}
