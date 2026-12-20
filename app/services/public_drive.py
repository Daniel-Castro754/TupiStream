"""Importação explícita de páginas públicas do Drive, sem conta ou cookies de usuário.

Execute python -m app.import_public_drive --help. Não usa URLs arbitrárias
para requisições, não aceita credenciais e nunca confirma avisos do Google.
"""

import re
import time
from collections import deque
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from bs4 import BeautifulSoup
from pydantic import BaseModel, Field, TypeAdapter

from app.audio import release_audio
from app.media_tags import release_quality
from app.models.config import settings
from app.models.torrent import StreamResult

ID = r"[A-Za-z0-9_-]{10,128}"
VIDEO = re.compile(r"\.(?:mp4|webm|mkv|avi|m4v|mov|mpg|mpeg)$", re.I)
MAX_ITEMS = 500


class PublicVideo(BaseModel):
    id: str = Field(pattern=rf"^{ID}$")
    name: str = Field(min_length=1, max_length=255)
    folder: str = Field(default="", max_length=180)
    imdb: str | None = Field(default=None, pattern=r"^tt[0-9]{7,10}(:\d{1,4}:\d{1,4})?$")

    @property
    def viewer(self):
        return f"https://drive.google.com/file/d/{self.id}/view"

    def stream(self):
        languages, dual, dubbed = release_audio(self.name)
        tags = [
            "Tupi Stream",
            "Google Drive",
            "Dublado" if dubbed else "",
            "Dual" if dual else "",
            "/".join(languages).upper(),
            release_quality(self.name),
        ]
        return StreamResult(
            name=" • ".join(filter(None, tags)),
            title=f"Abrir no Drive\n{self.name}",
            externalUrl=self.viewer,
        )


def parse_link(url: str):
    parsed = urlsplit(url)
    if parsed.scheme != "https" or parsed.netloc != "drive.google.com":
        raise ValueError("Use um link HTTPS público do Google Drive")
    for kind, pattern in (
        ("file", rf"/file/d/({ID})(?:/view)?/?"),
        ("folder", rf"/drive/folders/({ID})/?"),
    ):
        match = re.fullmatch(pattern, parsed.path)
        if match:
            return kind, match[1]
    raise ValueError("Link de arquivo ou pasta inválido")


def _page(client, path):
    with client.stream(
        "GET", "https://drive.google.com/" + path, follow_redirects=False
    ) as response:
        if response.status_code != 200 or "text/html" not in response.headers.get(
            "content-type", ""
        ):
            raise ValueError(f"Página indisponível ({response.status_code})")
        content = bytearray()
        for chunk in response.iter_bytes():
            content.extend(chunk)
            if len(content) > 4 * 1024 * 1024:
                raise ValueError("Página muito grande")
    return BeautifulSoup(bytes(content), "html.parser")


def collect(client, url, imdb=None, depth=3):
    kind, root = parse_link(url)
    if kind == "file":
        page = _page(client, f"file/d/{root}/view")
        name = page.title.get_text(strip=True).removesuffix(" - Google Drive") if page.title else ""
        if not VIDEO.search(name):
            raise ValueError("O link não identifica um vídeo público")
        return [PublicVideo(id=root, name=name, imdb=imdb)]
    if imdb:
        raise ValueError("O ID IMDb deve identificar um arquivo individual")
    queue = deque([(root, "", 0)])
    seen, items = set(), {}
    while queue and len(seen) < 40 and len(items) < MAX_ITEMS:
        fid, folder, level = queue.popleft()
        if fid in seen:
            continue
        if seen:
            time.sleep(0.5)
        seen.add(fid)
        page = _page(client, f"drive/folders/{fid}")
        for node in page.select("[data-id][data-tooltip]"):
            child = node["data-id"]
            if not re.fullmatch(ID, child):
                continue
            name = node.get_text(" ", strip=True)
            if VIDEO.search(name) and len(items) < MAX_ITEMS:
                items[child] = PublicVideo(id=child, name=name[:255], folder=folder)
            elif level < depth and re.search(
                r"(?:folder|pasta compartilhada)$", node["data-tooltip"], re.I
            ):
                queue.append((child, name[:180], level + 1))
    if queue:
        print("Limite atingido. Algumas subpastas ficaram de fora.")
    if not items:
        raise ValueError("Nenhum vídeo visível na página pública")
    return list(items.values())


@lru_cache(maxsize=1)
def _read(path, stamp):
    if path.stat().st_size > 1024 * 1024:
        raise ValueError("Índice muito grande")
    return TypeAdapter(list[PublicVideo]).validate_json(path.read_bytes())[:MAX_ITEMS]


def videos():
    if not settings.ENABLE_PUBLIC_DRIVE:
        return []
    path = Path(settings.PUBLIC_DRIVE_PATH)
    try:
        return _read(path, path.stat().st_mtime_ns)
    except (OSError, ValueError):
        return []


def matches(imdb, content_type, season, episode):
    key = f"{imdb}:{season}:{episode}" if content_type == "series" else imdb
    return [item.stream() for item in videos() if item.imdb == key][:5]
