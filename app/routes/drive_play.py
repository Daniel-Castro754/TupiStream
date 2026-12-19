"""Entrega o vídeo da biblioteca do Drive ao player (GET/HEAD com Range)."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Path, Request, Response
from fastapi.responses import PlainTextResponse, StreamingResponse

from app.services.drive_playback import PlaybackError, drive_playback, read_play_token

router = APIRouter()

PlayToken = Annotated[str, Path(min_length=20, max_length=1024, pattern=r"^[A-Za-z0-9_=-]+$")]

_PRIVATE_HEADERS = {
    "Cache-Control": "private, no-store",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
}


def _error(exc: PlaybackError) -> Response:
    headers = dict(_PRIVATE_HEADERS)
    if exc.retry_after:
        headers["Retry-After"] = str(exc.retry_after)
    return PlainTextResponse(exc.message, status_code=exc.status, headers=headers)


@router.api_route("/drive/play/{token}", methods=["GET", "HEAD"])
async def drive_play(token: PlayToken, request: Request) -> Response:
    try:
        connection_id, file_id = read_play_token(token)
        opened = await drive_playback.open(
            connection_id, file_id, request.headers.get("range")
        )
    except PlaybackError as exc:
        return _error(exc)
    headers = {**opened.headers, **_PRIVATE_HEADERS}
    if request.method == "HEAD":
        await opened.close()
        return Response(status_code=opened.status, headers=headers)
    return StreamingResponse(opened.body, status_code=opened.status, headers=headers)
