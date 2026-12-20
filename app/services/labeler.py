"""Rótulos de texto para a lista de streams do Stremio."""

import re

from app.media_tags import release_quality, release_tags
from app.models.direct import DirectResult
from app.models.torrent import TorrentResult

ADDON_LABEL = "Tupi Stream"


def _unique(items: list[str]) -> list[str]:
    return list(dict.fromkeys(x for x in items if x))


def _technical_text(torrent: TorrentResult) -> str:
    title = "" if torrent.source in ("YTS", "Internet Archive") else torrent.title
    return (title[:2048] + " " + torrent.quality).upper().replace("_", " ")


def quality_label(torrent: TorrentResult) -> str | None:
    quality = release_quality(_technical_text(torrent))
    if quality:
        return quality
    if torrent.quality.casefold() not in ("", "desconhecida", "unknown"):
        return torrent.quality.strip()[:25]
    return None


def _audio_tag(torrent: TorrentResult) -> str:
    languages = "/".join(code.upper() for code in torrent.audio_languages[:3])
    labels = []
    if torrent.dubbed:
        labels.append("Dublado")
    if torrent.dual_audio:
        labels.append("Dual")
    if languages:
        labels.append(languages)
    return " ".join(labels)


def build_stream_name(torrent: TorrentResult, has_play_url: bool, p2p: bool = False) -> str:
    parts = [ADDON_LABEL, _audio_tag(torrent), quality_label(torrent) or ""]
    if has_play_url:
        parts.append("RD")
    elif p2p:
        parts.append("P2P")
    return " • ".join(p for p in parts if p)


def build_stream_title(torrent: TorrentResult, has_play_url: bool, p2p: bool = False) -> str:
    # A qualidade, o idioma e o canal RD/P2P já ficam no nome em destaque.
    tags = list(torrent.media_tags) + release_tags(_technical_text(torrent))
    if torrent.movie_language and not torrent.audio_languages:
        tags.insert(0, "Filme " + torrent.movie_language.upper())
    details = []
    if torrent.seeders is not None:
        suffix = ("", " estim.", " histórico")[torrent.seed_age_class()]
        details.append(f"👥 {torrent.seeders}{suffix}")
    if torrent.size:
        details.append(torrent.size)
    details.append(torrent.source)
    title = " ".join(torrent.title.split())
    if torrent.source == "YTS":
        title = title.removesuffix(f" [{torrent.quality}]")
    if torrent.source == "Internet Archive":
        title = title.removesuffix(" [Internet Archive]")
    lines = [" • ".join(_unique(tags)), " • ".join(details), title]
    return "\n".join(line for line in lines if line)


def build_direct_name(result: DirectResult) -> str:
    quality = result.quality if result.quality.casefold() != "desconhecida" else ""
    audio = "Dublado" if result.dubbed else ""
    return " • ".join(p for p in (ADDON_LABEL, audio, result.license or "Grátis", quality) if p)


_TRAILING_YEAR = re.compile(r"\s*[\(\[]\s*(?:18|19|20)\d{2}\s*[\)\]]\s*$")


def build_direct_title(result: DirectResult) -> str:
    mode = {"external": "Abre no navegador", "youtube": "Abre no YouTube"}.get(
        result.kind, "Vídeo direto"
    )
    details = [d for d in (mode, result.size, result.source) if d]
    heading = " ".join(result.title.split())
    if result.year:
        # Títulos do Archive já vêm como "Nosferatu ( 1922)": tira o ano do
        # fim antes de acrescentar o nosso, para não sair "(1922) (1922)".
        heading = f"{_TRAILING_YEAR.sub('', heading) or heading} ({result.year})"
    lines = [" • ".join(details), heading]
    if result.note:
        lines.append(result.note)
    return "\n".join(lines)
