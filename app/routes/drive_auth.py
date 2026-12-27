"""Rotas do login Google para a biblioteca pessoal no Drive."""

from __future__ import annotations

import html

from fastapi import APIRouter, Query, Request, Response
from fastapi.responses import HTMLResponse, RedirectResponse
from pydantic import BaseModel, Field

from app.http_security import require_same_origin
from app.services.drive_library import drive_library
from app.services.google_drive import DriveAuthError, google_drive_auth

router = APIRouter()

# A URL do retorno traz o código de uso único; nada disso deve ir para cache
# nem para o cabeçalho Referer de outro site.
_PRIVATE_HEADERS = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}


class ConnectionRequest(BaseModel):
    connection_id: str = Field(min_length=32, max_length=32, pattern=r"^[A-Za-z0-9_-]+$")


def _error_page(message: str, status_code: int) -> HTMLResponse:
    body = (
        "<!DOCTYPE html><html lang='pt-BR'><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width, initial-scale=1'>"
        "<title>Tupi Stream - Google Drive</title></head>"
        "<body style='font-family:system-ui;background:#0f0f0f;color:#e0e0e0;"
        "max-width:32rem;margin:3rem auto;padding:0 1rem'>"
        "<h1 style='font-size:1.2rem'>Não foi possível conectar o Google Drive</h1>"
        f"<p>{html.escape(message)}</p>"
        "<p><a style='color:#7cc4ff' href='/configure'>Voltar para a configuração</a></p>"
        "</body></html>"
    )
    return HTMLResponse(body, status_code=status_code, headers=_PRIVATE_HEADERS)


@router.get("/oauth/google/start")
async def google_start() -> Response:
    try:
        url = await google_drive_auth.begin()
    except DriveAuthError as exc:
        return _error_page(exc.message, 503)
    return RedirectResponse(url, status_code=302, headers=_PRIVATE_HEADERS)


@router.get("/oauth/google/callback")
async def google_callback(
    code: str | None = Query(default=None, max_length=2048),
    state: str | None = Query(default=None, max_length=256),
    error: str | None = Query(default=None, max_length=100),
) -> Response:
    if error:
        # `access_denied` quando o usuário recusa; o texto do Google não é repetido.
        message = (
            "Você não autorizou o acesso. Nada foi conectado."
            if error == "access_denied"
            else "O Google não concluiu o login. Tente de novo."
        )
        return _error_page(message, 400)
    if not code or not state:
        return _error_page("Resposta de login incompleta. Tente conectar de novo.", 400)
    try:
        connection_id = await google_drive_auth.complete(state, code)
    except DriveAuthError as exc:
        return _error_page(exc.message, 400)
    # O ID vai no fragmento (#): o navegador não o envia ao servidor nem a logs.
    return RedirectResponse(
        f"/configure#drive={connection_id}", status_code=302, headers=_PRIVATE_HEADERS
    )


@router.post("/api/drive/status")
async def drive_status(payload: ConnectionRequest, response: Response, request: Request) -> dict:
    require_same_origin(request)
    response.headers.update(_PRIVATE_HEADERS)
    return await google_drive_auth.status(payload.connection_id)


@router.post("/api/drive/disconnect")
async def drive_disconnect(
    payload: ConnectionRequest, response: Response, request: Request
) -> dict:
    require_same_origin(request)
    response.headers.update(_PRIVATE_HEADERS)
    await google_drive_auth.disconnect(payload.connection_id)
    drive_library.forget(payload.connection_id)  # nomes de arquivo saem da memória
    return {"disconnected": True}
