const $ = (s) => document.getElementById(s),
  esc = (s) =>
    String(s).replace(/[&<>"']/g, (x) => "&#" + x.charCodeAt(0) + ";");
const icons = {
  monitor: "M3 4h18v13H3z M8 21h8m-4-4v4",
  down: "m6 9 6 6 6-6",
  left: "m15 6-6 6 6 6",
  right: "m9 6 6 6-6 6",
  up: "M12 20V4m-7 7 7-7 7 7",
  lower: "M12 4v16m7-7-7 7-7-7",
  check: "m4 12 5 5L20 6",
  x: "m6 6 12 12M18 6 6 18",
  menu: "M3 6h18M3 12h18M3 18h18",
  audio: "M3 10v4m4-8v12m5-15v18m5-15v12m4-8v4",
  filter: "M3 6h6m4 0h8M3 18h10m4 0h4M9 4h4v4H9zM13 16h4v4h-4z",
  sources: "m12 3 10 5-10 5L2 8zM2 12l10 5 10-5M2 16l10 5 10-5",
  sort: "M8 6h13M8 12h10M8 18h7M3 4v16m-2-3 2 3 2-3",
  format: "M3 5h18v14H3zM7 9h10M7 13h6",
  file: "M5 3h9l5 5v13H5zM14 3v6h5m-10 4h6m-6 4h4",
  help: "M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0 M9 9a3 3 0 1 1 5 2l-2 2v1M12 17h.01",
  import: "M4 15v5h16v-5M12 3v12m-5-5 5 5 5-5",
  export: "M4 15v5h16v-5M12 15V3m-5 5 5-5 5 5",
  plus: "M4 12h16m-8-8v16",
  refresh: "M3 10a9 9 0 1 1 1 7 M3 4v6h6",
};
const ic = (k) =>
  '<svg class="icon" aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="' +
  icons[k] +
  '"/></svg>';
document
  .querySelectorAll("[data-ic]")
  .forEach((b) => b.insertAdjacentHTML("afterbegin", ic(b.dataset.ic)));

const pages = {
  audio: "Áudio e vídeo",
  filter: "Tamanho e limites",
  sources: "Fontes",
  sort: "Prioridades",
  format: "Texto dos resultados",
};
const modes = [
  [
    "pref",
    "Priorizar PT-BR",
    "Dá preferência ao português do Brasil na ordenação.",
  ],
  [
    "dub",
    "Só dublados em PT-BR",
    "Exige dublagem brasileira indicada pela fonte.",
  ],
  ["br", "Só áudio em PT-BR", "Inclui áudio dual e produções nacionais."],
  ["all", "Qualquer idioma", "Sem preferência de idioma."],
];
const qualities = ["4K", "1080p", "720p", "480p", "Indefinida"],
  codecs = ["H.264", "HEVC", "AV1", "VP9"],
  hdrs = ["SDR", "HDR", "HDR10", "Dolby Vision"],
  channels = ["1.0", "2.0", "5.1", "7.1"],
  sources = [
    "Índice BR",
    "Torrents-CSV",
    "TorrentsDB",
    "BeTor",
    "Brazuca",
    "MicoLeão",
  ],
  sourceMode = ["Principal", "Reserva", "Desligada"];
const priorities = {
  audio: ["Áudio em PT-BR", "Dá preferência a faixas brasileiras."],
  q: ["Resolução", "Usa a resolução preferida e depois a mais alta."],
  seed: ["Disponibilidade", "Mais seeders estimados primeiro."],
  size: ["Tamanho", "Arquivos menores primeiro."],
  src: ["Fonte favorita", "Prioriza uma fonte entre as ativas."],
};
const defaults = {
  audio: "pref",
  res: [...qualities],
  preferred: "1080p",
  codecs: [...codecs],
  hdrs: [...hdrs],
  channels: [...channels],
  maxSize: 0,
  minSeeds: 0,
  unknown: true,
  limit: 30,
  source: Array(14).fill(0),
  backup: 3,
  priority: Object.keys(priorities),
  favorite: 0,
  compact: true,
  showName: true,
  showSource: true,
  showSize: true,
  showSeeds: true,
  showTech: false,
  showFile: false,
  preferHD: false,
  dedup: true,
  formatter: null,
  custom: false,
};
const copy = (o) => JSON.parse(JSON.stringify(o));
const factory = {
  "TV da sala": copy(defaults),
  "Só dublados": { ...copy(defaults), audio: "dub" },
  "Cinema 4K": {
    ...copy(defaults),
    preferred: "4K",
    res: ["4K", "1080p"],
    priority: ["q", "audio", "seed", "size", "src"],
  },
  "Dados móveis": {
    ...copy(defaults),
    res: ["720p", "480p"],
    preferred: "720p",
    maxSize: 1.5,
    priority: ["audio", "size", "q", "seed", "src"],
  },
};
const validName = (n) =>
  typeof n === "string" &&
  n.trim().length > 0 &&
  n.length <= 35 &&
  !Object.hasOwn(Object.prototype, n) &&
  n !== "prototype";
function validate(o) {
  if (!o || typeof o !== "object") throw Error();
  const s = copy(defaults);
  if (o.source?.length === 6) {
    o = {
      ...o,
      source: [...o.source, ...Array(8).fill(0)],
      formatter: null,
      custom: false,
    };
  }
  for (let k of Object.keys(defaults)) {
    if (typeof o[k] !== typeof defaults[k]) throw Error();
    s[k] = o[k];
  }
  for (const [k, list] of Object.entries({
    res: qualities,
    codecs,
    hdrs,
    channels,
    priority: Object.keys(priorities),
  })) {
    if (
      !Array.isArray(s[k]) ||
      !s[k].every((x) => list.includes(x)) ||
      new Set(s[k]).size !== s[k].length
    )
      throw Error();
  }
  if (
    !s.priority.length ||
    s.priority.length !== 5 ||
    !Array.isArray(s.source) ||
    s.source.length !== sources.length ||
    !s.source.every((x) => [0, 1, 2].includes(x)) ||
    !modes.some((m) => m[0] === s.audio) ||
    !s.res.includes(s.preferred)
  )
    throw Error();
  for (const [k, a, b] of [
    ["maxSize", 0, 250],
    ["minSeeds", 0, 1000],
    ["limit", 1, 30],
    ["backup", 0, 10],
    ["favorite", 0, sources.length - 1],
  ])
    if (
      !Number.isFinite(s[k]) ||
      s[k] < a ||
      s[k] > b ||
      (k !== "maxSize" && !Number.isInteger(s[k]))
    )
      throw Error();
  if (s.formatter !== null) s.formatter = validateFormat(s.formatter);
  if (s.custom && !s.formatter) throw Error();
  return s;
}
let profile = "TV da sala",
  profiles = copy(factory),
  page = "audio",
  client = "Nuvio",
  movie = false,
  config,
  registry = [],
  example = null,
  active = { pc: "", tv: "" },
  pending = false;
async function api(path, data) {
  const r = await fetch("/panel/" + path, {
    method: data ? "POST" : "GET",
    headers: { "X-TupiStream": "panel-v2", "Content-Type": "application/json" },
    body: data ? JSON.stringify(data) : undefined,
    cache: "no-store",
  });
  if (!r.ok) {
    const e = await r.json().catch(() => ({}));
    throw Error(
      typeof e.detail === "string"
        ? e.detail
        : "Falha ao acessar o servidor (" + r.status + ").",
    );
  }
  return r.json();
}
async function start() {
  const response = await api("state");
  registry = response.sources;
  example = validateFormat(response.display_example);
  sources.splice(0, sources.length, ...registry.map((x) => x.name));
  const { pc, tv, profiles: saved } = response.state;
  active = { pc, tv };
  for (const [name, obj] of Object.entries(saved))
    if (validName(name)) profiles[name] = validate(obj);
  profile = tv || pc || profile;
  config = copy(profiles[profile]);
  $("save").disabled = false;
  feature();
  render();
  showTargets();
}
function showTargets() {
  $("targets").innerHTML =
    "<span>PC · " +
    esc(active.pc || "Padrão") +
    "</span><span>TV · " +
    esc(active.tv || "Padrão") +
    "</span>";
  $("dest").value =
    active.pc === profile && active.tv !== profile
      ? "pc"
      : active.tv === profile && active.pc !== profile
        ? "tv"
        : "both";
}
function dirty() {
  return JSON.stringify(config) !== JSON.stringify(profiles[profile]);
}
let tid;
function notify(s) {
  $("toast").textContent = s;
  $("toast").hidden = false;
  clearTimeout(tid);
  tid = setTimeout(() => ($("toast").hidden = true), 3400);
}
function modal(title, text) {
  $("dlgtitle").textContent = title;
  $("dlgcontent").innerHTML = text;
  if (!$("modal").open) $("modal").showModal();
  $("modal").scrollTop = 0;
}
function closeDlg() {
  $("modal").close();
}
$("close").onclick = closeDlg;
function nav() {
  $("profiles").innerHTML =
    ic("monitor") + "<span>" + esc(profile) + "</span>" + ic("down");
  $("nav").innerHTML = Object.entries(pages)
    .map(
      ([k, v], i) =>
        (i === 0 ? "<h3>Filtros</h3>" : i === 3 ? "<h3>Resultados</h3>" : "") +
        '<button class="navitem" data-page="' +
        k +
        '" ' +
        (k === page ? 'aria-current="page"' : "") +
        ">" +
        ic(k) +
        (k === "format" ? "Exibição" : v) +
        "</button>",
    )
    .join("");
  $("mobilepage").innerHTML = pages[page] + ic("down");
}
function section(title, body) {
  return '<div class="part"><h2>' + title + "</h2>" + body + "</div>";
}
function label(t, d = "") {
  return (
    "<span><b>" + t + "</b>" + (d ? "<small>" + d + "</small>" : "") + "</span>"
  );
}
function radio(k, items) {
  return items
    .map(
      ([v, t, d]) =>
        '<label class="option"><input type="radio" name="' +
        k +
        '" data-key="' +
        k +
        '" value="' +
        v +
        '" ' +
        (config[k] === v ? "checked" : "") +
        ">" +
        label(t, d) +
        "</label>",
    )
    .join("");
}
function choices(k, values) {
  return (
    '<div class="choose">' +
    values
      .map(
        (v) =>
          '<label><input type="checkbox" data-multi="' +
          k +
          '" value="' +
          v +
          '" ' +
          (config[k].includes(v) ? "checked" : "") +
          ">" +
          ic("check") +
          v +
          "</label>",
      )
      .join("") +
    "</div>"
  );
}
function select(k, t, opts, desc = "", index = false) {
  return (
    '<label class="field">' +
    label(t, desc) +
    '<select data-key="' +
    k +
    '" ' +
    (index ? 'data-idx="1"' : "") +
    ">" +
    opts
      .map(
        (v, i) =>
          '<option value="' +
          (index ? i : v) +
          '" ' +
          (config[k] === (index ? i : v) ? "selected" : "") +
          ">" +
          v +
          "</option>",
      )
      .join("") +
    "</select></label>"
  );
}
function toggle(k, t, d = "") {
  return (
    '<label class="field">' +
    label(t, d) +
    '<input class="switch" type="checkbox" data-key="' +
    k +
    '" ' +
    (config[k] ? "checked" : "") +
    "></label>"
  );
}
function numeric(k, t, d, min, max, step = 1) {
  return (
    '<label class="field">' +
    label(t, d) +
    '<input type="number" data-key="' +
    k +
    '" min="' +
    min +
    '" max="' +
    max +
    '" step="' +
    step +
    '" value="' +
    config[k] +
    '"></label>'
  );
}
function render(focus) {
  nav();
  let body = "";
  if (page === "audio") {
    body =
      "<p>Escolha quais versões podem aparecer na sua lista.</p>" +
      section("Idioma do áudio", radio("audio", modes)) +
      section(
        "Resolução",
        choices("res", qualities) +
          select("preferred", "Mostrar primeiro", config.res) +
          toggle(
            "preferHD",
            "Ocultar resoluções mais baixas",
            "Se houver pelo menos três opções em 1080p ou 4K.",
          ),
      ) +
      section(
        "Compatibilidade",
        '<p>Desmarque os formatos que seu aparelho não reproduz.</p><div class="hint">Codec de vídeo</div>' +
          choices("codecs", codecs) +
          '<div class="hint">Imagem</div>' +
          choices("hdrs", hdrs) +
          '<div class="hint">Canais de áudio</div>' +
          choices("channels", channels),
      );
  }
  if (page === "filter") {
    body =
      "<p>Controle o consumo de dados e o número de opções por título.</p>" +
      section(
        "Por arquivo",
        numeric(
          "maxSize",
          "Tamanho máximo em GB",
          "Use 0 para deixar sem limite.",
          0,
          250,
          0.1,
        ) +
          numeric(
            "minSeeds",
            "Mínimo de seeders",
            "Aplica-se a torrents. Use 0 para desativar.",
            0,
            1000,
          ) +
          toggle(
            "unknown",
            "Aceitar contagem desconhecida",
            "Uma fonte sem medição pode funcionar.",
          ),
      ) +
      section(
        "Lista de resultados",
        numeric(
          "limit",
          "Máximo de opções",
          "Entre 1 e 30, após os filtros e a ordenação.",
          1,
          30,
        ) +
          toggle(
            "dedup",
            "Agrupar arquivos idênticos",
            "Um arquivo em duas fontes ocupa apenas uma linha.",
          ),
      ) +
      '<div class="hint">Seeders são estimativas nesta prévia. O número pode variar ao longo do dia.</div>';
  }
  if (page === "sources") {
    body =
      "<p>Defina quais fontes consultar e quais deixar de reserva.</p>" +
      section(
        "Fontes de torrent",
        sources
          .map(
            (v, i) =>
              '<label class="field">' +
              label(
                esc(v),
                registry[i].enabled === "true"
                  ? esc(registry[i].description)
                  : "Desativada no servidor",
              ) +
              '<select data-src="' +
              i +
              '" ' +
              (registry[i].enabled === "true" ? "" : "disabled") +
              ">" +
              sourceMode
                .map(
                  (m, j) =>
                    '<option value="' +
                    j +
                    '" ' +
                    (j === config.source[i] ? "selected" : "") +
                    ">" +
                    m +
                    "</option>",
                )
                .join("") +
              "</select></label>",
          )
          .join(""),
      ) +
      section(
        "Busca complementar",
        numeric(
          "backup",
          "Quando houver menos de",
          "Quantidade de opções válidas. Zero desativa a reserva.",
          0,
          10,
        ) +
          select(
            "favorite",
            "Fonte favorita",
            sources,
            "A prioridade pode ser alterada em Resultados.",
            true,
          ),
      ) +
      '<p class="hint">As reservas seguem os mesmos filtros. Uma fonte desligada permanece fora da busca.</p>' +
      '<div class="part" id="manifestPanel"><h2>Manifesto de fontes</h2><p class="hint">Carregando…</p></div>';
  }
  if (page === "sort") {
    let active = config.priority.filter(
      (k) => k !== "audio" || config.audio === "pref",
    );
    body =
      "<p>O primeiro critério decide. Em caso de empate, vale o próximo.</p>" +
      section(
        "Ordem de comparação",
        active
          .map(
            (k, i) =>
              '<div class="rule"><span class="order">' +
              (i + 1) +
              "</span>" +
              label(...priorities[k]) +
              [-1, 1]
                .map(
                  (dir) =>
                    '<button class="outline" data-move="' +
                    k +
                    '" data-dir="' +
                    dir +
                    '" aria-label="' +
                    (dir < 0 ? "Subir " : "Descer ") +
                    priorities[k][0] +
                    '" ' +
                    (i + dir < 0 || i + dir >= active.length
                      ? "disabled"
                      : "") +
                    ">" +
                    ic(dir < 0 ? "up" : "lower") +
                    "</button>",
                )
                .join("") +
              "</div>",
          )
          .join("") +
          (active.length < 5
            ? '<p class="hint">O critério de idioma aparece quando você escolhe “Priorizar PT-BR”.</p>'
            : ""),
      ) +
      section(
        "Preferências",
        select("preferred", "Resolução", config.res) +
          select("favorite", "Fonte", sources, "", true),
      ) +
      '<div class="linkrow"><button class="outline" id="orderReset">Restaurar ordem</button></div>';
  }
  if (page === "format") {
    body =
      section(
        "Design dos cartões",
        '<p>Monte o título e as linhas de cada opção, ou importe um design em JSON. Cores, abas e formato dos cartões são do aplicativo.</p><div class="linkrow"><button class="outline" id="loadFormat">' +
          ic("import") +
          'Importar JSON</button><button class="outline" id="exportFormat">' +
          ic("export") +
          'Exportar JSON</button><button class="outline" id="useExample">' +
          ic("format") +
          'Carregar exemplo</button><button class="outline" id="saveExample">' +
          ic("file") +
          'Baixar exemplo</button></div><p id="formatHelp" role="status"></p>' +
          (config.formatter
            ? toggle(
                "custom",
                "Usar design personalizado",
                "Desative para voltar aos controles manuais. O design continua guardado no perfil.",
              )
            : ""),
      ) +
      (config.custom ? designEditor() : "") +
      (config.custom
        ? ""
        : "<p>Personalize as linhas enviadas ao aplicativo. Compare os dois formatos na prévia.</p>" +
          section(
            "Cabeçalho",
            toggle(
              "compact",
              "Destacar áudio e resolução",
              "Desative para colocar a informação de áudio na descrição.",
            ),
          ) +
          section(
            "Informações visíveis",
            toggle("showName", "Título e episódio") +
              toggle("showSize", "Tamanho do arquivo") +
              toggle("showSeeds", "Seeders e tipo de contagem") +
              toggle("showSource", "Fonte de origem") +
              toggle(
                "showTech",
                "Informações técnicas",
                "Formato, codec, imagem e canais de áudio.",
              ) +
              toggle(
                "showFile",
                "Nome original do arquivo",
                "Útil para investigar resultados incorretos.",
              ),
          ) +
          '<div class="linkrow"><button class="outline" data-format="few">Compacto</button><button class="outline" data-format="all">Detalhado</button><button class="outline" id="fromManual">Editar como design</button></div>');
  }
  $("editor").innerHTML = '<h1 tabindex="-1">' + pages[page] + "</h1>" + body;
  if (focus) $("editor").querySelector(focus)?.focus({ preventScroll: true });
  if (page === "sources") loadManifest();
  preview();
}
function manifestChange(change) {
  const kind =
    { added: "nova", removed: "removida", changed: "alterada" }[change.change] ||
    change.change;
  let text =
    "<li><b>" +
    esc(change.name || change.id) +
    "</b> (" +
    esc(change.id) +
    ") — " +
    esc(kind);
  if (change.fields && change.fields.length)
    text += ": " + esc(change.fields.join(", "));
  return text + "</li>";
}
function renderManifest(data) {
  const active = data.active || { sources: [] };
  let html = "<h2>Manifesto de fontes</h2>";
  html +=
    "<p class='hint'>Fontes declarativas aprovadas neste servidor. " +
    (data.configured
      ? "Atualização remota ativa em " +
        esc(data.source_host) +
        (data.auto_approve
          ? " (aprovação automática)."
          : " (aprovação manual).")
      : "Atualização remota não configurada (SOURCE_MANIFEST_URL e SOURCE_MANIFEST_PUBLIC_KEY).") +
    "</p>";
  if (data.last_check_at)
    html +=
      "<p class='hint'>Última verificação: " +
      esc(new Date(data.last_check_at * 1000).toLocaleString()) +
      "</p>";
  if (data.last_error)
    html += "<p class='hint'>Último erro: " + esc(data.last_error) + "</p>";
  if (active.sources.length) {
    html +=
      "<div class='hint'>Ativas (versão " +
      esc(active.version) +
      (active.from_remote ? ", remota" : ", empacotada") +
      ")</div><ul>" +
      active.sources
        .map(
          (s) =>
            "<li><b>" +
            esc(s.name) +
            "</b> (" +
            esc(s.id) +
            ") — " +
            esc(s.host) +
            (s.enabled ? "" : " · desligada") +
            "</li>",
        )
        .join("") +
      "</ul>";
  } else {
    html += "<p class='hint'>Nenhuma fonte declarativa ativa.</p>";
  }
  if (data.pending) {
    html +=
      "<div class='hint'>Alterações pendentes (v" +
      esc(data.pending.version) +
      ")</div>";
    html += data.pending.diff.length
      ? "<ul>" + data.pending.diff.map(manifestChange).join("") + "</ul>"
      : "<p class='hint'>Sem diferenças de conteúdo.</p>";
    html +=
      "<div class='linkrow'><button class='primary' data-manifest='approve'>Aprovar</button><button class='outline' data-manifest='discard'>Descartar</button></div>";
  }
  html +=
    "<div class='linkrow'><button class='outline' data-manifest='refresh'" +
    (data.configured ? "" : " disabled") +
    ">" +
    ic("refresh") +
    "Verificar agora</button></div>";
  return html;
}
async function loadManifest() {
  const box = $("manifestPanel");
  if (!box) return;
  try {
    box.innerHTML = renderManifest(await api("manifest"));
  } catch (e) {
    box.innerHTML =
      "<h2>Manifesto de fontes</h2><p class='hint'>" + esc(e.message) + "</p>";
  }
}
async function manifestAction(action) {
  try {
    if (
      action === "approve" &&
      !confirm("Aprovar o manifesto pendente e ativar as fontes?")
    )
      return;
    await api("manifest/" + action, {});
    notify(
      action === "approve"
        ? "Manifesto aprovado"
        : action === "discard"
          ? "Manifesto descartado"
          : "Verificação concluída",
    );
  } catch (e) {
    notify(e.message);
  }
  loadManifest();
}
function art() {
  let stars = "";
  for (let i = 1; i < 120; i++)
    stars +=
      '<circle fill="white" cx="' +
      ((i * 71.59) % 548) +
      '" cy="' +
      ((i * i * 6.79) % 175) +
      '" r="' +
      (i % 4 === 0 ? 0.98 : 0.48) +
      '" opacity="' +
      (0.25 + (i % 6) / 10) +
      '"/>';
  let rings = "";
  for (let i = 0; i < 21; i++) {
    let d = "";
    for (let j = 0; j <= 90; j++) {
      const t = (j * Math.PI) / 45,
        r =
          11 +
          i * 4.55 +
          Math.sin(t * 8 + i / 2) * 3.6 +
          Math.sin(t * 21 + 1.1 * i) * 2.4;
      d +=
        (j ? "L" : "M") +
        (r * Math.cos(t)).toFixed(1) +
        " " +
        (r * Math.sin(t)).toFixed(1);
    }
    rings +=
      '<path d="' +
      d +
      '" fill="none" stroke="' +
      ["#dafc8b", "#a6ed37", "#1cbf67", "#c5ff52", "#e2fa90"][i % 5] +
      '" stroke-width="' +
      (1.1 + 0.97 * (i % 4)) +
      '"/>';
  }
  return (
    '<svg class="scene" viewBox="0 0 550 225" preserveAspectRatio="xMidYMid slice" aria-hidden="true"><defs><linearGradient id="sky" x2="0" y2="1"><stop stop-color="' +
    (movie ? "#111c30" : "#072533") +
    '"/><stop offset="1" stop-color="' +
    (movie ? "#c59061" : "#026e69") +
    '"/></linearGradient><linearGradient id="fog" x2=".2" y2="1"><stop stop-color="#05101b" stop-opacity="0"/><stop offset="1" stop-color="#060e16" stop-opacity=".92"/></linearGradient><radialGradient id="glow"><stop stop-color="#daff82"/><stop offset=".56" stop-color="#75fc4b"/><stop offset="1" stop-color="#0ca760" stop-opacity="0"/></radialGradient><radialGradient id="gold"><stop offset=".45" stop-color="#45362f"/><stop offset=".51" stop-color="#ffe4b8"/><stop offset=".6" stop-color="#ebae6b" stop-opacity=".6"/><stop offset="1" stop-color="#df9856" stop-opacity="0"/></radialGradient></defs><path d="M0 0h550v225H0z" fill="url(#sky)"/>' +
    stars +
    (movie
      ? '<g transform="translate(351 103) rotate(-13)"><circle r="159" fill="url(#gold)"/><circle r="74" fill="#0a0e14"/><ellipse rx="270" ry="15" fill="#ffe1c3" opacity=".45"/><ellipse rx="275" ry="5" fill="#fff3d9"/><ellipse rx="188" ry="22" stroke="#ffe2b6" stroke-width="2" fill="none"/></g>'
      : '<path d="M0 175 57 82l27 33L123 65l39 42 23-22 102 64 91-77 50 42 27-40 27 10 68-38v179H0Z" fill="#11534f"/><path d="M0 147 72 129 55 144 160 116 135 143 262 117 281 169 401 105 550 89V225H0Z" fill="#103c47"/><g transform="translate(372 115) rotate(22) scale(.69 1)"><circle r="163" fill="url(#glow)"/><circle r="94" fill="#47ce53"/>' +
        rings +
        '</g><g fill="#092631"><path d="M0 156 76 159 164 152 287 173 393 160 450 136 480 149 550 95V225H0Z"/><path d="m88 155-6-69-12 12 8-20-11 5 14-22-7 5 13-29 11 25-6-2 14 22-13-6 11 24-13-11 6 74ZM501 138l-1-42-11 7 8-17-7 3 14-32 11 30-7-4 12 24-13-10 3 45Z"/></g>') +
    '<path d="M0 0h550v225H0z" fill="url(#fog)"/></svg>'
  );
}
function feature() {
  $("feature").innerHTML =
    art() +
    '<div class="flip"><button data-flip aria-label="Título anterior">' +
    ic("left") +
    '</button><button data-flip aria-label="Próximo título">' +
    ic("right") +
    "</button></div><h2>" +
    (movie ? "Interestelar" : "Rick e Morty") +
    "</h2><p>" +
    (movie ? "2014 · 2h 49min" : "T07 E01 · How Poopy Got His Poop Back") +
    "</p>";
}

const samples = [
  ["dual", "1080p", 1.39, 3, 0, "H.264", "SDR", "5.1", "WEB-DL", 1],
  ["na", "1080p", 1.33, 106, 1, "H.264", "SDR", "2.0", "WEB-DL", 2],
  ["na", "1080p", 1.5, 72, 2, "H.264", "SDR", "5.1", "BluRay", 3],
  ["dub", "1080p", 1.65, 19, 3, "HEVC", "SDR", "5.1", "BluRay", 4],
  ["dub", "720p", 0.71, 38, 2, "H.264", "SDR", "2.0", "WEB-DL", 5],
  ["en", "4K", 3.2, 82, 2, "HEVC", "HDR10", "5.1", "WEB-DL", 6],
  ["dub", "4K", 4.1, 6, 1, "HEVC", "Dolby Vision", "7.1", "WEB-DL", 7],
  ["na", "480p", 0.31, 11, 3, "H.264", "SDR", "2.0", "WEBRip", 8],
  ["pt", "Indefinida", 0.89, null, 2, "AV1", "SDR", "2.0", "WEB-DL", 9],
  ["dual", "1080p", 1.39, 3, 1, "H.264", "SDR", "5.1", "WEB-DL", 1],
  ["dub", "1080p", 1.26, 32, 4, "AV1", "SDR", "5.1", "WEB-DL", 10],
  ["dub", "720p", 0.64, null, 4, "H.264", "SDR", "2.0", "WEB-DL", 11],
];
const films = [
  ["dub", "1080p", 2.77, 16, 2, "H.264", "SDR", "5.1", "BluRay", 1],
  ["dual", "720p", 1.55, 17, 0, "H.264", "SDR", "5.1", "WEB-DL", 2],
  ["dual", "1080p", 2.79, 1, 0, "H.264", "SDR", "5.1", "BluRay", 3],
  ["dual", "1080p", 2.79, 1, 5, "H.264", "SDR", "5.1", "BluRay", 3],
  ["en", "4K", 11.3, 168, 1, "HEVC", "HDR10", "7.1", "BluRay", 4],
  ["dub", "4K", 7.48, 11, 3, "HEVC", "HDR10", "5.1", "WEB-DL", 5],
  ["dub", "1080p", 2.9, null, 5, "H.264", "SDR", "5.1", "BluRay", 6],
  ["na", "4K", 6.1, 75, 2, "HEVC", "Dolby Vision", "5.1", "WEB-DL", 7],
  ["na", "720p", 1.33, 52, 2, "AV1", "SDR", "2.0", "WEBRip", 8],
  ["dub", "480p", 0.81, 26, 4, "H.264", "SDR", "2.0", "WEBRip", 9],
];
const language = {
  dual: "Dual PT-BR/EN",
  dub: "Dublado PT-BR",
  en: "Inglês",
  pt: "Português PT",
  na: "Áudio não informado",
};
const isBR = (x) => ["dual", "dub"].includes(x.l);
const size = (x) =>
  x.gb.toLocaleString("pt-BR", { minimumFractionDigits: 2 }) + " GB";
const seeding = (x) =>
  x.seeds === null
    ? "Seeders desconhecidos"
    : x.seeds + (x.seeds === 1 ? " seeder est." : " seeders est.");
const title = () => (movie ? "Interestelar (2014)" : "Rick e Morty · T07 E01");
const qLabel = (x) => (x.q === "Indefinida" ? "Resolução desconhecida" : x.q);
function applyRules() {
  const c = config,
    raw = (movie ? films : samples).map(
      ([l, q, gb, seeds, src, codec, hdr, ch, format, id]) => ({
        l,
        q,
        gb,
        seeds,
        src,
        codec,
        hdr,
        ch,
        format,
        id,
        sources: [src],
      }),
    ),
    hidden = [],
    kept = [];
  function reject(x, why) {
    hidden.push({ x, why });
  }
  function test(x) {
    if (c.audio === "dub" && x.l !== "dub")
      return "Dublagem PT-BR não indicada";
    if (c.audio === "br" && !isBR(x)) return "Sem indicação de áudio PT-BR";
    if (!c.res.includes(x.q)) return "Resolução excluída";
    if (!c.codecs.includes(x.codec)) return "Codec " + x.codec + " excluído";
    if (!c.hdrs.includes(x.hdr)) return x.hdr + " excluído";
    if (!c.channels.includes(x.ch)) return "Áudio " + x.ch + " excluído";
    if (c.maxSize && x.gb > c.maxSize) return "Excede o limite de tamanho";
    if (x.seeds === null && !c.unknown) return "Sem dados de seeders";
    if (x.seeds !== null && x.seeds < c.minSeeds) return "Poucos seeders";
  }
  function add(x) {
    const reason = test(x);
    if (reason) {
      reject(x, reason);
      return;
    }
    const dupe = c.dedup && kept.find((v) => v.id === x.id);
    if (dupe) {
      dupe.sources.push(x.src);
      reject(x, "Arquivo idêntico agrupado");
      return;
    }
    kept.push(x);
  }
  raw
    .filter((x) => c.source[x.src] === 2)
    .forEach((x) => reject(x, "Fonte desligada"));
  raw.filter((x) => c.source[x.src] === 0).forEach(add);
  const backup = kept.length < c.backup;
  raw
    .filter((x) => c.source[x.src] === 1)
    .forEach((x) => (backup ? add(x) : reject(x, "Reserva não acionada")));
  const enough =
    c.preferHD && kept.filter((x) => ["4K", "1080p"].includes(x.q)).length >= 3;
  const scores = {
    audio: (x) => (c.audio === "pref" && !isBR(x) ? 1 : 0),
    q: (x) => (x.q === c.preferred ? -1 : qualities.indexOf(x.q)),
    size: (x) => x.gb,
    src: (x) => (x.sources.includes(c.favorite) ? 0 : 1),
    seed: (x) => (x.seeds === null ? 1 : -x.seeds),
  };
  const list = kept
    .filter((x) => {
      if (enough && ["720p", "480p"].includes(x.q)) {
        reject(x, "Já há três opções em Full HD ou 4K");
        return false;
      }
      return true;
    })
    .sort((a, b) => {
      for (let k of c.priority) {
        let d = scores[k](a) - scores[k](b);
        if (d) return d;
      }
      return a.id - b.id;
    });
  list.slice(c.limit).forEach((x) => reject(x, "Limite da lista atingido"));
  return { list: list.slice(0, c.limit), hidden, backup };
}
function result(x) {
  const c = config,
    info = [
      c.showSize && size(x),
      c.showSeeds && seeding(x),
      c.showSource && x.sources.map((i) => sources[i]).join(" + "),
    ]
      .filter(Boolean)
      .join(" · ");
  const technical = [x.format, x.codec, x.hdr, x.ch].join(" · ");
  const lang =
    '<span class="' +
    (isBR(x) ? "accent" : "") +
    '">' +
    language[x.l] +
    "</span>";
  const filename =
    (movie ? "Interestelar.2014" : "Rick.and.Morty.S07E01") +
    "." +
    x.q +
    "." +
    x.format +
    "." +
    x.codec +
    "." +
    x.ch +
    ".mkv";
  const heading =
    client === "Nuvio"
      ? "Tupi Stream · " + (c.compact ? lang + " · " : "") + qLabel(x)
      : "Tupi Stream<br>" + qLabel(x);
  const sub = [
    (client === "Stremio" || !c.compact) && lang,
    c.showName && title(),
  ]
    .filter(Boolean)
    .join(" · ");
  return (
    '<article class="source"><div class="headline">' +
    heading +
    "</div><div>" +
    (sub ? '<div class="sub">' + sub + "</div>" : "") +
    (info ? '<div class="meta">' + info + "</div>" : "") +
    (c.showTech ? '<div class="extra">' + technical + "</div>" : "") +
    (c.showFile ? '<div class="extra">' + filename + "</div>" : "") +
    "</div></article>"
  );
}
function preview() {
  const { list, hidden } = applyRules();
  const generation = ++previewId;
  $("saveNote").textContent = dirty()
    ? "Alterações locais pendentes"
    : "Servidor local";
  $("discard").disabled = !dirty();
  document
    .querySelectorAll("[data-client]")
    .forEach((b) =>
      b.setAttribute("aria-pressed", String(b.dataset.client === client)),
    );
  $("results").className = client.toLowerCase();
  // Com design próprio, a lista anterior fica até a resposta, sem piscar.
  if (!config.custom || !list.length) $("results").innerHTML =
    list.map(result).join("") ||
    '<div class="empty"><h2>Nenhuma opção compatível</h2><p>Veja quais regras eliminaram os resultados antes de alterar o perfil.</p><button class="outline" data-why>Revisar exclusões</button></div>';
  $("count").textContent =
    list.length + (list.length === 1 ? " opção" : " opções");
  $("diagnose").innerHTML =
    hidden.length +
    (hidden.length === 1 ? " oculta" : " ocultas") +
    ic("right");
  if (config.custom && list.length) customPreview(list, generation);
  $("jump").textContent = "Prévia (" + list.length + ") ↓";
}
function diagnosis() {
  let { hidden, backup } = applyRules(),
    by = {};
  for (let h of hidden) (by[h.why] ??= []).push(h.x);
  modal(
    "O que ficou de fora?",
    "<p>" +
      (backup ? "Busca de reserva acionada." : "Busca de reserva inativa.") +
      " Cada linha mostra a primeira regra aplicada.</p>" +
      (hidden.length
        ? Object.entries(by)
            .map(
              ([why, items]) =>
                '<div class="item"><b>' +
                items.length +
                " × " +
                esc(why) +
                "</b>" +
                items
                  .map(
                    (x) =>
                      "<small>" +
                      [sources[x.src], x.q, language[x.l], size(x)].join(
                        " · ",
                      ) +
                      "</small>",
                  )
                  .join("") +
                "</div>",
            )
            .join("")
        : "<p>Todos os exemplos estão visíveis.</p>") +
      '<p class="small">As entradas agrupadas continuam representadas pelo mesmo arquivo na lista.</p>',
  );
}
function chooseProfile() {
  modal(
    "Perfil de reprodução",
    "<p>Salve antes de trocar se quiser manter as alterações.</p>" +
      Object.keys(profiles)
        .map(
          (n) =>
            '<button data-profile="' +
            esc(n) +
            '">' +
            ic(n === profile ? "check" : "monitor") +
            esc(n) +
            "</button>",
        )
        .join("") +
      '<button class="outline" data-clone>' +
      ic("plus") +
      "Duplicar perfil atual</button>",
  );
}
function useProfile(name) {
  if (dirty() && name !== profile) {
    modal(
      "Trocar de perfil?",
      "<p>Há alterações pendentes em " +
        esc(profile) +
        '.</p><button class="primary" id="saveSwitch">Salvar e trocar</button><button id="dropSwitch">Descartar alterações e trocar</button>',
    );
    $("saveSwitch").onclick = () => {
      save().then((ok) => {
        if (ok) switchTo(name);
      });
    };
    $("dropSwitch").onclick = () => switchTo(name);
  } else if (name === profile) closeDlg();
  else switchTo(name);
}
function switchTo(name) {
  profile = name;
  config = copy(profiles[profile]);
  closeDlg();
  render();
  showTargets();
}
async function save() {
  if (pending || !config) return false;
  pending = true;
  $("save").disabled = true;
  try {
    const next = { ...active },
      dest = $("dest").value;
    if (dest === "none" && Object.values(active).includes(profile)) {
      notify(
        "Duplique o perfil para guardar sem alterar os dispositivos atuais.",
      );
      return false;
    }
    if (config.formatter) config.formatter = validateFormat(config.formatter);
    const updated = { ...profiles, [profile]: copy(config) };
    for (const key of ["pc", "tv"]) {
      if (dest === "both" || dest === key) next[key] = profile;
      else if (dest !== "none" && next[key] === profile && dirty()) {
        let name = profile.slice(0, 21) + " (" + key.toUpperCase() + ")",
          i = 1;
        while (Object.hasOwn(updated, name))
          name =
            profile.slice(0, 21) + " (" + key.toUpperCase() + " " + i++ + ")";
        updated[name] = copy(profiles[profile]);
        next[key] = name;
      }
    }
    await api("state", { profiles: updated, ...next });
    profiles = updated;
    active = next;
    showTargets();
    preview();
    notify("Perfil salvo no servidor. Atualize a lista no aplicativo.");
    return true;
  } catch (e) {
    notify("Não foi possível salvar. " + e.message);
    return false;
  } finally {
    pending = false;
    $("save").disabled = false;
  }
}
function manage() {
  modal(
    "Gerenciar perfis",
    "<p>Os perfis ficam no servidor. Para copiar filtros e exibição juntos, exporte o perfil.</p><button data-clone>" +
      ic("plus") +
      'Duplicar perfil atual</button><button id="download">' +
      ic("import") +
      'Exportar em JSON</button><button id="import">' +
      ic("export") +
      'Importar perfil</button><button id="undoLocal">' +
      ic("refresh") +
      'Desfazer alterações pendentes</button><button id="restore">' +
      ic("refresh") +
      'Carregar valores iniciais</button><p class="small">Para transferir só o formato do texto, use Exibição. O limite é de 24 perfis.</p>',
  );
}
function renameForm(name, opts) {
  modal(
    "Criar perfil",
    '<label>Nome do perfil<input type="text" id="pname" maxlength="35" value="' +
      esc(name) +
      '"></label><p id="msg"></p><button class="primary" id="create">Criar cópia local</button>',
  );
  $("pname").focus();
  $("pname").select();
  $("create").onclick = () => {
    const n = $("pname").value.trim();
    if (!validName(n) || Object.hasOwn(profiles, n)) {
      $("msg").textContent = "Escolha um nome válido e ainda não utilizado.";
      return;
    }
    if (dirty() && opts !== config) {
      $("msg").textContent =
        "Salve as alterações do perfil atual antes de importar.";
      return;
    }
    profiles[n] = copy(opts);
    switchTo(n);
    notify("Perfil criado. Clique em Salvar perfil para gravar.");
  };
}
function guide() {
  modal(
    "Guia do painel",
    "<p>Escolha um perfil, ajuste os filtros e selecione PC, TV ou ambos ao salvar. Atualize a lista de fontes no aplicativo.</p><h3>Exibição</h3><p>Edite o título e as linhas dos cartões ou importe um design em JSON. <b>Carregar exemplo</b> mostra um design pronto para adaptar. As condições usam os dados da fonte. Campos sem dados como cache, legendas e classificações externas ficam vazios. A expressão de idioma do arquivo pode atribuir dublagem a uma faixa em português, sem mudar a filtragem real.</p><h3>Filtros</h3><p>As preferências se aplicam às fontes de torrent habilitadas no link instalado. Credenciais, integrações e instalação ficam na página clássica. Informações técnicas ausentes não são presumidas.</p><h3>Prévia</h3><p>Use as setas para trocar o exemplo e a contagem de opções ocultas para conferir regras. A lista é ilustrativa.</p>",
  );
}
function drawer(on) {
  document.body.classList.toggle("drawer", on);
  $("editor").inert = on;
  $("preview").inert = on;
  document.querySelector("header").inert = on;
  $("mobilebar").inert = on;
  if (on) $("hide").focus();
  else if (innerWidth <= 1050) $("menu").focus({ preventScroll: true });
}
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape" && document.body.classList.contains("drawer"))
    drawer(false);
});
window.addEventListener("resize", () => {
  if (innerWidth > 1050 && document.body.classList.contains("drawer"))
    drawer(false);
});
document.addEventListener("click", (e) => {
  if (
    document.body.classList.contains("drawer") &&
    !$("side").contains(e.target)
  ) {
    drawer(false);
    return;
  }
  const b = e.target.closest("button");
  if (!b) return;
  const d = b.dataset;
  if (b.closest("#side") && document.body.classList.contains("drawer"))
    drawer(false);
  if (b.id === "menu" || b.id === "mobilepage") {
    drawer(true);
    return;
  }
  if (b.id === "jump") {
    $("preview").scrollIntoView();
    return;
  }
  if (b.id === "loadFormat") {
    $("formatFile").click();
    return;
  }
  if (b.id === "exportFormat") {
    exportFormat();
    return;
  }
  if (b.id === "useExample") {
    replaceDesign(example, "Exemplo carregado. Salve o perfil para aplicar.");
    return;
  }
  if (b.id === "saveExample") {
    downloadJson("TupiStream-exemplo-design.json", example);
    return;
  }
  if (b.id === "fromManual") {
    replaceDesign(
      manualDesign(config),
      "Controles convertidos em design. Salve o perfil para aplicar.",
    );
    return;
  }
  if (b.id === "toLines") {
    convertToLines();
    return;
  }
  if (d.line) {
    editLines(d.line, Number(d.i));
    return;
  }
  if (d.page) {
    page = d.page;
    render("h1");
    window.scrollTo(0, 0);
    return;
  }
  if (d.manifest) {
    manifestAction(d.manifest);
    return;
  }
  if (d.client) {
    client = d.client;
    preview();
    return;
  }
  if (d.flip !== undefined) {
    movie = !movie;
    let i = Array.from(document.querySelectorAll("[data-flip]")).indexOf(b);
    feature();
    preview();
    document.querySelectorAll("[data-flip]")[i].focus({ preventScroll: true });
    return;
  }
  if (d.move) {
    let arr = config.priority,
      keys = arr.filter((k) => k !== "audio" || config.audio === "pref"),
      i = arr.indexOf(d.move),
      j = arr.indexOf(keys[keys.indexOf(d.move) + Number(d.dir)]);
    if (j < 0) return;
    [arr[i], arr[j]] = [arr[j], arr[i]];
    render();
    let c = Array.from(document.querySelectorAll("[data-move]")).filter(
      (el) => el.dataset.move === d.move && !el.disabled,
    );
    (c.find((el) => el.dataset.dir === d.dir) || c[0])?.focus({
      preventScroll: true,
    });
    return;
  }
  if (d.format) {
    const full = d.format === "all";
    Object.assign(config, {
      compact: true,
      showName: true,
      showSeeds: true,
      showSource: true,
      showSize: true,
      showTech: full,
      showFile: full,
    });
    render('[data-format="' + d.format + '"]');
    return;
  }
  if (d.profile) {
    useProfile(d.profile);
    return;
  }
  if (d.clone !== undefined) {
    renameForm(profile + " (cópia)", config);
    return;
  }
  if (d.why !== undefined || b.id === "diagnose") {
    diagnosis();
    return;
  }
  switch (b.id) {
    case "profiles":
      chooseProfile();
      break;
    case "guide":
      guide();
      break;
    case "files":
      manage();
      break;
    case "save":
      save();
      break;
    case "discard":
    case "undoLocal":
      config = copy(profiles[profile]);
      render();
      closeDlg();
      break;
    case "orderReset":
      config.priority = [...defaults.priority];
      render("#orderReset");
      break;
    case "restore":
      config = copy(
        Object.hasOwn(factory, profile) ? factory[profile] : defaults,
      );
      closeDlg();
      render();
      notify("Revise e salve para confirmar.");
      break;
    case "download": {
      const a = document.createElement("a");
      a.href = URL.createObjectURL(
        new Blob(
          [
            JSON.stringify(
              {
                schema: "tupistream-preview/2",
                name: profile,
                settings: config,
              },
              null,
              2,
            ),
          ],
          { type: "application/json" },
        ),
      );
      a.download = "TupiStream-perfil.json";
      a.click();
      setTimeout(() => URL.revokeObjectURL(a.href), 2500);
      break;
    }
    case "import":
      $("upload").click();
      break;
  }
});
$("upload").onchange = async (e) => {
  let f = e.target.files[0];
  if (!f) return;
  e.target.value = "";
  try {
    if (f.size > 60000) throw Error();
    let data = JSON.parse(await f.text());
    if (data.schema !== "tupistream-preview/2" || !validName(data.name))
      throw Error();
    renameForm(
      data.name + (Object.hasOwn(profiles, data.name) ? " 2" : ""),
      validate(data.settings),
    );
  } catch {
    modal(
      "Arquivo incompatível",
      "<p>Selecione um JSON exportado por este painel. O perfil atual foi preservado.</p>",
    );
  }
};
$("editor").addEventListener("change", (e) => {
  const el = e.target,
    { key, multi, src } = el.dataset;
  if (el.id === "insertBlock") {
    insertBlock(el);
    return;
  }
  if (el.dataset.design) return;
  if (multi) {
    const vals = Array.from(
      document.querySelectorAll('[data-multi="' + multi + '"]:checked'),
      (t) => t.value,
    );
    if (!vals.length) {
      el.checked = true;
      notify("Mantenha pelo menos uma opção.");
      return;
    }
    config[multi] = vals;
    if (multi === "res") {
      if (!vals.includes(config.preferred)) config.preferred = vals[0];
      render('[data-multi="res"][value="' + el.value + '"]');
      return;
    }
  } else if (src !== undefined) config.source[Number(src)] = Number(el.value);
  else if (key) {
    if (el.type === "number") {
      if (!el.value || !el.validity.valid) {
        el.value = config[key];
        notify("Use um valor válido entre " + el.min + " e " + el.max + ".");
        return;
      }
      config[key] = Number(el.value);
    } else
      config[key] =
        el.type === "checkbox"
          ? el.checked
          : el.dataset.idx
            ? Number(el.value)
            : el.value;
  }
  if (key === "custom") {
    render("[data-key=custom]");
    return;
  }
  preview();
});

let previewId = 0;
// Trechos prontos do editor. Mantenha em JSON: tests/test_display_design.py valida cada um.
const BLOCKS = [
  ["Título", "{stream.title}"],
  ["Ano", "{stream.year}"],
  ["Temporada e episódio", "{stream.seasonEpisode::join(' ')}"],
  ["Resolução", "{stream.resolutionLabel}"],
  ["HDR", "{stream.hdr::join(' ')}"],
  ["Idiomas", "{stream.languageNames::join(' / ')}"],
  ["Bandeiras de idioma", "{stream.languageEmojis::join(' ')}"],
  ["Resumo do áudio", "{stream.audioLabel}"],
  ["Tamanho", "{stream.size}"],
  ["Seeders", "{stream.seedersLabel}"],
  ["Fonte", "{stream.indexer}"],
  ["Dados técnicos", "{stream.technical::join(' · ')}"],
  ["Nome do arquivo", "{stream.filename}"],
  ["Nome do addon", "{addon.name}"]
];
const CONDITIONS = [
  ["Só em 4K", "stream.resolutionLabel::=4K"],
  ["Só com HDR", "stream.hdr::exists"],
  ["Só dublado", "stream.dubbed::istrue"],
  ["Só áudio dual", "stream.dual::istrue"],
  ["Mais de 50 seeders", "stream.seeders::>50"],
  ["Só via debrid", "stream.type::=debrid"],
  ["Só em séries", "stream.seasonEpisode::exists"],
  ["Só em filmes", "stream.seasonEpisode::exists::isfalse"]
];
const MAX_LINES = 12;
let designField = { field: "text", i: 0 };

function validateFormat(model) {
  const fail = (message) => {
    throw Error(message);
  };
  const only = (obj, keys, where) => {
    if (!obj || typeof obj !== "object" || Array.isArray(obj))
      fail(where + " precisa ser um objeto JSON.");
    const extra = Object.keys(obj).find((k) => !keys.includes(k));
    if (extra) fail(where + " tem um campo desconhecido, " + extra + ".");
  };
  const text = (value, max, where) => {
    if (typeof value !== "string" || !value.trim()) fail(where + " está sem texto.");
    if ([...value].length > max) fail(where + " passa de " + max + " caracteres.");
    return value;
  };
  if (model?.schema)
    fail("Este arquivo é um perfil completo. Importe em Gerenciar perfis.");
  if (!model || !(Object.hasOwn(model, "lines") || Object.hasOwn(model, "version"))) {
    only(model, ["name", "description"], "O modelo");
    return {
      name: text(model.name, 8192, "O campo name"),
      description: text(model.description, 8192, "O campo description"),
    };
  }
  only(model, ["version", "name", "lines"], "O design");
  if (model.version !== 1) fail("O design precisa de version com o valor 1.");
  if (!Array.isArray(model.lines) || model.lines.length > MAX_LINES)
    fail("O design precisa de lines, uma lista com até " + MAX_LINES + " linhas.");
  return {
    version: 1,
    name: text(model.name, 1024, "O título"),
    lines: model.lines.map((line, i) => {
      const where = "A linha " + (i + 1);
      only(line, ["icon", "text", "when"], where);
      const out = {};
      if (line.icon) {
        out.icon = text(line.icon, 16, "O ícone da linha " + (i + 1));
      }
      out.text = text(line.text, 1024, where);
      if (line.when) out.when = text(line.when, 512, "A condição da linha " + (i + 1));
      return out;
    }),
  };
}
function manualDesign(c) {
  const audio =
    '{stream.audioLabel::exists["{stream.audioLabel}"||"Áudio não informado"]}';
  const year =
    '{stream.seasonEpisode::exists::isfalse::and::stream.year::exists[" ({stream.year})"||""]}';
  const join = (...parts) => parts.filter(Boolean).join(" · ");
  return {
    version: 1,
    name: join(
      "{addon.name}",
      c.compact && audio,
      "{stream.resolutionLabel}",
      '{stream.type::=debrid["RD"||""]}',
    ),
    lines: [
      join(
        !c.compact && audio,
        c.showName && "{stream.title}" + year,
        c.showName && "{stream.seasonEpisode::join(' ')}",
      ),
      join(
        c.showSize && "{stream.size}",
        c.showSeeds && "{stream.seedersLabel}",
        c.showSource && "{stream.indexer}",
      ),
      c.showTech && "{stream.technical::join(' · ')}",
      c.showFile && "{stream.filename}",
    ]
      .filter(Boolean)
      .map((text) => ({ text })),
  };
}
function designEditor() {
  const f = config.formatter;
  if (!f.lines)
    return section(
      "Modelo importado",
      '<p>Este modelo usa o formato de texto livre. Converta para editar linha por linha.</p><details><summary>Ver modelo</summary><pre id="modelPreview">' +
        esc(JSON.stringify(f, null, 2)) +
        '</pre></details><div class="linkrow"><button class="outline" id="toLines">Converter em linhas</button></div>',
    );
  const act = (what, i, icon, text, off) =>
    '<button class="outline" data-line="' +
    what +
    '" data-i="' +
    i +
    '" aria-label="' +
    text +
    " linha " +
    (i + 1) +
    '" ' +
    (off ? "disabled" : "") +
    ">" +
    ic(icon) +
    "</button>";
  const condition = (line, i) => {
    const known = CONDITIONS.some(([, expr]) => expr === line.when);
    return (
      '<select data-design="when" data-i="' +
      i +
      '" aria-label="Quando mostrar a linha ' +
      (i + 1) +
      '"><option value="">Mostrar sempre que houver dado</option>' +
      [
        ...CONDITIONS,
        ...(line.when && !known ? [["Condição do JSON", line.when]] : []),
      ]
        .map(
          ([name, expr]) =>
            '<option value="' +
            esc(expr) +
            '" ' +
            (line.when === expr ? "selected" : "") +
            ">" +
            esc(name) +
            "</option>",
        )
        .join("") +
      "</select>"
    );
  };
  return section(
    "Título e linhas",
    '<label class="designname"><b>Título do cartão</b><input type="text" data-design="name" maxlength="1024" spellcheck="false" value="' +
      esc(f.name) +
      '"></label>' +
      f.lines
        .map(
          (line, i) =>
            '<div class="designline"><input type="text" class="designicon" data-design="icon" data-i="' +
            i +
            '" maxlength="16" aria-label="Ícone da linha ' +
            (i + 1) +
            '" value="' +
            esc(line.icon || "") +
            '"><input type="text" data-design="text" data-i="' +
            i +
            '" maxlength="1024" spellcheck="false" aria-label="Texto da linha ' +
            (i + 1) +
            '" value="' +
            esc(line.text) +
            '"><div class="designtools">' +
            condition(line, i) +
            act("up", i, "up", "Subir", i === 0) +
            act("down", i, "lower", "Descer", i === f.lines.length - 1) +
            act("remove", i, "x", "Remover", false) +
            "</div></div>",
        )
        .join("") +
      '<div class="linkrow"><button class="outline" data-line="add" data-i="' +
      f.lines.length +
      '" ' +
      (f.lines.length >= MAX_LINES ? "disabled" : "") +
      ">" +
      ic("plus") +
      'Adicionar linha</button><select id="insertBlock" aria-label="Inserir informação no campo em edição"><option value="">Inserir informação…</option>' +
      BLOCKS.map(
        ([name, code]) =>
          '<option value="' + esc(code) + '">' + esc(name) + "</option>",
      ).join("") +
      '</select></div><p class="hint">A informação entra no último campo de texto usado. No Windows, abra os emojis com <b>Win + ponto</b>. Linhas sem dado somem junto com o ícone, e separadores · • | sobrando são removidos.</p>',
  );
}
const designInput = (field, i) =>
  document.querySelector(
    '[data-design="' + field + '"]' + (field === "name" ? "" : '[data-i="' + i + '"]'),
  );
function editLines(what, i) {
  const lines = config.formatter.lines;
  let to = i;
  if (what === "add") {
    if (lines.length >= MAX_LINES) return;
    lines.push({ icon: "🎬", text: "{stream.title}" });
  } else if (what === "remove") {
    lines.splice(i, 1);
    to = Math.min(i, lines.length - 1);
  } else {
    to = what === "up" ? i - 1 : i + 1;
    if (to < 0 || to >= lines.length) return;
    [lines[i], lines[to]] = [lines[to], lines[i]];
  }
  designField = { field: to < 0 ? "name" : "text", i: to };
  render();
  const button =
    what === "up" || what === "down"
      ? document.querySelector(
          '[data-line="' + what + '"][data-i="' + to + '"]:enabled',
        )
      : null;
  (button || designInput(designField.field, to))?.focus({ preventScroll: true });
}
function insertBlock(el) {
  const code = el.value;
  el.value = "";
  const field =
    designInput(designField.field, designField.i) || designInput("name");
  if (!code || !field) return;
  field.setRangeText(code, field.selectionStart, field.selectionEnd, "end");
  field.dispatchEvent(new Event("input", { bubbles: true }));
  field.focus({ preventScroll: true });
}
$("editor").addEventListener("focusin", (e) => {
  const { design, i } = e.target.dataset;
  if (design === "name" || design === "text")
    designField = { field: design, i: Number(i || 0) };
});
let designTimer;
$("editor").addEventListener("input", (e) => {
  const { design, i } = e.target.dataset;
  if (!design) return;
  const value = e.target.value;
  if (design === "name") config.formatter.name = value;
  else {
    const line = { ...config.formatter.lines[i], [design]: value };
    // Mesma ordem e mesmos campos da validação, para comparar com o perfil salvo.
    config.formatter.lines[i] = {
      ...(line.icon ? { icon: line.icon } : {}),
      text: line.text,
      ...(line.when ? { when: line.when } : {}),
    };
  }
  clearTimeout(designTimer);
  designTimer = setTimeout(preview, 250);
});
function formatMessage(message, error = false) {
  const field = $("formatHelp");
  if (!field) {
    notify(message);
    return;
  }
  field.className = error ? "error" : "";
  field.textContent = message;
}
function applyDesign(model, message) {
  config.formatter = copy(model);
  config.custom = true;
  designField = { field: "text", i: 0 };
  render();
  notify(message);
}
function replaceDesign(model, message) {
  if (!config.formatter) {
    applyDesign(model, message);
    return;
  }
  modal(
    "Substituir o design atual?",
    '<p>O design deste perfil será trocado na tela. Exporte antes se quiser guardar uma cópia.</p><button class="primary" id="confirmDesign">Substituir</button>',
  );
  $("confirmDesign").onclick = () => {
    closeDlg();
    applyDesign(model, message);
  };
}
async function convertToLines() {
  const cfg = config;
  const { name, description } = config.formatter;
  try {
    // Variáveis e condições não contêm quebras, então cada linha é independente.
    const model = validateFormat({
      version: 1,
      name: name.replace(/\s*\n\s*/g, " "),
      lines: description
        .split(/\r?\n/)
        .filter((s) => s.trim())
        .map((text) => ({ text })),
    });
    await api("preview", { formatter: model, rows: [{}] });
    if (config !== cfg) return;
    applyDesign(model, "Modelo convertido em linhas. Salve o perfil para aplicar.");
  } catch (err) {
    formatMessage("Não foi possível converter. " + err.message, true);
  }
}
function downloadJson(filename, data) {
  const link = document.createElement("a");
  link.href = URL.createObjectURL(
    new Blob([JSON.stringify(data, null, 2) + "\n"], { type: "application/json" }),
  );
  link.download = filename;
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 2500);
}
async function exportFormat() {
  try {
    const model = validateFormat(
      config.custom ? config.formatter : manualDesign(config),
    );
    // O servidor confere as variáveis para o arquivo poder ser reimportado.
    await api("preview", { formatter: model, rows: [{}] });
    downloadJson("TupiStream-design.json", model);
    formatMessage("");
  } catch (err) {
    formatMessage("Não foi possível exportar. " + err.message, true);
  }
}
$("formatFile").onchange = async (e) => {
  const file = e.target.files[0];
  e.target.value = "";
  if (!file) return;
  const cfg = config;
  try {
    if (file.size > 65536) throw Error("O limite de importação é 64 KB.");
    const fmt = validateFormat(
      JSON.parse((await file.text()).replace(/^\uFEFF/, "")),
    );
    await api("preview", { formatter: fmt, rows: [{}] });
    if (config !== cfg) return;
    applyDesign(fmt, "Design importado. Salve o perfil para aplicar.");
  } catch (err) {
    formatMessage(
      err instanceof SyntaxError
        ? "JSON inválido. O design anterior foi preservado."
        : err.message,
      true,
    );
  }
};
async function customPreview(list, generation) {
  const rows = list.map((x) => {
    const langs = {
      dub: ["pt-br"],
      dual: ["pt-br", "en"],
      en: ["en"],
      pt: ["pt-pt"],
      na: [],
    }[x.l];
    const fields = {
      type: "p2p",
      resolution: x.q === "Indefinida" ? null : x.q === "4K" ? "2160p" : x.q,
      quality: x.format,
      codec: x.codec,
      hdr: x.hdr === "SDR" ? [] : [x.hdr],
      channels: x.ch,
      seeders: x.seeds,
      size: size(x),
      indexer: x.sources.map((i) => sources[i]).join(" + "),
      languages: langs,
      audio: langs,
      resolutionLabel: x.q === "Indefinida" ? null : x.q,
      audioLabel: { dual: "Dual PT-BR/EN", dub: "Dublado PT-BR", en: "EN", pt: "PT-PT", na: "" }[x.l],
      seedersLabel: x.seeds === null ? "" : x.seeds + " seeders est.",
      technical: [x.format, x.codec, x.hdr === "SDR" ? "" : x.hdr, x.ch].filter(Boolean),
      languageNames: langs.map(
        (l) =>
          ({ "pt-br": "Português (Brasil)", en: "Inglês", "pt-pt": "Português (Portugal)" })[l],
      ),
      languageEmojis: langs
        .map((l) => ({ "pt-br": "🇧🇷", en: "🇺🇸", "pt-pt": "🇵🇹" })[l])
        .concat(
          x.l === "dual" ? ["Dual Audio"] : x.l === "dub" ? ["Dubbed"] : [],
        ),
      seasons: movie ? [] : [7],
      episodes: movie ? [] : [1],
      seasonEpisode: movie ? [] : ["T07 E01"],
      formattedSeasons: movie ? "" : "T07",
      formattedEpisodes: movie ? "" : "E01",
      title: movie ? "Interestelar" : "Rick e Morty",
      year: movie ? 2014 : 2013,
      duration: movie ? 10140 : null,
      filename:
        (movie ? "Interestelar.2014" : "Rick.and.Morty.S07E01") +
        "." +
        x.q +
        "." +
        x.format +
        "." +
        x.codec +
        "." +
        x.ch +
        ".mkv",
      dubbed: x.l === "dub",
      dual: x.l === "dual",
    };
    return {
      "addon.name": "Tupi Stream",
      ...Object.fromEntries(
        Object.entries(fields).map(([k, v]) => ["stream." + k, v]),
      ),
    };
  });
  try {
    const formatter = validateFormat(config.formatter);
    const out = await api("preview", { formatter, rows });
    if (generation !== previewId) return;
    $("results").innerHTML = out
      .map(
        ([name, desc]) =>
          '<article class="source"><div class="headline resulttext">' +
          esc(name) +
          '</div><div class="sub resulttext">' +
          esc(desc) +
          "</div></article>",
      )
      .join("");
  } catch (e) {
    if (generation === previewId)
      $("results").innerHTML =
        '<div class="empty" role="alert"><h2>Design incompleto</h2><p>' +
        esc(e.message) +
        "</p></div>";
  }
}
start().catch((e) => {
  $("editor").textContent = "Não foi possível abrir os perfis. " + e.message;
  $("saveNote").textContent = "Servidor indisponível";
});
