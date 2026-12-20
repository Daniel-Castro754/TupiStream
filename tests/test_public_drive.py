import json
from unittest.mock import patch

import httpx
import pytest

from app.main import app
from app.models.config import settings
from app.services.public_drive import collect, matches, parse_link


@pytest.mark.parametrize(
    "url",
    [
        "http://drive.google.com/file/d/aaaaaaaaaaa/view",
        "https://drive.google.com.example.com/file/d/aaaaaaaaaaaaaaaa/view",
        "https://drive.google.com@localhost/file/d/aaaaaaaaaaa/view",
        "https://drive.google.com/drive/folders/../../secret",
    ],
)
def test_drive_only(url):
    with pytest.raises(ValueError):
        parse_link(url)


async def test_public_folder(tmp_path, monkeypatch):
    def reply(request):
        assert request.url.host == "drive.google.com"
        if "file/d/" in request.url.path:
            html = "<title>Exemplo 2014 Dublado 1080p.mkv - Google Drive</title>"
        elif "aaaaaaaaaa" in request.url.path:
            html = '<div data-id="bbbbbbbbbb" data-tooltip="Pasta Shared folder">Pasta</div>'
        else:
            html = """<div data-id="cccccccccc" data-tooltip="Filme Video">Filme.mp4</div>
                    <div data-id="dddddddddd" data-tooltip="Outro">Outro.exe</div>"""
        return httpx.Response(200, text=html, headers={"content-type": "text/html"})

    with (
        httpx.Client(transport=httpx.MockTransport(reply)) as client,
        patch("app.services.public_drive.time.sleep"),
    ):
        [video] = collect(client, "https://drive.google.com/drive/folders/aaaaaaaaaa")
        assert video.folder == "Pasta"
        [file] = collect(
            client, "https://drive.google.com/file/d/eeeeeeeeee/view?usp=sharing", "tt1234567"
        )
    index = tmp_path / "public.json"
    index.write_text(json.dumps([file.model_dump(), video.model_dump()]))
    monkeypatch.setattr(settings, "PUBLIC_DRIVE_PATH", str(index))
    monkeypatch.setattr(settings, "ENABLE_PUBLIC_DRIVE", True)
    async with (
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test/drive-publico/"
        ) as client,
    ):
        assert len((await client.get("catalog/movie/tupidrive.json")).json()["metas"]) == 2
        [stream] = matches("tt1234567", "movie", None, None)
        assert stream.externalUrl == file.viewer and not stream.url and "Dublado" in stream.name
        assert not matches("tt1234567", "series", 1, 1)
        assert (await client.get("meta/movie/tupidrive:cccccccccc.json")).json()["meta"][
            "name"
        ] == "Filme"
        assert (await client.get("stream/movie/tupidrive:cccccccccc.json")).json()["streams"][0][
            "externalUrl"
        ] == video.viewer
        assert (await client.get("stream/movie/tupidrive:11111111111.json")).status_code == 404
        settings.ENABLE_PUBLIC_DRIVE = False
        assert (await client.get("manifest.json")).status_code == 404
        assert not matches("tt1234567", "movie", None, None)
