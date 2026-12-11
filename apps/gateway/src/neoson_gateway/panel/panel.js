"use strict";
// Painel do NeoSon: só DOM com textContent, nunca HTML montado de texto — dados podem
// conter texto de e-mails ou páginas; como texto, não viram código nem roubam o token.

const KEY = "neoson-token";
const API = "/api/v1";
const $ = (id) => document.getElementById(id);

function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [name, value] of Object.entries(props)) {
    if (name === "class") node.className = value;
    else if (name === "on") for (const [ev, fn] of Object.entries(value)) node.addEventListener(ev, fn);
    else node.setAttribute(name, value);
  }
  for (const child of children.flat()) {
    if (child == null || child === false) continue;
    node.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return node;
}

class Unauthorized extends Error {}

async function api(path, options = {}) {
  const token = sessionStorage.getItem(KEY);
  const response = await fetch(API + path, {
    ...options,
    headers: { Authorization: `Bearer ${token}`, "Content-Type": "application/json" },
  });
  if (response.status === 401) throw new Unauthorized();
  if (!response.ok) {
    const body = await response.json().catch(() => ({}));
    throw new Error(body.message || body.detail || `Erro ${response.status} em ${path}.`);
  }
  return response.json();
}

// ---------- formatação ----------
const when = (iso) =>
  new Date(iso).toLocaleString("pt-BR", { day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" });
const ms = (value) =>
  value == null ? "—" : value < 1000 ? `${value} ms` : `${(value / 1000).toFixed(1).replace(".", ",")} s`;
const usd = (value) => (value == null ? "sem preço" : `US$ ${value.toFixed(4).replace(".", ",")}`);
const CHANNELS = { voice: "voz", whatsapp: "WhatsApp", http: "mensagem", task: "tarefa" };
const STATUS = { completed: "concluída", failed: "falhou", needs_approval: "esperando aprovação" };
const ACTION_STATES = {
  pending: "esperando", approved: "aprovadas", denied: "negadas", expired: "expiradas",
  executing: "executando", completed: "concluídas", unknown: "resultado incerto", invalid: "inválidas",
};
const KINDS = {
  route: "rota", recall: "memória", model_call: "modelo",
  tool_call: "ferramenta", delegation: "delegação", approval: "aprovação",
};

function setStatus(text, isError = false) {
  const node = $("status");
  node.textContent = text;
  node.classList.toggle("error", isError);
}

// ---------- navegação ----------
let current = "runs";

function show(tab) {
  current = tab;
  for (const button of document.querySelectorAll("[data-tab]")) {
    if (button.dataset.tab === tab) button.setAttribute("aria-current", "page");
    else button.removeAttribute("aria-current");
  }
  for (const id of ["runs", "overview", "actions"]) $(id).hidden = id !== tab;
  load(tab);
}

async function load(tab) {
  setStatus("");
  try {
    if (tab === "runs") await loadRuns(true);
    if (tab === "overview") await loadOverview();
    if (tab === "actions") await loadActions();
  } catch (error) {
    if (error instanceof Unauthorized) return logout("Token recusado. Confira o NEOSON_API_TOKEN e cole de novo.");
    setStatus(error.message, true);
  }
}

// ---------- execuções ----------
let before = null;

async function loadRuns(reset) {
  if (reset) {
    before = null;
    $("run-list").replaceChildren();
  }
  const page = await api(`/runs?limit=40${before ? `&before=${encodeURIComponent(before)}` : ""}`);
  if (reset && page.items.length === 0) {
    $("run-list").append(el("li", { class: "empty" }, "Nenhuma execução ainda. Fale com o NeoSon ou mande uma mensagem pelo WhatsApp."));
  }
  for (const run of page.items) {
    const item = el(
      "li", {},
      el("button", { type: "button", class: `run ${run.status}`, on: { click: () => openRun(run.run_id, item) } },
        el("span", { class: "when" }, when(run.started_at)),
        el("span", { class: "channel" }, CHANNELS[run.channel] || run.channel),
        el("span", { class: "state" }, run.error_code ? `falhou: ${run.error_code}` : STATUS[run.status] || run.status),
        el("span", { class: "nums" }, `${ms(run.duration_ms)}, ${run.total_tokens} tokens`),
      ),
    );
    $("run-list").append(item);
  }
  before = page.next_before;
  $("more").hidden = !before;
}

async function openRun(id, item) {
  for (const node of document.querySelectorAll(".run-list li")) node.classList.toggle("open", node === item);
  const run = await api(`/runs/${id}`);
  const spans = run.spans || [];
  $("run-detail").replaceChildren(
    el("h2", {}, `${CHANNELS[run.channel] || run.channel || "execução"}, ${when(run.started_at)}`),
    el("dl", { class: "facts" },
      el("dt", {}, "Estado"), el("dd", {}, run.error_code ? `falhou (${run.error_code})` : STATUS[run.status] || run.status),
      el("dt", {}, "Modelo"), el("dd", {}, run.model || "—"),
      el("dt", {}, "Tokens"), el("dd", {}, `${run.usage.input_tokens} entrada, ${run.usage.output_tokens} saída, ${run.usage.cached_tokens} em cache`),
      el("dt", {}, "Custo"), el("dd", {}, usd(run.cost_usd)),
    ),
    tape(spans),
    stepTable(spans),
    run.text ? el("details", {}, el("summary", {}, "Resposta"), el("p", { class: "answer" }, run.text)) : null,
  );
}

// A fita: cada passo no seu lugar e com a sua duração, da rota à resposta.
function tape(spans) {
  if (!spans.length) return el("p", { class: "hint" }, "Esta execução é anterior ao registro dos passos.");
  const starts = spans.map((s) => Date.parse(s.started_at));
  const origin = Math.min(...starts);
  const end = Math.max(...spans.map((s, i) => starts[i] + s.duration_ms));
  const total = Math.max(end - origin, 1);
  const track = el("div", { class: "tape", role: "img", "aria-label": `Linha do tempo com ${spans.length} passos em ${ms(total)}` });
  spans.forEach((span, i) => {
    const bar = el("span", { class: `seg ${span.kind} ${span.status}`, title: `${KINDS[span.kind]}: ${span.name} (${ms(span.duration_ms)})` });
    bar.style.left = `${((starts[i] - origin) / total) * 100}%`;
    bar.style.width = `${Math.max((span.duration_ms / total) * 100, 0.6)}%`;
    track.append(bar);
  });
  return el("figure", { class: "tape-wrap" }, track, el("figcaption", {}, `${spans.length} passos em ${ms(total)}`));
}

function stepTable(spans) {
  if (!spans.length) return null;
  return el("table", { class: "steps" },
    el("thead", {}, el("tr", {}, ["Passo", "Nome", "Resultado", "Tempo", "Tokens", "Detalhe"].map((h) => el("th", { scope: "col" }, h)))),
    el("tbody", {}, spans.map((s) =>
      el("tr", { class: s.status },
        el("td", {}, el("span", { class: `dot ${s.kind}` }), KINDS[s.kind] || s.kind),
        el("td", {}, s.name),
        el("td", {}, s.error_code ? `${s.status} (${s.error_code})` : s.status),
        el("td", { class: "num" }, ms(s.duration_ms)),
        el("td", { class: "num" }, s.tokens ?? "—"),
        el("td", { class: "detail-cell" }, s.detail || ""),
      ))),
  );
}

// ---------- visão geral ----------
async function loadOverview() {
  const o = await api("/observability?days=7");
  const peak = Math.max(...o.days.map((d) => d.runs_total), 1);
  const days = el("div", { class: "days" }, [...o.days].reverse().map((d) => {
    const bar = el("span", { class: "bar" });
    bar.style.height = `${(d.runs_total / peak) * 100}%`;
    const failed = el("span", { class: "bar failed" });
    failed.style.height = `${(d.failed / peak) * 100}%`;
    return el("div", { class: "day" },
      el("div", { class: "bars" }, bar, failed),
      el("strong", {}, String(d.runs_total)),
      el("span", {}, new Date(`${d.day}T12:00`).toLocaleDateString("pt-BR", { weekday: "short", day: "2-digit" })),
      el("span", { class: "cost" }, d.runs_total ? usd(d.cost_usd) : "—"),
    );
  }));
  const total = o.days.reduce((sum, d) => sum + (d.cost_usd || 0), 0);
  const unpriced = o.days.reduce((sum, d) => sum + d.runs_without_cost, 0);
  $("overview").replaceChildren(
    el("h2", {}, "Últimos 7 dias"),
    el("p", { class: "lede" },
      `${o.days.reduce((s, d) => s + d.runs_total, 0)} execuções, US$ ${total.toFixed(2).replace(".", ",")} no modelo` +
      (unpriced ? `, sem contar ${unpriced} sem preço configurado.` : ".")),
    days,
    el("div", { class: "grid" },
      block("Latência", el("dl", { class: "facts" },
        el("dt", {}, "Execução (mediana / pior 5%)"), el("dd", {}, `${ms(o.run_latency.p50_ms)} / ${ms(o.run_latency.p95_ms)}`),
        el("dt", {}, "Voz até o 1º áudio"), el("dd", {}, `${ms(o.voice_first_audio.p50_ms)} / ${ms(o.voice_first_audio.p95_ms)}`),
        el("dt", {}, "Fila do worker"), el("dd", {}, `${o.outbox_pending} pendentes, ${o.outbox_dead_letter} com falha`),
      )),
      block("Falhas", list(o.failures, (f) => `${f.code}: ${f.count}`, "Nenhuma falha no período.")),
      block("Ferramentas", list(o.tools, (t) => `${t.name}: ${t.calls} usos, ${t.errors} sem sucesso, ${ms(t.avg_ms)} em média`, "Nenhuma ferramenta usada.")),
      block("Autorizações", list(o.approvals, (a) => `${ACTION_STATES[a.state] || a.state}: ${a.count}`, "Nenhum pedido de aprovação.")),
      block("Skills", list(o.skills, (s) => `${s.id} ${s.version} (${s.status}, aprovada em ${when(s.approved_at)})`, "Nenhuma skill aprovada.")),
      block("Mudanças de configuração", list(o.config_changes, (c) => `${when(c.changed_at)}: ${c.keys.join(", ") || "primeiro registro"}`, "Nenhuma mudança registrada.")),
    ),
  );
}

const block = (title, body) => el("section", { class: "block" }, el("h3", {}, title), body);
const list = (items, text, empty) =>
  items.length ? el("ul", {}, items.map((item) => el("li", {}, text(item)))) : el("p", { class: "hint" }, empty);

// ---------- autorizações ----------
async function loadActions() {
  const actions = await api("/actions");
  $("action-list").replaceChildren(
    ...(actions.length
      ? actions.map(actionCard)
      : [el("p", { class: "hint" }, "Nada esperando aprovação.")]),
  );
}

function actionCard(action) {
  const card = el("article", { class: "action" },
    el("h3", {}, action.tool),
    el("p", { class: "hint" }, `${action.tool_description ? `${action.tool_description}. ` : ""}Vale até ${when(action.expires_at)}.`),
    el("pre", {}, JSON.stringify(action.arguments, null, 2)),
  );
  const decide = async (approve) => {
    for (const b of card.querySelectorAll("button")) b.disabled = true;
    try {
      await api(`/actions/${action.id}/decision`, { method: "POST", body: JSON.stringify({ approve }) });
      if (approve) await api(`/actions/${action.id}/resume`, { method: "POST", body: "{}" });
      setStatus(approve ? "Aprovado e executado." : "Negado.");
      await loadActions();
    } catch (error) {
      if (error instanceof Unauthorized) return logout("Token recusado.");
      setStatus(error.message, true);
      for (const b of card.querySelectorAll("button")) b.disabled = false;
    }
  };
  card.append(el("div", { class: "choices" },
    el("button", { type: "button", class: "deny", on: { click: () => decide(false) } }, "Negar"),
    el("button", { type: "button", class: "approve", on: { click: () => decide(true) } }, "Aprovar"),
  ));
  return card;
}

// ---------- entrada ----------
function logout(message = "") {
  sessionStorage.removeItem(KEY);
  for (const id of ["runs", "overview", "actions"]) $(id).hidden = true;
  $("login").hidden = false;
  $("login-error").textContent = message;
  document.body.classList.add("signed-out");
}

$("login-form").addEventListener("submit", (event) => {
  event.preventDefault();
  sessionStorage.setItem(KEY, $("token").value.trim());
  $("token").value = "";
  $("login").hidden = true;
  document.body.classList.remove("signed-out");
  show(current);
});
$("logout").addEventListener("click", () => logout());
$("more").addEventListener("click", () => loadRuns(false).catch((e) => setStatus(e.message, true)));
for (const button of document.querySelectorAll("[data-tab]")) button.addEventListener("click", () => show(button.dataset.tab));

if (sessionStorage.getItem(KEY)) show("runs");
else logout();
