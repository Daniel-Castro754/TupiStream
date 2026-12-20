"""Cadastra no índice local links explícitos de arquivos e pastas públicas."""

import argparse
import os
import re
import tempfile
from pathlib import Path

import httpx
from pydantic import TypeAdapter

from app.models.config import settings
from app.services.public_drive import MAX_ITEMS, PublicVideo, _read, collect


def main():
    parser = argparse.ArgumentParser(
        description="Adiciona arquivos ou pastas públicas do Drive ao índice do servidor."
    )
    parser.add_argument(
        "links", nargs="+", help="URL ou tt1234567=URL. Para série use tt1234567:1:2=URL"
    )
    parser.add_argument("--depth", type=int, choices=range(4), default=3)
    args = parser.parse_args()
    path = Path(settings.PUBLIC_DRIVE_PATH)
    current = _read(path, path.stat().st_mtime_ns) if path.exists() else []
    indexed = {v.id: v for v in current}
    with httpx.Client(timeout=12, headers={"Accept-Language": "en"}) as client:
        for raw in args.links:
            match = re.fullmatch(r"(tt\d{7,10}(?::\d{1,4}:\d{1,4})?)=(https://.+)", raw)
            entries = collect(
                client, match[2] if match else raw, match[1] if match else None, args.depth
            )
            for v in entries:
                if v.id in indexed and not v.imdb:
                    v.imdb = indexed[v.id].imdb
                indexed[v.id] = v
            print(len(entries), "vídeo(s) nesta origem")
    if len(indexed) > MAX_ITEMS:
        raise ValueError("Limite de 500 vídeos. Índice anterior mantido.")
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False, mode="wb") as out:
        out.write(TypeAdapter(list[PublicVideo]).dump_json(list(indexed.values()), indent=2))
    os.replace(out.name, path)
    print(len(indexed), "vídeos únicos no índice local")


if __name__ == "__main__":
    main()
