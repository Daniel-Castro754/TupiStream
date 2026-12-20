import re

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

    def _parsear_stream(self, stream: dict) -> TorrentResult | None:
        torrent = super()._parsear_stream(stream)
        if torrent is None:
            return None
        # O addon coloca o nome do release na primeira linha de `title`; as
        # demais linhas são ícones (seeders, tamanho, origem). Sem isso o
        # título exibido e a checagem de episódio ficam poluídos.
        title = stream.get("title")
        if isinstance(title, str):
            first = next((ln.strip() for ln in title.splitlines() if ln.strip()), "")
            if first:
                torrent.title = first[:500]
        return torrent
