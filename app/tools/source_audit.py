"""Auditoria de fontes: consulta cada fonte habilitada e classifica o resultado.

Uso:
    python -m app.tools.source_audit
    python -m app.tools.source_audit --source eztv --source tpb --json report.json

Cada fonte habilitada recebe uma amostra pequena (um filme e, quando a fonte
suporta, um episódio de série). O código de saída é 1 quando alguma fonte
habilitada falha (timeout/erro) e 0 quando todas respondem ou ficam vazias.
"""

from __future__ import annotations

import argparse
import asyncio
import inspect
import json
import logging
import time
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

from app.models.config import settings
from app.scrapers.direct_base import DirectProvider
from app.services.stream_aggregator import ALL_REGISTRY, SOURCE_ID_BY_FLAG

# (título, imdb_id, tipo, ano, temporada, episódio)
MOVIE_SAMPLE = ("The Matrix", "tt0133093", "movie", 1999, None, None)
SERIES_SAMPLE = ("Breaking Bad", "tt0903747", "series", None, 1, 1)

OK_STATUSES = ("ok", "empty")
SKIP_STATUSES = ("disabled", "not_configured", "sem_catalogo", "pending")


def origin(value: str) -> str:
    """Só esquema + host + porta: nunca expõe caminho, query ou credenciais."""
    try:
        parts = urlsplit(value or "")
        if not parts.scheme or not parts.hostname:
            return ""
        port = f":{parts.port}" if parts.port else ""
        return f"{parts.scheme}://{parts.hostname}{port}"
    except ValueError:
        return ""


def error_summary(value: object) -> str:
    texto = str(value) if value else type(value).__name__
    return " ".join(texto.split())[:160]


def samples_for(scraper) -> list[tuple]:
    supported = getattr(scraper.__class__, "SUPPORTED_TYPES", ("movie", "series"))
    amostras = []
    if "movie" in supported:
        amostras.append(MOVIE_SAMPLE)
    if "series" in supported:
        amostras.append(SERIES_SAMPLE)
    return amostras or [MOVIE_SAMPLE]


def _wants_year(scraper) -> bool:
    try:
        return "year" in inspect.signature(scraper.search).parameters
    except (TypeError, ValueError):
        return False


async def _search(scraper, sample: tuple):
    title, imdb, kind, year, season, episode = sample
    if isinstance(scraper, DirectProvider):
        return await scraper.search_direct(title, imdb, kind, year)
    if kind == "movie" and _wants_year(scraper):
        return await scraper.search(title, imdb, kind, year=year)
    if kind == "series":
        return await scraper.search(title, imdb, kind, season=season, episode=episode)
    return await scraper.search(title, imdb, kind)


async def audit_source(flag: str, cls: type, timeout: float) -> dict:
    """Consulta uma fonte e devolve a linha do relatório (nunca levanta)."""
    source_id = SOURCE_ID_BY_FLAG.get(flag, flag)
    row = {
        "id": source_id,
        "name": getattr(cls, "name", cls.__name__),
        "origin": origin(getattr(cls, "base_url", "")),
        "status": "",
        "count": 0,
        "elapsed_ms": 0,
        "error": None,
    }
    if not getattr(settings, flag, False):
        return {**row, "status": "disabled"}
    is_configured = getattr(cls, "is_configured", None)
    if callable(is_configured) and not is_configured():
        return {**row, "status": "not_configured"}
    if source_id == "betor" and not Path(settings.BETOR_DB_PATH).exists():
        return {**row, "status": "sem_catalogo", "error": "índice local ausente"}

    scraper = cls()
    t0 = time.monotonic()
    status, count, error = "empty", 0, None
    try:
        row["origin"] = origin(scraper.base_url)
        for sample in samples_for(scraper):
            scraper.last_error = None
            try:
                async with asyncio.timeout(timeout):
                    result = await _search(scraper, sample)
            except TimeoutError:
                status, error = "timeout", f"sem resposta em {timeout:.0f}s"
                break
            except Exception as exc:
                status, error = "error", error_summary(exc)
                break
            if result:
                status, count, error = "ok", len(result), None
                break
            if scraper.last_error:
                status, error = "error", error_summary(scraper.last_error)
                break
            status, count, error = "empty", 0, None
    finally:
        row["origin"] = origin(scraper.base_url)
        await scraper.close()
    row.update(
        status=status,
        count=count,
        error=error,
        elapsed_ms=round((time.monotonic() - t0) * 1000),
    )
    return row


async def run_audit(
    source_ids: list[str] | None = None, timeout: float = 12.0, concurrency: int = 3
) -> dict:
    selected = [
        (flag, cls)
        for flag, cls in ALL_REGISTRY
        if not source_ids or SOURCE_ID_BY_FLAG[flag] in source_ids
    ]
    sem = asyncio.Semaphore(max(1, concurrency))

    async def one(flag: str, cls: type) -> dict:
        async with sem:
            try:
                return await audit_source(flag, cls, timeout)
            except Exception as exc:  # defesa extra: uma fonte nunca derruba a auditoria
                return {
                    "id": SOURCE_ID_BY_FLAG.get(flag, flag),
                    "name": getattr(cls, "name", cls.__name__),
                    "origin": origin(getattr(cls, "base_url", "")),
                    "status": "error",
                    "count": 0,
                    "elapsed_ms": 0,
                    "error": error_summary(exc),
                }

    results = await asyncio.gather(*(one(flag, cls) for flag, cls in selected))
    return {
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "results": list(results),
    }


def format_table(report: dict) -> str:
    lines = [f"{'fonte':<16} {'status':<15} {'n':>3} {'ms':>6}  detalhe"]
    for row in report.get("results", []):
        detail = row.get("error") or ""
        lines.append(
            f"{row.get('id', ''):<16} {row.get('status', ''):<15} "
            f"{row.get('count', 0):>3} {row.get('elapsed_ms', 0):>6}  {detail}"
        )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Audita as fontes configuradas do Tupi Stream.")
    parser.add_argument(
        "--source", action="append", default=[], help="ID da fonte (repetível). Sem ele: todas."
    )
    parser.add_argument("--timeout", type=float, default=12.0, help="Tempo máximo por fonte (s).")
    parser.add_argument("--concurrency", type=int, default=3)
    parser.add_argument("--json", dest="json_path", help="Grava o relatório JSON neste caminho.")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")

    known = {SOURCE_ID_BY_FLAG[flag] for flag, _ in ALL_REGISTRY}
    unknown = sorted(set(args.source) - known)
    if unknown:
        parser.error(f"fontes desconhecidas: {', '.join(unknown)}")

    report = asyncio.run(run_audit(args.source or None, args.timeout, args.concurrency))
    print(format_table(report))
    if args.json_path:
        destino = Path(args.json_path)
        destino.parent.mkdir(parents=True, exist_ok=True)
        destino.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    failed = [row for row in report["results"] if row["status"] not in OK_STATUSES + SKIP_STATUSES]
    if failed:
        print(f"{len(failed)} fonte(s) com falha: {', '.join(r['id'] for r in failed)}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
