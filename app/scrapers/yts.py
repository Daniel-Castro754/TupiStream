import logging
from urllib.parse import quote

from app.audio import language_code
from app.info_hash import normalize_info_hash
from app.media_tags import release_tags
from app.models.torrent import TorrentResult
from app.scrapers.base import BaseScraper

logger = logging.getLogger(__name__)

# Trackers públicos usados somente para montar o magnet a partir do hash.
YTS_TRACKERS = [
    "udp://open.demonii.com:1337/announce",
    "udp://tracker.openbittorrent.com:80",
    "udp://tracker.coppersurfer.tk:6969",
    "udp://glotorrents.pw:6969/announce",
    "udp://exodus.desync.com:6969",
    "udp://p4p.arenabg.com:1337",
]


class YTSScraper(BaseScraper):
    """Busca filmes pela API JSON usando o IMDb ID para evitar homônimos."""

    SUPPORTED_TYPES = ("movie",)
    name = "YTS"
    # The API response now announces this exact migration target, with a
    # 2026-04-10 sunset for yts.gg. Keep the old live origin as fallback, but
    # never learn/trust a host dynamically from response metadata.
    base_url = "https://movies-api.accel.li"
    # Busca só por imdb_id — o texto de `query` nunca é usado.
    USES_TEXT_QUERY = False
    _fallback_urls = [
        "https://movies-api.accel.li",
        "https://yts.gg",
        "https://yts.bz",
    ]

    async def search(
        self,
        query: str,
        imdb_id: str,
        type: str,
        season: int | None = None,
        episode: int | None = None,
    ) -> list[TorrentResult]:
        resultados: list[TorrentResult] = []
        if type != "movie":
            return resultados

        urls = [
            f"{base}/api/v2/list_movies.json?query_term={quote(imdb_id)}&limit=5"
            for base in self._fallback_urls
        ]
        response = await self._get_with_fallback(urls)
        if not response:
            return resultados

        try:
            data = response.json()
        except Exception as exc:
            self.last_error = f"JSON inválido: {exc}"
            logger.error(f"[{self.name}] Erro ao parsear JSON: {exc}")
            return resultados

        filmes = data.get("data", {}).get("movies") or []
        for filme in filmes:
            returned_imdb = str(filme.get("imdb_code") or "").lower()
            if returned_imdb and returned_imdb != imdb_id.lower():
                logger.warning(
                    f"[{self.name}] IMDb divergente descartado: "
                    f"esperado={imdb_id} recebido={returned_imdb}"
                )
                continue

            titulo_filme = filme.get("title_long") or filme.get("title", "")
            for torrent_info in filme.get("torrents") or []:
                try:
                    result = self._parsear_torrent(titulo_filme, torrent_info, filme.get("language"))
                    if result:
                        resultados.append(result)
                except Exception as exc:
                    logger.error(f"[{self.name}] Erro ao processar torrent: {exc}")

        logger.info(f"[{self.name}] Encontrados {len(resultados)} torrents para '{imdb_id}'")
        return resultados

    def _parsear_torrent(self, titulo: str, torrent_info: dict, movie_language=None) -> TorrentResult | None:
        info_hash = normalize_info_hash(torrent_info.get("hash"))
        if info_hash is None:
            return None
        trackers_str = "&".join(f"tr={quote(tracker, safe=':/')}" for tracker in YTS_TRACKERS)
        magnet = f"magnet:?xt=urn:btih:{info_hash}&dn={quote(titulo)}&{trackers_str}"

        # O idioma geral do filme não identifica as faixas de cada arquivo.
        audio = torrent_info.get("audio_languages") or torrent_info.get("audio_language")
        values = audio[:10] if isinstance(audio, list) else [audio]
        languages = list(dict.fromkeys(code for v in values if (code := language_code(v))))
        tags = release_tags(" ".join(
            str(torrent_info.get(k) or "")[:64]
            for k in ("type", "video_codec", "audio_codec", "audio_channels", "hdr")
        ))
        if torrent_info.get("type") == "web" and not any(t.startswith("WEB") for t in tags):
            tags.insert(0, "WEB")
        if torrent_info.get("hdr") is True and "HDR" not in tags:
            tags.append("HDR")
        if str(torrent_info.get("bit_depth")) in ("10", "12"):
            tags.append(f"{torrent_info['bit_depth']} bits")
        return TorrentResult(
            title=f"{titulo} [{torrent_info.get('quality', 'Desconhecida')}]",
            info_hash=info_hash,
            magnet=magnet,
            quality=torrent_info.get("quality", "Desconhecida"),
            movie_language=language_code(movie_language),
            audio_languages=languages,
            dual_audio=len(languages) == 2,
            dubbed=torrent_info.get("dubbed") is True and bool(languages),
            media_tags=tags,
            source=self.name,
            size=torrent_info.get("size"),
            seeders=torrent_info.get("seeds"),
        )
