from app.scrapers.apache_torrent import ApacheTorrentScraper
from app.scrapers.archive_org import ArchiveOrgScraper
from app.scrapers.betor import BeTorScraper
from app.scrapers.brazuca_addon import BrazucaAddonScraper
from app.scrapers.comando_filmes import ComandoFilmesScraper
from app.scrapers.hdr_torrent import HDRTorrentScraper
from app.scrapers.index_br import IndexBrScraper
from app.scrapers.micoleao import MicoLeaoScraper
from app.scrapers.rutracker import RuTrackerScraper
from app.scrapers.torrent_1337x import Torrent1337xScraper
from app.scrapers.torrent_galaxy import TorrentGalaxyScraper
from app.scrapers.torrentscsv import TorrentsCSVScraper
from app.scrapers.torrentsdb import TorrentsDBScraper
from app.scrapers.yts import YTSScraper

__all__ = [
    "ApacheTorrentScraper",
    "ArchiveOrgScraper",
    "ComandoFilmesScraper",
    "HDRTorrentScraper",
    "IndexBrScraper",
    "MicoLeaoScraper",
    "BeTorScraper",
    "BrazucaAddonScraper",
    "YTSScraper",
    "TorrentGalaxyScraper",
    "Torrent1337xScraper",
    "RuTrackerScraper",
    "TorrentsCSVScraper",
    "TorrentsDBScraper",
]
