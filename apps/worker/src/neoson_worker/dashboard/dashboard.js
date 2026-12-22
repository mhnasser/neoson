"use strict";

// Só leitura: os números chegam de /api/estado e entram na página como texto.
const INTERVALO_MS = 5000;
const GIB = 1024 ** 3;
const MIB = 1024 ** 2;
const DISCO_CHEIO = 90;
const NOMES = {
  "neoson-gateway": "Gateway",
  "neoson-worker": "Worker",
  "neoson-whatsapp": "WhatsApp",
  "neoson-robot-touch": "Robô (tela touch)",
  "neoson-documents": "Documentos (OCR)",
  "neoson-chest": "Display do peito",
  "neoson-dashboard": "Painel",
  "neoson-chaveiro": "Chaveiro (Outlook)",
  "neoson-backup": "Backup diário",
};
const ORDEM = Object.keys(NOMES);
let ultimosLogs = "";

const $ = (id) => document.getElementById(id);
const nome = (unidade) => NOMES[unidade] ?? unidade;

function numero(valor, casas = 0) {
  return valor.toLocaleString("pt-BR", {
    minimumFractionDigits: casas,
    maximumFractionDigits: casas,
  });
}

function gb(bytes) {
  const valor = bytes / GIB;
  return `${numero(valor, valor >= 100 ? 0 : 1)} GB`;
}

function tamanho(bytes) {
  return bytes >= GIB ? gb(bytes) : `${numero(bytes / MIB)} MB`;
}

function mil(valor) {
  return valor >= 1000 ? `${numero(valor / 1000, 1)} mil` : numero(valor);
}

function dolares(valor) {
  return valor === null ? "--" : `US$ ${numero(valor, valor < 0.1 ? 4 : 2)}`;
}

function plural(quantidade, palavra) {
  return `${numero(quantidade)} ${palavra}${quantidade === 1 ? "" : "s"}`;
}

function duracao(segundos) {
  const dias = Math.floor(segundos / 86400);
  const horas = Math.floor((segundos % 86400) / 3600);
  const minutos = Math.floor((segundos % 3600) / 60);
  if (dias) return `${dias}d ${horas}h ${minutos}m`;
  if (horas) return `${horas}h ${minutos}m`;
  return `${minutos}m`;
}

function ha(unix) {
  return duracao(Math.max(0, Date.now() / 1000 - unix));
}

function hora(unix) {
  const quando = new Date(unix * 1000);
  const texto = quando.toLocaleTimeString("pt-BR", { hour: "2-digit", minute: "2-digit" });
  const hoje = new Date();
  const ontem = new Date(hoje);
  ontem.setDate(hoje.getDate() - 1);
  if (quando.toDateString() === hoje.toDateString()) return texto;
  if (quando.toDateString() === ontem.toDateString()) return `ontem ${texto}`;
  return `${quando.toLocaleDateString("pt-BR", { day: "2-digit", month: "2-digit" })} ${texto}`;
}

function el(tag, classe, texto) {
  const item = document.createElement(tag);
  if (classe) item.className = classe;
  if (texto !== undefined) item.textContent = texto;
  return item;
}

function barra(id, valor, rotulo, critico = false) {
  const item = $(id);
  item.value = valor;
  item.classList.toggle("critico", critico);
  item.setAttribute("aria-label", rotulo);
}

function nucleos(lista, cpu) {
  while (lista.children.length < cpu.length) {
    const item = el("li");
    item.append(el("span"), el("progress"), el("span"));
    item.children[1].max = 100;
    lista.append(item);
  }
  while (lista.children.length > cpu.length) lista.lastElementChild.remove();
  lista.classList.toggle("muitos", cpu.length > 8); // linhas mais juntas
  cpu.forEach((uso, indice) => {
    const [nomeNucleo, medida, valor] = lista.children[indice].children;
    nomeNucleo.textContent = String(indice + 1);
    medida.value = uso;
    medida.setAttribute("aria-label", `Núcleo ${indice + 1}: ${numero(uso)}%`);
    valor.textContent = `${numero(uso)}%`;
  });
}

function medidor(id, rotulo, usado, total, critico) {
  const arco = $(id);
  const parte = total ? Math.min(1, usado / total) : 0;
  // O arco tem 270° de 360°: 75 das 100 unidades do círculo.
  arco.querySelector(".valor").setAttribute("stroke-dasharray", `${(parte * 75).toFixed(2)} 100`);
  arco.classList.toggle("critico", critico);
  arco.setAttribute("aria-label", `${rotulo}: ${gb(usado)} de ${gb(total)}`);
  $(`${id}-usado`).textContent = gb(usado);
  $(`${id}-total`).textContent = `/ ${gb(total)}`;
}

function sinal(dbm) {
  if (dbm >= -50) return "ótimo";
  if (dbm >= -60) return "bom";
  if (dbm >= -70) return "razoável";
  return "fraco";
}

// `vcgencmd get_throttled`: bits 0 a 3 valem agora; 16 a 19, desde o boot.
function energia(bits) {
  if (bits === null) return ["--", false];
  if (bits & 0x1) return ["Subtensão agora", true];
  if (bits & 0x6) return ["CPU limitada agora", true];
  if (bits & 0x8) return ["No limite de temperatura", true];
  if (bits & 0x10000) return ["Teve subtensão desde o boot", true];
  if (bits & 0xe0000) return ["Foi limitada desde o boot", true];
  return ["Sem subtensão", false];
}

function aviso(icone, mensagem, classe) {
  const item = el("li", classe);
  const simbolo = el("span", "icone", icone);
  simbolo.setAttribute("aria-hidden", "true");
  item.append(simbolo, el("span", "", mensagem));
  return item;
}

// Falhas que o systemd registrou nas últimas 24 h, por unidade, da mais antiga.
function falhasPorServico(logs) {
  const falhas = new Map();
  for (const linha of [...logs].reverse()) {
    if (!linha.failed) continue;
    if (!falhas.has(linha.unit)) falhas.set(linha.unit, []);
    falhas.get(linha.unit).push(linha.time);
  }
  return falhas;
}

function mostrarPi(pi, falhas) {
  const avisos = [
    ...pi.alerts,
    ...[...falhas].map(([unidade, vezes]) =>
      `${nome(unidade)} falhou ${vezes.length === 1 ? "1 vez" : `${vezes.length} vezes`} nas últimas 24 h`),
  ];
  $("pi").classList.toggle("alerta", avisos.length > 0);
  $("pi-estado").textContent = `No ar · ligada há ${duracao(pi.uptime_s)}`
    + (avisos.length ? ` · ${plural(avisos.length, "aviso")}` : "");

  const total = pi.cpu.reduce((soma, uso) => soma + uso, 0) / pi.cpu.length;
  $("cpu-total").textContent = `${numero(total)}%`;
  nucleos($("nucleos"), pi.cpu);
  $("carga").textContent = [pi.load1, pi.load5, pi.load15].map((carga) => numero(carga, 2)).join(" · ");

  medidor("memoria", "Memória", pi.memory_used, pi.memory_total, false);
  $("swap").textContent = pi.swap_total ? `Swap ${gb(pi.swap_used)} de ${gb(pi.swap_total)}` : "Sem swap";
  const discoPorcento = pi.disk_total ? (100 * pi.disk_used) / pi.disk_total : 0;
  medidor("disco", "Disco", pi.disk_used, pi.disk_total, discoPorcento >= DISCO_CHEIO);

  const temperatura = pi.temperature_c === null ? "--" : `${numero(pi.temperature_c)} °C`;
  $("temperatura").textContent = temperatura;
  barra("temperatura-barra", pi.temperature_c ?? 0, `Temperatura: ${temperatura}`,
    pi.temperature_c !== null && pi.temperature_c >= pi.hot_c);

  const frequencia = pi.cpu_mhz === null
    ? "--"
    : `${numero(pi.cpu_mhz / 1000, 1)} / ${numero(pi.cpu_max_mhz / 1000, 1)} GHz`;
  $("frequencia").textContent = frequencia;
  barra("frequencia-barra", pi.cpu_max_mhz ? Math.min(100, (100 * pi.cpu_mhz) / pi.cpu_max_mhz) : 0,
    `Frequência da CPU: ${frequencia}`);

  // De -90 dBm (quase sem sinal) a -30 dBm (ao lado do roteador).
  const wifi = pi.wifi_dbm === null ? "--" : `${numero(pi.wifi_dbm)} dBm · ${sinal(pi.wifi_dbm)}`;
  $("wifi").textContent = wifi;
  barra("wifi-barra", pi.wifi_dbm === null ? 0 : Math.min(100, Math.max(0, ((pi.wifi_dbm + 90) * 100) / 60)),
    `Wi-Fi: ${wifi}`, pi.wifi_dbm !== null && pi.wifi_dbm < -70);

  const [textoEnergia, ruim] = energia(pi.throttled);
  $("energia").textContent = textoEnergia;
  $("energia").classList.toggle("ruim", ruim);
  $("energia").classList.toggle("ok", pi.throttled !== null && !ruim);

  $("processos").textContent = numero(pi.processes);
  $("threads").textContent = numero(pi.threads);
  $("uptime").textContent = duracao(pi.uptime_s);
  $("avisos").replaceChildren(...(avisos.length
    ? avisos.map((mensagem) => aviso("⚠", mensagem, "critico"))
    : [aviso("✓", "Tudo certo: serviços do NeoSon no ar", "ok")]));
}

function quando(servico) {
  if (servico.since === null) return servico.state;
  if (servico.state === "active") return `${servico.oneshot ? "rodando" : "no ar"} há ${ha(servico.since)}`;
  if (servico.state === "failed") return `falhou às ${hora(servico.since)}`;
  if (servico.state === "inactive") {
    return servico.oneshot ? `rodou às ${hora(servico.since)}` : `parado desde ${hora(servico.since)}`;
  }
  return servico.state;
}

function mostrarServicos(servicos, falhas) {
  const posicao = (unidade) => (ORDEM.includes(unidade) ? ORDEM.indexOf(unidade) : ORDEM.length);
  const lista = [...servicos].sort((a, b) => posicao(a.name) - posicao(b.name));
  $("servicos").replaceChildren(...lista.map((servico) => {
    const vezes = falhas.get(servico.name) ?? [];
    let classe = "";
    if (servico.down) classe = "critico";
    else if (vezes.length) classe = "aviso";
    else if (servico.state !== "active" && !servico.oneshot) classe = "parado";
    const ponto = el("span", `ponto ${classe}`);
    ponto.setAttribute("aria-hidden", "true");
    const detalhe = el("small", "", servico.name);
    if (vezes.length) detalhe.append(" · ", el("span", "ruim", `falhou às ${vezes.slice(-3).map(hora).join(", ")}`));
    const titulo = el("span", "nome");
    titulo.append(el("strong", "", nome(servico.name)), detalhe);
    const item = el("li");
    item.append(ponto, titulo, el("span", "quando", quando(servico)));
    return item;
  }));
  const noAr = servicos.filter((servico) => servico.state === "active").length;
  const parados = servicos.filter((servico) => servico.down).length;
  $("servicos-estado").textContent = `${numero(noAr)} no ar`
    + (parados ? ` · ${plural(parados, "parado")}` : "");
}

function cartao(rotulo, valor, nota, ruim = false) {
  const texto = el("p");
  texto.append(el("span", "", rotulo), el("strong", ruim ? "ruim" : "", valor), el("small", "", nota));
  const item = el("article", "cartao");
  item.append(texto);
  return item;
}

function mostrarNeoson(neo) {
  if (!neo) {
    $("neoson").replaceChildren(el("p", "vazio", "Uso do NeoSon indisponível: o banco não abriu."));
    $("neoson-estado").textContent = "--";
    $("banco").textContent = "--";
    return;
  }
  const hoje = neo.today;
  const modelos = Object.keys(hoje.models).join(", ");
  const descartados = neo.outbox.dead_letter ?? 0;
  let fila = `atraso médio ${neo.lag_s === null ? "--" : `${numero(neo.lag_s, 1)} s`}`;
  if (neo.retrying) fila = `${numero(neo.retrying)} em nova tentativa`;
  if (descartados) fila = `${plural(descartados, "descartado")}`;
  $("neoson").replaceChildren(
    cartao("Respostas", numero(hoje.runs_total),
      `${numero(hoje.completed)} concluídas · ${plural(hoje.failed, "falha")}`, hoje.failed > 0),
    cartao("Custo estimado", dolares(hoje.cost_usd),
      `${mil(hoje.input_tokens + hoje.output_tokens)} tokens${modelos ? ` · ${modelos}` : ""}`),
    cartao("Custo em 7 dias", dolares(neo.week_cost_usd), plural(neo.week_runs, "resposta")),
    cartao("Aguardando aprovação", numero(hoje.waiting_approval), "pedidos de hoje"),
    cartao("Fila do worker", numero(neo.outbox.pending ?? 0), fila, descartados > 0),
  );
  $("neoson-estado").textContent = neo.last_run_at === null
    ? "Nenhuma resposta ainda"
    : `Última resposta há ${ha(neo.last_run_at)}`;
  $("banco").textContent = `Banco do NeoSon ${tamanho(neo.db_bytes)}`;
}

function mostrarLogs(logs) {
  const chave = JSON.stringify(logs);
  if (chave === ultimosLogs) return; // a lista só muda a cada 30 s; a rolagem fica
  ultimosLogs = chave;
  const erros = logs.filter((linha) => linha.level === "error").length;
  $("logs-estado").textContent = `${plural(erros, "erro")} · ${plural(logs.length - erros, "aviso")}`
    + (logs.length >= 100 ? " · os 100 mais novos" : "");
  if (!logs.length) {
    $("logs").replaceChildren(el("li", "vazio", "✓ Nenhum aviso ou erro nas últimas 24 h"));
    return;
  }
  $("logs").replaceChildren(...logs.map((linha) => {
    const momento = el("time", "", hora(linha.time));
    momento.dateTime = new Date(linha.time * 1000).toISOString();
    const item = el("li");
    item.append(
      momento,
      el("span", `nivel ${linha.level}`, linha.level === "error" ? "Erro" : "Aviso"),
      el("span", "servico", nome(linha.unit)),
      el("span", "mensagem", linha.message),
    );
    return item;
  }));
}

async function atualizar() {
  const relogio = $("relogio");
  try {
    const resposta = await fetch("/api/estado", { cache: "no-store" });
    if (!resposta.ok) throw new Error(`HTTP ${resposta.status}`);
    const estado = await resposta.json();
    const falhas = falhasPorServico(estado.logs);
    mostrarPi(estado.pi, falhas);
    mostrarServicos(estado.pi.services, falhas);
    mostrarNeoson(estado.neoson);
    mostrarLogs(estado.logs);
    document.body.classList.remove("sem-resposta");
    relogio.textContent = `Atualizado às ${new Date().toLocaleTimeString("pt-BR")}`;
  } catch {
    document.body.classList.add("sem-resposta");
    relogio.textContent = "Pi sem resposta, tentando de novo…";
  } finally {
    setTimeout(atualizar, INTERVALO_MS);
  }
}

atualizar();
