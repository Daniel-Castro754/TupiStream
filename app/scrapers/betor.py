"""Catálogo BeTor. A busca só lê a última geração completa do índice."""

import asyncio
import json
import logging
import os
import re
import sqlite3
import tempfile
import time
import unicodedata
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

import ijson

from app.audio import language_code
from app.episode_matching import episode_marker, extract_explicit_episode
from app.info_hash import info_hash_from_magnet
from app.media_tags import release_quality
from app.models.config import settings
from app.models.torrent import TorrentResult
from app.scrapers.base import BaseScraper

logger = logging.getLogger(__name__)
MAX_BYTES = 128 * 1024 * 1024
INTERVAL = 6 * 3600
_VIDEO = re.compile(r"\.(mkv|mp4|avi|webm|m4v|ts|mov|wmv)$", re.I)
_PREFIX = re.compile(r"^(?:\[[^\]]{1,60}\]\s*|(?:www\.)?[\w-]+\.(?:to|com|net|org)\s*-\s*)+", re.I)
_MOVIE_TAG = re.compile(r"(?<!\w)(?:\d{3,4}p|4k|web[-. ]?dl|bluray|webrip|bdrip|x26[45])\b", re.I)


def _identity(text: str) -> str:
    # Não usar similaridade parcial: "The Office" e "The Office Australia"
    # podem ter exatamente a mesma numeração de episódios.
    text = unicodedata.normalize("NFKD", text.casefold().replace("&", " and "))
    text = "".join(c for c in text if not unicodedata.combining(c) and c not in "'’")
    words = re.findall(r"[^\W_]+", text)
    return " ".join(
        "and" if w == "e" and 0 < i < len(words) - 1 else w for i, w in enumerate(words)
    )


def _matches_release(name: str, titles: set[str], episode: tuple[int, int] | None) -> bool:
    if episode is not None:
        marker = episode_marker(name)
        if not marker or (int(marker[1]), int(marker[2])) != episode:
            return False
        # O subtítulo depois de SxxExx pode conter o nome de outra série.
        name = name[: marker.start()]
    else:
        name = _MOVIE_TAG.split(_VIDEO.sub("", name), maxsplit=1)[0]
    candidate = _identity(_PREFIX.sub("", name.strip()))
    return candidate in titles or re.sub(r" (?:19|20)\d{2}$", "", candidate) in titles


def _parse(row: dict) -> tuple | None:
    tt = row.get("imdb_id")
    if row.get("torrent_is_dead") or not isinstance(tt, str) or not re.fullmatch(r"tt\d{7,10}", tt):
        return None
    magnet = row.get("magnet_uri")
    if not isinstance(magnet, str) or len(magnet) > 16384:
        return None
    h = info_hash_from_magnet(magnet)
    name = row.get("torrent_name") or row.get("magnet_dn")
    if not h or not isinstance(name, str) or not name.strip() or len(name) > 500:
        return None
    marker = extract_explicit_episode(name)
    if row.get("item_type") == "tv" and not marker:
        return None
    if marker:
        # A ordem de torrent_files não garante o índice no torrent.
        files = row.get("torrent_files") or []
        if not isinstance(files, list):
            return None
        videos = [v for v in files if isinstance(v, str) and _VIDEO.search(v)]
        if len(videos) != 1 or extract_explicit_episode(videos[0]) != marker:
            return None
    languages = []
    for tag in row["languages"][:15] if isinstance(row.get("languages"), list) else []:
        code = "pt-br" if tag == "brazilian" else language_code(tag)
        if code and code not in languages:
            languages.append(code)
    try:
        updated = datetime.fromisoformat(row.get("updated_at"))
        if not updated.tzinfo:
            updated = updated.replace(tzinfo=UTC)
        timestamp = int(updated.timestamp())
        if timestamp <= 0 or timestamp > time.time():
            timestamp = None
    except (ValueError, TypeError, OSError, OverflowError):
        timestamp = None
    result = TorrentResult.from_index(
        name,
        h,
        "BeTor",
        row.get("torrent_num_seeds"),
        size_bytes=row.get("torrent_size"),
        explicit_br="pt-br" in languages,
        audio_languages=languages,
        quality=release_quality(name),
        seed_record_updated=timestamp,
    )
    key = f"{tt}:{marker[0]}:{marker[1]}" if marker else tt
    return (
        key,
        h,
        int("pt-br" in result.audio_languages),
        timestamp or 0,
        result.seeders,
        result.model_dump_json(),
    )


def _build(path: Path, dump: Path, generation: str, expected: int) -> None:
    # Uma interrupção nunca publica uma tabela parcial. Cada processo usa seu temporário.
    with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
        staged = Path(tmp) / "next.db"
        with closing(sqlite3.connect(staged)) as db, dump.open("rb") as source:
            db.execute("CREATE TABLE meta(generation TEXT, synced INTEGER, total INTEGER)")
            db.execute("""CREATE TABLE releases(
                id TEXT, hash TEXT, br INTEGER, updated INTEGER, seeds INTEGER, payload TEXT,
                PRIMARY KEY(id,hash))""")
            count = 0
            for item in ijson.items(source, "item"):
                count += 1
                if count > expected or not isinstance(item, dict):
                    raise ValueError("catálogo inválido")
                record = _parse(item)
                if record:
                    db.execute(
                        """INSERT INTO releases VALUES(?,?,?,?,?,?)
                        ON CONFLICT(id,hash) DO UPDATE SET
                        br=excluded.br, updated=excluded.updated, seeds=excluded.seeds,
                        payload=excluded.payload
                        WHERE (excluded.br,excluded.updated) > (br,updated)""",
                        record,
                    )
            total = db.execute("SELECT count(*) FROM releases").fetchone()[0]
            if count != expected or not total:
                raise ValueError("catálogo vazio ou incompleto")
            db.execute("CREATE INDEX releases_hash ON releases(hash, id)")
            db.execute("INSERT INTO meta VALUES(?,?,?)", (generation, int(time.time()), total))
            db.commit()
        os.replace(staged, path)


class BeTorScraper(BaseScraper):
    name = "BeTor"
    base_url = "https://v1.betor.top"
    USES_TEXT_QUERY = False
    stability = "variável"

    def __init__(self):
        super().__init__()
        self.path = Path(settings.BETOR_DB_PATH).resolve()
        self.catalog_status = {"state": "pending"}

    def _metadata(self):
        if self.path.is_file():
            with closing(sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True)) as db:
                return db.execute("SELECT generation, synced, total FROM meta").fetchone()
        return None

    async def refresh(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        current = await asyncio.to_thread(self._metadata)
        if current:
            self.catalog_status.update(generation=current[0], total=current[2])
            if time.time() - current[1] < INTERVAL:
                return max(1, INTERVAL - (time.time() - current[1]))
        # Manifesto muda pouco: 60s de cache e revalidação condicional (ETag).
        raw = await self._get_bytes_limited(
            self.base_url + "/download-items/", 16384, cache_ttl=60.0
        )
        if raw is None:
            raise ValueError("manifesto indisponível")
        info = json.loads(raw)
        generation, url, expected = info["generated_at"], info["download_url"], info["items_total"]
        datetime.fromisoformat(generation)
        if (
            not re.fullmatch(r"https://download\.betor\.top/items/[a-zA-Z0-9_-]+\.json", url)
            or type(expected) is not int
            or not 0 < expected <= 200_000
            or len(generation) > 64
        ):
            raise ValueError("manifesto inválido")
        if current and generation <= current[0]:
            return
        with tempfile.TemporaryDirectory(dir=self.path.parent) as tmp:
            dump = Path(tmp) / "items.json"
            async with (
                asyncio.timeout(120),
                self.client.stream("GET", url, follow_redirects=False, timeout=25) as response,
            ):
                response.raise_for_status()
                if "application/json" not in response.headers.get("content-type", ""):
                    raise ValueError("formato inválido")
                with dump.open("wb") as out:
                    async for chunk in response.aiter_bytes(chunk_size=65536):
                        if out.tell() + len(chunk) > MAX_BYTES:
                            raise ValueError("catálogo muito grande")
                        out.write(chunk)
            task = asyncio.create_task(
                asyncio.to_thread(_build, self.path, dump, generation, expected)
            )
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                await task
                raise
        current = await asyncio.to_thread(self._metadata)
        self.catalog_status.update(generation=current[0], total=current[2])

    async def maintain(self):
        while True:
            try:
                delay = await self.refresh() or INTERVAL
                self.catalog_status["state"] = "ready"
            except Exception as exc:
                self.catalog_status["state"] = "stale" if self.path.exists() else "unavailable"
                logger.warning("BeTor: falha na atualização (%s)", type(exc).__name__)
                delay = max(900, self.rate_limited_until - time.monotonic())
            await asyncio.sleep(delay)

    def _read(self, key, titles, episode):
        # Um mesmo hash pode constar em vários IDs. O filtro também vale
        # para índices antigos já instalados, antes da próxima sincronização.
        results = []
        with closing(sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True)) as db:
            rows = db.execute(
                """SELECT r.payload, CASE WHEN ? THEN 1 ELSE EXISTS (
                       SELECT 1 FROM releases other
                       WHERE other.hash=r.hash AND other.id<>r.id
                   ) END
                   FROM releases r WHERE r.id=?
                   ORDER BY br DESC, seeds>=5 DESC, updated DESC, seeds DESC""",
                (episode is not None, key),
            )
            for payload, check_title in rows:
                item = TorrentResult.model_validate_json(payload)
                if check_title and not _matches_release(item.title, titles, episode):
                    continue
                results.append(item)
                if len(results) >= settings.MAX_UPSTREAM_STREAMS:
                    break
        return results

    async def search(self, query, imdb_id, type, season=None, episode=None, *, original_title=None):
        if type not in self.SUPPORTED_TYPES:
            return []
        if not self.path.exists():
            self.last_error = "Índice BeTor em preparação"
            return []
        titles = {_identity(t) for t in (query, original_title) if t and t != imdb_id} - {""}
        if type == "series" and (not titles or season is None or episode is None):
            return []
        marker = (season, episode) if type == "series" else None
        key = f"{imdb_id}:{season}:{episode}" if marker else imdb_id
        return await asyncio.to_thread(self._read, key, titles, marker)
