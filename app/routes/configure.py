from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from app.audio import DEFAULT_AUDIO, LANGUAGE_NAMES
from app.models.config import settings
from app.services.google_drive import google_drive_auth
from app.services.stream_aggregator import ALL_REGISTRY, SOURCE_ID_BY_FLAG

router = APIRouter()

SCRAPER_UI_INFO: dict[str, dict[str, str]] = {
    "ENABLE_APACHE_TORRENT": {
        "emoji": "&#x1F525;",
        "description": "Dublado e dual áudio. Depende da disponibilidade do domínio Apache.",
    },
    "ENABLE_COMANDO_FILMES": {
        "emoji": "&#x1F3AC;",
        "description": "Filmes e séries. A disponibilidade do domínio Comando pode variar.",
    },
    "ENABLE_HDR_TORRENT": {
        "emoji": "&#x1F4FA;",
        "description": "Opções em HDR e Dolby Vision quando o domínio está disponível.",
    },
    "ENABLE_INDEX_BR": {
        "emoji": "&#x1F50E;",
        "description": "Índice brasileiro por IMDb. Somente opções com indicação de áudio PT-BR.",
    },
    "ENABLE_TORRENTSCSV": {
        "emoji": "&#x1F50D;",
        "description": "Busca complementar por título e ano ou episódio. Indica a idade da contagem.",
    },
    "ENABLE_TORRENTSDB": {
        "emoji": "&#x1F4C2;",
        "description": "Busca complementar por IMDb com identificação de episódios e seeders estimados.",
    },
    "ENABLE_BETOR": {
        "emoji": "&#x1F1E7;&#x1F1F7;",
        "description": "Índice brasileiro local atualizado em segundo plano a cada seis horas.",
    },
    "ENABLE_MICOLEAO": {
        "emoji": "&#x1F981;",
        "description": "Filmes por ID IMDb. A fonte diferencia Dublado e Dual Áudio.",
    },
    "ENABLE_BRAZUCA": {
        "emoji": "&#x1F310;",
        "description": "Filmes e séries por ID IMDb. A fonte pode limitar consultas temporariamente.",
    },
    "ENABLE_YTS": {
        "emoji": "&#x1F39E;",
        "description": "API JSON oficial do YTS, muito confiavel, mas majoritariamente legendado.",
    },
    "ENABLE_ARCHIVE_ORG": {
        "emoji": "&#x1F4DA;",
        "description": "API publica do Internet Archive. Dominio publico e licenca aberta, sem scraping.",
    },
    "ENABLE_ARCHIVE_VIDEO": {
        "emoji": "&#x1F4FD;",
        "description": "Filmes de domínio público ou licença aberta tocados direto no Stremio, sem torrent. Sem anúncios nem login.",
    },
    "ENABLE_COMMONS_VIDEO": {
        "emoji": "&#x1F30D;",
        "description": "Filmes e curtas livres do Wikimedia Commons, em reprodução direta. Acervo pequeno; complementa o Internet Archive.",
    },
    "ENABLE_YOUTUBE": {
        "emoji": "&#x25B6;",
        "description": "Filmes completos de canais licenciados escolhidos pelo administrador. Abre no YouTube. Exige chave da API no servidor.",
    },
    "ENABLE_TMDB_WATCH": {
        "emoji": "&#x1F4FA;",
        "description": "Mostra onde o título está disponível grátis (ou com anúncios) no Brasil, como Pluto TV e Plex. Abre no navegador. Dados do JustWatch via TMDB; este produto usa a API do TMDB mas não é endossado nem certificado por ele. Exige token do TMDB no servidor.",
    },
    "ENABLE_TORRENT_GALAXY": {
        "emoji": "&#x1F6E1;",
        "description": "Domínio principal sem DNS; mirrors testados responderam 403 anti-bot.",
    },
    "ENABLE_1337X": {
        "emoji": "&#x1F512;",
        "description": "Domínio e mirrors testados responderam 403 anti-bot.",
    },
    "ENABLE_RUTRACKER": {
        "emoji": "&#x1F510;",
        "description": "Busca pública bloqueada por 403; magnets de tópicos podem exigir login.",
    },
    "ENABLE_EZTV": {
        "emoji": "&#x1F4FA;",
        "description": "Séries de TV por ID IMDb pela API JSON do EZTV, com mirrors oficiais.",
    },
    "ENABLE_TPB": {
        "emoji": "&#x1F3F4;&#x200D;&#x2620;&#xFE0F;",
        "description": "The Pirate Bay pela API JSON do apibay; catálogo internacional.",
    },
    "ENABLE_TORZNAB": {
        "emoji": "&#x1F50C;",
        "description": "Torznab/Newznab genérico: endpoints de TORZNAB_URLS (Prowlarr, Jackett ou indexador compatível).",
    },
}

STABILITY_LABELS: dict[str, str] = {
    "estável": "Estável",
    "variável": "Disponibilidade variável",
    "bloqueado_antibot": "Bloqueado por anti-bot",
    "não_confiável_cloud": "Nao confiavel em cloud",
    "dominio_indisponivel": "Dominio indisponivel",
}

SOURCE_TYPE_BY_FLAG = {
    "ENABLE_BRAZUCA": "Addon Stremio / JSON",
    "ENABLE_YTS": "API JSON",
    "ENABLE_ARCHIVE_ORG": "API pública / .torrent",
    "ENABLE_ARCHIVE_VIDEO": "Vídeo direto / domínio público",
    "ENABLE_COMMONS_VIDEO": "Vídeo direto / conteúdo livre",
    "ENABLE_YOUTUBE": "YouTube / canais licenciados",
    "ENABLE_TMDB_WATCH": "Link / onde assistir",
    "ENABLE_APACHE_TORRENT": "WordPress / HTML",
    "ENABLE_COMANDO_FILMES": "WordPress / HTML",
    "ENABLE_HDR_TORRENT": "WordPress / HTML",
    "ENABLE_INDEX_BR": "Torrent Indexer / JSON",
    "ENABLE_TORRENTSCSV": "API JSON",
    "ENABLE_TORRENTSDB": "Addon Stremio / JSON",
    "ENABLE_BETOR": "Catálogo local / SQLite",
    "ENABLE_MICOLEAO": "Addon Stremio / JSON",
    "ENABLE_TORRENT_GALAXY": "HTML",
    "ENABLE_1337X": "HTML",
    "ENABLE_RUTRACKER": "HTML / fórum",
    "ENABLE_EZTV": "API JSON",
    "ENABLE_TPB": "API JSON",
    "ENABLE_TORZNAB": "Torznab / XML",
}

# Fontes instaveis ficam disponiveis para escolha, mas nao consomem recursos
# nem entram na URL instalada ate o usuario marca-las explicitamente.
OPTIONAL_SOURCE_FLAGS = frozenset(
    {
        "ENABLE_TORRENTSCSV",
        "ENABLE_TORRENTSDB",
        "ENABLE_BETOR",
        "ENABLE_HDR_TORRENT",
        "ENABLE_TORRENT_GALAXY",
        "ENABLE_1337X",
        "ENABLE_RUTRACKER",
        # Vídeo direto: opt-in, para não mudar as instalações existentes.
        "ENABLE_ARCHIVE_VIDEO",
        "ENABLE_COMMONS_VIDEO",
        "ENABLE_YOUTUBE",
        "ENABLE_TMDB_WATCH",
        # Conectores novos por API JSON: opt-in.
        "ENABLE_EZTV",
        "ENABLE_TPB",
        # Torznab genérico (endpoints do administrador): opt-in.
        "ENABLE_TORZNAB",
    }
)


def _source_available(flag_name: str, scraper_cls: type) -> bool:
    """Habilitada pelo administrador e, quando exige, com a configuração presente."""
    if not getattr(settings, flag_name, False):
        return False
    is_configured = getattr(scraper_cls, "is_configured", None)
    return bool(is_configured()) if callable(is_configured) else True


def _get_scraper_entries() -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    """Separa scrapers ativos e desativados com base no registry real."""
    enabled_entries: list[dict[str, str]] = []
    disabled_entries: list[dict[str, str]] = []

    for flag_name, scraper_cls in ALL_REGISTRY:
        meta = SCRAPER_UI_INFO.get(flag_name, {})
        stability = getattr(scraper_cls, "stability", "estável")
        entry = {
            "flag": flag_name,
            "id": SOURCE_ID_BY_FLAG[flag_name],
            "name": getattr(scraper_cls, "name", scraper_cls.__name__),
            "emoji": meta.get("emoji", "&#x1F4E6;"),
            "description": meta.get("description", "Sem nota operacional cadastrada."),
            "stability": STABILITY_LABELS.get(stability, stability.replace("_", " ").title()),
            "type": SOURCE_TYPE_BY_FLAG.get(flag_name, "Fonte externa"),
            "enabled": "true" if _source_available(flag_name, scraper_cls) else "false",
            "default_selected": "false" if flag_name in OPTIONAL_SOURCE_FLAGS else "true",
        }
        if entry["enabled"] == "true":
            enabled_entries.append(entry)
        else:
            disabled_entries.append(entry)

    return enabled_entries, disabled_entries


def _render_source_picker(entries: list[dict[str, str]]) -> str:
    """Renderiza seleção do usuário sem confundir seleção com saúde."""
    items = []
    for entry in entries:
        available = entry["enabled"] == "true"
        disabled = "" if available else " disabled"
        checked = " checked" if available and entry["default_selected"] == "true" else ""
        card_class = "" if available else " is-unavailable"
        badge_class = "badge-on" if available else "badge-off"
        badge = "Disponivel" if available else "Indisponivel nesta instancia"
        initial_status = "Ainda nao verificada" if available else "Desabilitada pelo administrador"
        items.append(
            f"""
    <label class="source-item{card_class}" data-source-card="{entry['id']}">
      <input class="source-toggle" type="checkbox" data-source-id="{entry['id']}"{checked}{disabled}>
      <span class="source-emoji">{entry['emoji']}</span>
      <span class="source-info">
        <span class="source-head">
          <span class="source-name">{entry['name']}</span>
          <span class="source-badge {badge_class}">{badge}</span>
        </span>
        <span class="source-desc">{entry['description']}</span>
        <span class="source-meta">{entry['type']} • {entry['stability']} • {entry['flag']}</span>
        <span class="source-state" data-health-id="{entry['id']}">{initial_status}</span>
      </span>
    </label>"""
        )

    return f"""
  <div class="card">
    <p class="sources-title">Fontes que desejo utilizar</p>
    <p class="sources-help">
      A fonte so executa quando esta disponivel no servidor e marcada aqui.
      Sua selecao fica na URL instalada; nao e salva como estado global.
    </p>
    {''.join(items)}
  </div>"""


ADDON_SECTION_HTML = """
    <div class="form-group" id="addon-card">
      <label for="addon-url-0">Meus addons Stremio</label>
      <input type="password" class="addon-url" id="addon-url-0" placeholder="URL de instalacao (https://.../manifest.json)" autocomplete="off" spellcheck="false">
      <input type="password" class="addon-url" id="addon-url-1" placeholder="Outro addon (opcional)" autocomplete="off" spellcheck="false">
      <input type="password" class="addon-url" id="addon-url-2" placeholder="Outro addon (opcional)" autocomplete="off" spellcheck="false">
      <div class="btn-group">
        <button class="btn btn-secondary" id="addon-check" type="button">Verificar addons</button>
      </div>
      <p class="security-note" id="addon-status">Nenhum addon verificado.</p>
      <p class="security-note">
        Para addons que voce ja configurou com a sua chave de debrid ou o seu
        Jackett/Prowlarr (IndexaBR, ProwJack, DebridBR e outros). Cole a URL de instalacao
        ou o link stremio://. Ela contem as suas chaves: fica criptografada, vale so para
        o seu link e nunca aparece na URL instalada. Os streams deles entram no topo da lista.
      </p>
    </div>
"""


MEGA_SECTION_HTML = """
    <div class="form-group" id="mega-card">
      <label for="mega-link-0">Minhas pastas do Mega</label>
      <input type="password" class="mega-link" id="mega-link-0" placeholder="https://mega.nz/folder/..." autocomplete="off" spellcheck="false">
      <input type="password" class="mega-link" id="mega-link-1" placeholder="Outra pasta (opcional)" autocomplete="off" spellcheck="false">
      <input type="password" class="mega-link" id="mega-link-2" placeholder="Outra pasta (opcional)" autocomplete="off" spellcheck="false">
      <div class="btn-group">
        <button class="btn btn-secondary" id="mega-check" type="button">Verificar links</button>
      </div>
      <p class="security-note" id="mega-status">Nenhum link verificado.</p>
      <p class="security-note">
        Use apenas pastas suas, compartilhadas por link de pasta (nao precisa de senha do
        Mega). O link contem a chave de leitura da pasta: ele e guardado criptografado e
        nunca aparece na URL instalada. Os videos que combinam com o titulo aparecem no
        topo e tocam no Stremio; o video passa pelo servidor deste addon.
      </p>
    </div>
"""


DRIVE_SECTION_HTML = """
    <div class="form-group" id="drive-card">
      <label>Minha biblioteca (Google Drive) </label>
      <p class="security-note" id="drive-status">Nao conectado.</p>
      <div class="btn-group">
        <a class="btn btn-secondary" id="drive-connect" href="/oauth/google/start">Conectar Google Drive</a>
        <button class="btn btn-secondary" id="drive-disconnect" type="button" hidden>Desconectar</button>
      </div>
      <p class="security-note">
        Pede acesso somente leitura aos seus arquivos. Guardamos apenas o token de
        renovacao, criptografado; nunca a sua senha. Voce pode desconectar aqui ou em
        myaccount.google.com/permissions. Seus videos do Drive aparecem no topo dos
        resultados quando o nome do arquivo (ou da pasta) bate com o titulo e tocam no
        Stremio. O video passa pelo servidor deste addon, entao depende da banda dele.
      </p>
    </div>
"""


def _build_config_html() -> str:
    """Monta a página de configuração com fontes disponíveis e bloqueadas."""
    enabled_entries, disabled_entries = _get_scraper_entries()
    sections_html = _render_source_picker(enabled_entries + disabled_entries)
    options = "".join(
        f'<option value="{code}"{" selected" if code == DEFAULT_AUDIO else ""}>{name}</option>'
        for code, name in LANGUAGE_NAMES.items()
    )
    return (CONFIG_HTML_TEMPLATE.replace("__SCRAPER_SECTIONS__", sections_html)
            .replace("__AUDIO_OPTIONS__", options)
            .replace("__DRIVE_SECTION__", DRIVE_SECTION_HTML if google_drive_auth.is_configured() else "")
            .replace("__MEGA_SECTION__", MEGA_SECTION_HTML if settings.ENABLE_MEGA else "")
            .replace("__ADDON_SECTION__", ADDON_SECTION_HTML if settings.ENABLE_USER_ADDONS else ""))


@router.get("/configure", response_class=HTMLResponse)
async def configure_page(request: Request):
    from fastapi.responses import FileResponse

    from app.routes.panel import STATIC, local

    if local(request):
        return FileResponse(STATIC / "index.html", headers={
            "Cache-Control":"no-store", "X-Frame-Options":"DENY",
            "Content-Security-Policy": "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'",
        })
    return await classic_page()


@router.get("/configure/classic", response_class=HTMLResponse)
async def classic_page() -> HTMLResponse:
    """Pagina de configuracao do addon."""
    return HTMLResponse(content=_build_config_html())


CONFIG_HTML_TEMPLATE = """\
<!DOCTYPE html>
<html lang="pt-BR">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Tupi Stream para Stremio e Nuvio | Configuração</title>
<style>
  *, *::before, *::after { box-sizing: border-box; margin: 0; padding: 0; }

  body {
    font-family: system-ui, -apple-system, 'Segoe UI', sans-serif;
    background: #0f0f0f;
    color: #e0e0e0;
    min-height: 100vh;
    display: flex;
    justify-content: center;
    padding: 0.9rem 0.6rem;
  }

  .container {
    width: 100%;
    max-width: 500px;
  }

  .header {
    text-align: center;
    margin-bottom: 0.9rem;
  }

  .header h1 {
    font-size: 1.55rem;
    font-weight: 800;
    color: #fff;
    margin-bottom: 0.4rem;
  }

  .header p {
    color: #888;
    font-size: 0.85rem;
  }

  .card {
    background: #1a1a1a;
    border: 1px solid #2a2a2a;
    border-radius: 12px;
    padding: 0.85rem;
    margin-bottom: 0.7rem;
  }

  .form-group { margin-bottom: 0.75rem; }

  .form-group label {
    display: block;
    font-weight: 600;
    font-size: 0.9rem;
    margin-bottom: 0.4rem;
    color: #ccc;
  }

  .form-group select,
  .form-group input[type="text"],
  .form-group input[type="password"] {
    width: 100%;
    padding: 0.65rem 0.8rem;
    background: #111;
    border: 1px solid #333;
    border-radius: 8px;
    color: #fff;
    font-size: 0.88rem;
    outline: none;
    transition: border-color 0.2s;
  }

  .form-group select:focus,
  .form-group input[type="text"]:focus,
  .form-group input[type="password"]:focus {
    border-color: #00b4d8;
  }

  .form-group .hint {
    display: inline-block;
    margin-top: 0.4rem;
    font-size: 0.8rem;
    color: #00b4d8;
    text-decoration: none;
    transition: color 0.2s;
  }

  .form-group .hint:hover { color: #48cae4; }

  .security-note {
    margin-top: 0.65rem;
    font-size: 0.8rem;
    color: #a9a9a9;
    line-height: 1.45;
  }

  .mode-option {
    margin-bottom: 0.75rem;
    padding: 0.7rem;
    background: #111;
    border: 1px solid #303030;
    border-radius: 8px;
  }

  .checkbox-row {
    display: flex;
    align-items: flex-start;
    gap: 0.75rem;
    cursor: pointer;
    color: #e0e0e0;
  }

  .checkbox-row input {
    width: 1.1rem;
    height: 1.1rem;
    margin-top: 0.15rem;
    accent-color: #00b4d8;
  }

  .checkbox-row span {
    display: flex;
    flex-direction: column;
    gap: 0.2rem;
  }

  .checkbox-row small,
  .mode-summary {
    color: #929292;
    font-size: 0.8rem;
    line-height: 1.4;
  }

  .mode-summary {
    margin-top: 0.75rem;
    padding-top: 0.75rem;
    border-top: 1px solid #282828;
  }

  .btn {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    padding: 0.62rem 1rem;
    border: none;
    border-radius: 8px;
    font-size: 0.85rem;
    font-weight: 600;
    cursor: pointer;
    transition: transform 0.15s, opacity 0.2s;
    text-decoration: none;
    color: #fff;
  }

  .btn:hover { transform: translateY(-1px); opacity: 0.9; }
  .btn:active { transform: translateY(0); }

  .btn-primary {
    background: #00b4d8;
    width: 100%;
  }

  .btn-secondary {
    background: #2a2a2a;
    border: 1px solid #3a3a3a;
  }

  .btn-stremio {
    background: #7b5bf5;
  }

  .btn-group {
    display: flex;
    gap: 0.6rem;
    margin-top: 0.75rem;
    flex-wrap: wrap;
  }

  .btn-group .btn { flex: 1; min-width: 140px; }

  .result {
    max-height: 0;
    overflow: hidden;
    opacity: 0;
    transition: max-height 0.4s ease, opacity 0.3s ease, margin 0.3s ease;
    margin-top: 0;
  }

  .result.visible {
    max-height: none;
    opacity: 1;
    margin-top: 1.25rem;
  }

  .result-url {
    width: 100%;
    padding: 0.75rem 1rem;
    background: #111;
    border: 1px solid #333;
    border-radius: 8px;
    color: #00b4d8;
    font-size: 0.85rem;
    font-family: monospace;
    outline: none;
  }

  .result-label {
    font-size: 0.8rem;
    color: #888;
    margin-bottom: 0.4rem;
  }

  .toast {
    position: fixed;
    bottom: 2rem;
    left: 50%;
    transform: translateX(-50%) translateY(20px);
    background: #00b4d8;
    color: #000;
    padding: 0.6rem 1.5rem;
    border-radius: 8px;
    font-size: 0.85rem;
    font-weight: 600;
    opacity: 0;
    transition: opacity 0.3s, transform 0.3s;
    pointer-events: none;
    z-index: 100;
  }

  .toast.show {
    opacity: 1;
    transform: translateX(-50%) translateY(0);
  }

  .sources-title {
    font-weight: 700;
    font-size: 1rem;
    margin-bottom: 0.35rem;
    color: #fff;
  }

  .sources-help {
    color: #929292;
    font-size: 0.82rem;
    line-height: 1.45;
    margin-bottom: 0.75rem;
  }

  .source-item {
    display: flex;
    align-items: flex-start;
    gap: 0.75rem;
    padding: 0.6rem 0;
    border-bottom: 1px solid #222;
    cursor: pointer;
  }

  .source-item.is-unavailable { opacity: 0.55; cursor: not-allowed; }

  .source-toggle {
    width: 1.1rem;
    height: 1.1rem;
    margin-top: 0.2rem;
    accent-color: #00b4d8;
    flex-shrink: 0;
  }

  .source-item:last-child { border-bottom: none; }

  .source-emoji {
    font-size: 1.15rem;
    width: 2rem;
    text-align: center;
    flex-shrink: 0;
  }

  .source-info { flex: 1; display: block; min-width: 0; }

  .source-head {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 0.75rem;
    margin-bottom: 0.2rem;
  }

  .source-name {
    font-weight: 600;
    font-size: 0.9rem;
    color: #e0e0e0;
  }

  .source-desc {
    font-size: 0.78rem;
    color: #b0b0b0;
    line-height: 1.45;
  }

  .source-meta {
    font-size: 0.76rem;
    color: #7e7e7e;
    margin-top: 0.25rem;
  }

  .source-state {
    display: block;
    font-size: 0.76rem;
    color: #63d8ef;
    margin-top: 0.3rem;
  }

  .source-item.is-unavailable .source-state { color: #ffcf7e; }

  .source-badge {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    padding: 0.18rem 0.5rem;
    border-radius: 999px;
    font-size: 0.72rem;
    font-weight: 700;
    white-space: nowrap;
  }

  .badge-on {
    background: rgba(0, 180, 216, 0.14);
    color: #63d8ef;
    border: 1px solid rgba(0, 180, 216, 0.28);
  }

  .badge-off {
    background: rgba(255, 181, 71, 0.12);
    color: #ffcf7e;
    border: 1px solid rgba(255, 181, 71, 0.24);
  }

  .footer {
    text-align: center;
    margin-top: 1.25rem;
    padding-top: 0.75rem;
    border-top: 1px solid #1a1a1a;
  }

  .footer a {
    color: #555;
    font-size: 0.8rem;
    text-decoration: none;
    transition: color 0.2s;
  }

  .footer a:hover { color: #00b4d8; }

  @media (max-width: 480px) {
    .header h1 { font-size: 1.45rem; }
    .btn-group { flex-direction: column; }
    .btn-group .btn { min-width: 100%; }
    .source-head { align-items: flex-start; flex-direction: column; }
  }
</style>
</head>
<body>

<div class="container">
  <div class="header">
    <h1>Tupi Stream &#x1F1E7;&#x1F1F7;</h1>
    <p>Compatível com Stremio e Nuvio</p>
    <p>P2P gratuito com Real-Debrid opcional</p>
  </div>

  <div class="card">
    <div class="form-group">
      <label for="preferred-audio">Idioma de áudio prioritário</label>
      <select id="preferred-audio" aria-describedby="audio-help">__AUDIO_OPTIONS__</select>
      <p class="security-note" id="audio-help">
        Escolha o mesmo idioma do player do Stremio ou do Nuvio. A preferência vale para este link.
        Dublagens e áudios nesse idioma aparecem antes das demais resoluções.
        Para mudar o idioma, gere e instale um novo link.
      </p>
      <details class="security-note">
        <summary>Como ler as tags</summary>
        <p><strong>Dublado PT-BR</strong> indica dublagem. <strong>Dual PT-BR/EN</strong>
        indica dois idiomas. Sem os códigos, a fonte só informou que há duas faixas.
        <strong>Filme EN</strong> é o idioma cadastrado para a obra. A faixa do arquivo pode variar.</p>
        <p>As demais tags mostram resolução, HDR, codec, áudio, número de seeders (👥),
        tamanho e fonte quando disponíveis. “Estim.” indica uma estimativa e “histórico”
        indica dados com mais de 24 horas. Sem número, a fonte não informou a contagem.</p>
      </details>
    </div>
    <div class="form-group">
      <label for="rd-token">Token Real-Debrid</label>
      <input type="password" id="rd-token" placeholder="Insira seu token da API do Real-Debrid" autocomplete="off" spellcheck="false">
      <a href="https://real-debrid.com/apitoken" target="_blank" rel="noopener" class="hint">Onde encontro meu token? &rarr;</a>
      <p class="security-note">
        O token e opcional. Sem token, o addon usa P2P. Com token, o modo padrao
        usa Real-Debrid. O token e enviado uma vez e armazenado criptografado;
        a URL instalada contem apenas um identificador aleatorio.
      </p>
    </div>

__DRIVE_SECTION__
__MEGA_SECTION__
__ADDON_SECTION__
    <div class="mode-option">
      <label class="checkbox-row" for="include-p2p">
        <input type="checkbox" id="include-p2p">
        <span>
          <strong>Tambem mostrar opcoes P2P</strong>
          <small>Com token preenchido, exibe RD e P2P juntos.</small>
        </span>
      </label>
      <p class="mode-summary" id="mode-summary">
        Sem token: o link sera gerado no modo P2P.
      </p>
    </div>

    <button class="btn btn-primary" id="btn-generate" type="button">Gerar link de instalação</button>

    <div class="result" id="result-area">
      <label class="result-label" for="manifest-url">Link de instalação para Stremio e Nuvio</label>
      <input type="text" class="result-url" id="manifest-url" readonly>
      <div class="btn-group">
        <button class="btn btn-secondary" id="btn-copy" type="button">Copiar URL</button>
        <button class="btn btn-stremio" id="btn-stremio" type="button">Instalar no Stremio</button>
        <button class="btn btn-secondary" id="btn-web" type="button">Instalar no Stremio Web</button>
      </div>
      <p class="security-note">
        <strong>Nuvio Desktop (Windows)</strong> · Clique em <strong>Copiar URL</strong>.
        No Nuvio, abra Configurações → Mídia → Conteúdo e descoberta → Addons.
        Cole o link em <strong>URL do addon</strong> e clique em <strong>Instalar addon</strong>.
        Para torrents, ative <strong>Streaming P2P</strong> em Configurações → Mídia → Reprodução.
      </p>
    </div>
  </div>

__SCRAPER_SECTIONS__

  <div class="card">
    <p class="sources-title">Como compartilhar com outras pessoas</p>
    <div class="share-info">
      <p style="color:#b0b0b0;font-size:0.9rem;line-height:1.6;margin-bottom:0.75rem;">
        Cada pessoa pode instalar sem token no modo P2P ou usar o proprio
        token Real-Debrid. Compartilhe apenas esta pagina de configuracao.
      </p>
      <div class="form-group" style="margin-bottom:0.75rem;">
        <label for="share-url">URL desta pagina</label>
        <div style="display:flex;gap:0.5rem;">
          <input type="text" id="share-url" readonly style="flex:1;color:#00b4d8;font-family:monospace;font-size:0.85rem;">
          <button class="btn btn-secondary" id="btn-share" type="button" style="flex:none;min-width:auto;padding:0.7rem 1rem;">Copiar</button>
        </div>
      </div>
      <p style="color:#ff6b6b;font-size:0.82rem;line-height:1.5;">
        &#x26A0; Nao compartilhe sua URL de manifest: embora ela nao contenha o
        token, o identificador permite usar a configuracao da sua conta.
      </p>
    </div>
  </div>

  <div class="footer">
    <a href="https://github.com/Daniel-Castro754/TupiStream" target="_blank" rel="noopener">GitHub &middot; Tupi Stream</a>
  </div>
</div>

<div class="toast" id="toast"></div>

<script>
(function() {
  var tokenInput = document.getElementById('rd-token');
  var preferredAudio = document.getElementById('preferred-audio');
  var includeP2PInput = document.getElementById('include-p2p');
  var sourceInputs = Array.prototype.slice.call(document.querySelectorAll('.source-toggle'));
  var modeSummary = document.getElementById('mode-summary');
  var resultArea = document.getElementById('result-area');
  var manifestInput = document.getElementById('manifest-url');
  var toast = document.getElementById('toast');
  var manifestUrl = '';

  var generateButton = document.getElementById('btn-generate');
  var driveCard = document.getElementById('drive-card');
  var driveStatus = document.getElementById('drive-status');
  var driveConnect = document.getElementById('drive-connect');
  var driveDisconnect = document.getElementById('drive-disconnect');
  var driveId = '';

  function driveRender(info) {
    if (!driveCard) { return; }
    if (info && info.connected) {
      driveStatus.textContent = 'Conectado' + (info.email ? ' como ' + info.email : '') + '.';
      driveConnect.hidden = true;
      driveDisconnect.hidden = false;
    } else {
      driveId = '';
      try { sessionStorage.removeItem('tupi-drive'); } catch (e) {}
      driveStatus.textContent = 'Nao conectado.';
      driveConnect.hidden = false;
      driveDisconnect.hidden = true;
    }
  }
  async function driveCall(path) {
    var response = await fetch(path, {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({connection_id: driveId})
    });
    if (!response.ok) { throw new Error('drive'); }
    return response.json();
  }
  if (driveCard) {
    // O retorno do Google traz o ID no fragmento (#drive=...). Guarda e limpa a URL.
    var hashMatch = /^#drive=([A-Za-z0-9_-]{32})$/.exec(window.location.hash);
    try {
      if (hashMatch) {
        sessionStorage.setItem('tupi-drive', hashMatch[1]);
        history.replaceState(null, '', window.location.pathname);
      }
      driveId = sessionStorage.getItem('tupi-drive') || '';
    } catch (e) {
      driveId = hashMatch ? hashMatch[1] : '';
    }
    if (driveId) {
      driveCall('/api/drive/status').then(driveRender).catch(function() { driveRender(null); });
    }
    driveDisconnect.addEventListener('click', async function() {
      try { await driveCall('/api/drive/disconnect'); } catch (e) {}
      driveRender(null);
      clearManifest();
    });
  }

  var megaInputs = Array.prototype.slice.call(document.querySelectorAll('.mega-link'));
  var megaStatus = document.getElementById('mega-status');
  function megaLinks() {
    return megaInputs.map(function(input) { return input.value.trim(); })
      .filter(function(value) { return value; });
  }
  var megaCheck = document.getElementById('mega-check');
  if (megaCheck) {
    megaCheck.addEventListener('click', async function() {
      var links = megaLinks();
      if (!links.length) { megaStatus.textContent = 'Cole um link de pasta do Mega.'; return; }
      megaCheck.disabled = true;
      megaStatus.textContent = 'Verificando...';
      var parts = [];
      for (var i = 0; i < links.length; i++) {
        try {
          var res = await fetch('/api/mega/check', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({link: links[i]})
          });
          var info = await res.json();
          parts.push('Pasta ' + (i + 1) + ': ' + (info.ok ? info.videos + ' video(s)' : (info.error || 'erro')));
        } catch (e) {
          parts.push('Pasta ' + (i + 1) + ': falha de rede');
        }
      }
      megaStatus.textContent = parts.join(' | ');
      megaCheck.disabled = false;
    });
    megaInputs.forEach(function(input) { input.addEventListener('input', clearManifest); });
  }

  var addonInputs = Array.prototype.slice.call(document.querySelectorAll('.addon-url'));
  var addonStatus = document.getElementById('addon-status');
  function addonUrls() {
    return addonInputs.map(function(input) { return input.value.trim(); })
      .filter(function(value) { return value; });
  }
  var addonCheck = document.getElementById('addon-check');
  if (addonCheck) {
    addonCheck.addEventListener('click', async function() {
      var urls = addonUrls();
      if (!urls.length) { addonStatus.textContent = 'Cole a URL de instalacao de um addon.'; return; }
      addonCheck.disabled = true;
      addonStatus.textContent = 'Verificando...';
      var parts = [];
      for (var i = 0; i < urls.length; i++) {
        try {
          var res = await fetch('/api/addons/check', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({url: urls[i]})
          });
          var info = await res.json();
          parts.push('Addon ' + (i + 1) + ': ' + (info.ok ? info.name : (info.error || 'erro')));
        } catch (e) {
          parts.push('Addon ' + (i + 1) + ': falha de rede');
        }
      }
      addonStatus.textContent = parts.join(' | ');
      addonCheck.disabled = false;
    });
    addonInputs.forEach(function(input) { input.addEventListener('input', clearManifest); });
  }

  function clearManifest() {
    resultArea.classList.remove('visible');
    manifestUrl = '';
    manifestInput.value = '';
  }
  [preferredAudio, includeP2PInput].concat(sourceInputs).forEach(function(input) {
    input.addEventListener('change', clearManifest);
  });
  tokenInput.addEventListener('input', clearManifest);
  generateButton.addEventListener('click', async function() {
    clearManifest();
    var language = preferredAudio.value;
    var token = tokenInput.value.trim();
    var baseUrl = window.location.origin;
    var selectedSources = sourceInputs.filter(function(input) {
      return input.checked && !input.disabled;
    }).map(function(input) { return input.dataset.sourceId; });

    if (!selectedSources.length) {
      showToast('Selecione pelo menos uma fonte');
      return;
    }

    var megaList = megaLinks();
    var addonList = addonUrls();
    if (!token && !driveId && !megaList.length && !addonList.length) {
      var sourcePrefix = '/sources/' + selectedSources.join(',');
      var audioPrefix = '/audio/' + language;
      manifestUrl = baseUrl + audioPrefix + sourcePrefix + '/manifest.json';
    } else {
      generateButton.disabled = true;
      generateButton.textContent = 'Protegendo configuracao...';
      try {
        var response = await fetch('/api/configurations', {
          method: 'POST',
          headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({
            rd_token: token,
            drive_connection_id: driveId || null,
            mega_links: megaList,
            addon_urls: addonList,
            include_p2p: includeP2PInput.checked,
            preferred_audio: language,
            source_ids: selectedSources
          })
        });
        var data = await response.json();
        if (!response.ok) {
          throw new Error(data.detail || 'Nao foi possivel salvar a configuracao');
        }
        if (language !== preferredAudio.value) {
          showToast('O idioma mudou. Gere o link novamente.');
          return;
        }
        manifestUrl = data.manifest_url;
        tokenInput.value = '';
        megaInputs.forEach(function(input) { input.value = ''; });
        addonInputs.forEach(function(input) { input.value = ''; });
        if (addonStatus) { addonStatus.textContent = 'Addons salvos (criptografados).'; }
        if (megaStatus) { megaStatus.textContent = 'Links salvos (criptografados).'; }
        updateModeSummary();
      } catch (error) {
        showToast(error.message || 'Erro ao gerar configuracao');
        return;
      } finally {
        generateButton.disabled = false;
        generateButton.textContent = 'Gerar link de instalação';
      }
    }

    manifestInput.value = manifestUrl;
    resultArea.classList.add('visible');
  });

  function updateModeSummary() {
    var token = tokenInput.value.trim();

    if (!token) {
      modeSummary.textContent = 'Modo P2P: nao exige token e depende de seeders.';
    } else if (includeP2PInput.checked) {
      modeSummary.textContent = 'Modo hibrido: resultados RD e P2P aparecerao juntos.';
    } else {
      modeSummary.textContent = 'Modo Real-Debrid: somente opcoes HTTP via RD.';
    }
  }

  tokenInput.addEventListener('input', updateModeSummary);
  includeP2PInput.addEventListener('change', updateModeSummary);
  updateModeSummary();

  var healthLabels = {
    ok: 'Saudavel',
    empty: 'Saudavel, sem resultado na ultima busca',
    unavailable: 'Indisponivel',
    error: 'Erro na ultima consulta',
    cooldown: 'Em cooldown',
    disabled: 'Desabilitada pelo administrador',
    not_checked: 'Ainda nao verificada'
  };
  fetch('/health').then(function(response) {
    return response.json();
  }).then(function(data) {
    (data.sources || []).forEach(function(source) {
      var node = document.querySelector('[data-health-id="' + source.id + '"]');
      if (!node) return;
      var label = healthLabels[source.status] || source.status;
      if (source.active_origin) label += ' • ' + source.active_origin;
      if (source.configured_mirrors) {
        label += ' • ' + source.configured_mirrors + ' origem(ns) configurada(s)';
      }
      node.textContent = label;
    });
  }).catch(function() {
    // A configuração continua utilizável mesmo se a telemetria estiver fora.
  });

  document.getElementById('btn-copy').addEventListener('click', function() {
    navigator.clipboard.writeText(manifestUrl).then(function() {
      showToast('URL copiada');
    });
  });

  document.getElementById('btn-stremio').addEventListener('click', function() {
    window.open('stremio://install?manifest=' + encodeURIComponent(manifestUrl), '_blank');
  });

  document.getElementById('btn-web').addEventListener('click', function() {
    var webUrl = 'https://web.stremio.com/#/addons?addon=' + encodeURIComponent(manifestUrl);
    window.open(webUrl, '_blank');
  });

  // URL de compartilhamento (pagina /configure)
  var shareInput = document.getElementById('share-url');
  var configureUrl = window.location.origin + '/configure';
  shareInput.value = configureUrl;

  document.getElementById('btn-share').addEventListener('click', function() {
    navigator.clipboard.writeText(configureUrl).then(function() {
      showToast('URL de configuracao copiada');
    });
  });

  function showToast(msg) {
    toast.textContent = msg;
    toast.classList.add('show');
    setTimeout(function() { toast.classList.remove('show'); }, 2000);
  }
})();
</script>

</body>
</html>
"""
