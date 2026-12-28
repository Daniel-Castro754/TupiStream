<p align="center">
  <img src="assets/tupistream-logo.jpg" alt="Tupi Stream" width="640">
</p>

# Tupi Stream 🇧🇷

> Addon comunitário PT-BR para **Stremio e Nuvio**.

O Tupi Stream reúne opções de reprodução para filmes e séries, prioriza o áudio em português brasileiro e mostra as informações que cada fonte fornece. **O mesmo link de instalação funciona no Stremio e no Nuvio Desktop para Windows.**

## Instalação no Stremio e no Nuvio

1. Abra `/configure` no servidor do Tupi Stream. Se ele roda neste computador na porta padrão, acesse [a configuração local](http://127.0.0.1:8000/configure). Com o painel V2 ativo, abra **Instalação e contas**.
2. Escolha **Português (Brasil)** e as fontes desejadas. Para priorizar dublagens, inclua **Índice BR** e **MicoLeão Dublado**.
3. Clique em **Gerar link de instalação** e siga as instruções do seu aplicativo.

| Aplicativo | Como instalar |
|---|---|
| **Stremio** | Clique em **Instalar no Stremio** e confirme no aplicativo. Para a versão web, use **Instalar no Stremio Web**. |
| **Nuvio Desktop (Windows)** | Clique em **Copiar URL**. No Nuvio, abra **Configurações → Mídia → Conteúdo e descoberta → Addons**. Cole o link em **URL do addon** e clique em **Instalar addon**. |

No Nuvio, mantenha o catálogo e as legendas que você já usa. O Tupi Stream adiciona opções de reprodução à ficha de cada título. Em **Configurações → Mídia → Reprodução**, ative **Streaming P2P** para reproduzir torrents. Em **Áudio → Idioma de áudio preferido**, escolha **Português (Brasil)** para priorizar essa faixa nos arquivos com mais de um idioma.

O endereço `127.0.0.1` funciona no computador que executa o servidor. Mantenha o Tupi Stream em execução ao usar qualquer um dos aplicativos. Para compartilhar o addon, envie a página `/configure` e preserve a privacidade do seu link de instalação.

## Painel V2 no PC e na TV

No computador que executa o servidor, defina `ENABLE_LOCAL_PANEL=true` no `.env`, reinicie o serviço e abra [o painel local](http://127.0.0.1:8000/configure). O acesso administrativo exige uma conexão direta de loopback. Mantenha essa interface fora de proxies públicos. Com a opção desativada, a instalação clássica continua disponível em `/configure`.

1. Selecione um perfil, escolha as resoluções permitidas e indique a preferida. Para exibir apenas dublagens identificadas em português brasileiro, escolha o filtro estrito. Uma indicação genérica de áudio dual ou de dublagem pode ser insuficiente.
2. Ordene as prioridades de áudio, qualidade, seeders, tamanho e fonte. As fontes de reserva entram quando há poucos resultados válidos e ainda há tempo de busca. O perfil respeita as fontes habilitadas no servidor e no link de instalação.
3. Selecione PC, TV ou ambos, clique em **Salvar perfil** e atualize a lista de opções no aplicativo. Os perfis ficam em `playback-profiles.json` ao lado do arquivo definido em `CACHE_DB_PATH`. Se esse arquivo estiver corrompido ou ilegível, o servidor o move para `playback-profiles.json.corrupt` e volta ao estado vazio, sem derrubar as buscas; a leitura fica em cache por data de modificação e tamanho.

Para usar o Nuvio na LG, configure um servidor acessível na rede doméstica e use `http://IP-DO-PC:8001/manifest.json` no addon da TV. Na TV, `127.0.0.1` aponta para a própria TV. O parâmetro `PANEL_TV_PORT` seleciona o perfil para as requisições que chegam nessa porta. A configuração do painel por si só não cria uma interface de rede. Todos os clientes nessa porta compartilham o perfil da TV.

### Design dos cartões

Em **Exibição**, monte o título e as linhas de cada opção e acompanhe o resultado na prévia. O Tupi Stream envia texto e emojis. Abas, cores, fonte e formato dos cartões são definidos pelo Stremio ou pelo Nuvio.

| Botão | O que faz |
|---|---|
| **Carregar exemplo** | Abre um design pronto no editor |
| **Baixar exemplo** | Salva o mesmo exemplo em JSON, também disponível em [display-example.json](app/data/display-example.json) |
| **Importar JSON** | Valida o arquivo e mostra a prévia. A mudança só vale após **Salvar perfil** |
| **Exportar JSON** | Baixa o design que está na tela, mesmo sem salvar. Com os controles manuais, gera um design equivalente |
| **Editar como design** | Converte os controles manuais em linhas editáveis |

Exemplo de design

```json
{
  "version": 1,
  "name": "{addon.name} {stream.resolutionLabel} {stream.hdr::join(' ')}",
  "lines": [
    { "icon": "🎬", "text": "{stream.title}" },
    { "icon": "🌎", "text": "{stream.languageNames::join(' / ')}" },
    { "icon": "💾", "text": "{stream.size} · {stream.seedersLabel}" },
    { "icon": "🔥", "text": "Muitos seeders", "when": "stream.seeders::>50" }
  ]
}
```

- `name` é o título do cartão, com até 1.024 caracteres.
- `lines` aceita até 12 linhas. Cada uma tem `text`, com até 1.024 caracteres, e pode ter `icon` e `when`.
- `when` é uma condição sem chaves. A linha aparece quando ela for verdadeira.
- Uma linha sem dados some junto com o ícone. Separadores `·`, `•` e `|` que sobrarem são removidos.

| Informação | Variável |
|---|---|
| Título, ano e episódio | `{stream.title}`, `{stream.year}`, `{stream.seasonEpisode::join(' ')}` |
| Resolução e HDR | `{stream.resolutionLabel}`, `{stream.hdr::join(' ')}` |
| Idiomas e resumo do áudio | `{stream.languageNames::join(' / ')}`, `{stream.audioLabel}` |
| Tamanho, seeders e fonte | `{stream.size}`, `{stream.seedersLabel}`, `{stream.indexer}` |
| Dados técnicos e arquivo | `{stream.technical::join(' · ')}`, `{stream.filename}` |
| Texto condicional | `{stream.dubbed::istrue["Dublado"\|\|"Original"]}` |

O formato anterior, com `name` e `description`, continua aceito com até 8.192 caracteres por campo e pode ser convertido em linhas no painel. O arquivo pode ter até 64 KB. O servidor valida as variáveis e um subconjunto de expressões declarativas, incluindo condições, `join`, `replace`, `truncate`, `title` e `time`. Expressões desconhecidas, HTML e CSS não são interpretados.

O design vale para as opções de torrent e debrid. Links diretos preservam as instruções de acesso da fonte. Os filtros usam os metadados originais, mesmo quando o texto muda. Para levar filtros e prioridades junto, exporte o perfil completo em **Gerenciar perfis**.

## ✨ Destaques

- 🇧🇷 Foco em conteúdo dublado e dual áudio PT-BR
- 🔎 Agregação de múltiplas fontes
- ⚡ Consultas em paralelo
- 🧲 Reprodução P2P via infoHash
- ☁️ Integração opcional com Real-Debrid
- 🎞️ Suporte a filmes e séries
- 🐳 Docker pronto para uso
- 🧩 Arquitetura modular para novas fontes

## 📚 Fontes atuais

| Fonte | Tipo | Conteúdo |
|---|---|---|
| 🔎 Índice BR | [Torrent Indexer](https://github.com/felipemarinho97/torrent-indexer) | Busca no índice em cache por ID IMDb e restringe a opções com indicação de áudio PT-BR |
| 🦁 MicoLeão Dublado | Addon Stremio | Filmes por ID IMDb, com dublagem e dual áudio indicados separadamente |
| 🌐 Brazuca Torrents | Addon Stremio | Filmes e episódios, sujeito a limites de requisições |
| 🔥 Apache Torrent | WordPress | Dublado e dual áudio |
| 🎬 Comando Filmes | WordPress | Dublado e dual áudio |
| 📺 HDR Torrent | WordPress | 4K, HDR e Dolby Vision |
| 🎞️ YTS | API JSON | Filmes em vários formatos |
| 📚 Internet Archive | API pública | Domínio público e licenças abertas |
| TorrentGalaxy, 1337x e RuTracker | HTML | Fontes opcionais, com disponibilidade variável |
| 📑 Torrents-CSV | API JSON | Piloto (`ENABLE_TORRENTSCSV`, desligada por padrão): busca por título, sem confirmação por IMDb; contagens de seeders com mais de 30 dias viram "desconhecido" |
| 🗃️ TorrentsDB | Addon Stremio | Piloto (`ENABLE_TORRENTSDB`, desligada por padrão): filmes e episódios por IMDb, catálogo internacional, poucas opções PT-BR |
| 📺 EZTV | API JSON | Piloto (`ENABLE_EZTV`, desligada por padrão): séries pelo ID IMDb numérico, com mirrors oficiais (`eztv.wf`, `eztv.tf`, `eztv.yt`), filtradas por temporada e episódio |
| ☠️ The Pirate Bay | API JSON (apibay) | Piloto (`ENABLE_TPB`, desligada por padrão): catálogo internacional; filtra por relevância do título, IMDb quando presente e episódio nas séries |
| 🔌 Torznab | Torznab / XML | Piloto (`ENABLE_TORZNAB`, desligado por padrão): até 5 endpoints em `TORZNAB_URLS` (Prowlarr, Jackett ou indexador compatível), com a chave embutida na URL e nunca exibida em log |

### Vídeo direto (sem torrent)

Estas fontes entregam o vídeo por HTTPS e tocam direto no Stremio, sem Real-Debrid, sem P2P e **sem login**. Vêm desmarcadas em `/configure`; marque para usar.

| Fonte | Tipo | Observações |
|---|---|---|
| 📽 Internet Archive (vídeo) | API pública | MP4 de obras em domínio público ou licença Creative Commons |
| 🌍 Wikimedia Commons | API pública | Filmes e curtas livres; acervo pequeno |
| ▶️ YouTube (canais licenciados) | YouTube Data API v3 | Filmes completos de canais escolhidos pelo administrador; abre no YouTube |

| 📺 Onde assistir grátis (BR) | TMDB / JustWatch | Mostra em quais serviços o título está grátis ou com anúncios; abre a página no navegador |

**Onde assistir grátis:** disponível quando o administrador define `TMDB_ACCESS_TOKEN` (token de acesso de leitura v4 do TMDB, enviado em cabeçalho; a chave v3 não serve). Consulta o TMDB pelo ID IMDb e a região de `TMDB_WATCH_REGION` (padrão `BR`), sem depender do IP do servidor. Lista só serviços grátis ou com anúncios, nunca assinatura, aluguel ou compra, e não pede login. Funciona para filmes e séries. Os dados de disponibilidade são do JustWatch. Este produto usa a API do TMDB, mas não é endossado nem certificado por ele.

**YouTube:** a fonte só aparece disponível quando o administrador define `YOUTUBE_API_KEY` e `YOUTUBE_CHANNEL_IDS` (até 5 IDs `UC...` de distribuidores licenciados) no `.env`. Ela nunca busca no YouTube inteiro. Um vídeo só aparece quando o título e o ano conferem e a duração passa de 60 minutos; títulos com "Dublado" são marcados e vão primeiro. Cada busca gasta 100 unidades da cota diária da API, por isso os resultados ficam em cache por 24 horas (6 horas quando não há resultado). A chave vai em cabeçalho HTTP, não na URL, e não é pedida ao usuário final.

Para não confundir refilmagens com o original, essas fontes só mostram um vídeo quando o título é idêntico **e** o ano confere (tolerância de um ano). Sem o ano do filme, não mostram nada. Domínio público varia por país: confira se a obra é livre onde você está. As opções de vídeo direto aparecem depois dos torrents e não ocupam o lugar deles.

### Minha biblioteca (Google Drive)

Quem hospeda o servidor pode habilitar o login com o Google para buscar filmes e
séries **dos próprios arquivos** do usuário no Drive. Os vídeos que casam com o
título aparecem no topo, como "Minha biblioteca", e **tocam direto no Stremio**.

Como o casamento funciona:

- Filmes: o título do nome do arquivo (ou da pasta) precisa ser igual ao título do
  filme, e o ano do nome precisa estar a ±1 do ano real. Sem ano no nome, o arquivo
  aparece depois dos que têm o ano certo. Trailers e amostras são ignorados.
- Séries: o nome precisa ter o episódio (`S01E02`, `1x02`, `Temporada 1 Episódio 2`),
  ou estar numa pasta "Temporada N" com `E02` no nome. O título pode vir do arquivo
  ou da pasta da série.
- O índice dos vídeos fica só na memória do servidor por 15 minutos (até 10 mil
  vídeos e 10 mil pastas por conta); nomes de arquivo não vão para logs nem para disco.
- Só entram arquivos com tipo de vídeo reconhecido pelo Drive (`video/*`).

Reprodução:

- O Stremio recebe `{BASE_URL}/drive/play/{token}`. O token é cifrado, vale 12 horas
  (`DRIVE_PLAY_LINK_TTL_SECONDS`) e não revela a conta nem o arquivo; a credencial do
  Google nunca sai do servidor.
- O servidor busca os bytes no Drive e os repassa com suporte a `Range` (avançar e
  voltar no vídeo). Isso funciona em qualquer cliente, mas **o tráfego do vídeo passa
  pelo servidor**: em hospedagem com banda limitada, ajuste `DRIVE_MAX_CONCURRENT_STREAMS`
  (padrão 6; acima disso o servidor responde 503 com `Retry-After`).
- Arquivos que não são MP4/WebM (MKV, AVI…) são marcados como "não prontos para a web":
  o Stremio Desktop, o celular e a TV tocam; o navegador pode não tocar o codec.
- O Google limita a banda de download de arquivos muito acessados (cota diária por
  arquivo); nesse caso a reprodução falha com erro 502 até a cota voltar.
- Desconectar o Google em `/configure` invalida todos os links já entregues.

Para habilitar:

1. No Google Cloud, crie um projeto e um cliente OAuth do tipo **Aplicativo da Web**.
2. Em URIs de redirecionamento autorizados, adicione `{BASE_URL}/oauth/google/callback`.
3. Ative a API do Google Drive e use o escopo `drive.readonly` (somente leitura).
4. Defina `ENABLE_GOOGLE_DRIVE=true`, `GOOGLE_OAUTH_CLIENT_ID` e `GOOGLE_OAUTH_CLIENT_SECRET`.

Pontos de atenção (confirme na documentação atual do Google):

- `drive.readonly` é um escopo restrito: enquanto o app estiver em modo de teste,
  o Google mostra o aviso de "app não verificado" e limita o número de usuários de teste.
- Em modo de teste, o token de renovação costuma expirar em 7 dias; a pessoa precisa
  conectar de novo. A verificação do app remove essa limitação.
- Guardamos apenas o token de renovação, cifrado com a chave de `CONFIG_ENCRYPTION_KEY`.
  A senha nunca passa pelo servidor. O ID da conexão não vai na URL do manifest nem em logs.
- Em `/configure`, o botão **Desconectar** revoga o acesso no Google e apaga o registro.

### Pastas do Mega (somente leitura, sem login)

O Mega não oferece login por OAuth para terceiros, e este addon **não pede nem guarda sua
senha**. Em vez disso, use um **link de pasta compartilhada**: no Mega, clique com o
botão direito na pasta → *Obter link* e copie o link da pasta (formato
`https://mega.nz/folder/ID#CHAVE`). O link dá leitura só daquela pasta e nada mais.
Use apenas pastas suas.

Habilite no servidor com `ENABLE_MEGA=true`; em `/configure`, cole até 3 links e use
**Verificar links** para ver quantos vídeos cada pasta tem. O casamento de nomes é o
mesmo da biblioteca do Drive, e os vídeos aparecem no topo como "Minha biblioteca".

- O link contém a chave de leitura, então é tratado como segredo: fica cifrado na
  configuração privada, nunca aparece na URL instalada, em logs ou em respostas de erro.
- O Stremio recebe `{BASE_URL}/mega/play/{token}`. O servidor baixa o conteúdo cifrado
  do Mega, **decifra no caminho** (AES-CTR) e repassa com suporte a `Range`. O tráfego
  passa pelo servidor e a decifragem usa CPU: o limite de reproduções simultâneas é
  `MEGA_MAX_CONCURRENT_STREAMS` (padrão 4).
- O Mega limita a transferência por IP. Se o servidor atingir a cota, a reprodução
  responde 503 com `Retry-After` até ela voltar.
- Não é verificada a integridade (MAC) do arquivo inteiro durante a reprodução; o
  conteúdo é decifrado em fluxo para permitir avançar e voltar.
- O servidor precisa alcançar `g.api.mega.co.nz` e `*.userstorage.mega.co.nz`
  (em ambientes com lista de hosts permitidos, libere esses domínios).
- Para revogar o acesso, pare de compartilhar a pasta no Mega. As configurações já
  instaladas continuam existindo, mas deixam de achar ou tocar qualquer arquivo.

### Meus addons Stremio (sua URL de instalação, cifrada)

Vários addons brasileiros só funcionam com a **sua** chave de debrid ou com o **seu**
Jackett/Prowlarr dentro da URL de instalação, então não dá para embuti-los de forma
pública. Por isso você pode colar a URL de instalação de addons que já usa, e o
Tupi Stream consulta cada um e junta os resultados no topo da lista.

Status das fontes que costumam ser pedidas:

| Fonte | Situação |
|---|---|
| Brazuca Torrents | Já embutida (`ENABLE_BRAZUCA`). |
| IndexaBR · Debrid, ProwJack, Intelligent Debrid Search / DebridBR | Cole a sua URL de instalação (precisam da sua chave de debrid ou do seu Jackett). |
| Brasil RD, FrostStream, PopPlay | Não foi possível identificar um addon público; se tiver a URL de instalação, funciona do mesmo jeito. |

Qualquer addon Stremio com recurso `stream` serve. Habilite no servidor com
`ENABLE_USER_ADDONS=true`; em `/configure`, cole até 5 URLs (aceita `stremio://`) e use
**Verificar addons**. Os resultados aparecem depois dos arquivos do Drive/Mega.

- A URL contém suas chaves, então é tratada como segredo: fica cifrada na configuração
  privada, nunca aparece na URL instalada, em logs ou em erros (os logs de rede do
  `httpx` são suprimidos durante essas chamadas).
- Proteção contra SSRF: só `https`, porta 443, nome de domínio público (sem IP, sem
  `.local`/`.internal`), todos os IPs resolvidos devem ser públicos, a conexão vai ao IP
  validado, redirecionamentos não são seguidos, resposta limitada a 1 MB.
- Aceitamos links `infoHash` e `url` https. Dicas `proxyHeaders` são descartadas.
  No máximo 15 streams por addon; resultados ficam 3 minutos em memória.
- `USER_ADDON_TIMEOUT_SECONDS` (padrão 4) limita cada consulta.
- Não foi validado contra addons reais neste ambiente: teste com a sua URL em `/configure`.

## Fontes complementares e disponibilidade

O Tupi Stream 1.5 usa a mesma resposta de streams no Stremio e no Nuvio.
Após atualizar as dependências com `python -m pip install -r requirements.txt`, habilite as fontes desejadas no `.env`, reinicie o servidor e selecione as fontes em `/configure`.

```dotenv
ENABLE_TORRENTSCSV=true
ENABLE_TORRENTSDB=true
ENABLE_BETOR=true
ENABLE_EZTV=true
ENABLE_TPB=true
RANK_BY_AVAILABILITY=true
```

- O BeTor importa metadados para `data/betor.db` em segundo plano. A cada seis horas verifica se há uma geração nova. Uma falha preserva o último índice completo. Confira a geração e o total em `/health`.
- Se houver menos de três opções PT-BR com cinco ou mais seeders recentes ou estimados, o servidor consulta em paralelo as fontes complementares selecionadas durante até 2,5 segundos, dentro do prazo total. O Torrents-CSV busca filmes por título e ano e séries por episódio. O TorrentsDB consulta por IMDb e prioriza as opções brasileiras antes de limitar os resultados.
- No P2P, dentro do idioma escolhido, a ordem favorece cinco ou mais seeders, depois um a quatro e depois opções sem informação atual. Zeros informados ficam no fim. A contagem é um indício de disponibilidade. “Estim.” indica que a medição recente não foi comprovada. “Histórico” sinaliza dados com mais de 24 horas. As contagens de fontes diferentes não são somadas.
- Para voltar à ordem anterior, defina `RANK_BY_AVAILABILITY=false`. As três fontes são independentes e vêm desativadas no servidor por padrão.
- O EZTV e o The Pirate Bay (apibay) também são opt-in e vêm desligados por padrão; funcionam por API JSON, sem raspar HTML. O EZTV só consulta séries (pelo número do IMDb, fase `1` no lugar de `tt`). O apibay usa a categoria de vídeo e aplica os mesmos filtros de relevância das demais fontes. Em instalações com o painel V2 local, essas fontes novas entram como primárias assim que o administrador as habilita.

## Torznab genérico, RSS e addons públicos

- **Torznab/Newznab genérico:** com `ENABLE_TORZNAB=true`, `TORZNAB_URLS` aceita até cinco URLs de API separadas por `;`, já com a chave (ex.: `http://prowlarr.local:9696/1/api?apikey=CHAVE;http://jackett.local:9117/api/v2.0/indexers/all/results/torznab/api?apikey=CHAVE`). O servidor consulta `t=movie`/`t=tvsearch` com `imdbid` numérico, filtra por IMDb/relevância/episódio e usa os mirrors/agregadores que você já roda. A URL é tratada como segredo: só o host aparece em log, `/health` e rótulo do resultado. Como é configuração do administrador, endpoints na rede local são permitidos.
- **RSS de busca nos sites WordPress:** quando a listagem HTML não traz links (ou falha), Apache Torrent, Comando Filmes e HDR Torrent caem para o feed RSS do próprio site (`?feed=rss2&s={consulta}`), tentando os mirrors declarados; os ímãs continuam sendo extraídos da página de cada post.
- **Addons Stremio públicos (catálogo curado):** `app/data/public_addons.json` lista addons públicos com recurso `stream`. Só entram na busca as entradas com `approved: true` e apenas com `ENABLE_PUBLIC_ADDONS=true`; as consultas reutilizam o cliente SSRF-safe de `user_addons` (HTTPS, domínio público, IP validado, sem redirect, 1 MB) e aparecem no topo, depois de Drive/Mega. Novas entradas entram como `approved: false` e o Source Watch valida manifesto + uma busca de stream (`python -m app.tools.public_addons_check`) antes da aprovação.

## Manifesto declarativo de fontes (assinado)

`app/data/sources.json` é o manifesto empacotado (passa por revisão no repositório e já vem ativo; por padrão não lista nenhuma fonte). Ele permite adicionar sites WordPress novos **sem deploy**, descrevendo a fonte em dados que alimentam o motor `DeclarativeWordPressScraper` (listagem HTML com fallback RSS, extração de ímãs na página do post):

```json
{
  "version": 1,
  "updated_at": "",
  "sources": [
    {
      "id": "meusite",
      "name": "Meu Site",
      "type": "wordpress",
      "base_url": "https://meusite.example",
      "mirrors": ["https://www.meusite.example"],
      "types": ["movie", "series"],
      "selectors": {
        "articles": ["article.post", "article"],
        "links": ["h2.entry-title a", "h2 a"]
      },
      "search_path": "/",
      "query_param": "s",
      "max_detail_pages": 10,
      "enabled": true,
      "description": "Catálogo PT-BR"
    }
  ]
}
```

Regras do schema (Pydantic, `extra=forbid`): `id` minúsculo sem colidir com fonte nativa, `base_url`/`mirrors` só `https` em domínio público (sem IP, `localhost`/`.local`, porta alternativa, credenciais, query ou fragmento), até 20 fontes e 4 mirrors, seletores CSS com lista de caracteres e tamanho limitados. As fontes do manifesto rodam no `/manifest.json` padrão e no painel local; links com seleção explícita de fontes (`/sources/...`) continuam usando apenas as fontes marcadas. A chave de cache de busca inclui uma impressão digital do manifesto, então aprovar um manifesto invalida resultados antigos.

**Atualização remota assinada (Ed25519).** Defina `SOURCE_MANIFEST_URL` (URL https de um envelope `{"manifest": ..., "signature": ...}`) e `SOURCE_MANIFEST_PUBLIC_KEY` (chave pública base64). Um worker verifica o manifesto a cada `SOURCE_MANIFEST_INTERVAL_SECONDS` (padrão 6 h). Se a assinatura ou o schema falharem, nada muda e o erro fica registrado. Se o manifesto mudar, ele é guardado como **pendente**: abra o painel local (`/configure` com `ENABLE_LOCAL_PANEL=true`), vá em **Fontes → Manifesto de fontes**, confira o diff (adicionada/removida/alterada e campos) e clique em **Aprovar** (ou **Descartar**). A aprovação promove o pendente a último conhecido bom e recarrega o agregador sem reiniciar. `SOURCE_MANIFEST_AUTO_APPROVE=true` dispensa a revisão manual (confia só na assinatura). Para gerar chaves e assinar:

```bash
python -m app.tools.source_manifest generate-key --key-file manifest.key
python -m app.tools.source_manifest sign --manifest sources.json --key-file manifest.key --out signed.json
python -m app.tools.source_manifest verify --file signed.json --public-key <chave-publica-base64>
```

## Cache por fonte, stale-while-revalidate e trust score

- **Cache por fonte:** cada scraper guarda o próprio resultado em `src:v1:{fonte}:{imdb}:{tipo}[:temporada:episódio]:q={hash}` (o hash cobre título da rodada e título original; fontes declarativas incluem a impressão digital do manifesto). Uma busca com seleção de fontes diferente reaproveita o que já está fresco e só consulta na rede as fontes que faltam. Erro/timeout não é cacheado; vazio confirmado usa o TTL curto de `NEGATIVE_CACHE_TTL_SECONDS`.
- **Stale-while-revalidate:** depois de `SOURCE_CACHE_TTL_SECONDS` (padrão 1 h), o resultado vencido continua sendo servido na hora durante `SOURCE_CACHE_STALE_SECONDS` (padrão 3 h) e a fonte é revalidada em segundo plano (uma tarefa por chave, com timeout e registro em saúde/trust). `0` no stale desliga o SWR; `PER_SOURCE_CACHE_ENABLED=false` desliga o cache por fonte.
- **Trust score:** cada execução real de fonte registra sucesso, vazio, erro, latência (EWMA) e rendimento. O score 0–100 combina taxa de sucesso (60%), latência (20%) e rendimento médio por busca bem-sucedida (20%), puxado para 50 quando há menos de 5 amostras. Ele alimenta: (1) o desempate na ordenação de resultados, como último critério depois de seeders; (2) o limiar do circuit breaker — fonte confiável tolera até `base+2` falhas, histórico ruim abre com 2, sempre respeitando a amostra mínima de 5; (3) o roteamento com budget curto: com até 3 s restantes, fonte com 5+ chamadas e score abaixo de 35 é pulada; (4) o `/health`, que mostra `trust` (score, chamadas, sucessos, falhas, latência e rendimento médio) por fonte. O estado fica em memória e é persistido em `source_trust:v1` (30 dias), restaurado no startup e salvo no shutdown. `SOURCE_TRUST_ENABLED=false` desliga o ajuste sem apagar as métricas.

## Source Watch e polidez com as fontes

Toda segunda-feira (e sob demanda) o workflow [Source Watch](.github/workflows/source-watch.yml) roda `python -m app.tools.source_audit` contra cada fonte habilitada (amostra de filme e de série) e `python -m app.tools.public_addons_check` contra o catálogo de addons públicos. Os relatórios JSON viram artefato, resumo no job summary e, quando alguma fonte aprovada falha (timeout/erro), uma issue aberta ou atualizada com a etiqueta `source-watch`. Entrada ainda não aprovada que falha fica como `pendente de aprovação` e não abre issue. Para rodar localmente:

```bash
python -m app.tools.source_audit --source eztv --source tpb --json reports/source-audit.json
python -m app.tools.public_addons_check --json reports/public-addons.json
python -m app.tools.source_watch --report reports/source-audit.json --report reports/public-addons.json
```

No `BaseScraper`, todas as fontes agora respeitam um intervalo mínimo entre requisições à mesma origem (`SCRAPER_HOST_MIN_INTERVAL_SECONDS`, padrão `0.15`; `0` desliga) e serializam pedidos simultâneos ao mesmo host. Fontes que declaram `RESPECT_ROBOTS = True` (os conectores novos) consultam o `robots.txt` da origem com cache de uma hora e liberam quando ele não existe ou não pode ser lido. `_get_bytes_limited(..., cache_ttl=...)` guarda corpo e validadores (`ETag`/`Last-Modified`) e revalida com `If-None-Match`/`If-Modified-Since`, reaproveitando o corpo em um `304`; o manifesto do BeTor já usa esse cache curto.

## Vídeos públicos do Google Drive

O administrador pode definir `ENABLE_PUBLIC_DRIVE=true` e reiniciar o servidor. Importe links que possam ser compartilhados com todos os usuários desta instância. O índice local `data/public-drive.json` contém nomes e identificadores. Mantenha-o fora do Git.

```shell
python -m app.import_public_drive "tt1234567=https://drive.google.com/file/d/ID_DO_ARQUIVO/view"
python -m app.import_public_drive "https://drive.google.com/drive/folders/ID_DA_PASTA" --depth 3
```

Substitua os exemplos pelo ID IMDb e pelo link público. Para um episódio use `tt1234567:1:2=URL`. O arquivo associado aparece em **Abrir no Drive** na lista do filme ou episódio. A opção abre o visualizador do Google, sujeito aos limites e avisos do Drive. A biblioteca pessoal com autenticação continua separada.

Acesse `/drive-publico` no navegador ou instale o catálogo opcional `/drive-publico/manifest.json`. Ele reúne inclusive vídeos sem IMDb. A importação lê os nomes visíveis nas páginas públicas, sem baixar vídeos. Processa até 40 pastas por origem e 500 vídeos no índice. Listas carregadas dinamicamente podem ficar incompletas. Repetir a importação acrescenta ou atualiza arquivos pelo ID e mantém os registros anteriores.

## Como priorizar áudio em português brasileiro

A preferência definida em `/configure` ordena as opções no Stremio e no Nuvio. O player escolhe a faixa de áudio durante a reprodução. Quem usa o manifesto geral `/manifest.json` já recebe as novas fontes habilitadas no servidor. Para mudar o idioma ou as fontes de um link personalizado, gere e instale um novo link.

Para atualizar uma instalação local sem reinstalar o addon, o administrador pode habilitar `UPGRADE_LEGACY_BR_PRESETS=true` no `.env` e reiniciar o servidor. Essa opção vem desligada. Ela acrescenta Índice BR e MicoLeão somente aos links P2P sem idioma explícito que usam a lista padrão de cinco fontes ou a lista completa de dez fontes da versão 1.3.0. Com essa migração ativa, os dois conjuntos equivalentes de 1.3.1 com Índice BR e MicoLeão, inclusive com `/audio/pt-br`, também recebem as três fontes complementares habilitadas. Para preservar exatamente as caixas marcadas em novas instalações, mantenha a migração desativada. Outros conjuntos de fontes, idiomas e configurações Real-Debrid permanecem intactos.

**Dublado PT-BR** significa que a fonte indicou dublagem brasileira. **Dual PT-BR/EN** indica duas faixas identificadas. **Dual** sozinho não garante português. As tags usam os metadados disponíveis e não verificam o áudio por reprodução. A lista prioriza o idioma escolhido, com opções que informam zero seeders no fim.

O Índice BR consulta apenas o endpoint público `/search` com o ID IMDb e um limite de resultados. A busca externa é aproximada. O addon exige correspondência exata do ID, do hash e, para séries, do episódio. Não abre links de detalhes. O administrador pode desativar essa consulta com `ENABLE_INDEX_BR=false`.

Consulte `/health` para ver a última resposta de cada fonte. **Disponível** na configuração indica que o servidor permite selecioná-la. A consulta ainda depende do domínio e da disponibilidade do provedor. Em caso de HTTP 429, o addon pausa a fonte pelo intervalo de `Retry-After`, limitado a sete dias, ou por cinco minutos se faltar uma indicação válida.

## ▶️ Modos de reprodução

### P2P gratuito

Sem token Real-Debrid, o Tupi Stream envia o `infoHash` do torrent ao Stremio ou ao Nuvio. O aplicativo usa esse identificador para buscar o conteúdo na rede P2P.

### Real-Debrid

Com um token configurado, o addon consulta o serviço e prioriza opções disponíveis pelo Real-Debrid.

### Híbrido

É possível usar Real-Debrid e, ao mesmo tempo, manter opções P2P visíveis.

> A velocidade e a disponibilidade no modo P2P dependem de seeders, trackers, rede e suporte do cliente.

## 🔐 Segurança do token Real-Debrid

Novas instalações não colocam mais o token no caminho do manifest:

- o navegador envia o token uma única vez por `POST /api/configurations`;
- o servidor grava somente um payload criptografado;
- a URL instalada usa `/config/{id}/manifest.json`, com um ID aleatório;
- sessões `/play` guardam o ID da configuração, não o token;
- o payload expira conforme `CONFIG_TTL_SECONDS` (um ano por padrão).

Em cloud, defina `CONFIG_ENCRYPTION_KEY` com uma chave Fernet. Em instalação
local, se essa variável ficar vazia, o servidor cria `data/config.key`; por
isso o diretório `data/` precisa ser persistente. Perder ou trocar a chave
invalida as configurações já instaladas.

As rotas antigas com token no caminho continuam disponíveis somente para
compatibilidade. Reinstale o addon pela página `/configure` para migrar.

**Não compartilhe sua URL pessoal de manifest.** Ela não revela o token, mas
o ID funciona como autorização para usar aquela configuração. Compartilhe
apenas a página `/configure`.

Caso seu token tenha sido exposto, gere um novo token diretamente no Real-Debrid.

### URL pública e proxy reverso

Os links gerados pelo servidor (`/config/{id}/manifest.json`, `/play/{id}`, `/drive/play/{token}`, `/mega/play/{token}`) usam `BASE_URL` como endereço canônico quando ela está definida com algo diferente de `http://localhost:8000`. Sem `BASE_URL` configurada, os links continuam derivando do `Host` e do esquema da requisição, o que mantém o uso local, o IP da TV na rede doméstica e os testes funcionando.

Em deploy atrás de proxy TLS (Railway, Render, nginx), defina `BASE_URL` com a URL pública (`https://...`). Se preferir que o servidor derive os links dos cabeçalhos encaminhados, ajuste `FORWARDED_ALLOW_IPS` para o IP/rede do proxy (o padrão `127.0.0.1` só confia em um proxy local; `*` confia em qualquer origem e só é aceitável quando a rede não permite outro caminho). O `Dockerfile` já repassa `FORWARDED_ALLOW_IPS` ao uvicorn com `--proxy-headers`.

### Cache de metadados

Título original, título PT-BR e ano resolvidos por Cinemeta, TMDB e OMDb ficam 30 dias no cache (`meta_title:v1:{tipo}:{imdb_id}:{tmdb|sem-tmdb}`); a presença de `TMDB_API_KEY` faz parte da chave, e busca sem título resolvido (falha/timeout) não é cacheada. O agregador reutiliza um único cliente HTTP com keep-alive para essas APIs (fechado no shutdown) em vez de abrir um cliente por chamada, e o ano obtido junto com o título é reaproveitado por Torrents-CSV, BeTor e fontes diretas sem nova consulta ao Cinemeta.

### Filtro de Host, CORS e limite de criação

O servidor agora aplica três proteções pensadas para instalações locais e públicas:

- **Host permitido:** só são aceitos `localhost`, IPs literais, o host de `BASE_URL` e os nomes listados em `ALLOWED_HOSTS` (aceita curinga como `*.up.railway.app`). Requisição com outro `Host` recebe `400`. Em deploy público, defina `BASE_URL` com o domínio real; para um domínio extra use `ALLOWED_HOSTS`. `ALLOWED_HOSTS=*` desliga a checagem.
- **CORS explícito:** só as origens listadas em `CORS_ALLOW_ORIGINS` (padrão `https://web.stremio.com`) recebem cabeçalhos CORS. O antigo `*` não é mais aceito. Se você usa o Stremio Web de outra origem, adicione-a à lista.
- **Rotas `POST` só da própria página:** `/api/configurations`, `/api/addons/check`, `/api/mega/check` e `/api/drive/*` recusam (`403`) chamadas de navegador com `Origin` ou `Sec-Fetch-Site` de outra origem. Curl, apps nativos e testes sem esses cabeçalhos continuam funcionando.
- **Limite de configurações:** `POST /api/configurations` aceita até `CONFIG_CREATE_LIMIT` criações por IP a cada `CONFIG_CREATE_WINDOW_SECONDS` (padrão 30 por minuto) e responde `429` com `Retry-After` acima disso. Com `0` o limite fica desligado.

## 🛠️ Rodando localmente

### Pré-requisitos

- Python 3.11+
- Git
- Token Real-Debrid opcional

### Instalação

```bash
git clone https://github.com/Daniel-Castro754/TupiStream.git
cd TupiStream

python -m venv venv
```

Windows:

```bash
venv\Scripts\activate
```

Linux/macOS:

```bash
source venv/bin/activate
```

Instale as dependências:

```bash
pip install -r requirements.txt
cp .env.example .env
python -m app.main
```

Depois acesse:

```text
http://localhost:8000/configure
```

### Dependências travadas, lint e auditoria

`requirements.txt` e `requirements-dev.txt` são gerados com versões fixas e hashes (universal: Windows, Linux e Python 3.11+) a partir de `requirements.in` e `requirements-dev.in`. Para atualizar dependências, edite o `.in` correspondente e rode `make lock` (requer `uv`: `pip install uv`); para instalar, `pip install -r requirements.txt` continua valendo.

O CI e o `make lint` rodam `ruff check app tests` completo (regras `E, F, I, UP, B` do `pyproject.toml`), os testes exigem cobertura mínima de 80% (`make test-cov`) e `make audit` (ou `pip-audit -r requirements.txt`) verifica vulnerabilidades conhecidas nas versões travadas.

## 🐳 Docker

```bash
docker build -t tupistream .
docker run -p 8000:8000 -v $(pwd)/data:/app/data tupistream
```

## ☁️ Deploy

### Railway

1. Faça um fork do repositório.
2. Crie um projeto no Railway.
3. Conecte o repositório.
4. Configure `BASE_URL` com a URL pública da aplicação.
5. Faça o deploy usando o Dockerfile existente.

### Render

1. Faça um fork do repositório.
2. Crie um Web Service.
3. Escolha Docker como runtime.
4. Configure `BASE_URL`.
5. Utilize o `render.yaml` incluído no projeto.

## ⚙️ Variáveis de ambiente

| Variável | Padrão | Descrição |
|---|---|---|
| `PORT` | `8000` | Porta HTTP |
| `BASE_URL` | `http://localhost:8000` | URL pública canônica dos links gerados; no valor padrão, deriva da requisição |
| `FORWARDED_ALLOW_IPS` | `127.0.0.1` | IPs/rede do proxy cujos `X-Forwarded-*` são confiáveis (`*` confia em todos) |
| `SCRAPER_HOST_MIN_INTERVAL_SECONDS` | `0.15` | Intervalo mínimo entre requisições do mesmo scraper à mesma origem (`0` desliga) |
| `ENABLE_EZTV` | `false` | Piloto: séries pela API JSON do EZTV (busca pelo número do IMDb) |
| `ENABLE_TPB` | `false` | Piloto: The Pirate Bay pela API JSON do apibay |
| `ENABLE_TORZNAB` | `false` | Piloto: consulta os endpoints Torznab de `TORZNAB_URLS` |
| `TORZNAB_URLS` | vazio | Até 5 URLs de API Torznab com a chave, separadas por `;` |
| `TORZNAB_TIMEOUT_SECONDS` | `6` | Tempo máximo por endpoint Torznab em segundos |
| `ENABLE_PUBLIC_ADDONS` | `false` | Consulta os addons públicos aprovados do catálogo curado |
| `SOURCE_MANIFEST_URL` | vazio | URL https do manifesto remoto assinado (`{"manifest", "signature"}`) |
| `SOURCE_MANIFEST_PUBLIC_KEY` | vazio | Chave pública Ed25519 base64 que verifica o manifesto remoto |
| `SOURCE_MANIFEST_INTERVAL_SECONDS` | `21600` | Intervalo da verificação do manifesto remoto (6 h) |
| `SOURCE_MANIFEST_AUTO_APPROVE` | `false` | Aprova sozinho manifesto remoto válido, sem revisão no painel |
| `PER_SOURCE_CACHE_ENABLED` | `true` | Cache de resultado por fonte, composto pela seleção |
| `SOURCE_CACHE_TTL_SECONDS` | `3600` | Tempo em que o resultado por fonte é considerado fresco |
| `SOURCE_CACHE_STALE_SECONDS` | `10800` | Janela extra em que o resultado vencido é servido e revalidado em segundo plano |
| `SOURCE_TRUST_ENABLED` | `true` | Trust score por fonte (desempate, circuit breaker, budget curto e `/health`) |
| `LOG_LEVEL` | `info` | Nível de log |
| `CACHE_TTL` | `3600` | Tempo de cache em segundos |
| `CACHE_DB_PATH` | `data/cache.db` | Banco SQLite de cache |
| `TMDB_API_KEY` | vazio | Melhora buscas de títulos PT-BR |
| `CORS_ALLOW_ORIGINS` | `https://web.stremio.com` | Origens CORS permitidas, separadas por vírgula (sem `*`) |
| `ALLOWED_HOSTS` | vazio | Hosts extras aceitos além de loopback, IPs, `BASE_URL` e `*.dominio` |
| `CONFIG_CREATE_LIMIT` | `30` | Máximo de configurações criadas por IP na janela (`0` desliga) |
| `CONFIG_CREATE_WINDOW_SECONDS` | `60` | Janela do limite de configurações em segundos |

Variáveis desconhecidas no `.env` são ignoradas, para que uma opção experimental ou removida não impeça o servidor de iniciar.

## 🧠 Arquitetura

```text
Stremio ou Nuvio
  ↓
/stream/{type}/{imdb_id}
  ↓
StreamAggregator
  ├── SQLiteCache
  ├── ApacheTorrentScraper
  ├── ComandoFilmesScraper
  ├── IndexBrScraper
  ├── MicoLeaoScraper
  ├── HDRTorrentScraper
  ├── BrazucaAddonScraper
  ├── ArchiveOrgScraper e YTSScraper
  └── TorrentGalaxyScraper, Torrent1337xScraper e RuTrackerScraper
  ↓
RealDebridService (opcional)
  ↓
Ordenação e rotulagem dos resultados
  ↓
Stremio ou Nuvio
```

## 🗂️ Estrutura

```text
TupiStream/
├── app/
│   ├── main.py
│   ├── manifest.py
│   ├── models/
│   ├── routes/
│   ├── scrapers/
│   └── services/
├── data/
├── .github/
├── Dockerfile
├── railway.json
├── render.yaml
└── requirements.txt
```

## 🤝 Contribuindo

Contribuições são bem-vindas.

Algumas formas de ajudar:

- adicionar novas fontes;
- melhorar os scrapers existentes;
- criar testes automatizados;
- melhorar cache e desempenho;
- revisar segurança e privacidade;
- melhorar documentação e experiência de configuração.

Consulte [`CONTRIBUTING.md`](CONTRIBUTING.md) antes de enviar alterações.

## ➕ Adicionando uma nova fonte

1. Crie `app/scrapers/nova_fonte.py` herdando `BaseScraper`.
2. Implemente `async search(query, imdb_id, type) -> list[TorrentResult]`.
3. Registre o scraper no agregador.
4. Teste falhas, timeouts e resultados duplicados antes de enviar um PR.

## ⚖️ Uso responsável

Tupi Stream é um projeto comunitário de software e não hospeda arquivos de mídia.

Cada usuário é responsável por utilizar o software de acordo com a legislação aplicável e por acessar apenas conteúdo para o qual possua autorização ou direito de acesso.

## 📄 Licença

MIT
