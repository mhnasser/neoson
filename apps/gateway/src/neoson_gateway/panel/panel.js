"use strict";
// Painel do NeoSon: dados externos entram sempre como texto, nunca como HTML executável.

const KEY = "neoson-token";
const API = "/api/v1";
const $ = (id) => document.getElementById(id);

function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [name, value] of Object.entries(props)) {
    if (name === "class") node.className = value;
    else if (name === "on") for (const [event, fn] of Object.entries(value)) node.addEventListener(event, fn);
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
  if (response.status === 204) return null;
  return response.json();
}

const when = (iso) => new Date(iso).toLocaleString("pt-BR", {
  day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit",
});
const ms = (value) => value == null ? "—" : value < 1000 ? `${value} ms` : `${(value / 1000).toFixed(1).replace(".", ",")} s`;
const usd = (value) => value == null ? "sem preço" : `US$ ${value.toFixed(4).replace(".", ",")}`;
const number = (value) => new Intl.NumberFormat("pt-BR").format(value);
const percent = (value) => `${Math.round(value)}%`;
const CHANNELS = { voice: "voz", whatsapp: "WhatsApp", http: "mensagem", task: "tarefa" };
const STATUS = { completed: "concluída", failed: "falhou", needs_approval: "esperando aprovação" };
const ACTION_STATES = {
  pending: "esperando", approved: "aprovadas", denied: "negadas", expired: "expiradas",
  executing: "executando", completed: "concluídas", unknown: "resultado incerto", invalid: "inválidas",
};
const KINDS = {
  route: "rota", recall: "memória", model_call: "modelo",
  tool_call: "ferramenta", delegation: "delegação", approval: "aprovação", verify: "verificação",
};

function setStatus(text, isError = false) {
  const node = $("status");
  node.textContent = text;
  node.classList.toggle("error", isError);
}

// ---------- navegação ----------
const TABS = ["runs", "overview", "tasks", "actions", "memory", "autonomy"];
let current = "runs";

function show(tab) {
  current = tab;
  for (const button of document.querySelectorAll("[data-tab]")) {
    if (button.dataset.tab === tab) button.setAttribute("aria-current", "page");
    else button.removeAttribute("aria-current");
  }
  for (const id of TABS) $(id).hidden = id !== tab;
  load(tab);
}

async function load(tab) {
  setStatus("Carregando dados...");
  const view = $(tab);
  view.setAttribute("aria-busy", "true");
  try {
    if (tab === "runs") await loadRuns(true);
    if (tab === "overview") await loadOverview();
    if (tab === "tasks") await loadTasks();
    if (tab === "actions") await loadActions();
    if (tab === "memory") await loadMemory();
    if (tab === "autonomy") await loadAutonomy();
    setStatus("");
  } catch (error) {
    if (error instanceof Unauthorized) return logout("Token recusado. Confira o NEOSON_API_TOKEN e cole de novo.");
    setStatus(error.message, true);
  } finally {
    view.removeAttribute("aria-busy");
  }
}

// ---------- execuções ----------
let runs = [];
let before = null;
let selectedRunId = null;

function runMatches(run) {
  const query = $("run-search").value.trim().toLocaleLowerCase();
  const channel = $("channel-filter").value;
  const status = $("status-filter").value;
  const haystack = [run.channel, CHANNELS[run.channel], run.status, STATUS[run.status], run.model, run.error_code]
    .filter(Boolean).join(" ").toLocaleLowerCase();
  return (channel === "all" || run.channel === channel) &&
    (status === "all" || run.status === status) && (!query || haystack.includes(query));
}

function renderRuns() {
  const visible = runs.filter(runMatches);
  const list = $("run-list");
  list.replaceChildren();
  if (!visible.length) {
    list.append(el("li", { class: "empty-state" },
      el("strong", {}, runs.length ? "Nenhuma execução corresponde aos filtros." : "Nenhuma execução ainda."),
      el("span", {}, runs.length ? "Tente limpar ou combinar os filtros." : "Fale com o NeoSon ou mande uma mensagem pelo WhatsApp."),
    ));
  }
  for (const run of visible) {
    const item = el("li", {},
      el("button", {
        type: "button", class: `run ${run.status}${run.run_id === selectedRunId ? " is-selected" : ""}`,
        on: { click: () => openRun(run.run_id, item) },
      },
      el("span", { class: "when" }, when(run.started_at)),
      el("span", { class: "channel" }, CHANNELS[run.channel] || run.channel),
      el("span", { class: "state" }, run.error_code ? `falhou: ${run.error_code}` : STATUS[run.status] || run.status),
      el("span", { class: "nums" }, `${ms(run.duration_ms)} · ${number(run.total_tokens)} tokens`),
      ),
    );
    list.append(item);
  }
  $("run-count").textContent = runs.length ? `${number(visible.length)} exibidas · ${number(runs.length)} carregadas` : "";
  $("more").hidden = !before;
}

async function loadRuns(reset) {
  if (reset) {
    before = null;
    runs = [];
    selectedRunId = null;
    $("run-detail").replaceChildren(el("p", { class: "hint" }, "Escolha uma execução para ver cada passo."));
  }
  const page = await api(`/runs?limit=100${before ? `&before=${encodeURIComponent(before)}` : ""}`);
  runs = reset ? page.items : [...runs, ...page.items];
  before = page.next_before;
  renderRuns();
}

async function openRun(id, item) {
  try {
    selectedRunId = id;
    for (const node of document.querySelectorAll(".run")) node.classList.toggle("is-selected", node.closest("li") === item);
    const run = await api(`/runs/${id}`);
    const spans = run.spans || [];
    const state = run.error_code ? `falhou (${run.error_code})` : STATUS[run.status] || run.status;
    $("run-detail").replaceChildren(
      el("div", { class: "detail-heading" },
        el("div", {}, el("p", { class: "eyebrow" }, "Detalhe da execução"), el("h2", {}, `${CHANNELS[run.channel] || run.channel || "execução"}, ${when(run.started_at)}`)),
        el("span", { class: `badge ${run.status}` }, state),
      ),
      el("dl", { class: "facts" },
        el("dt", {}, "Modelo"), el("dd", {}, run.model || "—"),
        el("dt", {}, "Tokens"), el("dd", {}, `${number(run.usage.input_tokens)} entrada · ${number(run.usage.output_tokens)} saída · ${number(run.usage.cached_tokens)} em cache`),
        el("dt", {}, "Custo"), el("dd", {}, usd(run.cost_usd)),
      ),
      tape(spans),
      stepTable(spans),
      run.text ? el("details", {}, el("summary", {}, "Resposta do NeoSon"), el("p", { class: "answer" }, run.text)) : null,
    );
  } catch (error) {
    if (error instanceof Unauthorized) return logout("Token recusado.");
    setStatus(error.message, true);
  }
}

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
    el("tbody", {}, spans.map((s) => el("tr", { class: s.status },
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
let overviewDays = 7;

async function loadOverview() {
  const o = await api(`/observability?days=${overviewDays}`);
  const total = o.days.reduce((sum, day) => sum + day.runs_total, 0);
  const failed = o.days.reduce((sum, day) => sum + day.failed, 0);
  const waiting = o.days.reduce((sum, day) => sum + day.waiting_approval, 0);
  const totalCost = o.days.reduce((sum, day) => sum + (day.cost_usd || 0), 0);
  const unpriced = o.days.reduce((sum, day) => sum + day.runs_without_cost, 0);
  const successful = Math.max(total - failed - waiting, 0);
  const peak = Math.max(...o.days.map((day) => day.runs_total), 1);
  const period = el("select", { id: "overview-range", "aria-label": "Período da visão geral", on: { change: () => {
    overviewDays = Number($("overview-range").value);
    loadOverview().catch((error) => setStatus(error.message, true));
  } } },
  [7, 14, 30].map((days) => el("option", { value: days }, `${days} dias`)),
  );
  period.value = String(overviewDays);
  const chart = el("div", { class: "chart", role: "group", "aria-label": `Execuções nos últimos ${overviewDays} dias` },
    el("div", { class: "chart-scale", "aria-hidden": "true" }, el("span", {}, String(peak)), el("span", {}, String(Math.ceil(peak / 2))), el("span", {}, "0")),
    el("div", { class: "chart-bars" }, [...o.days].reverse().map((day) => {
      const failedHeight = day.failed / peak * 100;
      const waitingHeight = day.waiting_approval / peak * 100;
      const totalBar = el("span", { class: "bar-total" });
      const failedBar = el("span", { class: "bar-failed" });
      const waitingBar = el("span", { class: "bar-waiting" });
      totalBar.style.height = `${Math.max(day.runs_total / peak * 100, day.runs_total ? 2 : 0)}%`;
      failedBar.style.height = `${failedHeight}%`;
      waitingBar.style.height = `${waitingHeight}%`;
      waitingBar.style.bottom = `${failedHeight}%`;
      return el("div", { class: "chart-column", role: "img", "aria-label": `${day.day}: ${day.runs_total} execuções, ${day.failed} falhas e ${day.waiting_approval} aguardando aprovação` },
        el("div", { class: "chart-bar" }, totalBar, failedBar, waitingBar),
        el("strong", {}, String(day.runs_total)),
        el("span", {}, new Date(`${day.day}T12:00`).toLocaleDateString("pt-BR", { weekday: "short", day: "2-digit" })),
      );
    })),
  );
  $("overview").replaceChildren(
    el("div", { class: "section-heading" },
      el("div", {}, el("p", { class: "eyebrow" }, "Observabilidade"), el("h2", {}, "Visão geral"), el("p", { class: "lede compact" }, `${number(total)} execuções analisadas no período selecionado.`)),
      el("div", { class: "heading-actions" }, period, el("button", { type: "button", class: "secondary", on: { click: () => loadOverview().catch((error) => setStatus(error.message, true)) } }, "Atualizar")),
    ),
    el("div", { class: "kpis" },
      metric("Execuções", number(total), `${number(successful)} concluídas`, "blue"),
      metric("Falhas", number(failed), total ? percent(failed / total * 100) + " do total" : "Nenhuma no período", failed ? "red" : "green"),
      metric("Custo conhecido", total > unpriced ? usd(totalCost) : "—", unpriced ? `${number(unpriced)} sem preço` : total ? "Todos precificados" : "Sem execuções", "purple"),
      metric("P95", ms(o.run_latency.p95_ms), `${number(o.run_latency.count)} medições`, "orange"),
    ),
    el("section", { class: "chart-card" },
      el("div", { class: "card-heading" }, el("div", {}, el("h3", {}, "Ritmo de execuções"), el("p", { class: "hint" }, "Total, falhas e aprovações pendentes por dia.")),
        el("div", { class: "legend" }, legend("bar-total", "total"), legend("bar-failed", "falhas"), legend("bar-waiting", "aprovação"))),
      chart,
      el("details", {}, el("summary", {}, "Ver números de cada dia"),
        el("table", { class: "steps chart-data" },
          el("caption", {}, `Execuções, falhas e autorizações nos últimos ${overviewDays} dias`),
          el("thead", {}, el("tr", {}, ["Dia", "Execuções", "Falhas", "Aguardando aprovação"].map((label) => el("th", { scope: "col" }, label)))),
          el("tbody", {}, [...o.days].reverse().map((day) => el("tr", {},
            el("th", { scope: "row" }, new Date(`${day.day}T12:00`).toLocaleDateString("pt-BR")),
            el("td", { class: "num" }, number(day.runs_total)),
            el("td", { class: "num" }, number(day.failed)),
            el("td", { class: "num" }, number(day.waiting_approval)),
          ))),
        ),
      ),
    ),
    el("div", { class: "grid" },
      block("Latência", el("dl", { class: "facts" },
        el("dt", {}, "Execução (mediana / pior 5%)"), el("dd", {}, `${ms(o.run_latency.p50_ms)} / ${ms(o.run_latency.p95_ms)}`),
        el("dt", {}, "Voz até o 1º áudio"), el("dd", {}, `${ms(o.voice_first_audio.p50_ms)} / ${ms(o.voice_first_audio.p95_ms)}`),
        el("dt", {}, "Fila do worker"), el("dd", {}, `${number(o.outbox_pending)} pendentes · ${number(o.outbox_dead_letter)} com falha`),
      )),
      block("Falhas", list(o.failures, (f) => `${f.code}: ${number(f.count)}`, "Nenhuma falha no período.")),
      block("Ferramentas", list(o.tools, (t) => `${t.name}: ${number(t.calls)} usos · ${number(t.errors)} sem sucesso · ${ms(t.avg_ms)} em média`, "Nenhuma ferramenta usada.")),
      block("Autorizações", list(o.approvals, (a) => `${ACTION_STATES[a.state] || a.state}: ${number(a.count)}`, "Nenhum pedido de aprovação.")),
      block("Skills", list(o.skills, (s) => `${s.id} ${s.version} (${s.status}, aprovada em ${when(s.approved_at)})`, "Nenhuma skill aprovada.")),
      block("Mudanças de configuração", list(o.config_changes, (c) => `${when(c.changed_at)}: ${c.keys.join(", ") || "primeiro registro"}`, "Nenhuma mudança registrada.")),
    ),
  );
}

function metric(label, value, note, tone) {
  return el("article", { class: `metric ${tone}` }, el("span", { class: "metric-label" }, label), el("strong", {}, value), el("small", {}, note));
}
function legend(className, label) { return el("span", { class: "legend-item" }, el("i", { class: className }), label); }
const block = (title, body) => el("section", { class: "block" }, el("h3", {}, title), body);
const list = (items, text, empty) => items.length ? el("ul", {}, items.map((item) => el("li", {}, text(item)))) : el("p", { class: "hint" }, empty);

// ---------- tarefas ----------
const TASK_STATES = { active: "ativa", paused: "pausada", done: "concluída", cancelled: "cancelada" };
const NOTE_STATES = { queued: "na fila", sending: "enviando", delivered: "entregue" };
const URGENCY = { high: "alta", normal: "normal", low: "baixa" };
const TASK_ERRORS = { run_failed: "a execução não terminou", engine_error: "erro interno ao rodar" };
const isOpen = (task) => task.status === "active" || task.status === "paused";
const emptyItem = (title, text) => el("li", { class: "empty-state" }, el("strong", {}, title), el("span", {}, text));

async function loadTasks() {
  const [board, notes, goals] = await Promise.all([api("/tasks"), api("/notifications?limit=50"), api("/goals")]);
  renderTasks(board.items);
  renderNotes(notes.items);
  renderGoals(goals.items);
}

const HORIZONS = { short: "curto prazo", medium: "médio prazo", long: "longo prazo" };
const GOAL_STATES = { active: "ativo", done: "concluído", dropped: "abandonado" };

function renderGoals(items) {
  $("goal-list").replaceChildren(...(items.length ? items.map((g) => {
    const total = g.tasks_done + g.tasks_open;
    return el("article", { class: "action" },
      el("p", { class: "eyebrow" }, `#${g.id} · ${HORIZONS[g.horizon]} · ${GOAL_STATES[g.status]}${g.target_date ? ` · até ${new Date(`${g.target_date}T12:00`).toLocaleDateString("pt-BR")}` : ""}`),
      el("h3", {}, g.title),
      el("p", {}, `Progresso: ${g.progress}%${total ? ` · tarefas: ${g.tasks_done} de ${total} concluídas` : ""}${g.tasks_blocked ? ` · ${g.tasks_blocked} esperando outra` : ""}`),
      ...(g.blocker ? [el("p", { class: "hint" }, `Impedimento: ${g.blocker}`)] : []),
    );
  }) : [emptyItem("Nenhum objetivo.", "Peça ao NeoSon: “meu objetivo é correr 10 km até março”.")]));
}

function renderTasks(items) {
  const open = items.filter(isOpen);
  const closed = items.filter((task) => !isOpen(task));
  $("task-list").replaceChildren(...(open.length ? open.map(taskCard)
    : [emptyItem("Nenhuma tarefa aberta.", "Crie uma acima ou peça ao NeoSon: “me lembra amanhã às 15h de…”.")]));
  $("task-closed").replaceChildren(...(closed.length ? closed.map(taskCard)
    : [emptyItem("Nada encerrado ainda.", "Lembretes de uma vez e tarefas canceladas aparecem aqui.")]));
}

function taskCard(task) {
  const undated = task.rule === "someday" && isOpen(task);
  const meta = [`#${task.id}`, task.schedule];
  if (task.status === "active" && task.next_run_at) meta.push(`próxima ${when(task.next_run_at)}`);
  if (task.kind === "agent") meta.push("trabalho do NeoSon");
  if (!isOpen(task)) meta.push(`${TASK_STATES[task.status]} em ${when(task.updated_at)}`);
  const item = el("li", { class: `task ${task.status}${task.last_error ? " failing" : ""}` },
    el("div", { class: "task-head" }, el("strong", {}, task.title), el("span", { class: `badge ${task.status}` }, undated ? "aberta" : TASK_STATES[task.status] || task.status)),
    el("span", { class: "meta" }, meta.join(" · ")),
    task.expected_result ? el("span", { class: "meta" }, `Entregar: ${task.expected_result}`) : null,
    task.last_error ? el("span", { class: "meta error" }, `Última falha: ${TASK_ERRORS[task.last_error] || task.last_error}`) : null,
  );
  if (isOpen(task)) {
    const [next, label] = undated ? ["done", "Concluir"] : task.status === "active" ? ["paused", "Pausar"] : ["active", "Retomar"];
    item.append(el("div", { class: "choices" },
      el("button", { type: "button", class: "secondary", "aria-label": `${label} ${task.title}`, on: { click: () => changeTask(task.id, next, item) } }, label),
      cancelButton(task, item),
    ));
  }
  return item;
}

// Cancelar não tem volta: o primeiro clique só pede confirmação.
function cancelButton(task, item) {
  const button = el("button", { type: "button", class: "deny", "aria-label": `Cancelar ${task.title}` }, "Cancelar");
  button.addEventListener("click", () => {
    if (button.dataset.armed) return changeTask(task.id, "cancelled", item);
    button.dataset.armed = "yes";
    button.textContent = "Confirmar cancelamento";
    button.setAttribute("aria-label", `Confirmar o cancelamento de ${task.title}`);
  });
  return button;
}

async function changeTask(id, status, item) {
  for (const button of item.querySelectorAll("button")) button.disabled = true;
  try {
    const board = await api(`/tasks/${id}/status`, { method: "POST", body: JSON.stringify({ status }) });
    renderTasks(board.items);
    setStatus({ paused: "Tarefa pausada.", active: "Tarefa retomada.", done: "Passo concluído.", cancelled: "Tarefa cancelada." }[status]);
  } catch (error) {
    if (error instanceof Unauthorized) return logout("Token recusado.");
    setStatus(error.message, true);
    for (const button of item.querySelectorAll("button")) button.disabled = false;
  }
}

function renderNotes(items) {
  $("notification-list").replaceChildren(...(items.length ? items.map((note) => el("li", { class: `task note ${note.state}` },
    el("div", { class: "task-head" },
      el("span", { class: "meta" }, [when(note.created_at), `urgência ${URGENCY[note.urgency] || note.urgency}`, note.task_id ? `tarefa #${note.task_id}` : null].filter(Boolean).join(" · ")),
      el("span", { class: `badge ${note.state}` }, note.state === "scheduled" ? `agendada para ${when(note.deliver_after)}` : NOTE_STATES[note.state] || note.state),
    ),
    el("p", { class: "note-text" }, note.text),
    note.state === "delivered" ? feedbackChoices(note.feedback, `/notifications/${note.id}/feedback`, loadTasks) : null,
  )) : [emptyItem("Nenhuma notificação ainda.", "Lembretes e resultados de trabalhos aparecem aqui.")]));
}

function syncTaskForm() {
  const repeat = $("task-repeat").value;
  $("task-date-field").hidden = repeat !== "once";
  $("task-time-field").hidden = repeat === "every";
  $("task-days").hidden = repeat !== "weekly";
  $("task-every-field").hidden = repeat !== "every";
  $("task-result-field").hidden = $("task-kind").value !== "agent";
  $("task-date").required = repeat === "once";
  $("task-time").required = repeat !== "every";
}

function taskRule() {
  const repeat = $("task-repeat").value;
  const time = $("task-time").value;
  if (repeat === "once") return `once ${$("task-date").value} ${time}`;
  if (repeat === "every") return `every ${$("task-every").value}m`;
  if (repeat === "weekly") {
    const days = [...$("task-days").querySelectorAll("input:checked")].map((box) => box.value);
    if (!days.length) throw new Error("Escolha pelo menos um dia da semana.");
    return `weekly ${days.join(",")} ${time}`;
  }
  return `${repeat} ${time}`;
}

async function createTask(event) {
  event.preventDefault();
  const button = $("task-form").querySelector('[type="submit"]');
  $("task-error").textContent = "";
  button.disabled = true;
  try {
    const kind = $("task-kind").value;
    const body = { title: $("task-title").value, rule: taskRule(), kind };
    const result = $("task-result").value.trim();
    if (kind === "agent" && result) body.expected_result = result;
    const board = await api("/tasks", { method: "POST", body: JSON.stringify(body) });
    renderTasks(board.items);
    $("task-title").value = "";
    $("task-result").value = "";
    setStatus("Tarefa criada.");
  } catch (error) {
    if (error instanceof Unauthorized) return logout("Token recusado.");
    $("task-error").textContent = error.message;
  } finally {
    button.disabled = false;
  }
}

// ---------- autorizações ----------
async function loadActions() {
  const actions = await api("/actions");
  $("action-list").replaceChildren(
    ...(actions.length ? actions.map(actionCard) : [el("div", { class: "empty-state panel-empty" },
      el("strong", {}, "Tudo em ordem"), el("span", {}, "Não há nenhuma ação externa esperando sua decisão."),
    )]),
  );
}

function actionCard(action) {
  const card = el("article", { class: "action" },
    el("div", { class: "action-heading" }, el("div", {}, el("p", { class: "eyebrow" }, "Aprovação necessária"), el("h3", {}, action.tool)), el("span", { class: "badge pending" }, "aguardando")),
    el("p", { class: "hint" }, `${action.tool_description ? `${action.tool_description}. ` : ""}Expira em ${when(action.expires_at)}.`),
    el("h4", {}, "Confira os argumentos antes de decidir"),
    el("pre", {}, JSON.stringify(action.arguments, null, 2)),
  );
  const decide = async (approve) => {
    for (const button of card.querySelectorAll("button")) button.disabled = true;
    try {
      await api(`/actions/${action.id}/decision`, { method: "POST", body: JSON.stringify({ approve }) });
      const done = approve && await api(`/actions/${action.id}/resume`, { method: "POST", body: "{}" });
      setStatus(!approve ? "Ação negada." : done.result
        || (done.state === "completed" ? "Ação aprovada e executada." : "Não sei se a ação foi concluída. Confira."));
      await loadActions();
    } catch (error) {
      if (error instanceof Unauthorized) return logout("Token recusado.");
      setStatus(error.message, true);
      for (const button of card.querySelectorAll("button")) button.disabled = false;
    }
  };
  card.append(el("div", { class: "choices" },
    el("button", { type: "button", class: "deny", on: { click: () => decide(false) } }, "Negar"),
    el("button", { type: "button", class: "approve", on: { click: () => decide(true) } }, "Aprovar e executar"),
  ));
  return card;
}

// ---------- memória ----------
const MEMORY_KINDS = { preference: "preferência", habit: "hábito", need: "necessidade", fact: "fato", reflection: "reflexão", autobiographical: "autobiográfico" };

async function loadMemory() {
  const m = await api("/memory");
  const groups = [
    memoryGroup("Fatos", "Sobre você e regras do próprio NeoSon.", m.facts.map((f) => memoryRow(
      `#${f.id} · ${f.namespace === "user" ? "você" : "NeoSon"} · ${MEMORY_KINDS[f.kind] || f.kind}${f.evidence > 1 ? ` · dito ${f.evidence} vezes` : ""}`,
      f.content,
      [["Esquecer", "deny", () => memoryAction(`/memory/facts/${f.id}/forget`, {}, "Fato esquecido.")]],
    ))),
    memoryGroup("Perfil", "Como o NeoSon te conhece, por seção.", m.profile.map((p) => memoryRow(
      `#${p.id} · ${p.section}`,
      p.content,
      [["Esquecer", "deny", () => memoryAction(`/memory/profile/${p.id}/forget`, {}, "Item do perfil esquecido.")]],
    ))),
  ];
  if (m.graph_pending) {
    groups.push(memoryGroup("Grafo: fatos pendentes", "Extraídos das conversas; só entram na busca depois do seu sim.", m.graph_pending.map((g) => memoryRow(
      `${g.confirmed ? "já ativado por outra fonte" : g.rejected ? "já retirado por outra fonte" : "novo"}`,
      `${g.subject} — ${g.relation} — ${g.object}`,
      [
        ["Retirar", "deny", () => memoryAction(`/memory/graph/${encodeURIComponent(g.id)}/decision`, { activate: false }, "Fato retirado.")],
        ["Ativar", "approve", () => memoryAction(`/memory/graph/${encodeURIComponent(g.id)}/decision`, { activate: true }, "Fato ativado.")],
      ],
    ))));
  }
  $("memory-list").replaceChildren(...groups);
}

function memoryGroup(title, hint, rows) {
  return el("section", { class: "chart-card" },
    el("div", { class: "card-heading" }, el("div", {}, el("h3", {}, title), el("p", { class: "hint" }, hint))),
    ...(rows.length ? rows : [el("p", { class: "hint" }, "Nada por aqui.")]),
  );
}

function memoryRow(meta, text, actions) {
  return el("article", { class: "action" },
    el("p", { class: "eyebrow" }, meta),
    el("p", {}, text),
    el("div", { class: "choices" }, ...actions.map(([label, kind, run]) => el("button", { type: "button", class: kind, on: { click: run } }, label))),
  );
}

async function memoryAction(path, body, done) {
  try {
    await api(path, { method: "POST", body: JSON.stringify(body) });
    setStatus(done);
    await loadMemory();
  } catch (error) {
    if (error instanceof Unauthorized) return logout("Token recusado.");
    setStatus(error.message, true);
  }
}

// ---------- autonomia ----------
const CATEGORIES = { memory: "Memória", profile: "Perfil", tasks: "Tarefas e objetivos", documents: "Documentos", game: "Jogo" };
const LEVELS = { ask: "Perguntar antes", notify: "Fazer e avisar", silent: "Fazer sem avisar" };
const RATINGS = { low: "baixo", medium: "médio", high: "alto" };
const FEEDBACK = { useful: "útil", not_useful: "não foi útil" };

async function loadAutonomy() {
  const [board, review, functions] = await Promise.all([api("/autonomy"), api("/self-review"), api("/functions")]);
  renderAutonomy(board);
  renderReview(review);
  renderFunctions(functions.items);
}

const FUNCTION_STATES = {
  requested: "pedida", building: "em construção", review: "pronta: publicar?",
  approved: "aprovada, esperando a implantação", published: "publicada", rejected: "recusada",
};

function renderFunctions(items) {
  $("function-list").replaceChildren(...(items.length ? items.map((f) => el("article", { class: "action" },
    el("p", { class: "eyebrow" }, `#${f.id} · ${FUNCTION_STATES[f.status] || f.status}${f.external ? " · escreve fora do NeoSon" : ""}`),
    el("h3", {}, f.name),
    el("p", {}, f.summary),
    el("p", { class: "meta" }, `Entrada: ${f.inputs} · Saída: ${f.output}`),
    el("p", { class: "hint" }, `Exemplo: ${f.example}`),
    f.pr_url ? el("p", { class: "meta" }, `PR: ${f.pr_url}`) : null,
    f.status === "review" ? el("div", { class: "choices" },
      el("button", { type: "button", class: "deny", on: { click: () => decideFunction(f.id, false) } }, "Recusar"),
      el("button", { type: "button", class: "approve", on: { click: () => decideFunction(f.id, true) } }, "Publicar"),
    ) : null,
  )) : [el("p", { class: "hint" }, "Nenhuma função pedida. Quando o NeoSon não souber fazer algo, ele pergunta se você quer que a função seja criada.")]));
}

async function decideFunction(id, publish) {
  try {
    renderFunctions((await api(`/functions/${id}/decision`, { method: "POST", body: JSON.stringify({ publish }) })).items);
    setStatus(publish ? "Publicação aprovada: o agente implanta e cada uso pede o seu sim." : "Função recusada.");
  } catch (error) {
    if (error instanceof Unauthorized) return logout("Token recusado.");
    setStatus(error.message, true);
  }
}

const PROPOSAL_KINDS = { prompt: "prompt", persona: "persona", skill: "skill", config: "configuração", retrieval: "recuperação da memória" };
const PROPOSAL_STATES = { pending: "esperando a sua decisão", accepted: "aceita", rejected: "recusada" };

function renderReview(review) {
  const report = review.report
    ? el("section", { class: "chart-card" }, el("p", { class: "eyebrow" }, `Relatório de ${new Date(`${review.report_day}T12:00`).toLocaleDateString("pt-BR")}`), el("p", { class: "note-text" }, review.report))
    : el("p", { class: "hint" }, "O primeiro relatório sai na madrugada de segunda, no ciclo de sono.");
  $("self-review").replaceChildren(report, ...review.proposals.map((p) => el("article", { class: "action" },
    el("p", { class: "eyebrow" }, `#${p.id} · ${PROPOSAL_KINDS[p.kind] || p.kind} · ${PROPOSAL_STATES[p.status] || p.status}`),
    el("h3", {}, p.title),
    el("p", {}, `Evidência: ${p.evidence}`),
    el("p", { class: "meta" }, `${p.metric}: ${p.baseline}${p.latest == null ? " (ainda sem nova medição)" : ` → ${p.latest}`} · objetivo: ${p.direction === "down" ? "cair" : "subir"}`),
    p.status === "pending" ? el("div", { class: "choices" },
      el("button", { type: "button", class: "deny", on: { click: () => decideProposal(p.id, false) } }, "Recusar"),
      el("button", { type: "button", class: "approve", on: { click: () => decideProposal(p.id, true) } }, "Aceitar"),
    ) : null,
  )));
}

async function decideProposal(id, accept) {
  try {
    await api(`/self-review/proposals/${id}/decision`, { method: "POST", body: JSON.stringify({ accept }) });
    setStatus(accept ? "Proposta aceita: entra na fila de mudanças." : "Proposta recusada.");
    await loadAutonomy();
  } catch (error) {
    if (error instanceof Unauthorized) return logout("Token recusado.");
    setStatus(error.message, true);
  }
}

function renderAutonomy(board) {
  $("autonomy-levels").replaceChildren(
    el("div", { class: "card-heading" }, el("div", {}, el("h3", {}, "O que ele faz sozinho"), el("p", { class: "hint" }, "“Fazer e avisar” acrescenta um aviso no fim da resposta."))),
    el("div", { class: "filters" }, ...board.levels.map((item) => {
      const select = el("select", { "aria-label": `Nível de ${CATEGORIES[item.category]}`, on: { change: () => setLevel(item.category, select) } },
        ...Object.entries(LEVELS).map(([value, label]) => el("option", { value }, label)));
      select.value = item.level;
      return el("label", { class: "field" }, el("span", {}, CATEGORIES[item.category] || item.category), select);
    })),
  );
  $("decision-list").replaceChildren(...(board.decisions.length ? board.decisions.map(decisionCard)
    : [el("p", { class: "hint" }, "Nenhuma decisão registrada. Ele registra quando age por iniciativa própria ou escolhe entre caminhos.")]));
}

function decisionCard(d) {
  return el("article", { class: "action" },
    el("p", { class: "eyebrow" }, [`#${d.id}`, when(d.created_at), d.channel ? CHANNELS[d.channel] || d.channel : null, `urgência ${URGENCY[d.urgency] || d.urgency}`, `confiança ${percent(d.confidence * 100)}`].filter(Boolean).join(" · ")),
    el("h3", {}, d.title),
    el("table", { class: "steps decision-table" },
      el("thead", {}, el("tr", {}, ...["Alternativa", "Risco", "Custo", "Benefício", "Reversível"].map((h) => el("th", { scope: "col" }, h)))),
      el("tbody", {}, ...d.alternatives.map((a, i) => el("tr", i === d.chosen ? { class: "chosen" } : {},
        el("td", {}, i === d.chosen ? `✔ ${a.option} (escolhida)` : a.option),
        el("td", {}, RATINGS[a.risk]), el("td", {}, RATINGS[a.cost]), el("td", {}, RATINGS[a.benefit]),
        el("td", {}, a.reversible ? "sim" : "não"),
      ))),
    ),
    d.reason ? el("p", { class: "hint" }, `Por quê: ${d.reason}`) : null,
    feedbackChoices(d.feedback, `/decisions/${d.id}/feedback`, loadAutonomy, d.feedback_note),
  );
}

// Útil ou não: o feedback do dono sobre uma iniciativa (decisão ou aviso).
function feedbackChoices(feedback, path, reload, note = null) {
  if (feedback) return el("p", { class: "meta" }, `Seu feedback: ${FEEDBACK[feedback] || feedback}${note ? ` — ${note}` : ""}`);
  const send = async (useful) => {
    try {
      await api(path, { method: "POST", body: JSON.stringify({ useful }) });
      setStatus("Feedback guardado.");
      await reload();
    } catch (error) {
      if (error instanceof Unauthorized) return logout("Token recusado.");
      setStatus(error.message, true);
    }
  };
  return el("div", { class: "choices" },
    el("button", { type: "button", class: "approve", on: { click: () => send(true) } }, "Útil"),
    el("button", { type: "button", class: "deny", on: { click: () => send(false) } }, "Não foi útil"),
  );
}

async function setLevel(category, select) {
  select.disabled = true;
  try {
    renderAutonomy(await api(`/autonomy/${category}`, { method: "PUT", body: JSON.stringify({ level: select.value }) }));
    setStatus(`${CATEGORIES[category]}: ${LEVELS[select.value].toLowerCase()}.`);
  } catch (error) {
    if (error instanceof Unauthorized) return logout("Token recusado.");
    setStatus(error.message, true);
    select.disabled = false;
  }
}

// ---------- entrada ----------
function logout(message = "") {
  sessionStorage.removeItem(KEY);
  for (const id of TABS) $(id).hidden = true;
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
$("more").addEventListener("click", () => loadRuns(false).catch((error) => setStatus(error.message, true)));
$("refresh-runs").addEventListener("click", () => load("runs"));
$("refresh-tasks").addEventListener("click", () => load("tasks"));
$("task-form").addEventListener("submit", createTask);
$("task-repeat").addEventListener("change", syncTaskForm);
$("task-kind").addEventListener("change", syncTaskForm);
$("task-date").value = new Date().toLocaleDateString("sv-SE");
syncTaskForm();
$("run-search").addEventListener("input", renderRuns);
$("channel-filter").addEventListener("change", renderRuns);
$("status-filter").addEventListener("change", renderRuns);
$("clear-filters").addEventListener("click", () => {
  $("run-search").value = "";
  $("channel-filter").value = "all";
  $("status-filter").value = "all";
  renderRuns();
});
for (const button of document.querySelectorAll("[data-tab]")) button.addEventListener("click", () => show(button.dataset.tab));

if (sessionStorage.getItem(KEY)) show("runs");
else logout();
