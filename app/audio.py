"""Preferência por instalação e indícios de áudio declarados pela fonte."""

import re
import unicodedata
from typing import Literal

AudioPreference = Literal[
    "pt-br", "pt-pt", "en", "es", "fr", "it", "de", "ja", "ko", "zh", "ru", "hi", "any"
]
DEFAULT_AUDIO: AudioPreference = "pt-br"
LANGUAGE_NAMES = {
    "pt-br": "Português (Brasil)",
    "pt-pt": "Português (Portugal)",
    "en": "Inglês",
    "es": "Espanhol",
    "fr": "Francês",
    "it": "Italiano",
    "de": "Alemão",
    "ja": "Japonês",
    "ko": "Coreano",
    "zh": "Chinês",
    "ru": "Russo",
    "hi": "Hindi",
    "any": "Sem preferência de idioma",
}


def _normalize(text: str) -> str:
    text = unicodedata.normalize("NFKD", text[:2048]).encode("ascii", "ignore").decode()
    return re.sub(r"[^A-Z0-9]+", " ", text.upper()).strip()


_TAGS = {
    "pt-br": r"PT ?BR|PT BRAZIL|PORTUGUES(?:E)? (?:DO )?(?:BRASIL|BRAZIL|BRASILEIRO)|BRAZILIAN PORTUGUESE",
    "pt-pt": r"PT ?PT|PORTUGUES(?:E)? (?:DE )?PORTUGAL",
    "pt": r"POR|PORTUGUES[EA]?",
    "en": r"ENG|ENGLISH|INGLES",
    "es": r"ESP|SPA|SPANISH|ESPANOL|ESPANHOL|CASTELLANO",
    "fr": r"FRA|FRE|FRENCH|FRANCES|FRANCAIS",
    "it": r"ITA|ITALIANO?",
    "de": r"GER|DEU|GERMAN|ALEMAO|DEUTSCH",
    "ja": r"JPN|JAPANESE|JAPONES",
    "ko": r"KOR|KOREAN|COREANO",
    "zh": r"ZHO|CHI|CHINESE|CHINES|MANDARIN",
    "ru": r"RUS|RUSSIAN|RUSSO",
    "hi": r"HIN|HINDI",
}
_FLAGS = {
    "🇧🇷": "PTBR",
    "🇵🇹": "PTPT",
    "🇺🇸": "ENG",
    "🇬🇧": "ENG",
    "🇪🇸": "SPA",
    "🇫🇷": "FRA",
    "🇮🇹": "ITA",
    "🇩🇪": "GER",
    "🇯🇵": "JPN",
    "🇰🇷": "KOR",
    "🇨🇳": "ZHO",
}
_SUB = r"(?:LEG(?:ENDAS?|ENDAD[OA]S?)?|SUB(?:S|TITLES?)?|SRT|CC)"
_LANG = re.compile(r"\b(?:" + "|".join(_TAGS.values()) + r")\b")
_DUB = re.compile(r"\bDUBLAD[OA]S?\b")


def language_code(value: object) -> str | None:
    """Aceita códigos curtos em campos de idioma, nunca em palavras soltas do título."""
    if not isinstance(value, str):
        return None
    key = _normalize(value)
    code = key.replace(" ", "-").lower()
    if (code in LANGUAGE_NAMES and code != "any") or code == "pt":
        return code
    return next((k for k, pat in _TAGS.items() if re.fullmatch(pat, key)), None)


def release_audio(title: str, *, infer: bool = True) -> tuple[list[str], bool, bool]:
    """Lê tags do release sem tratar legenda ou ‘dual’ como evidência de PT-BR."""
    title = title[:2048]
    for flag, label in _FLAGS.items():
        title = title.replace(flag, f" {label} ")
    text = _normalize(title)
    dual = bool(re.search(r"\bDUAL\b", text))
    text = re.sub(r"\b(?:NAO|SEM) DUBLAD[OA]S?\b", "", text)
    dubbed = bool(_DUB.search(text))
    languages = []
    for match in _LANG.finditer(text):
        prefix, suffix = text[: match.start()].rstrip(), text[match.end() :].lstrip()
        if re.search(rf"\b{_SUB}(?: EM| IN)?$", prefix):
            continue
        if (
            re.match(rf"{_SUB}\b", suffix)
            and not re.search(r"\b(?:AUDIO|DUBLAD[OA])$", prefix)
            and not re.match(rf"{_SUB} (?:EM |IN )?{_LANG.pattern}", suffix)
        ):
            continue
        # "POR" também é uma preposição comum em títulos de filmes.
        if match[0] == "POR" and not re.search(r"\bAUDIO$", prefix):
            continue
        code = language_code(match[0])
        if code and code not in languages:
            languages.append(code)
    if infer and not languages and (dubbed or re.search(r"\bNACIONAL\b", text)):
        languages.append("pt-br")
    return languages, dual, dubbed


def preference_rank(languages: list[str], dubbed: bool, preferred: AudioPreference) -> int:
    if preferred == "any":
        return 0
    if preferred in languages:
        return 0 if dubbed else 1
    if preferred.startswith("pt-") and "pt" in languages:
        return 2
    return 3
