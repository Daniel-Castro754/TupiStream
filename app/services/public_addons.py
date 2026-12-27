"""Registro curado de addons Stremio públicos (recurso `stream`).

O catálogo é o JSON versionado em `app/data/public_addons.json`. Cada entrada
só é consultada quando está `approved` E o administrador liga
`ENABLE_PUBLIC_ADDONS=true`. O `public_addons_check` (Source Watch) valida
manifesto e uma busca de stream antes de uma entrada ser aprovada; a mesma
validação de URL/SSRF de `user_addons` é aplicada pela hora da consulta.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from pathlib import Path

from app.models.config import settings
from app.services.user_addons import AddonError, parse_addon_url

logger = logging.getLogger(__name__)

CATALOG_PATH = Path(__file__).resolve().parents[1] / "data" / "public_addons.json"
MAX_PUBLIC_ADDONS = 5

# (caminho, mtime_ns, tamanho) -> entradas validadas
_cache: tuple[str, int, int, list[PublicAddon]] | None = None


@dataclass(frozen=True, slots=True)
class PublicAddon:
    id: str
    name: str
    url: str
    approved: bool = False
    types: tuple[str, ...] = ("movie", "series")
    notes: str = ""


def _parse_catalog(payload: object) -> list[PublicAddon]:
    if not isinstance(payload, dict):
        return []
    raw = payload.get("addons")
    if not isinstance(raw, list):
        return []
    entries: list[PublicAddon] = []
    seen: set[str] = set()
    for item in raw[:100]:
        if not isinstance(item, dict):
            continue
        addon_id = item.get("id")
        name = item.get("name")
        url = item.get("url")
        if not isinstance(addon_id, str) or not addon_id or addon_id in seen:
            continue
        if not isinstance(name, str) or not name or not isinstance(url, str):
            continue
        try:
            parse_addon_url(url)
        except AddonError:
            logger.warning("[ADDONS] entrada pública ignorada: %s", addon_id[:40])
            continue
        types = item.get("types") if isinstance(item.get("types"), list) else []
        entries.append(
            PublicAddon(
                id=addon_id[:40],
                name=name[:60],
                url=url,
                approved=item.get("approved") is True,
                types=tuple(t for t in types if t in ("movie", "series")) or ("movie", "series"),
                notes=item.get("notes") if isinstance(item.get("notes"), str) else "",
            )
        )
        seen.add(addon_id)
    return entries


def load_catalog(path: Path | None = None) -> list[PublicAddon]:
    """Entradas válidas do catálogo; JSON ausente/inválido vira lista vazia."""
    global _cache
    target = Path(path) if path is not None else CATALOG_PATH
    key = str(target)
    try:
        stat = target.stat()
    except OSError:
        return []
    if _cache and _cache[0] == key and _cache[1] == stat.st_mtime_ns and _cache[2] == stat.st_size:
        return list(_cache[3])
    try:
        payload = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    entries = _parse_catalog(payload)
    _cache = (key, stat.st_mtime_ns, stat.st_size, entries)
    return list(entries)


def approved_urls() -> tuple[str, ...]:
    """URLs de instalação aprovadas no catálogo (sem checar a flag global)."""
    return tuple(entry.url for entry in load_catalog() if entry.approved)[:MAX_PUBLIC_ADDONS]


def enabled_urls() -> tuple[str, ...]:
    """URLs a consultar nesta instância: vazio quando ENABLE_PUBLIC_ADDONS=false."""
    if not settings.ENABLE_PUBLIC_ADDONS:
        return ()
    return approved_urls()
