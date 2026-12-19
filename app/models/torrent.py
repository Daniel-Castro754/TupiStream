from typing import Self

from pydantic import BaseModel, Field, field_validator, model_validator

from app.audio import release_audio
from app.info_hash import normalize_info_hash


class TorrentResult(BaseModel):
    """Resultado de um torrent encontrado por um scraper"""

    title: str  # ex: "Interestelar 1080p Dublado"
    info_hash: str  # hash do torrent, lowercase, sem espaço
    magnet: str  # link magnet completo
    quality: str  # ex: "1080p", "720p", "4K"
    dubbed: bool = False  # a fonte identifica uma dublagem
    source: str  # nome da fonte, ex: "Apache Torrent"
    size: str | None = None
    seeders: int | None = None
    file_idx: int | None = None
    sources: list[str] = Field(default_factory=list)
    audio_languages: list[str] = Field(default_factory=list)
    dual_audio: bool = False
    movie_language: str | None = None
    media_tags: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def fill_release_info(self) -> Self:
        # Essas fontes retornam título da obra, não o nome técnico do release.
        if self.source not in ("YTS", "Internet Archive"):
            languages, dual, dubbed = release_audio(self.title)
            self.audio_languages = list(dict.fromkeys(self.audio_languages + languages))
            self.dual_audio |= dual
            self.dubbed |= dubbed
        if self.dubbed and not self.audio_languages and not self.dual_audio:
            self.audio_languages = ["pt-br"]
        return self

    @field_validator("info_hash", mode="before")
    @classmethod
    def canonical_info_hash(cls, value: object) -> str:
        normalized = normalize_info_hash(value)
        if normalized is None:
            raise ValueError("info_hash must be a 40-hex or 32-char Base32 BTIH")
        return normalized


class StreamResult(BaseModel):
    """Resultado formatado para a API do Stremio"""

    name: str  # label exibido no Stremio, ex: "🇧🇷 1080p | Dublado | RD ✅"
    title: str  # subtítulo com detalhes
    url: str | None = None  # link HTTP direto do RD
    infoHash: str | None = None  # fallback magnet (campo camelCase para Stremio)
    ytId: str | None = None  # vídeo do YouTube (fontes diretas)
    externalUrl: str | None = None  # página aberta no navegador (fontes diretas)
    fileIdx: int | None = None  # arquivo correto dentro do torrent
    sources: list[str] | None = None  # trackers/DHT adicionais do Stremio
    behaviorHints: dict = Field(default_factory=dict)
