"""Local playback preferences. No provider credentials or URLs belong here."""

import logging
import re
from pathlib import Path
from tempfile import NamedTemporaryFile

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from app.audio import LANGUAGE_NAMES, release_audio
from app.media_tags import release_quality, release_tags
from app.models.config import settings
from app.models.torrent import TorrentResult
from app.services.formatter import Display
from app.services.labeler import audio_tag, quality_label

logger = logging.getLogger(__name__)

# (caminho, mtime_ns, tamanho) -> estado já validado. `load()` é chamado a
# cada /stream com o painel local ativo; sem o cache, cada busca relia e
# revalidava o JSON do disco. A chave inclui o caminho para troca de
# CACHE_DB_PATH em runtime e para os testes.
_state_cache: tuple[str, int, int, "PanelState"] | None = None

# Stable order for exported profiles. Append new IDs, never re-order them.
IDS = [
    "indexbr",
    "torrentscsv",
    "torrentsdb",
    "betor",
    "brazuca",
    "micoleao",
    "apache",
    "comando",
    "hdr",
    "yts",
    "archive",
    "torrentgalaxy",
    "1337x",
    "rutracker",
]
QUALITY = ["4K", "1080p", "720p", "480p", "Indefinida"]
CODECS = ["H.264", "HEVC", "AV1", "VP9"]
HDR = ["SDR", "HDR", "HDR10", "Dolby Vision"]
CHANNELS = ["1.0", "2.0", "5.1", "7.1"]
PRIORITIES = ["audio", "q", "seed", "size", "src"]
FLAGS = {
    "pt-br": "🇧🇷",
    "pt": "PT",
    "pt-pt": "🇵🇹",
    "en": "🇺🇸",
    "es": "🇪🇸",
    "de": "🇩🇪",
    "fr": "🇫🇷",
    "it": "🇮🇹",
    "ja": "🇯🇵",
    "ko": "🇰🇷",
    "ru": "🇷🇺",
    "zh": "🇨🇳",
}


class Preferences(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    audio: str = "pref"
    res: list[str] = QUALITY
    preferred: str = "1080p"
    codecs: list[str] = CODECS
    hdrs: list[str] = HDR
    channels: list[str] = CHANNELS
    maxSize: float = Field(0, ge=0, le=250)
    minSeeds: int = Field(0, ge=0, le=1000)
    unknown: bool = True
    limit: int = Field(30, ge=1, le=30)
    source: list[int] = [0] * len(IDS)
    backup: int = Field(3, ge=0, le=10)
    priority: list[str] = PRIORITIES
    favorite: int = Field(0, ge=0, lt=len(IDS))
    compact: bool = True
    showName: bool = True
    showSource: bool = True
    showSize: bool = True
    showSeeds: bool = True
    showTech: bool = False
    showFile: bool = False
    preferHD: bool = False
    dedup: bool = True
    formatter: Display | None = None
    custom: bool = False

    @model_validator(mode="after")
    def valid(self):
        for chosen, allowed in [
            (self.res, QUALITY),
            (self.codecs, CODECS),
            (self.hdrs, HDR),
            (self.channels, CHANNELS),
            (self.priority, PRIORITIES),
        ]:
            if not chosen or len(set(chosen)) != len(chosen) or not set(chosen) <= set(allowed):
                raise ValueError("Seleção inválida")
        if (
            self.audio not in ("pref", "br", "dub", "all")
            or self.preferred not in self.res
            or len(self.source) != len(IDS)
            or set(self.source) - {0, 1, 2}
            or len(self.priority) != len(PRIORITIES)
            or (self.custom and not self.formatter)
        ):
            raise ValueError("Perfil inválido")
        return self

    def sources(self, mode):
        return frozenset(k for k, v in zip(IDS, self.source, strict=True) if v == mode)


class PanelState(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    profiles: dict[str, Preferences] = Field(default_factory=dict, max_length=24)
    pc: str = ""
    tv: str = ""

    @model_validator(mode="after")
    def names(self):
        if any(
            not n.strip() or len(n) > 35 or n in ("__proto__", "constructor", "prototype")
            for n in self.profiles
        ):
            raise ValueError("Nome de perfil inválido")
        if any(n and n not in self.profiles for n in (self.pc, self.tv)):
            raise ValueError("Perfil inexistente")
        return self

    @staticmethod
    def path():
        return Path(settings.CACHE_DB_PATH).with_name("playback-profiles.json")

    @classmethod
    def _quarantine(cls, path: Path) -> None:
        """Afasta o arquivo ilegível para o próximo save começar limpo.

        Sem isso o mesmo arquivo corrompido seria lido e rejeitado em toda
        requisição. Falha ao renomear não é fatal: o estado vazio ainda é
        devolvido e o painel volta a funcionar.
        """
        try:
            backup = path.with_name(path.name + ".corrupt")
            path.replace(backup)
            logger.warning("[PAINEL] playback-profiles.json inválido; movido para %s", backup.name)
        except OSError as exc:
            logger.warning(
                "[PAINEL] playback-profiles.json inválido e não pôde ser movido: %s",
                type(exc).__name__,
            )

    @classmethod
    def load(cls):
        """Estado do painel; nunca levanta por arquivo ausente, ilegível ou corrompido."""
        global _state_cache
        path = cls.path()
        key = str(path)
        try:
            stat = path.stat()
        except FileNotFoundError:
            _state_cache = None
            return cls()
        except OSError as exc:
            logger.warning(
                "[PAINEL] falha ao consultar playback-profiles.json: %s", type(exc).__name__
            )
            return cls()

        cached = _state_cache
        if (
            cached
            and cached[0] == key
            and cached[1] == stat.st_mtime_ns
            and cached[2] == stat.st_size
        ):
            return cached[3].model_copy(deep=True)

        try:
            raw = path.read_bytes()
        except FileNotFoundError:
            _state_cache = None
            return cls()
        except OSError as exc:
            logger.warning("[PAINEL] falha ao ler playback-profiles.json: %s", type(exc).__name__)
            return cls()

        try:
            state = cls.model_validate_json(raw)
        except (ValidationError, ValueError):
            _state_cache = None
            cls._quarantine(path)
            return cls()

        _state_cache = (key, stat.st_mtime_ns, stat.st_size, state)
        return state.model_copy(deep=True)

    def save(self):
        global _state_cache
        target = self.path()
        target.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=target.parent, delete=False) as f:
            temp = Path(f.name)
            f.write(self.model_dump_json().encode())
        try:
            temp.replace(target)
        finally:
            temp.unlink(missing_ok=True)
        try:
            stat = target.stat()
        except OSError:
            _state_cache = None
            return
        _state_cache = (str(target), stat.st_mtime_ns, stat.st_size, self.model_copy(deep=True))


def size_gb(text):
    m = re.search(r"(\d+(?:[.,]\d+)?)\s*([KMGT])I?B", text or "", re.I)
    if m:
        return float(m[1].replace(",", ".")) * 1024 ** ("KMGT".index(m[2].upper()) - 2)
    return None


def technical(t):
    return list(dict.fromkeys([*t.media_tags, *release_tags(t.title)]))


def audio_br(t):
    # A palavra "dublado" sozinha não comprova a região da faixa.
    return "pt-br" in t.audio_languages and (
        not t.dubbed or t.explicit_br or "pt-br" in release_audio(t.title, infer=False)[0]
    )


def accepts(p, t):
    if p.audio in ("dub", "br") and not audio_br(t):
        return False
    if p.audio == "dub" and not t.dubbed:
        return False
    if not accepts_video(p, quality_label(t), technical(t), size_gb(t.size)):
        return False
    return p.unknown if t.seeders is None else t.seeders >= p.minSeeds


def accepts_link(p, stream):
    # Links diretos não têm seeders e conservam instruções próprias de acesso.
    info = stream.name + " " + stream.title
    languages, _, dubbed = release_audio(info, infer=False)
    if p.audio in ("br", "dub") and "pt-br" not in languages:
        return False
    if p.audio == "dub" and not dubbed:
        return False
    return accepts_video(p, release_quality(info), release_tags(info), size_gb(info))


def accepts_video(p, q, tags, size):
    if (q if q in QUALITY else "Indefinida") not in p.res:
        return False
    for group, allowed in [(CODECS, p.codecs), (CHANNELS, p.channels)]:
        if any(tag in group and tag not in allowed for tag in tags):
            return False
    hdr = (
        "Dolby Vision"
        if "DV" in tags
        else "HDR10"
        if any(s.startswith("HDR10") for s in tags)
        else "HDR"
        if "HDR" in tags
        else "SDR"
    )
    if hdr not in p.hdrs:
        return False
    return not p.maxSize or (size is not None and size <= p.maxSize)


def rank_torrents(p, items, favorite):
    filtered = [t for t in items if accepts(p, t)]
    if p.preferHD and sum(quality_label(t) in ("4K", "1080p") for t in filtered) >= 3:
        filtered = [t for t in filtered if quality_label(t) not in ("720p", "480p")]

    def rank(t):
        q = quality_label(t)
        scores = {
            "audio": p.audio == "pref" and "pt-br" not in t.audio_languages,
            "q": -1 if q == p.preferred else QUALITY.index(q) if q in QUALITY else 5,
            "seed": (t.seeders is None, t.seed_age_class(), -(t.seeders or 0)),
            "size": size_gb(t.size) or float("inf"),
            "src": favorite not in t.source.split(" + "),
        }
        return (
            t.seeders == 0 and t.seed_age_class() == 0,
            *(scores[k] for k in p.priority),
            t.info_hash,
        )

    return sorted(filtered, key=rank)


def seeders_label(t):
    if t.seeders is None:
        return ""
    return f"{t.seeders} seeders" + ("", " est.", " históricos")[t.seed_age_class()]


def fields_for(t: TorrentResult, meta, kind, season, episode):
    tags = technical(t)
    episode_text = (
        f"T{season:02} E{episode:02}" if season is not None and episode is not None else ""
    )
    langs = t.audio_languages
    quality = quality_label(t)
    flags = [FLAGS.get(lang, lang.upper()) for lang in langs]
    if t.dual_audio:
        flags.append("Dual Audio")
    if t.dubbed:
        flags.append("Dubbed")
    data = {
        "type": kind,
        "filename": t.title,
        "title": meta.get("title") or t.title,
        "year": meta.get("year"),
        "duration": meta.get("duration"),
        "seeders": t.seeders,
        "resolution": "2160p" if quality == "4K" else quality,
        "seasons": [season] if episode_text else [],
        "episodes": [episode] if episode_text else [],
        "formattedSeasons": f"T{season:02}" if episode_text else "",
        "formattedEpisodes": f"E{episode:02}" if episode_text else "",
        "seasonEpisode": [episode_text] if episode_text else [],
        "indexer": t.source,
        "languages": langs,
        "languageEmojis": flags,
        "size": t.size,
        "quality": next((v for v in tags if v in ("WEB-DL", "WEBRip", "BluRay", "REMUX")), None),
        "codec": next((v for v in tags if v in CODECS), None),
        "channels": next((v for v in tags if v in CHANNELS), None),
        "hdr": [v for v in tags if v == "DV" or v.startswith("HDR")],
        "audio": langs,
        "dual": t.dual_audio,
        "dubbed": t.dubbed,
        "edition": re.findall(
            r"\b(?:extended|theatrical|director|ultimate|anniversary|imax|remastered|collectors|uncut|diamond)\b",
            t.title,
            re.I,
        ),
        # Textos prontos, iguais aos dos controles manuais.
        "resolutionLabel": quality,
        "audioLabel": audio_tag(t),
        "seedersLabel": seeders_label(t),
        "technical": tags,
        "languageNames": [
            "Português" if lang == "pt" else LANGUAGE_NAMES.get(lang, lang.upper())
            for lang in langs
        ],
        "subbed": bool(re.search(r"\b(?:legendad[oa]|subbed)\b", t.title, re.I)),
    }
    return {"addon.name": "Tupi Stream", **{"stream." + k: v for k, v in data.items()}}


def display(p, t, meta, kind, season, episode):
    fields = fields_for(t, meta, kind, season, episode)
    if p.custom:
        return p.formatter.format(fields)
    audio = audio_tag(t) or "Áudio não informado"

    def line(*parts):
        return " · ".join(filter(None, parts))

    name = line(
        "Tupi Stream",
        audio if p.compact else "",
        quality_label(t),
        "RD" if kind == "debrid" else "",
    )
    count = seeders_label(t) if p.showSeeds else ""
    title = meta.get("title") or t.title
    episode_text = "".join(fields["stream.seasonEpisode"])
    if not episode_text and meta.get("year"):
        title += f" ({meta['year']})"
    lines = [
        line(
            "" if p.compact else audio,
            title if p.showName else "",
            episode_text if p.showName else "",
        ),
        line(t.size if p.showSize else "", count, t.source if p.showSource else ""),
        line(*technical(t)) if p.showTech else "",
        t.title if p.showFile and (not p.showName or title != t.title) else "",
    ]
    return name, "\n".join(filter(None, lines))
