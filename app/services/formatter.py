"""Interpret the bounded, declarative subset used by the display JSON."""

import re
from functools import lru_cache

from pydantic import BaseModel, ConfigDict, Field, field_validator

# Literals inside a condition may contain simple placeholders. They cannot
# contain another condition or evaluate data returned by a provider.
EXPR = re.compile(r"""\{([^{}\[\]\n]{1,512})(?:\["([^"\n]*?)"\|\|"([^"\n]*?)"\])?\}""")
ARG = re.compile(r"'([^']{0,64})'")
FIELDS = {
    "addon.name",
    "service.cached",
    *(
        "stream." + key
        for key in (
            "type seeders resolution regexMatched edition uncensored unrated seasons episodes "
            "seasonEpisode formattedEpisodes formattedSeasons languages uSubtitles uSmallSubtitleCodes "
            "subbed title year duration languageEmojis releaseGroup indexer filename message "
            "size quality codec hdr audio channels dubbed dual"
        ).split()
    ),
}


def present(value):
    return value is not None and value != "" and value != []


def operation(value, op):
    if op == "exists":
        return present(value)
    if op in ("istrue", "isfalse"):
        return value is (op == "istrue")
    if op == "title":
        return str(value or "").title()
    if op == "time":
        seconds = int(value or 0) if isinstance(value, (int, float)) else 0
        return f"{seconds // 3600}:{seconds // 60 % 60:02}:{seconds % 60:02}"
    if re.fullmatch(r"[=~][\w .+-]{1,64}", op):
        text = str(value or "").casefold()
        arg = op[1:].casefold()
        return arg == text if op[0] == "=" else arg in text
    if re.fullmatch(r">\d{1,8}", op):
        return isinstance(value, (int, float)) and value > int(op[1:])
    if re.fullmatch(r"truncate\(\d{1,3}\)", op):
        return str(value or "")[: int(op[9:-1])]
    func, _, params = op.partition("(")
    args = ARG.findall(params)
    if not args or params != ",".join("'" + a + "'" for a in args) + ")":
        raise ValueError("Operador de exibição inválido")
    items = value if isinstance(value, list) else [value] if present(value) else []
    if func == "join" and len(args) == 1:
        return args[0].join(map(str, items))[:1024]
    if func == "in":
        return any(str(item).casefold() in args for item in items)
    if func == "replace" and len(args) == 2 and args[0]:
        return str(value or "").replace(*args, 64)[:1024]
    raise ValueError("Função de exibição inválida")


def evaluate(expr, fields):
    # AND has precedence over OR. Validate every branch, even when short-circuited.
    groups = []
    for alternative in expr.split("::or::"):
        tests = []
        for predicate in alternative.split("::and::"):
            key, *ops = predicate.split("::")
            if key not in FIELDS or len(ops) > 12:
                raise ValueError("Variável ou expressão de exibição desconhecida")
            value = fields.get(key)
            for op in ops:
                value = operation(value, op)
            tests.append(value)
        groups.append(all(tests) if len(tests) > 1 else tests[0])
    return any(groups) if len(groups) > 1 else groups[0]


@lru_cache(maxsize=128)
def parse(template, inner=False):
    parts = []
    start = 0
    for m in EXPR.finditer(template):
        literal = template[start : m.start()]
        if "{" in literal or "}" in literal or len(parts) >= 200:
            raise ValueError("Expressão de exibição inválida")
        expr, yes, no = m.groups()
        evaluate(expr, {})
        parts.append(literal)
        if yes is not None:
            if inner:
                raise ValueError("Condições aninhadas não são suportadas")
            parts.append((expr, parse(yes, True), parse(no, True)))
        else:
            parts.append((expr, None, None))
        start = m.end()
    if "{" in template[start:] or "}" in template[start:]:
        raise ValueError("Expressão incompleta")
    return (*parts, template[start:])


def render(parts, fields):
    result = []
    for part in parts:
        if isinstance(part, str):
            result.append(part)
        else:
            expr, yes, no = part
            val = evaluate(expr, fields)
            if yes is not None:
                result.append(render(yes if val else no, fields))
            elif present(val):
                result.append(", ".join(map(str, val)) if isinstance(val, list) else str(val))
    return "".join(result)[:2048]


class Formatter(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    name: str = Field(min_length=1, max_length=8192)
    description: str = Field(min_length=1, max_length=8192)

    @field_validator("name", "description")
    @classmethod
    def syntax(cls, text):
        if not text.strip() or re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", text):
            raise ValueError("Texto de exibição inválido")
        parse(text)
        return text

    def format(self, fields):
        name = render(parse(self.name), fields).strip()[:240]
        description = render(parse(self.description), fields)
        return name or "Tupi Stream", "\n".join(
            s.strip() for s in description.splitlines() if s.strip()
        )
