from pydantic import Field
from pydantic_settings import BaseSettings

DEFAULT_BASE_URL = "http://localhost:8000"


class Settings(BaseSettings):
    """Configurações do addon carregadas do .env"""

    # ── Servidor ──
    ENABLE_LOCAL_PANEL: bool = False
    PANEL_TV_PORT: int = 8001
    HOST: str = "0.0.0.0"
    PORT: int = 8000
    # URL pública canônica usada nos links gerados (manifest e play). Mantida
    # no valor padrão, os links derivam do Host/esquema da requisição.
    BASE_URL: str = DEFAULT_BASE_URL
    # IPs/rede do proxy reverso cujos cabeçalhos X-Forwarded-* são confiáveis
    # (mesmo formato do uvicorn: "127.0.0.1", "10.0.0.0/8" ou "*").
    FORWARDED_ALLOW_IPS: str = "127.0.0.1"
    LOG_LEVEL: str = "info"

    # ── Proteção HTTP ──
    # Origens autorizadas a ler respostas no navegador (CORS), separadas por
    # vírgula. O Stremio Web precisa da origem dele; "*" é ignorado.
    CORS_ALLOW_ORIGINS: str = "https://web.stremio.com"
    # Hosts extras aceitos além de loopback, IPs literais e do host de
    # BASE_URL. Aceita curinga de subdomínio ("*.meudominio.com"); "*" desliga
    # a checagem de Host.
    ALLOWED_HOSTS: str = ""
    # Teto de configurações privadas criadas por IP a cada janela. 0 desliga.
    CONFIG_CREATE_LIMIT: int = 30
    CONFIG_CREATE_WINDOW_SECONDS: int = 60

    # ── Cache / Storage ──
    CACHE_TTL: int = 3600
    # TTL curto para "busquei e realmente nao achei nada". Separado do
    # CACHE_TTL porque ausencia de resultado envelhece muito mais rapido
    # que uma lista de torrents encontrada.
    NEGATIVE_CACHE_TTL_SECONDS: int = 300
    CACHE_DB_PATH: str = "data/cache.db"
    # Intervalo da limpeza periodica de entradas expiradas. O TTL e logico:
    # sem isto, uma entrada so era removida quando alguem tentava le-la, ou
    # no shutdown.
    CACHE_CLEANUP_INTERVAL_SECONDS: int = 300
    STORAGE_BACKEND: str = "sqlite"          # "sqlite" | "redis"
    REDIS_URL: str = "redis://localhost:6379"

    # ── Configurações privadas ──
    # Credenciais nunca entram na URL. O servidor guarda um payload Fernet
    # cifrado e expõe apenas um identificador aleatório no manifest.
    CONFIG_TTL_SECONDS: int = 365 * 24 * 3600
    CONFIG_ENCRYPTION_KEY: str = ""
    CONFIG_ENCRYPTION_KEY_FILE: str = "data/config.key"

    # ── Request — budget total ──
    # Tempo máximo que get_streams() pode gastar antes de retornar resultados parciais.
    # O Stremio corta em ~20s — este budget garante resposta antes disso.
    REQUEST_BUDGET_SECONDS: float = 12.0

    # Margem do budget reservada para fechar a resposta: serializar os
    # StreamResult e gravar as play sessions. Antes os scrapers podiam
    # consumir ate o ultimo milissegundo e sobrava zero para isso.
    BUDGET_RESERVE_SECONDS: float = 0.5

    # ── Playback — budget total do /play ──
    # O fluxo Real-Debrid sao ate 7 chamadas sequenciais de 15s cada, mais
    # 1,5s de sleep entre retries: 106,5s no pior caso, sem teto algum. O
    # Stremio corta em ~20s, entao o servidor ficava trabalhando muito tempo
    # depois de o cliente ja ter desistido.
    PLAYBACK_BUDGET_SECONDS: float = 20.0

    # ── Limites de resposta/upstream ──
    # Um request com token cria uma play session por torrent. Sem teto, uma
    # fonte que devolva milhares de itens vira milhares de linhas SQLite e
    # cópias do token. O limite também mantém a UI do Stremio utilizável.
    MAX_STREAMS_PER_REQUEST: int = 30
    # Corta listas externas antes de criar modelos/deduplicar. O agregador
    # aplica o teto final menor depois do ranking.
    MAX_UPSTREAM_STREAMS: int = 100
    # Limite sobre bytes já descomprimidos do arquivo .torrent. O parser aplica
    # o mesmo teto como defesa em profundidade.
    MAX_TORRENT_BYTES: int = 4 * 1024 * 1024

    # ── Concorrência de buscas ──
    # Cada busca abre vários scrapers e páginas de detalhe. O semáforo limita
    # quantos conteúdos DIFERENTES podem fazer esse fan-out ao mesmo tempo.
    MAX_CONCURRENT_SEARCHES: int = 5
    # Se todos os slots estiverem ocupados, falha rápido com 503 em vez de
    # esperar até o timeout do Stremio mantendo mais requests na memória.
    SEARCH_QUEUE_TIMEOUT_SECONDS: float = 0.25
    SEARCH_RETRY_AFTER_SECONDS: int = 2

    # ── Scrapers — timeout por scraper ──
    SCRAPER_TIMEOUT_SECONDS: float = 8.0
    # Intervalo mínimo entre requisições do mesmo scraper à mesma origem
    # (0 desliga). Vale para todos os scrapers e reduz bloqueio por excesso.
    SCRAPER_HOST_MIN_INTERVAL_SECONDS: float = Field(default=0.15, ge=0.0, le=5.0)

    # ── Scrapers — feature flags ──
    # Fontes verificadas / úteis (ativas por padrão)
    ENABLE_APACHE_TORRENT: bool = True
    ENABLE_COMANDO_FILMES: bool = True
    # Conectores novos (opt-in, como os demais pilotos): EZTV por API JSON
    # (séries por IMDb) e The Pirate Bay pelo JSON público do apibay.
    ENABLE_EZTV: bool = False
    ENABLE_TPB: bool = False
    # Torznab/Newznab genérico: até 5 URLs de API (com a chave) separadas por
    # ";". Ex.: Prowlarr/Jackett ou qualquer indexador com Torznab.
    ENABLE_TORZNAB: bool = False
    TORZNAB_URLS: str = ""
    TORZNAB_TIMEOUT_SECONDS: float = Field(default=6.0, ge=1.0, le=15.0)
    # Registro curado de addons Stremio públicos (app/data/public_addons.json).
    # Desligado por padrão: só entram as entradas aprovadas no catálogo.
    ENABLE_PUBLIC_ADDONS: bool = False
    # ── Manifesto declarativo de fontes ──
    # Manifesto remoto assinado (Ed25519): exige URL https e chave pública
    # base64. Sem os dois, só o manifesto empacotado (app/data/sources.json) vale.
    SOURCE_MANIFEST_URL: str = ""
    SOURCE_MANIFEST_PUBLIC_KEY: str = ""
    SOURCE_MANIFEST_INTERVAL_SECONDS: int = Field(default=6 * 3600, ge=300, le=7 * 86400)
    # Aprova automaticamente manifesto remoto válido (sem revisão no painel).
    SOURCE_MANIFEST_AUTO_APPROVE: bool = False

    # ── Cache por fonte e trust score ──
    # Cada scraper guarda o próprio resultado (composto pela seleção de fontes).
    PER_SOURCE_CACHE_ENABLED: bool = True
    SOURCE_CACHE_TTL_SECONDS: int = Field(default=3600, ge=0, le=86400)
    # Depois do TTL "fresco", o resultado vencido é servido na hora e a fonte é
    # revalidada em segundo plano (stale-while-revalidate). 0 desliga o SWR.
    SOURCE_CACHE_STALE_SECONDS: int = Field(default=10800, ge=0, le=7 * 86400)
    # Trust score por fonte: desempate na ordenação, limiar do circuit breaker,
    # pulo de fonte ruim com budget curto e exibição no /health.
    SOURCE_TRUST_ENABLED: bool = True
    # Migração opcional dos presets P2P brasileiros de 1.3.0 e 1.3.1.
    UPGRADE_LEGACY_BR_PRESETS: bool = False
    ENABLE_INDEX_BR: bool = True
    ENABLE_TORRENTSCSV: bool = False
    ENABLE_TORRENTSDB: bool = False
    ENABLE_BETOR: bool = False
    ENABLE_PUBLIC_DRIVE: bool = False
    PUBLIC_DRIVE_PATH: str = "data/public-drive.json"
    BETOR_DB_PATH: str = "data/betor.db"
    RANK_BY_AVAILABILITY: bool = True
    ENABLE_BRAZUCA: bool = True
    ENABLE_YTS: bool = True
    ENABLE_ARCHIVE_ORG: bool = True

    # Fontes de vídeo direto (sem torrent). Disponíveis na tela de
    # configuração, mas só rodam quando o usuário as marca.
    ENABLE_ARCHIVE_VIDEO: bool = True
    ENABLE_COMMONS_VIDEO: bool = True
    # YouTube: só funciona com chave da YouTube Data API v3 e uma lista de
    # canais licenciados (IDs "UC..." separados por vírgula). Sem os dois, a
    # fonte fica indisponível. A chave é do administrador do servidor, nunca
    # do usuário final, e não aparece em URL nem em log.
    ENABLE_YOUTUBE: bool = True
    YOUTUBE_API_KEY: str = ""
    YOUTUBE_CHANNEL_IDS: str = ""
    # "Onde assistir grátis": usa a API de provedores do TMDB (dados JustWatch).
    # Exige o token de acesso de leitura (v4) do TMDB, enviado em cabeçalho; a
    # chave v3 só funcionaria na URL, o que a vazaria em logs.
    ENABLE_TMDB_WATCH: bool = True
    TMDB_ACCESS_TOKEN: str = ""
    TMDB_WATCH_REGION: str = "BR"

    # Minha biblioteca (Google Drive). Desligada por padrão: a etapa de login
    # existe, mas a busca nos arquivos ainda não. O administrador cria o
    # cliente OAuth no Google Cloud; o redirect autorizado é
    # {BASE_URL}/oauth/google/callback.
    ENABLE_GOOGLE_DRIVE: bool = False
    GOOGLE_OAUTH_CLIENT_ID: str = ""
    GOOGLE_OAUTH_CLIENT_SECRET: str = ""
    # Reprodução da biblioteca: o servidor repassa os bytes do Drive ao player.
    DRIVE_MAX_CONCURRENT_STREAMS: int = 6
    DRIVE_PLAY_LINK_TTL_SECONDS: int = 12 * 3600
    # Pastas compartilhadas do Mega (link de leitura, sem login). Decifrar o
    # vídeo usa CPU do servidor, então o limite padrão é menor que o do Drive.
    ENABLE_MEGA: bool = False
    MEGA_MAX_CONCURRENT_STREAMS: int = 4
    # Addons Stremio do próprio usuário (a URL de instalação traz as chaves dele).
    # O servidor busca essa URL, então fica desligado até o administrador ligar.
    ENABLE_USER_ADDONS: bool = False
    USER_ADDON_TIMEOUT_SECONDS: float = 4.0

    # Todas as fontes ficam disponíveis na instalação padrão. As fontes
    # instáveis continuam protegidas pelo circuit breaker do agregador.
    ENABLE_HDR_TORRENT: bool = True
    ENABLE_MICOLEAO: bool = True

    # ── API Keys opcionais ──
    TMDB_API_KEY: str = ""  # opcional — se vazio, usa alternativas gratuitas

    # Fontes instáveis / sujeitas a anti-bot. Ativas para poderem se recuperar
    # quando um domínio/mirror voltar, sem exigir um novo deploy.
    ENABLE_TORRENT_GALAXY: bool = True
    ENABLE_1337X: bool = True
    ENABLE_RUTRACKER: bool = True

    # "ignore": variável desconhecida no .env não derruba o boot. O padrão do
    # pydantic-settings para entradas do arquivo .env é "forbid".
    model_config = {"env_file": ".env", "env_file_encoding": "utf-8", "extra": "ignore"}


# Instância global de configurações
settings = Settings()
