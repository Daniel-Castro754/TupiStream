"""Biblioteca pessoal no Google Drive: índice dos vídeos e casamento com o título.

Só leitura. O índice (nomes e pastas dos arquivos do usuário) fica apenas na
memória do processo, com prazo curto, e nunca vai para log nem para o cache
em disco: nome de arquivo é dado pessoal.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
import unicodedata
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass

import httpx

from app.audio import release_audio
from app.episode_matching import extract_explicit_episode
from app.media_tags import release_quality
from app.models.direct import DirectResult
from app.scrapers.direct_base import year_matches
from app.scrapers.relevance import normalize_release_title
from app.services.google_drive import DriveAuthError, google_drive_auth

logger = logging.getLogger(__name__)

FILES_URL = "https://www.googleapis.com/drive/v3/files"
FOLDER_MIME = "application/vnd.google-apps.folder"
PAGE_SIZE = 1000
MAX_PAGES = 10  # até 10 mil vídeos e 10 mil pastas
INDEX_TTL_SECONDS = 900
MAX_CACHED_INDEXES = 32
MAX_FOLDER_DEPTH = 3
MAX_RESULTS = 5
HTTP_TIMEOUT_SECONDS = 10.0
LIBRARY_LABEL = "Minha biblioteca"
_FILE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{10,128}$")

_VIDEO_FIELDS = (
    "nextPageToken,files(id,name,size,mimeType,parents,"
    "videoMediaMetadata(width,height))"
)
_FOLDER_FIELDS = "nextPageToken,files(id,name,parents)"


class DriveLibraryError(Exception):
    """Falha ao ler o Drive. A mensagem é segura para log (sem nomes de arquivo)."""


@dataclass(frozen=True, slots=True)
class DriveFile:
    id: str
    name: str
    size: int | None
    height: int | None
    folders: tuple[str, ...]  # nomes das pastas, da mais próxima para a mais distante


# ── leitura do nome do arquivo ──

_EXTENSION = re.compile(r"\.(?:mkv|mp4|m4v|avi|mov|webm|ts|wmv|flv|mpg|mpeg)$", re.IGNORECASE)
# Onde o "título" termina e começam as tags de release.
_STOP_TOKEN = re.compile(
    r"^(?:\d{3,4}p|4k|uhd|s\d{1,3}(?:e\d{1,3})?|e\d{1,3}|\d{1,2}x\d{1,3}|"
    r"web[-]?dl|webrip|bluray|blu|brrip|bdrip|dvdrip|hdtv|hdrip|remux|"
    r"x26[45]|h26[45]|hevc|avc|xvid|dublado|dublada|legendado|dual|nacional|"
    r"temporada|season|complete|completa)$",
    re.IGNORECASE,
)
_YEAR_TOKEN = re.compile(r"^(?:18|19|20)\d{2}$")
_SEASON_FOLDER = re.compile(
    r"^(?:season|temporada|s)\s*0*(\d{1,2})$|^0*(\d{1,2})\s*(?:a\s*)?temporada$",
    re.IGNORECASE,
)
_EPISODE_ONLY = re.compile(
    r"(?<![a-z0-9])(?:e|ep|epis[oó]dio)[\s._-]*0*(\d{1,3})(?!\d)", re.IGNORECASE
)
_EXTRA_FILE = re.compile(
    r"(?:^|[^a-z0-9])(?:trailer|sample|teaser|extras?|making[._ -]?of|featurette)(?:[^a-z0-9]|$)",
    re.IGNORECASE,
)


def _ascii(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(c for c in decomposed if not unicodedata.combining(c))


def title_part(name: str) -> tuple[str, int | None]:
    """(título normalizado, ano) do começo do nome, antes das tags de release.

    "The.Matrix.1999.1080p.BluRay.x264-GRP.mkv" → ("the matrix", 1999)
    "1917 (2019) 1080p.mkv"                      → ("1917", 2019)
    "S01E02.mkv"                                 → ("", None)
    """
    base = _EXTENSION.sub("", name or "")
    tokens = [t for t in re.split(r"[\s._\-\[\]\(\)]+", _ascii(base)) if t]
    title_tokens: list[str] = []
    year: int | None = None
    for index, token in enumerate(tokens):
        if _YEAR_TOKEN.match(token):
            if index == 0:
                title_tokens.append(token)  # o ano pode ser o título ("1917")
                continue
            year = int(token)
            break
        if _STOP_TOKEN.match(token):
            break
        title_tokens.append(token)
    title = normalize_release_title(" ".join(title_tokens)) if title_tokens else ""
    if year is None:
        # "1917 2019": o ano real vem depois do título-ano.
        later = next((int(t) for t in tokens[1:] if _YEAR_TOKEN.match(t)), None)
        year = later
    return title, year


def _quality_of(entry: DriveFile) -> str:
    height = entry.height or 0
    if height >= 2000:
        return "4K"
    if height >= 1000:
        return "1080p"
    if height >= 700:
        return "720p"
    if height >= 400:
        return "480p"
    return release_quality(entry.name) or "Desconhecida"


def _format_size(size: int | None) -> str | None:
    if not size or size <= 0:
        return None
    value = float(size)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return f"{value:.1f} {unit}" if unit != "B" else f"{int(value)} B"
        value /= 1024
    return None


def _season_from_folders(folders: tuple[str, ...]) -> int | None:
    for folder in folders:
        match = _SEASON_FOLDER.match(_ascii(folder).strip())
        if match:
            return int(match.group(1) or match.group(2))
    return None


def _episode_of(entry: DriveFile) -> tuple[int, int] | None:
    """(temporada, episódio): marcador explícito no nome, ou pasta de temporada + "E05"."""
    explicit = extract_explicit_episode(entry.name)
    if explicit:
        return explicit
    season = _season_from_folders(entry.folders)
    only = _EPISODE_ONLY.search(_ascii(entry.name))
    if season is not None and only:
        return season, int(only.group(1))
    return None


def _candidate_titles(entry: DriveFile) -> list[tuple[str, int | None]]:
    """Título e ano do arquivo e das pastas próximas, na ordem de confiança."""
    out = [title_part(entry.name)]
    for folder in entry.folders[:MAX_FOLDER_DEPTH]:
        if _SEASON_FOLDER.match(_ascii(folder).strip()):
            continue  # "Temporada 1" não nomeia a obra
        out.append(title_part(folder))
    return [(t, y) for t, y in out if t]


@dataclass(frozen=True, slots=True)
class _Match:
    entry: DriveFile
    exact_year: bool


def match_library(
    files: list[DriveFile],
    *,
    titles: list[str],
    year: int | None,
    type: str,
    season: int | None = None,
    episode: int | None = None,
) -> list[DriveFile]:
    """Arquivos cujo título (ou pasta) é exatamente a obra pedida.

    Filmes: ano do nome precisa estar a ±1 do esperado; sem ano no nome, aceita
    (é a biblioteca da própria pessoa), mas depois dos que têm o ano certo.
    Séries: exige o episódio pedido; o ano não conta.
    """
    wanted = {normalize_release_title(t) for t in titles if t}
    wanted.discard("")
    if not wanted:
        return []
    matches: list[_Match] = []
    for entry in files:
        if _EXTRA_FILE.search(entry.name):
            continue
        if type == "series":
            if season is None or episode is None or _episode_of(entry) != (season, episode):
                continue
            if any(t in wanted for t, _ in _candidate_titles(entry)):
                matches.append(_Match(entry, True))
            continue
        found = [(t, y) for t, y in _candidate_titles(entry) if t in wanted]
        if not found:
            continue
        if extract_explicit_episode(entry.name):
            continue  # é episódio de série, não o filme
        # Só vale o ano de quem nomeou a obra (arquivo ou a pasta do filme);
        # "Natal 2019" como pasta-mãe não data o filme que está dentro.
        years = [y for _, y in found if y is not None]
        if years:
            if year is None or not any(year_matches(y, year) for y in years):
                continue
            matches.append(_Match(entry, True))
        elif year is not None:
            matches.append(_Match(entry, False))
    matches.sort(key=lambda m: (not m.exact_year, -(m.entry.height or 0), -(m.entry.size or 0)))
    return [m.entry for m in matches]


def library_result(
    entry: DriveFile, target: str, kind: str, provider: str
) -> DirectResult:
    """Opção do Stremio para um arquivo da biblioteca pessoal (Drive ou Mega)."""
    languages, _dual, dubbed = release_audio(entry.name)
    return DirectResult(
        kind=kind,
        target=target,
        title=_EXTENSION.sub("", entry.name)[:200],
        source=f"{provider} · {entry.folders[0]}" if entry.folders else provider,
        quality=_quality_of(entry),
        size=_format_size(entry.size),
        license=LIBRARY_LABEL,
        audio_languages=languages,
        dubbed=dubbed,
    )


def to_result(entry: DriveFile, play_url: str | None = None) -> DirectResult | None:
    """Opção do Stremio: toca pelo servidor (`play_url`) ou, sem ela, abre no Drive."""
    if not _FILE_ID_RE.fullmatch(entry.id):
        return None
    if play_url:
        return library_result(entry, play_url, "url", "Google Drive")
    return library_result(
        entry, f"https://drive.google.com/file/d/{entry.id}/view", "external", "Google Drive"
    )


_WEB_READY = (".mp4", ".m4v", ".webm")


def playback_hints(entry: DriveFile, binge: str = "tupi-drive") -> dict:
    """Dicas do Stremio para o arquivo: formatos além de MP4/WebM não tocam no navegador."""
    hints: dict = {"bingeGroup": binge, "filename": entry.name[:255]}
    if entry.size:
        hints["videoSize"] = entry.size
    if not entry.name.lower().endswith(_WEB_READY):
        hints["notWebReady"] = True
    return hints


# ── índice ──


class DriveLibrary:
    def __init__(
        self,
        client_factory: Callable[[], httpx.AsyncClient] | None = None,
        auth=google_drive_auth,
    ) -> None:
        self._client_factory = client_factory or (
            lambda: httpx.AsyncClient(timeout=HTTP_TIMEOUT_SECONDS, follow_redirects=False)
        )
        self._auth = auth
        self._indexes: OrderedDict[str, tuple[float, list[DriveFile]]] = OrderedDict()
        self._building: dict[str, asyncio.Task[list[DriveFile]]] = {}

    def forget(self, connection_id: str) -> None:
        self._indexes.pop(connection_id, None)

    async def index(self, connection_id: str) -> list[DriveFile]:
        """Índice da conexão. Uma montagem por vez; se o chamador desistir, ela continua."""
        cached = self._indexes.get(connection_id)
        if cached and cached[0] > time.monotonic():
            self._indexes.move_to_end(connection_id)
            return cached[1]
        task = self._building.get(connection_id)
        if task is None:
            task = asyncio.create_task(self._build(connection_id))
            self._building[connection_id] = task
            task.add_done_callback(lambda t: self._finish(connection_id, t))
        # shield: um pedido que estoura o prazo não cancela a montagem; o
        # próximo já encontra o índice pronto.
        return await asyncio.shield(task)

    def _finish(self, connection_id: str, task: asyncio.Task[list[DriveFile]]) -> None:
        self._building.pop(connection_id, None)
        if task.cancelled():
            return
        error = task.exception()  # marca como lida; quem aguardou já recebeu
        if error is not None:
            return
        self._indexes[connection_id] = (time.monotonic() + INDEX_TTL_SECONDS, task.result())
        self._indexes.move_to_end(connection_id)
        while len(self._indexes) > MAX_CACHED_INDEXES:
            self._indexes.popitem(last=False)

    async def _build(self, connection_id: str) -> list[DriveFile]:
        videos, folders = await asyncio.gather(
            self._list(connection_id, "mimeType contains 'video/' and trashed = false", _VIDEO_FIELDS),
            self._list(connection_id, f"mimeType = '{FOLDER_MIME}' and trashed = false", _FOLDER_FIELDS),
        )
        by_id = {f["id"]: f for f in folders if isinstance(f.get("id"), str)}

        def path_of(parents: object) -> tuple[str, ...]:
            names: list[str] = []
            current = parents[0] if isinstance(parents, list) and parents else None
            seen: set[str] = set()
            while current and current in by_id and current not in seen and len(names) < MAX_FOLDER_DEPTH:
                seen.add(current)
                folder = by_id[current]
                name = folder.get("name")
                if isinstance(name, str):
                    names.append(name)
                nxt = folder.get("parents")
                current = nxt[0] if isinstance(nxt, list) and nxt else None
            return tuple(names)

        out: list[DriveFile] = []
        for item in videos:
            file_id, name = item.get("id"), item.get("name")
            if not isinstance(file_id, str) or not isinstance(name, str):
                continue
            try:
                size = int(item["size"]) if item.get("size") is not None else None
            except (TypeError, ValueError):
                size = None
            meta = item.get("videoMediaMetadata")
            height = meta.get("height") if isinstance(meta, dict) else None
            out.append(
                DriveFile(
                    id=file_id,
                    name=name,
                    size=size,
                    height=height if isinstance(height, int) else None,
                    folders=path_of(item.get("parents")),
                )
            )
        logger.info("[DRIVE] índice montado: %d vídeos, %d pastas", len(out), len(by_id))
        return out

    async def _list(self, connection_id: str, query: str, fields: str) -> list[dict]:
        items: list[dict] = []
        page_token: str | None = None
        async with self._client_factory() as client:
            for _ in range(MAX_PAGES):
                params = {
                    "q": query,
                    "fields": fields,
                    "pageSize": str(PAGE_SIZE),
                    "corpora": "user",
                    "spaces": "drive",
                }
                if page_token:
                    params["pageToken"] = page_token
                payload = await self._get_page(client, connection_id, params)
                files = payload.get("files")
                if isinstance(files, list):
                    items.extend(f for f in files if isinstance(f, dict))
                page_token = payload.get("nextPageToken")
                if not isinstance(page_token, str) or not page_token:
                    break
        return items

    async def _get_page(
        self, client: httpx.AsyncClient, connection_id: str, params: dict[str, str]
    ) -> dict:
        for attempt in (1, 2):
            try:
                token = await self._auth.access_token(connection_id)
            except DriveAuthError as exc:
                raise DriveLibraryError("conexão com o Google indisponível") from exc
            try:
                response = await client.get(
                    FILES_URL, params=params, headers={"Authorization": f"Bearer {token}"}
                )
            except httpx.HTTPError as exc:
                raise DriveLibraryError(f"rede: {type(exc).__name__}") from exc
            if response.status_code == 401 and attempt == 1:
                self._auth.drop_access_token(connection_id)  # expirou antes da hora
                continue
            if response.status_code != 200:
                raise DriveLibraryError(f"Drive respondeu HTTP {response.status_code}")
            try:
                data = response.json()
            except ValueError as exc:
                raise DriveLibraryError("resposta do Drive inválida") from exc
            return data if isinstance(data, dict) else {}
        raise DriveLibraryError("Drive recusou a credencial")

    async def find(
        self,
        connection_id: str,
        *,
        titles: list[str],
        year: int | None,
        type: str,
        season: int | None = None,
        episode: int | None = None,
    ) -> list[DriveFile]:
        files = await self.index(connection_id)
        matched = match_library(
            files, titles=titles, year=year, type=type, season=season, episode=episode
        )
        return [f for f in matched if _FILE_ID_RE.fullmatch(f.id)][:MAX_RESULTS]


drive_library = DriveLibrary()

__all__ = [
    "DriveFile", "DriveLibrary", "DriveLibraryError", "drive_library",
    "library_result", "match_library", "playback_hints", "to_result",
]
