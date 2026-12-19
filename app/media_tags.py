import re


def release_quality(raw: str) -> str | None:
    text = raw[:2048].upper().replace("_", " ")
    if re.search(r"\b(?:4K|2160P)\b", text):
        return "4K"
    for label in ("1080p", "720p", "480p", "3D"):
        if re.search(rf"\b{label.upper()}\b", text):
            return label
    return None


def release_tags(raw: str) -> list[str]:
    """Só expõe nomes reconhecidos, inclusive para dados técnicos vindos de APIs."""
    text = raw[:2048].upper().replace("_", " ")
    tags = []
    for pattern, label in [
        (r"\b(?:DOLBY[ .-]?VISION|DV)\b", "DV"),
        (r"\bHDR(?:10\+|10PLUS|10)?", "HDR"),
        (r"\bWEB[ .-]?DL\b", "WEB-DL"),
        (r"\bWEB[ .-]?RIP\b", "WEBRip"),
        (r"\b(?:BLU[ .-]?RAY|BDRIP|BRRIP|BDREMUX)\b", "BluRay"),
        (r"\b(?:BD)?REMUX\b", "REMUX"),
        (r"\b(?:HEVC|[XH][ .-]?265)\b", "HEVC"),
        (r"\b(?:AVC|[XH][ .-]?264)\b", "H.264"),
        (r"\bAV1\b", "AV1"),
        (r"\bVP9\b", "VP9"),
        (r"\b(?:E[ .-]?AC[ .-]?3|DDP|DD\+)(?=\d|\W|$)", "DD+"),
        (r"\bTRUE[ .-]?HD", "TrueHD"),
        (r"\bDTS(?:[ .-]?HD)?", "DTS"),
        (r"\bAAC", "AAC"),
        (r"\bATMOS\b", "Atmos"),
    ]:
        if re.search(pattern, text):
            if label == "HDR":
                if re.search(r"HDR10(?:\+|PLUS)", text):
                    label = "HDR10+"
                elif "HDR10" in text:
                    label = "HDR10"
            tags.append(label)
    if "DD+" not in tags and re.search(r"\b(?:AC[ .-]?3|DD)(?=\d|\W|$)", text):
        tags.append("DD")
    channel = re.search(
        r"(?:\b|DDP|AAC|AC3|DTS|DD)([12]\.0|5\.1|7\.1)(?!\d|\s*(?:GB|MB|TB|GIB|MIB))", text
    )
    if channel:
        tags.append(channel[1])
    return tags
