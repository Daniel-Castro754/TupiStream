"""Valida o catálogo curado de addons públicos (manifesto + busca de stream).

Uso:
    python -m app.tools.public_addons_check
    python -m app.tools.public_addons_check --json reports/public-addons.json

O relatório usa o mesmo formato do `source_audit` (id/name/status/count/
elapsed_ms/error) para o `source_watch` resumir junto. Entrada ainda não
aprovada que falha recebe status "pending" e não abre issue.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import time
from datetime import UTC, datetime
from pathlib import Path

from app.services.public_addons import PublicAddon, load_catalog
from app.services.user_addons import AddonClient, AddonError, parse_addon_url

SAMPLE_IMDB = "tt0133093"


def _error_summary(value: object) -> str:
    texto = str(value) if value else type(value).__name__
    return " ".join(texto.split())[:160]


async def check_addon(
    entry: PublicAddon, *, client: AddonClient | None = None, timeout: float = 10.0
) -> dict:
    """Valida manifesto e uma busca de stream; nunca levanta e nunca cita a URL."""
    row = {
        "id": f"addon:{entry.id}",
        "name": entry.name,
        "origin": "",
        "approved": entry.approved,
        "status": "",
        "count": 0,
        "elapsed_ms": 0,
        "error": None,
    }
    t0 = time.monotonic()
    client = client or AddonClient()
    try:
        ref = parse_addon_url(entry.url)
        row["origin"] = ref.host
        info = await client.manifest(ref)
        data = await client.get_json(ref, f"/stream/movie/{SAMPLE_IMDB}.json", timeout)
    except AddonError as exc:
        status, error = "error", exc.message
    except Exception as exc:
        status, error = "error", f"falha inesperada: {type(exc).__name__}"
    else:
        streams = data.get("streams")
        if not isinstance(streams, list):
            status, error = "error", "resposta sem lista de streams"
        else:
            status, error = ("ok" if streams else "empty"), None
            row["count"] = len(streams)
            row["name"] = str(info.get("name") or entry.name)[:60]
    if status == "error" and not entry.approved:
        status = "pending"
    row.update(status=status, error=error, elapsed_ms=round((time.monotonic() - t0) * 1000))
    return row


async def run_check(
    entries: list[PublicAddon] | None = None,
    *,
    client: AddonClient | None = None,
    timeout: float = 10.0,
) -> dict:
    selected = entries if entries is not None else load_catalog()
    results = await asyncio.gather(
        *(check_addon(entry, client=client, timeout=timeout) for entry in selected)
    )
    return {
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "results": list(results),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Valida o catálogo de addons públicos.")
    parser.add_argument("--timeout", type=float, default=10.0)
    parser.add_argument("--json", dest="json_path", help="Grava o relatório JSON neste caminho.")
    parser.add_argument("--catalog", help="Caminho alternativo do catálogo JSON.")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")

    entries = load_catalog(Path(args.catalog)) if args.catalog else None
    report = asyncio.run(run_check(entries, timeout=args.timeout))
    for row in report["results"]:
        detail = row.get("error") or row.get("origin", "")
        print(
            f"{row['id']:<24} {row['status']:<12} {row['count']:>3} "
            f"{row['elapsed_ms']:>6}ms  {detail}"
        )
    if args.json_path:
        destino = Path(args.json_path)
        destino.parent.mkdir(parents=True, exist_ok=True)
        destino.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    failed = [row for row in report["results"] if row["status"] not in ("ok", "empty", "pending")]
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
