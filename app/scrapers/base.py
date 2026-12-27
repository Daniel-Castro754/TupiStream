import asyncio
import contextvars
import ipaddress
import logging
import time
from abc import ABC, abstractmethod
from contextlib import asynccontextmanager
from email.utils import parsedate_to_datetime
from urllib.parse import urljoin, urlparse
from urllib.robotparser import RobotFileParser

import httpx

from app.models.config import settings
from app.models.torrent import TorrentResult

logger = logging.getLogger(__name__)

# Compartilha o conjunto de CAs verificado pelo HTTPX. Cada origem mantém seu
# próprio cliente, seus cookies e seu pool de conexões.
SCRAPER_TLS = httpx.create_ssl_context()

# ContextVar para request_id — seguro sob concorrência async.
# Cada asyncio.Task herda uma cópia do contexto do pai. O request_id também
# permite que a instância compartilhada do scraper mantenha o erro separado
# por requisição, sem uma busca sobrescrever a telemetria de outra.
_current_req_id: contextvars.ContextVar[str] = contextvars.ContextVar(
    "_current_req_id", default=""
)

# Retry só para falhas TRANSITÓRIAS (timeout, conexão, 5xx) — nunca para
# 403/429/404, que são estados estáveis (bloqueio ou recurso inexistente)
# onde tentar de novo não muda o resultado, só desperdiça budget.
DEFAULT_RETRIES = 1
RETRY_BACKOFF_SECONDS = 0.4
MAX_TRACKED_REQUEST_ERRORS = 256
MAX_REDIRECTS = 5
_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
ROBOTS_TTL_SECONDS = 3600
ROBOTS_MAX_BYTES = 64 * 1024
ROBOTS_MAX_ORIGINS = 64
BYTE_CACHE_MAX_ENTRIES = 32

# Headers realistas para evitar bloqueio
DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/120.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "pt-BR,pt;q=0.9,en-US;q=0.8,en;q=0.7",
}


def set_req_id(req_id: str) -> contextvars.Token[str]:
    """Define o request_id no contexto atual. Retorna token para reset."""
    return _current_req_id.set(req_id)


def get_req_id() -> str:
    """Retorna o request_id do contexto atual."""
    return _current_req_id.get()


class ResponseTooLargeError(ValueError):
    """Resposta externa ultrapassou o limite de bytes descomprimidos."""


class BaseScraper(ABC):
    """Classe base para todos os scrapers de torrent"""

    name: str = ""
    base_url: str = ""

    # Classificação operacional — usada para documentação e triagem.
    stability: str = "estável"

    # True se o resultado da busca muda com o texto de `query` (a maioria
    # dos scrapers busca por título). Scrapers que ignoram `query` e usam
    # só imdb_id/season/episode (ex: consomem outra API por ID) devem
    # marcar False — rodar de novo com um título diferente não muda o
    # resultado, então o agregador pode pular esse re-run com segurança.
    USES_TEXT_QUERY: bool = True
    SUPPORTED_TYPES = ("movie", "series")
    rate_limited_until: float = 0.0

    # Polidez com o host. O intervalo mínimo entre requisições à mesma origem
    # vale para todos os scrapers (settings.SCRAPER_HOST_MIN_INTERVAL_SECONDS
    # ou HOST_MIN_INTERVAL_SECONDS da subclasse, o maior dos dois). Já o
    # robots.txt é opt-in por subclasse: buscá-lo gasta uma requisição extra
    # por origem e os scrapers antigos foram testados sem essa etapa.
    HOST_MIN_INTERVAL_SECONDS: float = 0.0
    RESPECT_ROBOTS: bool = False

    def __init__(self) -> None:
        self._default_last_error: str | None = None
        self._last_errors_by_req_id: dict[str, str | None] = {}
        self._host_locks: dict[str, asyncio.Lock] = {}
        self._host_next_at: dict[str, float] = {}
        self._host_gate = asyncio.Lock()
        self._robots: dict[str, tuple[float, RobotFileParser | None]] = {}
        self._byte_cache: dict[str, tuple[float, bytes, dict[str, str]]] = {}
        self.client = httpx.AsyncClient(
            headers=DEFAULT_HEADERS,
            verify=SCRAPER_TLS,
            # Redirect automático faz a requisição ao destino ANTES de termos
            # chance de validá-lo. Cada Location é seguido manualmente.
            follow_redirects=False,
            timeout=settings.SCRAPER_TIMEOUT_SECONDS,
        )

    @property
    def last_error(self) -> str | None:
        """Erro da requisição atual, isolado pelo req_id quando disponível."""
        req_id = get_req_id()
        if req_id:
            return self._last_errors_by_req_id.get(req_id)
        return self._default_last_error

    @last_error.setter
    def last_error(self, value: str | None) -> None:
        req_id = get_req_id()
        if not req_id:
            self._default_last_error = value
            return

        self._last_errors_by_req_id[req_id] = value
        # Evita crescimento indefinido numa instância global de longa duração.
        while len(self._last_errors_by_req_id) > MAX_TRACKED_REQUEST_ERRORS:
            oldest_req_id = next(iter(self._last_errors_by_req_id))
            self._last_errors_by_req_id.pop(oldest_req_id, None)

    def _rate_limited(self, response: httpx.Response | None = None) -> bool:
        """O limite da origem vale também para chamadas concorrentes e outros títulos."""
        if response is not None and response.status_code == 429:
            header = response.headers.get("Retry-After")
            delay = 300.0
            if isinstance(header, str):
                try:
                    delay = float(int(header)) if header.isdecimal() else (
                        parsedate_to_datetime(header).timestamp() - time.time()
                    )
                except (ValueError, TypeError, OverflowError, OSError):
                    pass
            delay = min(7 * 86400, max(1, delay))
            self.rate_limited_until = max(self.rate_limited_until, time.monotonic() + delay)
        if self.rate_limited_until > time.monotonic():
            self.last_error = "HTTP 429: limite de requisições"
            return True
        return False

    def _host_interval(self) -> float:
        return max(self.HOST_MIN_INTERVAL_SECONDS, settings.SCRAPER_HOST_MIN_INTERVAL_SECONDS)

    @asynccontextmanager
    async def _host_turn(self, url: str):
        """Serializa e espaça requisições à mesma origem.

        Segura o lock do host durante a requisição e garante o intervalo
        mínimo antes da próxima. Dois pedidos simultâneos ao mesmo site saem
        um de cada vez, o que reduz bloqueio por excesso de requisições.
        """
        interval = self._host_interval()
        host = (urlparse(url).hostname or "").lower()
        if interval <= 0 or not host:
            yield
            return
        async with self._host_gate:
            lock = self._host_locks.get(host)
            if lock is None:
                lock = asyncio.Lock()
                self._host_locks[host] = lock
        async with lock:
            wait = self._host_next_at.get(host, 0.0) - time.monotonic()
            if wait > 0:
                await asyncio.sleep(wait)
            self._host_next_at[host] = time.monotonic() + interval
            yield

    async def _robots_for(self, origin: str) -> RobotFileParser | None:
        """robots.txt da origem com cache de 1h; None quando não há regra legível."""
        agora = time.monotonic()
        cached = self._robots.get(origin)
        if cached and cached[0] > agora:
            return cached[1]
        parser: RobotFileParser | None = None
        try:
            robots_url = f"{origin}/robots.txt"
            async with self._host_turn(robots_url):
                response = await self.client.get(robots_url, follow_redirects=False)
            if response.status_code == 200:
                texto = response.text[:ROBOTS_MAX_BYTES]
                parser = RobotFileParser()
                parser.parse(texto.splitlines())
        except Exception:
            # Sem robots.txt legível (rede, 4xx/5xx, challenge), libera: a
            # ausência de regra não pode derrubar a fonte.
            parser = None
        if len(self._robots) >= ROBOTS_MAX_ORIGINS:
            self._robots.clear()
        self._robots[origin] = (agora + ROBOTS_TTL_SECONDS, parser)
        return parser

    async def _robots_allows(self, url: str) -> bool:
        if not self.RESPECT_ROBOTS:
            return True
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            return True
        parser = await self._robots_for(f"{parsed.scheme}://{parsed.netloc}")
        if parser is None:
            return True
        try:
            return parser.can_fetch(DEFAULT_HEADERS["User-Agent"], url)
        except Exception:
            return True

    def _log_prefix(self) -> str:
        """Prefixo de log com req_id do contexto atual."""
        req_id = get_req_id()
        if req_id:
            return f"[{req_id}] [{self.name}]"
        return f"[{self.name}]"

    def _hosts_permitidos(self) -> frozenset[str]:
        """
        Hosts que este scraper pode acessar: o base_url e os mirrors.

        Derivado da configuracao que ja existe, entao nenhum scraper precisa
        declarar nada novo. Se o conjunto sair vazio — caso de duble de teste
        sem base_url —, a validacao nao restringe nada: fechar aqui quebraria
        testes sem ganho de seguranca real, porque duble nao faz rede.
        """
        urls = [self.base_url, *getattr(self, "_fallback_urls", [])]
        hosts = {
            (urlparse(u).hostname or "").lower().rstrip(".")
            for u in urls
            if u
        }
        return frozenset(h for h in hosts if h)

    def _host_permitido(self, host: str) -> bool:
        """Política de host desta fonte. Subclasses podem estreitar ou ampliar."""
        return host in self._hosts_permitidos()

    def _url_permitida(self, url: str) -> bool:
        """
        True quando a URL aponta para um host declarado pelo scraper.

        Substitui a checagem `dominio in href`, que comparava SUBSTRING e por
        isso aceitava qualquer destino que contivesse o dominio em qualquer
        posicao:

            https://evil.example/?next=apachetorrent.com     -> aceito
            https://apachetorrent.com@169.254.169.254/       -> aceito
            https://apachetorrent.com.evil.example/x         -> aceito

        Os tres apontam para fora. O terceiro e o classico: um subdominio
        controlado pelo atacante que termina com o dominio esperado. O
        segundo usa userinfo para disfarcar o host real — e 169.254.169.254
        e o endpoint de metadados de nuvem.

        A comparacao passa a ser de HOSTNAME exato, com esquema e porta
        restritos e credenciais embutidas recusadas.
        """
        permitidos = self._hosts_permitidos()
        if not permitidos:
            return True

        try:
            partes = urlparse(url)
        except ValueError:
            return False

        if partes.scheme not in ("http", "https"):
            return False
        if partes.username or partes.password:
            return False
        try:
            porta = partes.port
        except ValueError:
            return False
        if porta not in (None, 80, 443):
            return False

        host = (partes.hostname or "").lower().rstrip(".")
        return self._host_permitido(host)

    def _resolver_link(self, href: str, url_da_pagina: str) -> str | None:
        """
        Transforma um href da pagina em URL absoluta validada, ou None.

        `urljoin` resolve link relativo contra a pagina de origem, que e o
        comportamento correto de um navegador. A validacao vem depois: href
        vem de HTML de terceiro e nao e evidencia de destino seguro.
        """
        if not href:
            return None
        try:
            absoluta = urljoin(url_da_pagina, href.strip())
        except ValueError:
            return None
        if not self._url_permitida(absoluta):
            logger.warning(
                f"{self._log_prefix()} link recusado por host nao permitido: {absoluta[:120]}"
            )
            return None
        return absoluta

    @staticmethod
    def _origin(url: str) -> str:
        parsed = urlparse(url)
        return f"{parsed.scheme}://{parsed.netloc}" if parsed.scheme and parsed.netloc else ""

    def _prioritize_fallback_urls(self, urls: list[str]) -> list[str]:
        """Coloca primeiro o último domínio funcional, preservando a ordem restante."""
        preferred_origin = self._origin(self.base_url)
        if not preferred_origin:
            return list(urls)

        preferred = [url for url in urls if self._origin(url) == preferred_origin]
        others = [url for url in urls if self._origin(url) != preferred_origin]
        return preferred + others

    @staticmethod
    def _literal_ip_is_global(host: str) -> bool:
        """
        Rejeita IP literal privado/loopback/link-local/reservado.

        Nomes declarados continuam permitidos sem resolução extra; DNS
        rebinding exige egress firewall para proteção conclusiva.
        """
        try:
            address = ipaddress.ip_address(host)
        except ValueError:
            return True
        return address.is_global

    async def _request_with_redirects(self, url: str) -> httpx.Response | None:
        """Segue redirects somente após validar cada Location."""
        current = url
        for hop in range(MAX_REDIRECTS + 1):
            if not self._url_permitida(current):
                self.last_error = "URL/host nao permitido"
                logger.warning(
                    f"{self._log_prefix()} URL recusada antes da rede: {current[:120]}"
                )
                return None

            host = (urlparse(current).hostname or "").lower().rstrip(".")
            if not self._literal_ip_is_global(host):
                self.last_error = "IP privado/nao global recusado"
                logger.warning(
                    f"{self._log_prefix()} IP nao global recusado antes da rede: {host}"
                )
                return None

            async with self._host_turn(current):
                response = await self.client.get(current, follow_redirects=False)
            status = response.status_code
            if status not in _REDIRECT_STATUSES:
                return response

            if hop >= MAX_REDIRECTS:
                self.last_error = f"mais de {MAX_REDIRECTS} redirects"
                logger.warning(f"{self._log_prefix()} cadeia de redirects excedida")
                return None

            location = response.headers.get("location")
            if not isinstance(location, str) or not location.strip():
                self.last_error = "redirect sem Location valido"
                return None

            try:
                next_url = urljoin(str(response.url or current), location.strip())
            except ValueError:
                self.last_error = "Location invalido"
                return None

            if urlparse(current).scheme == "https" and urlparse(next_url).scheme != "https":
                self.last_error = "redirect rebaixou HTTPS para HTTP"
                logger.warning(
                    f"{self._log_prefix()} downgrade HTTPS recusado: {next_url[:120]}"
                )
                return None

            if not self._url_permitida(next_url):
                self.last_error = "redirect para host nao permitido"
                logger.warning(
                    f"{self._log_prefix()} redirect recusado antes da rede: {next_url[:120]}"
                )
                return None

            next_host = (urlparse(next_url).hostname or "").lower().rstrip(".")
            if not self._literal_ip_is_global(next_host):
                self.last_error = "redirect para IP privado/nao global"
                logger.warning(
                    f"{self._log_prefix()} redirect para IP nao global recusado: {next_host}"
                )
                return None
            current = next_url

        return None

    async def _get(self, url: str, *, retries: int = DEFAULT_RETRIES) -> httpx.Response | None:
        """
        Faz GET com retry em falhas transitórias, métricas de tempo e
        classificação de falha.

        Retry só acontece para timeout, erro de transporte e HTTP 5xx — falhas
        que podem se resolver sozinhas numa tentativa seguinte. 403/429
        continuam retornando na hora: são bloqueio/limite conhecidos, não
        adianta tentar de novo no mesmo request.
        """
        prefix = self._log_prefix()
        self.last_error = None
        if not await self._robots_allows(url):
            self.last_error = "robots.txt não permite a consulta"
            logger.info(f"{prefix} robots.txt recusou: {url[:120]}")
            return None
        if self._rate_limited():
            return None
        tentativas_totais = retries + 1

        for tentativa in range(1, tentativas_totais + 1):
            t0 = time.monotonic()
            try:
                response = await self._request_with_redirects(url)
                if response is None:
                    return None
                elapsed = (time.monotonic() - t0) * 1000
                status = response.status_code

                if status == 403:
                    self.last_error = "HTTP 403: provável bloqueio anti-bot/Cloudflare"
                    logger.warning(
                        f"{prefix} HTTP 403 Forbidden ({elapsed:.0f}ms) "
                        f"— provável bloqueio anti-bot/Cloudflare"
                    )
                    return None
                if status == 429:
                    self._rate_limited(response)
                    logger.warning(f"{prefix} HTTP 429 Rate Limited ({elapsed:.0f}ms)")
                    return None

                if status >= 500:
                    self.last_error = f"HTTP {status}: erro no servidor"
                    if tentativa < tentativas_totais:
                        logger.warning(
                            f"{prefix} HTTP {status} ({elapsed:.0f}ms) — "
                            f"tentativa {tentativa}/{tentativas_totais}, retry..."
                        )
                        await asyncio.sleep(RETRY_BACKOFF_SECONDS * tentativa)
                        continue
                    logger.warning(
                        f"{prefix} HTTP {status} ({elapsed:.0f}ms) — esgotou tentativas"
                    )
                    return None

                response.raise_for_status()
                logger.debug(f"{prefix} GET {status} ({elapsed:.0f}ms)")
                return response

            except httpx.TimeoutException:
                elapsed = (time.monotonic() - t0) * 1000
                self.last_error = f"timeout após {elapsed:.0f}ms"
                if tentativa < tentativas_totais:
                    logger.warning(
                        f"{prefix} TIMEOUT após {elapsed:.0f}ms — "
                        f"tentativa {tentativa}/{tentativas_totais}, retry..."
                    )
                    await asyncio.sleep(RETRY_BACKOFF_SECONDS * tentativa)
                    continue
                logger.warning(
                    f"{prefix} TIMEOUT após {elapsed:.0f}ms "
                    f"(limite: {settings.SCRAPER_TIMEOUT_SECONDS}s) — esgotou tentativas"
                )
                return None

            except httpx.TransportError as e:
                elapsed = (time.monotonic() - t0) * 1000
                self.last_error = str(e)
                if tentativa < tentativas_totais:
                    logger.warning(
                        f"{prefix} Erro de transporte ({elapsed:.0f}ms) — "
                        f"tentativa {tentativa}/{tentativas_totais}, retry..."
                    )
                    await asyncio.sleep(RETRY_BACKOFF_SECONDS * tentativa)
                    continue
                logger.error(
                    f"{prefix} Erro de transporte após {elapsed:.0f}ms: "
                    f"{e} — esgotou tentativas"
                )
                return None

            except Exception as e:
                # Falhas não classificadas como transitórias (ex: JSON
                # inválido, HTTPStatusError de um 4xx que não seja
                # 403/429) — não adianta tentar de novo no mesmo request.
                elapsed = (time.monotonic() - t0) * 1000
                self.last_error = str(e)
                logger.error(f"{prefix} ERRO ({elapsed:.0f}ms): {e}")
                return None

        return None

    def _pode_adotar_origem(self, url_pedida: str, url_final: str) -> bool:
        """
        A origem final pode virar o novo `base_url` deste scraper?

        Isto importa mais do que parece: o scraper e um SINGLETON criado no
        startup. Adotar uma origem nao contamina uma requisicao — contamina
        o scraper pelo resto da vida do processo, e `_prioritize_fallback_urls`
        passa a PREFERIR essa origem em todas as buscas seguintes.

        Adotar e seguro em dois casos:
          - nao houve troca de host, ou seja, a origem veio da propria lista
            de mirrors, que e codigo e nao HTML de terceiro;
          - o host final esta declarado nos mirrors.

        Um redirect que CRUZA para host nao declarado continua sendo seguido
        e usado nesta requisicao — a adaptacao a mirror que mudou de dominio
        e deliberada e nao vai embora. O que ele deixa de fazer e virar
        estado permanente do processo.
        """
        host_pedido = (urlparse(url_pedida).hostname or "").lower().rstrip(".")
        host_final = (urlparse(url_final).hostname or "").lower().rstrip(".")
        if host_pedido and host_pedido == host_final:
            return True
        return self._url_permitida(url_final)

    async def _get_bytes_limited(
        self, url: str, max_bytes: int, *, cache_ttl: float = 0.0
    ) -> bytes | None:
        """
        Baixa bytes em streaming e aborta antes de materializar corpo enorme.

        Redirects são seguidos manualmente, com a mesma política SSRF de
        `_get`. Isso é necessário para o Internet Archive: `archive.org`
        entrega o `.torrent` por um CDN como `dn710105.ca.archive.org`.

        Com `cache_ttl > 0` guarda corpo e validadores (ETag/Last-Modified) em
        memória: dentro do TTL não há rede; depois, a próxima busca é
        condicional (If-None-Match/If-Modified-Since) e um 304 reaproveita o
        corpo guardado. Indicado para manifestos e listas que mudam pouco.
        """
        prefix = self._log_prefix()
        self.last_error = None
        if not await self._robots_allows(url):
            self.last_error = "robots.txt não permite a consulta"
            return None
        if self._rate_limited():
            return None
        cacheado = self._byte_cache.get(url) if cache_ttl > 0 else None
        if cacheado is not None and cacheado[0] > time.monotonic():
            return cacheado[1]
        condicionais: dict[str, str] = {}
        if cacheado is not None:
            if cacheado[2].get("etag"):
                condicionais["If-None-Match"] = cacheado[2]["etag"]
            if cacheado[2].get("last-modified"):
                condicionais["If-Modified-Since"] = cacheado[2]["last-modified"]

        current = url
        try:
            for hop in range(MAX_REDIRECTS + 1):
                if not self._url_permitida(current):
                    self.last_error = "URL/host nao permitido"
                    logger.warning(f"{prefix} download recusado antes da rede: {current[:120]}")
                    return None

                host = (urlparse(current).hostname or "").lower().rstrip(".")
                if not self._literal_ip_is_global(host):
                    self.last_error = "IP privado/nao global recusado"
                    return None

                extra = condicionais if hop == 0 and condicionais else None
                async with self._host_turn(current):
                    if extra:
                        requisicao = self.client.stream(
                            "GET", current, follow_redirects=False, headers=extra
                        )
                    else:
                        requisicao = self.client.stream(
                            "GET", current, follow_redirects=False
                        )
                    async with requisicao as response:
                        status = response.status_code
                        if status == 429:
                            self._rate_limited(response)
                            return None
                        if status in _REDIRECT_STATUSES:
                            if hop >= MAX_REDIRECTS:
                                self.last_error = f"mais de {MAX_REDIRECTS} redirects"
                                return None
                            location = response.headers.get("location")
                            if not isinstance(location, str) or not location.strip():
                                self.last_error = "redirect sem Location valido"
                                return None
                            try:
                                next_url = urljoin(
                                    str(getattr(response, "url", None) or current),
                                    location.strip(),
                                )
                            except ValueError:
                                self.last_error = "Location invalido"
                                return None
                            if (
                                urlparse(current).scheme == "https"
                                and urlparse(next_url).scheme != "https"
                            ):
                                self.last_error = "redirect rebaixou HTTPS para HTTP"
                                return None
                            if not self._url_permitida(next_url):
                                self.last_error = "redirect para host nao permitido"
                                return None
                            next_host = (
                                urlparse(next_url).hostname or ""
                            ).lower().rstrip(".")
                            if not self._literal_ip_is_global(next_host):
                                self.last_error = "redirect para IP privado/nao global"
                                return None
                            current = next_url
                            continue

                        if status == 304 and extra and cacheado is not None:
                            self._byte_cache[url] = (
                                time.monotonic() + cache_ttl,
                                cacheado[1],
                                cacheado[2],
                            )
                            return cacheado[1]

                        response.raise_for_status()
                        content_length = response.headers.get("content-length")
                        if content_length:
                            try:
                                declared = int(content_length)
                            except ValueError:
                                declared = 0
                            if declared > max_bytes:
                                raise ResponseTooLargeError(
                                    f"Content-Length {declared} excede limite {max_bytes}"
                                )

                        chunks: list[bytes] = []
                        total = 0
                        async for chunk in response.aiter_bytes():
                            total += len(chunk)
                            if total > max_bytes:
                                raise ResponseTooLargeError(
                                    f"resposta excede limite de {max_bytes} bytes"
                                )
                            chunks.append(chunk)
                        body = b"".join(chunks)
                        if cache_ttl > 0:
                            validadores = {
                                nome: response.headers[nome]
                                for nome in ("etag", "last-modified")
                                if response.headers.get(nome)
                            }
                            if len(self._byte_cache) >= BYTE_CACHE_MAX_ENTRIES:
                                self._byte_cache.clear()
                            self._byte_cache[url] = (
                                time.monotonic() + cache_ttl,
                                body,
                                validadores,
                            )
                        return body
            return None
        except ResponseTooLargeError as exc:
            self.last_error = str(exc)
            logger.warning(f"{prefix} resposta recusada: {exc}")
            return None
        except Exception as exc:
            self.last_error = f"{type(exc).__name__}: {exc}"
            logger.warning(f"{prefix} falha no download limitado: {type(exc).__name__}")
            return None

    async def _get_with_fallback(self, urls: list[str]) -> httpx.Response | None:
        """
        Tenta cada URL em ordem, com retry transitório por mirror.

        O último domínio funcional passa a ser priorizado nas buscas seguintes,
        evitando repetir timeouts conhecidos antes de chegar ao mirror saudável.

        Segurança de redirects:
          Cada Location é seguida manualmente por `_request_with_redirects`.
          Host novo não declarado é recusado antes da segunda requisição.
          Mudança legítima de domínio passa a exigir atualização explícita da
          lista `_fallback_urls`, em troca de não transformar um mirror
          comprometido em proxy para localhost/metadata de nuvem.

          DNS rebinding continua sendo risco residual; bloqueio de egress na
          infraestrutura é a proteção conclusiva para redes privadas.
        """
        prefix = self._log_prefix()
        self.last_error = None

        for url in self._prioritize_fallback_urls(urls):
            response = await self._get(url)
            if response is None:
                logger.debug(f"{prefix} Mirror falhou: {url} ({self.last_error})")
                continue

            parsed = urlparse(str(response.url))
            new_base = f"{parsed.scheme}://{parsed.netloc}"
            if new_base and new_base != self.base_url:
                if self._pode_adotar_origem(url, str(response.url)):
                    logger.info(f"{prefix} URL ativa: {new_base}")
                    self.base_url = new_base
                else:
                    logger.warning(
                        f"{prefix} redirect cruzou para host nao declarado "
                        f"({new_base}) — usado nesta requisicao, nao adotado"
                    )
            self.last_error = None
            return response

        logger.error(f"{prefix} Todas as URLs falharam: {urls}")
        return None

    @abstractmethod
    async def search(
        self,
        query: str,
        imdb_id: str,
        type: str,
        season: int | None = None,
        episode: int | None = None,
    ) -> list[TorrentResult]:
        """Busca torrents — implementar em cada scraper"""
        ...

    async def close(self) -> None:
        """Fecha o cliente HTTP"""
        await self.client.aclose()
