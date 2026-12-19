"""Configurações privadas referenciadas por um ID opaco no manifest."""

from __future__ import annotations

import json
import os
import re
import secrets
from dataclasses import dataclass
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken

from app.audio import DEFAULT_AUDIO, LANGUAGE_NAMES, AudioPreference
from app.models.config import settings
from app.services.cache import cache

CONFIG_ID_RE = re.compile(r"^[A-Za-z0-9_-]{32}$")
CONFIG_CACHE_PREFIX = "configuration:v1:"


MAX_MEGA_LINKS = 3
MAX_ADDON_URLS = 5


class ConfigurationNotFoundError(LookupError):
    """O ID não existe ou expirou."""


class ConfigurationCorruptError(RuntimeError):
    """O registro existe, mas não pode ser autenticado/decifrado."""


@dataclass(frozen=True)
class PrivateConfiguration:
    rd_token: str  # vazio quando a configuração só usa a biblioteca do Drive
    include_p2p: bool
    source_ids: tuple[str, ...]
    preferred_audio: AudioPreference = DEFAULT_AUDIO
    drive_connection_id: str | None = None
    # Links de pastas compartilhadas do Mega. Cada link contém a chave de leitura,
    # então só existem aqui, cifrados.
    mega_links: tuple[str, ...] = ()
    # URLs de instalação de addons Stremio do usuário (trazem as chaves dele).
    addon_urls: tuple[str, ...] = ()


def _read_or_create_file_key(path_value: str) -> bytes:
    path = Path(path_value)
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        return path.read_bytes().strip()
    except FileNotFoundError:
        key = Fernet.generate_key()
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            return path.read_bytes().strip()
        with os.fdopen(fd, "wb") as handle:
            handle.write(key + b"\n")
        return key


def _fernet() -> Fernet:
    key = (
        settings.CONFIG_ENCRYPTION_KEY.encode("ascii")
        if settings.CONFIG_ENCRYPTION_KEY
        else _read_or_create_file_key(settings.CONFIG_ENCRYPTION_KEY_FILE)
    )
    try:
        return Fernet(key)
    except (ValueError, TypeError) as exc:
        raise RuntimeError(
            "CONFIG_ENCRYPTION_KEY inválida; use uma chave Fernet url-safe de 32 bytes"
        ) from exc


def seal_json(payload: dict) -> str:
    """Cifra um dicionário JSON com a chave do servidor (Fernet)."""
    plaintext = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    return _fernet().encrypt(plaintext).decode("ascii")


def open_json(ciphertext: str) -> dict:
    """Decifra o que `seal_json` produziu; levanta ConfigurationCorruptError."""
    try:
        payload = json.loads(_fernet().decrypt(ciphertext.encode("ascii")))
    except (InvalidToken, UnicodeError, ValueError, TypeError) as exc:
        raise ConfigurationCorruptError from exc
    if not isinstance(payload, dict):
        raise ConfigurationCorruptError
    return payload


class ConfigurationStore:
    async def create(
        self,
        *,
        rd_token: str,
        include_p2p: bool,
        source_ids: tuple[str, ...],
        preferred_audio: AudioPreference = DEFAULT_AUDIO,
        drive_connection_id: str | None = None,
        mega_links: tuple[str, ...] = (),
        addon_urls: tuple[str, ...] = (),
    ) -> str:
        config_id = secrets.token_urlsafe(24)
        data = {
            "rd_token": rd_token,
            "include_p2p": include_p2p,
            "source_ids": list(source_ids),
            "preferred_audio": preferred_audio,
        }
        if drive_connection_id:
            data["drive_connection_id"] = drive_connection_id
        if mega_links:
            data["mega_links"] = list(mega_links)
        if addon_urls:
            data["addon_urls"] = list(addon_urls)
        ciphertext = seal_json(data)
        await cache.set(
            CONFIG_CACHE_PREFIX + config_id,
            {"version": 1, "ciphertext": ciphertext},
            ttl=settings.CONFIG_TTL_SECONDS,
        )
        return config_id

    async def get(self, config_id: str) -> PrivateConfiguration:
        if not CONFIG_ID_RE.fullmatch(config_id):
            raise ConfigurationNotFoundError
        record = await cache.get(CONFIG_CACHE_PREFIX + config_id)
        if not isinstance(record, dict):
            raise ConfigurationNotFoundError
        ciphertext = record.get("ciphertext")
        if not isinstance(ciphertext, str):
            raise ConfigurationCorruptError
        try:
            plaintext = _fernet().decrypt(ciphertext.encode("ascii"))
            payload = json.loads(plaintext)
            rd_token = payload["rd_token"]
            include_p2p = payload["include_p2p"]
            source_ids = payload["source_ids"]
            preferred_audio = payload.get("preferred_audio", DEFAULT_AUDIO)
            drive_connection_id = payload.get("drive_connection_id")
            mega_links = payload.get("mega_links", [])
            addon_urls = payload.get("addon_urls", [])
        except (InvalidToken, UnicodeError, ValueError, KeyError, TypeError) as exc:
            raise ConfigurationCorruptError from exc
        if drive_connection_id is not None and (
            not isinstance(drive_connection_id, str) or not CONFIG_ID_RE.fullmatch(drive_connection_id)
        ):
            raise ConfigurationCorruptError
        if not (
            isinstance(addon_urls, list)
            and len(addon_urls) <= MAX_ADDON_URLS
            and all(isinstance(url, str) and len(url) <= 600 for url in addon_urls)
        ):
            raise ConfigurationCorruptError
        if not (
            isinstance(mega_links, list)
            and len(mega_links) <= MAX_MEGA_LINKS
            and all(isinstance(link, str) and len(link) <= 300 for link in mega_links)
        ):
            raise ConfigurationCorruptError
        if (
            not isinstance(rd_token, str)
            or (not rd_token and not drive_connection_id and not mega_links and not addon_urls)
            or not isinstance(include_p2p, bool)
            or not isinstance(source_ids, list)
            or not source_ids
            or not all(isinstance(item, str) for item in source_ids)
            or not isinstance(preferred_audio, str)
            or preferred_audio not in LANGUAGE_NAMES
        ):
            raise ConfigurationCorruptError
        return PrivateConfiguration(
            rd_token,
            include_p2p,
            tuple(source_ids),
            preferred_audio,
            drive_connection_id,
            tuple(mega_links),
            tuple(addon_urls),
        )


configuration_store = ConfigurationStore()
