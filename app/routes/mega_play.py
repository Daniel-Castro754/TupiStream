"""Entrega o vídeo de uma pasta compartilhada do Mega (GET/HEAD com Range)."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Path, Request, Response
from fastapi.responses import PlainTextResponse, StreamingResponse

from app.models.config import settings
from app.routes.drive_play import _PRIVATE_HEADERS, _error
from app.services.drive_playback import PlaybackError
from app.services.mega_playback import mega_playback, read_play_token

router = APIRouter()

PlayToken = Annotated[str, Path(min_length=20, max_length=1500, pattern=r"^[A-Za-z0-9_=-]+$")]


@router.api_route("/mega/play/{token}", methods=["GET", "HEAD"])
async def mega_play(token: PlayToken, request: Request) -> Response:
    if not settings.ENABLE_MEGA:
        return PlainTextResponse("Mega desabilitado neste servidor.", status_code=404)
    try:
        folder, handle, key, size = read_play_token(token)
        opened = await mega_playback.open(folder, handle, key, size, request.headers.get("range"))
    except PlaybackError as exc:
        return _error(exc)
    headers = {**opened.headers, **_PRIVATE_HEADERS}
    if request.method == "HEAD":
        await opened.close()
        return Response(status_code=opened.status, headers=headers)
    return StreamingResponse(opened.body, status_code=opened.status, headers=headers)
