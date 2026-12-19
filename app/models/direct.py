"""Resultado de uma fonte que entrega vídeo sem torrent."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class DirectResult(BaseModel):
    """
    Opção de reprodução que não passa por torrent nem Real-Debrid.

    Cada `kind` corresponde a um campo do stream do Stremio:
      - "url":      vídeo HTTP(S) tocado dentro do Stremio (`url`)
      - "youtube":  vídeo do YouTube (`ytId`)
      - "external": página aberta no navegador do usuário (`externalUrl`)

    Nenhum tipo carrega credencial: quem precisa de login usa "external", e o
    navegador do usuário já está autenticado.
    """

    kind: Literal["url", "youtube", "external"] = "url"
    target: str  # URL do vídeo, id do YouTube ou URL da página
    title: str
    source: str  # nome da fonte, ex: "Internet Archive (vídeo)"
    quality: str = "Desconhecida"
    size: str | None = None
    year: int | None = None
    license: str | None = None  # ex: "Domínio público", "CC BY 4.0"
    audio_languages: list[str] = Field(default_factory=list)
    dubbed: bool = False
    note: str | None = None  # linha extra no stream, ex: serviços onde assistir
