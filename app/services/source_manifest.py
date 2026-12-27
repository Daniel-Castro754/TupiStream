"""Manifesto declarativo de fontes: JSON validado, assinatura Ed25519 e aprovação.

Fluxo:
  1. O manifesto empacotado (`app/data/sources.json`) é confiável porque passa
     por revisão no repositório; já vem ativo.
  2. Opcionalmente `SOURCE_MANIFEST_URL` aponta para um manifesto remoto
     assinado. O worker baixa, exige assinatura Ed25519 válida com
     `SOURCE_MANIFEST_PUBLIC_KEY`, valida o schema e guarda como *pendente* —
     nada muda até o administrador aprovar no painel local (ou com
     `SOURCE_MANIFEST_AUTO_APPROVE=true`).
  3. A aprovação promove o pendente a ativo (último conhecido bom) e o
     agregador recarrega as fontes do manifesto sem reiniciar o processo.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import re
import time
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Literal
from urllib.parse import urlsplit

import httpx
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)

from app.models.config import settings
from app.scrapers.declarative import build_scraper

logger = logging.getLogger(__name__)

BUNDLED_PATH = Path(__file__).resolve().parents[1] / "data" / "sources.json"
ACTIVE_FILE = "sources-manifest-active.json"
PENDING_FILE = "sources-manifest-pending.json"
STATUS_FILE = "sources-manifest-status.json"

MAX_SOURCES = 20
MAX_MIRRORS = 4
MAX_SELECTORS = 4
MAX_MANIFEST_BYTES = 256 * 1024

_HOST_RE = re.compile(r"^(?=.{3,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")
_BLOCKED_SUFFIXES = (
    ".local",
    ".localhost",
    ".internal",
    ".lan",
    ".home",
    ".corp",
    ".intranet",
    ".arpa",
)
_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,30}$")
_SELECTOR_RE = re.compile(r"^[A-Za-z0-9 .#>\[\]=\"'_:,()~^$*+|-]{1,80}$")
_PATH_RE = re.compile(r"^/[A-Za-z0-9._~%/-]{0,100}$")
_PARAM_RE = re.compile(r"^[a-z][a-z0-9_]{0,20}$")
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")

_active_cache: tuple[str, int, int, Manifest] | None = None


def _clean_https_url(value: str) -> str:
    text = (value or "").strip()
    if not text or len(text) > 300:
        raise ValueError("URL inválida")
    try:
        parts = urlsplit(text)
        port = parts.port
    except ValueError:
        raise ValueError("URL inválida") from None
    if parts.scheme != "https" or not parts.hostname:
        raise ValueError("use uma URL https pública")
    if parts.username is not None or parts.password is not None:
        raise ValueError("URL não pode conter credenciais")
    if port not in (None, 443):
        raise ValueError("porta não permitida")
    if parts.query or parts.fragment:
        raise ValueError("URL não pode conter query ou fragmento")
    host = parts.hostname.lower().rstrip(".")
    if not _HOST_RE.fullmatch(host) or host.endswith(_BLOCKED_SUFFIXES):
        raise ValueError("host público inválido")
    path = parts.path or ""
    if path and (not _PATH_RE.fullmatch(path) or ".." in path.split("/")):
        raise ValueError("caminho inválido")
    return f"https://{host}{path.rstrip('/')}"


class Selectors(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    articles: list[str] = Field(default_factory=list, max_length=MAX_SELECTORS)
    links: list[str] = Field(default_factory=list, max_length=MAX_SELECTORS)

    @field_validator("articles", "links")
    @classmethod
    def validar(cls, value: list[str]) -> list[str]:
        limpos = []
        for item in value:
            texto = item.strip()
            if not _SELECTOR_RE.fullmatch(texto):
                raise ValueError("seletor CSS inválido")
            limpos.append(texto)
        return limpos


class ManifestSource(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    id: str
    name: str = Field(min_length=1, max_length=60)
    type: Literal["wordpress"] = "wordpress"
    base_url: str
    mirrors: list[str] = Field(default_factory=list, max_length=MAX_MIRRORS)
    types: list[Literal["movie", "series"]] = Field(
        default_factory=lambda: ["movie", "series"], min_length=1
    )
    selectors: Selectors = Field(default_factory=Selectors)
    search_path: str = "/"
    query_param: str = "s"
    max_detail_pages: int = Field(default=10, ge=1, le=10)
    enabled: bool = True
    description: str = Field(default="", max_length=200)

    @field_validator("id")
    @classmethod
    def validar_id(cls, value: str) -> str:
        if not _ID_RE.fullmatch(value):
            raise ValueError("id inválido")
        return value

    @field_validator("name")
    @classmethod
    def validar_nome(cls, value: str) -> str:
        if not value.strip() or _CONTROL_RE.search(value):
            raise ValueError("nome inválido")
        return value.strip()

    @field_validator("base_url")
    @classmethod
    def validar_base(cls, value: str) -> str:
        return _clean_https_url(value)

    @field_validator("mirrors")
    @classmethod
    def validar_mirrors(cls, value: list[str]) -> list[str]:
        limpos = []
        for item in value:
            url = _clean_https_url(item)
            if url not in limpos:
                limpos.append(url)
        return limpos

    @field_validator("search_path")
    @classmethod
    def validar_path(cls, value: str) -> str:
        if not _PATH_RE.fullmatch(value) or ".." in value.split("/"):
            raise ValueError("search_path inválido")
        return value

    @field_validator("query_param")
    @classmethod
    def validar_param(cls, value: str) -> str:
        if not _PARAM_RE.fullmatch(value):
            raise ValueError("query_param inválido")
        return value

    @field_validator("description")
    @classmethod
    def validar_descricao(cls, value: str) -> str:
        if _CONTROL_RE.search(value):
            raise ValueError("descrição inválida")
        return value.strip()

    @property
    def urls(self) -> list[str]:
        return [self.base_url, *self.mirrors]


class Manifest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    version: int = Field(default=1, ge=1, le=1000)
    updated_at: str = Field(default="", max_length=40)
    sources: list[ManifestSource] = Field(default_factory=list, max_length=MAX_SOURCES)

    @model_validator(mode="after")
    def ids_unicos(self):
        ids = [source.id for source in self.sources]
        if len(ids) != len(set(ids)):
            raise ValueError("ids duplicados no manifesto")
        if _CONTROL_RE.search(self.updated_at):
            raise ValueError("updated_at inválido")
        return self


class ManifestError(RuntimeError):
    """Falha ao baixar, verificar ou aprovar o manifesto."""


# ── assinatura Ed25519 ──


def canonical_bytes(manifest: dict) -> bytes:
    return json.dumps(manifest, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode(
        "utf-8"
    )


def generate_keypair() -> tuple[str, str]:
    """(chave privada base64, chave pública base64) para o manifesto."""
    private = Ed25519PrivateKey.generate()
    private_b64 = base64.b64encode(private.private_bytes_raw()).decode("ascii")
    public_b64 = base64.b64encode(private.public_key().public_bytes_raw()).decode("ascii")
    return private_b64, public_b64


def sign_manifest(manifest: dict, private_key_b64: str) -> str:
    try:
        key = Ed25519PrivateKey.from_private_bytes(base64.b64decode(private_key_b64))
    except ValueError as exc:
        raise ManifestError("chave privada Ed25519 inválida") from exc
    return base64.b64encode(key.sign(canonical_bytes(manifest))).decode("ascii")


def verify_signature(manifest: dict, signature_b64: str, public_key_b64: str) -> bool:
    try:
        public = Ed25519PublicKey.from_public_bytes(base64.b64decode(public_key_b64))
        signature = base64.b64decode(signature_b64)
        public.verify(signature, canonical_bytes(manifest))
        return True
    except (InvalidSignature, ValueError, TypeError):
        return False


# ── arquivos e estado ──


def _state_path(name: str) -> Path:
    return Path(settings.CACHE_DB_PATH).with_name(name)


def _write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete=False, mode="w", encoding="utf-8") as handle:
        temp = Path(handle.name)
        json.dump(payload, handle, ensure_ascii=False)
    try:
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def _read_json(path: Path) -> object:
    return json.loads(path.read_text(encoding="utf-8"))


def read_document(path: Path) -> tuple[dict, str | None]:
    """Aceita envelope {"manifest", "signature"} ou manifesto puro."""
    data = _read_json(path)
    if not isinstance(data, dict):
        raise ValueError("documento inválido")
    if isinstance(data.get("manifest"), dict):
        signature = data.get("signature")
        return data["manifest"], signature if isinstance(signature, str) else None
    return data, None


def _reserved_ids() -> frozenset[str]:
    try:
        from app.services.stream_aggregator import ALL_SOURCE_IDS

        return ALL_SOURCE_IDS
    except Exception:
        return frozenset()


def parse_manifest_payload(payload: object) -> Manifest:
    """Valida o schema e recusa ids que colidem com fontes nativas."""
    manifest = Manifest.model_validate(payload)
    colisoes = sorted({s.id for s in manifest.sources} & set(_reserved_ids()))
    if colisoes:
        raise ValueError(f"id de fonte reservado: {', '.join(colisoes)}")
    return manifest


def bundled_manifest() -> Manifest:
    try:
        raw, _signature = read_document(BUNDLED_PATH)
        return parse_manifest_payload(raw)
    except Exception as exc:
        logger.warning("[MANIFEST] manifesto empacotado inválido: %s", type(exc).__name__)
        return Manifest()


def load_active_manifest() -> Manifest:
    """Manifesto ativo (arquivo aprovado, se existir; senão o empacotado)."""
    global _active_cache
    path = _state_path(ACTIVE_FILE)
    if not path.is_file():
        path = BUNDLED_PATH
    try:
        stat = path.stat()
    except OSError:
        return Manifest()
    if (
        _active_cache
        and _active_cache[0] == str(path)
        and _active_cache[1] == stat.st_mtime_ns
        and _active_cache[2] == stat.st_size
    ):
        return _active_cache[3]
    try:
        raw, _signature = read_document(path)
        manifest = parse_manifest_payload(raw)
    except Exception as exc:
        if path != BUNDLED_PATH:
            logger.warning(
                "[MANIFEST] manifesto ativo inválido (%s); usando o empacotado",
                type(exc).__name__,
            )
            return bundled_manifest()
        return Manifest()
    _active_cache = (str(path), stat.st_mtime_ns, stat.st_size, manifest)
    return manifest


def enabled_sources() -> list[ManifestSource]:
    return [source for source in load_active_manifest().sources if source.enabled]


def enabled_source_ids() -> frozenset[str]:
    return frozenset(source.id for source in enabled_sources())


def active_scrapers() -> list:
    """Instâncias dos scrapers declarativos do manifesto ativo (tolerante a falha)."""
    scrapers = []
    for source in enabled_sources():
        try:
            scrapers.append(build_scraper(source)())
        except Exception as exc:
            logger.warning("[MANIFEST] falha ao criar fonte %s: %s", source.id, type(exc).__name__)
    return scrapers


def cache_tag() -> str:
    """Impressão digital das fontes declarativas para invalidar caches de busca."""
    entries = enabled_sources()
    if not entries:
        return ""
    payload = json.dumps(
        [entry.model_dump() for entry in entries],
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()[:10]


def diff_manifests(active: Manifest, target: Manifest) -> list[dict]:
    """Lista de mudanças (added/removed/changed) entre dois manifestos."""
    ativos = {s.id: s for s in active.sources}
    alvo = {s.id: s for s in target.sources}
    mudancas: list[dict] = []
    for sid in sorted(alvo):
        if sid not in ativos:
            mudancas.append({"id": sid, "change": "added", "name": alvo[sid].name, "fields": []})
            continue
        antigo, novo = ativos[sid].model_dump(), alvo[sid].model_dump()
        campos = sorted(campo for campo in novo if antigo.get(campo) != novo.get(campo))
        if campos:
            mudancas.append(
                {"id": sid, "change": "changed", "name": novo["name"], "fields": campos}
            )
    for sid in sorted(set(ativos) - set(alvo)):
        mudancas.append({"id": sid, "change": "removed", "name": ativos[sid].name, "fields": []})
    return mudancas


# ── pendente / aprovação ──


def _pending_path() -> Path:
    return _state_path(PENDING_FILE)


def pending_document() -> dict | None:
    path = _pending_path()
    if not path.is_file():
        return None
    try:
        data = _read_json(path)
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("manifest"), dict):
        return None
    return data


def discard_pending() -> None:
    _pending_path().unlink(missing_ok=True)


def _write_active(manifest: dict, signature: str | None) -> None:
    global _active_cache
    documento = {"manifest": manifest}
    if signature:
        documento["signature"] = signature
    _write_json(_state_path(ACTIVE_FILE), documento)
    _active_cache = None


def approve_pending() -> Manifest:
    """Promove o manifesto pendente a ativo; exige assinatura válida."""
    pending = pending_document()
    if not pending:
        raise ManifestError("nenhum manifesto pendente")
    signature = pending.get("signature")
    key = _public_key()
    if not isinstance(signature, str) or not key:
        raise ManifestError("manifesto pendente sem assinatura verificável")
    if not verify_signature(pending["manifest"], signature, key):
        raise ManifestError("assinatura do manifesto pendente inválida")
    try:
        target = parse_manifest_payload(pending["manifest"])
    except (ValidationError, ValueError) as exc:
        raise ManifestError("manifesto pendente inválido") from exc
    _write_active(pending["manifest"], signature)
    discard_pending()
    return target


# ── atualização remota ──


def _manifest_url() -> str:
    url = (settings.SOURCE_MANIFEST_URL or "").strip()
    if not url:
        return ""
    try:
        parts = urlsplit(url)
    except ValueError:
        return ""
    if parts.scheme != "https" or not parts.hostname:
        return ""
    if parts.username is not None or parts.password is not None:
        return ""
    return url


def _public_key() -> str:
    return (settings.SOURCE_MANIFEST_PUBLIC_KEY or "").strip()


def remote_configured() -> bool:
    return bool(_manifest_url() and _public_key())


def _status_path() -> Path:
    return _state_path(STATUS_FILE)


def _write_status(**fields) -> None:
    atual = _read_status()
    atual.update({k: v for k, v in fields.items() if v is not None or k == "last_error"})
    try:
        _write_json(_status_path(), atual)
    except OSError:
        pass


def _read_status() -> dict:
    try:
        data = _read_json(_status_path())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


async def refresh_remote(client: httpx.AsyncClient | None = None) -> dict:
    """Baixa, verifica e guarda o manifesto remoto (pendente ou ativo). Nunca levanta."""
    url = _manifest_url()
    key = _public_key()
    result = {"ok": False, "error": None, "changed": False, "pending": False, "activated": False}
    if not url or not key:
        result["error"] = "SOURCE_MANIFEST_URL/SOURCE_MANIFEST_PUBLIC_KEY não configurados"
        return result
    now = time.time()
    try:
        if client is None:
            async with httpx.AsyncClient(timeout=10.0, follow_redirects=False) as own:
                response = await own.get(url)
        else:
            response = await client.get(url)
        if response.status_code != 200:
            raise ManifestError(f"HTTP {response.status_code}")
        raw = response.content
        if len(raw) > MAX_MANIFEST_BYTES:
            raise ManifestError("manifesto grande demais")
        try:
            doc = json.loads(raw)
        except ValueError:
            raise ManifestError("JSON inválido") from None
        if (
            not isinstance(doc, dict)
            or not isinstance(doc.get("manifest"), dict)
            or not isinstance(doc.get("signature"), str)
        ):
            raise ManifestError("envelope sem manifesto/assinatura")
        if not verify_signature(doc["manifest"], doc["signature"], key):
            raise ManifestError("assinatura inválida")
        try:
            target = parse_manifest_payload(doc["manifest"])
        except (ValidationError, ValueError) as exc:
            raise ManifestError("manifesto inválido") from exc
        active = load_active_manifest()
        if target.model_dump() == active.model_dump():
            _write_status(last_check_at=now, last_success_at=now, last_error=None)
            result["ok"] = True
            return result
        _write_json(
            _pending_path(),
            {
                "manifest": doc["manifest"],
                "signature": doc["signature"],
                "fetched_at": now,
                "source_host": urlsplit(url).hostname or "",
            },
        )
        result.update(ok=True, changed=True, pending=True)
        if settings.SOURCE_MANIFEST_AUTO_APPROVE:
            _write_active(doc["manifest"], doc["signature"])
            discard_pending()
            result.update(pending=False, activated=True)
        _write_status(last_check_at=now, last_success_at=now, last_error=None)
        return result
    except Exception as exc:
        mensagem = str(exc) if isinstance(exc, ManifestError) else f"falha: {type(exc).__name__}"
        _write_status(last_check_at=now, last_error=mensagem[:160])
        result["error"] = mensagem[:160]
        return result


async def manifest_worker(interval_seconds: float | None = None) -> None:
    """Atualiza o manifesto remoto periodicamente enquanto o servidor roda."""
    interval = interval_seconds or settings.SOURCE_MANIFEST_INTERVAL_SECONDS
    while True:
        try:
            resultado = await refresh_remote()
            if resultado.get("error"):
                logger.warning("[MANIFEST] atualização falhou: %s", resultado["error"])
            elif resultado.get("activated"):
                logger.info("[MANIFEST] manifesto remoto aprovado automaticamente")
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("[MANIFEST] erro inesperado na atualização: %s", type(exc).__name__)
        await asyncio.sleep(interval)


def status() -> dict:
    """Resumo para o painel local: ativo, pendente, diff e última verificação."""
    active = load_active_manifest()
    pending = pending_document()
    pending_info = None
    if pending:
        try:
            target = parse_manifest_payload(pending["manifest"])
            pending_info = {
                "fetched_at": pending.get("fetched_at"),
                "source_host": pending.get("source_host", ""),
                "version": target.version,
                "sources": len(target.sources),
                "diff": diff_manifests(active, target),
            }
        except Exception:
            pending_info = None
    meta = _read_status()
    url = _manifest_url()
    return {
        "configured": remote_configured(),
        "source_host": (urlsplit(url).hostname or "") if url else "",
        "auto_approve": bool(settings.SOURCE_MANIFEST_AUTO_APPROVE),
        "active": {
            "version": active.version,
            "updated_at": active.updated_at,
            "from_remote": _state_path(ACTIVE_FILE).is_file(),
            "sources": [
                {
                    "id": source.id,
                    "name": source.name,
                    "host": urlsplit(source.base_url).hostname or "",
                    "enabled": source.enabled,
                    "types": list(source.types),
                    "type": source.type,
                }
                for source in active.sources
            ],
        },
        "pending": pending_info,
        "last_check_at": meta.get("last_check_at"),
        "last_success_at": meta.get("last_success_at"),
        "last_error": meta.get("last_error"),
    }
