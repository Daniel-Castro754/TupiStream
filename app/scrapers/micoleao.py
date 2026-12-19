from app.scrapers.brazuca_addon import BrazilianAddonScraper


class MicoLeaoScraper(BrazilianAddonScraper):
    """O manifesto do Mico-Leão oferece filmes por ID IMDb."""

    name = "MicoLeão Dublado"
    base_url = "https://27a5b2bfe3c0-stremio-brazilian-addon.baby-beamup.club"
    SUPPORTED_TYPES = ("movie",)
    TIMEOUT_SECONDS = 6.0
