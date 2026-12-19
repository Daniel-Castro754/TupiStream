import asyncio
import logging
import re
from urllib.parse import quote

from app.audio import release_audio
from app.media_tags import release_quality, release_tags
from app.models.config import settings
from app.models.torrent import TorrentResult
from app.scrapers.base import BaseScraper
from app.scrapers.bencode import parse_torrent
from app.scrapers.relevance import normalize_release_title

logger = logging.getLogger(__name__)

_VIDEO_EXTENSIONS = (b".mp4", b".mkv", b".webm", b".avi", b".mov", b".m4v", b".ogv", b".mpeg", b".mpg")
_EXTRA = re.compile(rb"(?:^|[^a-z0-9])(?:documentary|trailer|sample|making[._ -]?of|teaser)(?:[^a-z0-9]|$)")


def _main_video(info: dict) -> tuple[int | None, int] | None:
    """Recusa pacotes cujo maior arquivo seria um extra ou arquivo não reproduzível."""
    if not isinstance(info, dict):
        return None
    files = info.get(b"files")
    if files is None:
        idx, name, length = None, info.get(b"name"), info.get(b"length")
    else:
        if not isinstance(files, list) or not files:
            return None
        if any(not isinstance(f, dict) or not isinstance(f.get(b"length"), int) for f in files):
            return None
        idx = max(range(len(files)), key=lambda i: files[i][b"length"])
        path = files[idx].get(b"path")
        if not isinstance(path, list) or not path:
            return None
        name, length = path[-1], files[idx][b"length"]
    if not isinstance(name, bytes) or not isinstance(length, int) or length <= 0:
        return None
    if not name.lower().endswith(_VIDEO_EXTENSIONS) or _EXTRA.search(name.lower()):
        return None
    return idx, length


class ArchiveOrgScraper(BaseScraper):
    """
    Busca filmes de domínio público / licença aberta no Internet Archive.

    Diferente das outras fontes, essa não depende de scraping de HTML nem
    de contornar proteção anti-bot: é a API pública e documentada do
    archive.org, e os torrents retornados são os próprios .torrent que o
    Internet Archive hospeda e semeia para cada item do acervo — não é
    conteúdo de tracker de pirataria.

    Cobertura real: o acervo do IA é forte em filmes de domínio público
    (pré-1929 nos EUA, clássicos, Prelinger Archive) e material com
    licença Creative Commons — não em lançamentos mainstream recentes.
    Por isso essa fonte deve ser vista como um complemento de catálogo,
    não substituto das demais.
    """

    SUPPORTED_TYPES = ("movie",)
    name = "Internet Archive"
    base_url = "https://archive.org"
    stability = "estável"

    def _host_permitido(self, host: str) -> bool:
        """
        Aceita apenas archive.org e subdomínios reais de archive.org.

        O ponto antes do sufixo é essencial: `archive.org.evil.com` e
        `evilarchive.org` não passam. A exceção fica limitada a esta fonte.
        """
        return host == "archive.org" or host.endswith(".archive.org")

    # Quantos itens candidatos avaliar por busca (cada um custa um download
    # extra do .torrent). Processados em paralelo (limitado por semáforo),
    # então aumentar isso não multiplica o tempo de resposta.
    MAX_CANDIDATES = 8
    MAX_CONCURRENT_TORRENT_FETCHES = 4
    SEARCH_SECONDS = 7.0

    async def search(
        self,
        query: str,
        imdb_id: str,
        type: str,
        season: int | None = None,
        episode: int | None = None,
    ) -> list[TorrentResult]:
        """Busca itens de mídia no Internet Archive. Só cobre filmes por ora —
        pacotes de série do IA não têm uma forma confiável de isolar por
        episódio sem inspecionar os arquivos internos do torrent."""
        resultados: list[TorrentResult] = []
        if type != "movie":
            return resultados
        loop = asyncio.get_running_loop()
        deadline = loop.time() + min(self.SEARCH_SECONDS, settings.SCRAPER_TIMEOUT_SECONDS)

        # O Archive não é uma fonte adequada para lançamentos comerciais.
        # Restringimos a busca a obras antigas ou explicitamente licenciadas,
        # em vez de devolver qualquer upload cujo título contenha a consulta.
        # O índice inclui o esquema da URL. O prefixo sem http(s) não
        # encontra as licenças CC. As barras têm de ser escapadas no Lucene.
        escaped_title = query.replace("\\", "\\\\").replace('"', '\\"')
        search_query = (
            f'title:("{escaped_title}") AND mediatype:(movies) AND '
            'format:"Archive BitTorrent" AND '
            r'(year:[* TO 1930] OR licenseurl:(http\:\/\/creativecommons.org\/* '
            r'OR https\:\/\/creativecommons.org\/*))'
        )
        search_url = (
            f"{self.base_url}/advancedsearch.php"
            f"?q={quote(search_query, safe='')}"
            "&fl[]=identifier&fl[]=title&fl[]=year&fl[]=licenseurl"
            "&sort[]=downloads%20desc"
            f"&rows={self.MAX_CANDIDATES}&page=1&output=json"
        )
        response = await self._get(search_url)
        if not response:
            return resultados

        try:
            data = response.json()
        except ValueError:
            self.last_error = "Resposta JSON inválida do Internet Archive"
            logger.warning(f"[{self.name}] {self.last_error}")
            return resultados

        # A API também sinaliza erros de consulta com status HTTP 200.
        payload = data.get("response") if isinstance(data, dict) and not data.get("error") else None
        docs = payload.get("docs") if isinstance(payload, dict) else None
        if not isinstance(docs, list):
            self.last_error = "Consulta ao Internet Archive sem lista de documentos"
            logger.warning(f"[{self.name}] {self.last_error}")
            return resultados
        candidatos: list[tuple[str, str]] = []
        rejeitados = 0
        for doc in docs[: self.MAX_CANDIDATES]:
            identifier = doc.get("identifier")
            titulo = str(doc.get("title") or identifier or "").strip()
            if not identifier or not titulo:
                continue
            # Na API do Archive, uma consulta curta como "Matrix" também
            # retorna dezenas de obras apenas relacionadas à palavra. Aqui
            # exigimos o título normalizado exato; tags de release continuam
            # sendo removidas pelo normalizador compartilhado.
            if normalize_release_title(query) != normalize_release_title(titulo):
                rejeitados += 1
                continue
            candidatos.append((identifier, titulo))

        # Baixa e decodifica os .torrent em paralelo (limitado por semáforo)
        # em vez de sequencial — mais candidatos sem multiplicar a latência.
        semaforo = asyncio.Semaphore(self.MAX_CONCURRENT_TORRENT_FETCHES)

        async def _extrair_com_limite(identifier: str, titulo: str) -> TorrentResult | None:
            async with semaforo:
                try:
                    return await self._extrair_torrent(identifier, titulo)
                except Exception as e:
                    logger.error(f"[{self.name}] Erro ao processar {identifier}: {e}")
                    return None

        if not candidatos:
            return []

        # Não perder os resultados prontos se um CDN demorar. Cancelamento
        # externo continua propagado e nenhum download fica em segundo plano.
        tasks = [asyncio.create_task(_extrair_com_limite(i, t)) for i, t in candidatos]
        try:
            done, pending = await asyncio.wait(tasks, timeout=max(0.0, deadline - loop.time()))
            resultados = [t for task in tasks if task in done and (t := task.result()) is not None]
        finally:
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        if pending and not resultados:
            self.last_error = "Prazo esgotado ao obter metadados dos torrents"

        logger.info(
            f"[{self.name}] Encontrados {len(resultados)} itens para '{query}' "
            f"({rejeitados} descartados por relevância)"
        )
        return resultados

    async def _extrair_torrent(self, identifier: str, titulo: str) -> TorrentResult | None:
        """Baixa o .torrent oficial do item (hospedado e semeado pelo IA) e
        monta o magnet a partir do info_hash real do arquivo."""
        safe_identifier = quote(str(identifier), safe="")
        torrent_url = (
            f"{self.base_url}/download/{safe_identifier}/"
            f"{safe_identifier}_archive.torrent"
        )
        torrent_bytes = await self._get_bytes_limited(
            torrent_url, settings.MAX_TORRENT_BYTES
        )
        if torrent_bytes is None:
            return None

        try:
            top, info_hash = parse_torrent(torrent_bytes)
        except Exception as e:
            logger.warning(f"[{self.name}] Falha ao decodificar torrent de '{identifier}': {e}")
            return None

        if not info_hash:
            return None

        principal = _main_video(top.get(b"info"))
        if principal is None:
            return None
        file_idx, length = principal
        info = top[b"info"]
        name = info[b"name"] if file_idx is None else info[b"files"][file_idx][b"path"][-1]
        filename = name.decode("utf-8", "replace")
        languages, dual, dubbed = release_audio(filename)
        trackers = self._extrair_trackers(top)
        magnet = self._montar_magnet(info_hash, titulo, trackers)

        return TorrentResult(
            title=f"{titulo} [Internet Archive]",
            info_hash=info_hash,
            magnet=magnet,
            quality=release_quality(filename) or release_quality(titulo) or "Desconhecida",
            audio_languages=languages,
            dual_audio=dual,
            dubbed=dubbed,
            media_tags=release_tags(filename),
            source=self.name,
            file_idx=file_idx,
            size=f"{length / (1024 ** 2):.1f} MiB",
            seeders=None,
        )

    def _extrair_trackers(self, top: dict) -> list[str]:
        """Reaproveita os trackers já embutidos no .torrent do IA, além do DHT."""
        trackers: list[str] = []

        announce = top.get(b"announce")
        if isinstance(announce, bytes):
            trackers.append(announce.decode("utf-8", "ignore"))

        for grupo in top.get(b"announce-list") or []:
            if not isinstance(grupo, list):
                continue
            for item in grupo:
                if isinstance(item, bytes):
                    url = item.decode("utf-8", "ignore")
                    if url and url not in trackers:
                        trackers.append(url)

        return trackers

    def _montar_magnet(self, info_hash: str, titulo: str, trackers: list[str]) -> str:
        partes = [f"magnet:?xt=urn:btih:{info_hash}", f"dn={quote(titulo)}"]
        for tracker in trackers:
            partes.append(f"tr={quote(tracker, safe=':/')}")
        return "&".join(partes)
