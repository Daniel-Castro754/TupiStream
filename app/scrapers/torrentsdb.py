import re

from app.audio import release_audio
from app.episode_matching import extract_explicit_episode
from app.info_hash import normalize_info_hash
from app.models.config import settings
from app.models.torrent import TorrentResult
from app.scrapers.brazuca_addon import BrazilianAddonScraper

# O TorrentsDB marca a contagem com um ícone de pessoa. O número é uma
# estimativa publicada pelo addon, não uma medição do swarm.
_SEEDS = re.compile(r"(?:👤|👥|seeders?\s*[:=]?)\s*(\d{1,8})\b", re.I)


class TorrentsDBScraper(BrazilianAddonScraper):
    """Addon Stremio TorrentsDB: catálogo internacional, filmes e episódios por IMDb."""

    name = "TorrentsDB"
    base_url = "https://torrentsdb.com"
    SEEDS_PATTERN = _SEEDS
    TIMEOUT_SECONDS = 5.0
    # 200 registros leves cabem folgadamente em 1 MiB; acima disso é anomalia.
    MAX_BODY_BYTES = 1_048_576

    def _select_streams(self, streams, content_type, season, episode):
        # O limite de 100 aplicado à ordem original perdia opções brasileiras.
        candidates = {}
        for row in streams[:200]:
            if not isinstance(row, dict):
                continue
            h = normalize_info_hash(row.get("infoHash") or row.get("info_hash"))
            idx = row.get("fileIdx")
            if not h or (idx is not None and (type(idx) is not int or not 0 <= idx <= 100000)):
                continue
            body = row.get("title") or row.get("description")
            if not isinstance(body, str) or not body.strip() or len(body) > 2048:
                continue
            hints = row.get("behaviorHints")
            filename = hints.get("filename") if isinstance(hints, dict) else ""
            filename = filename[:500] if isinstance(filename, str) else ""
            # O rodapé pode repetir o episódio pedido mesmo se o arquivo estiver errado.
            release = re.split(r"[📅👤💾⚙]", body, maxsplit=1)[0].strip()
            if not release:
                continue
            row = dict(row, display_file=release.splitlines()[0])
            if content_type == "series":
                marker = extract_explicit_episode(filename or release)
                if not marker or marker != (season, episode):
                    continue
                if idx is None and (extract_explicit_episode(release) != marker or "\n" in release):
                    continue
                row = dict(row, display_file=filename or release.splitlines()[-1][:500])
            seeds = self.SEEDS_PATTERN.search(body)
            languages = release_audio(release + " " + filename)[0]
            priority = ("pt-br" not in languages, -int(seeds[1]) if seeds else 0)
            key = (h, idx)
            if key not in candidates or priority < candidates[key][0]:
                candidates[key] = (priority, row)
        ordered = sorted(candidates.values(), key=lambda pair: pair[0])
        return [row for _, row in ordered[: settings.MAX_UPSTREAM_STREAMS]]

    def _parsear_stream(self, stream: dict) -> TorrentResult | None:
        torrent = super()._parsear_stream(stream)
        if torrent is None:
            return None
        # O addon coloca o nome do release na primeira linha de `title`; as
        # demais linhas são ícones (seeders, tamanho, origem). Sem isso o
        # título exibido e a checagem de episódio ficam poluídos.
        title = stream.get("display_file") or stream.get("title")
        if isinstance(title, str):
            first = next((ln.strip() for ln in title.splitlines() if ln.strip()), "")
            if first:
                torrent.title = first[:500]
        return torrent
