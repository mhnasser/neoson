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
const HISTORICO_MS = 60000;
const SVG = "http://www.w3.org/2000/svg";
const MARGEM = { esquerda: 40, direita: 10, topo: 10, base: 24 };
let ultimosLogs = "";
let historico = { interval_s: 60, points: [] }; // pontos: [unix, cpu %, ram %]
let cursor = null; // índice sob o mouse ou o teclado; null = o mais novo
let escala = null; // posição do gráfico para achar o ponto sob o mouse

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

function svg(tag, atributos, texto) {
  const item = document.createElementNS(SVG, tag);
  for (const [nomeAtributo, valor] of Object.entries(atributos)) item.setAttribute(nomeAtributo, valor);
  if (texto !== undefined) item.textContent = texto;
  return item;
}

function horaCurta(unix) {
  return new Date(unix * 1000).toLocaleTimeString("pt-BR", { hour: "2-digit", minute: "2-digit" });
}

function resumo(pontos, indice, rotulo) {
  const valores = pontos.map((ponto) => ponto[indice]);
  const media = valores.reduce((soma, valor) => soma + valor, 0) / valores.length;
  return `${rotulo} agora ${numero(valores.at(-1))}%, média ${numero(media)}%, máxima ${numero(Math.max(...valores))}%`;
}

function desenharHistorico() {
  const grafico = $("grafico");
  const largura = grafico.clientWidth;
  const altura = grafico.clientHeight;
  if (!largura) return;
  grafico.setAttribute("viewBox", `0 0 ${largura} ${altura}`);
  const pontos = historico.points;
  const w = largura - MARGEM.esquerda - MARGEM.direita;
  const h = altura - MARGEM.topo - MARGEM.base;
  const y = (valor) => MARGEM.topo + h - (Math.min(100, Math.max(0, valor)) / 100) * h;
  const partes = [];
  for (const porcento of [0, 50, 100]) {
    partes.push(
      svg("line", { x1: MARGEM.esquerda, x2: largura - MARGEM.direita, y1: y(porcento), y2: y(porcento), class: "grade-linha" }),
      svg("text", { x: MARGEM.esquerda - 6, y: y(porcento) + 4, "text-anchor": "end", class: "eixo" }, `${porcento}%`),
    );
  }
  if (pontos.length < 2) {
    partes.push(svg("text", { x: MARGEM.esquerda + w / 2, y: MARGEM.topo + h / 2, "text-anchor": "middle", class: "eixo" },
      "Coletando: um ponto por minuto"));
    grafico.replaceChildren(...partes);
    escala = null;
    return;
  }
  const inicio = pontos[0][0];
  const fim = pontos.at(-1)[0];
  const x = (unix) => MARGEM.esquerda + ((unix - inicio) / (fim - inicio)) * w;
  for (let passo = 0; passo <= 4; passo += 1) {
    const ancora = ["start", "middle", "middle", "middle", "end"][passo];
    const quando = inicio + ((fim - inicio) * passo) / 4;
    partes.push(svg("text", { x: x(quando), y: altura - 6, "text-anchor": ancora, class: "eixo" }, horaCurta(quando)));
  }
  for (const [indice, serie] of [[1, "cpu"], [2, "ram"]]) {
    // Um buraco maior que três intervalos (leitura que falhou) quebra a linha.
    const caminho = pontos.map((ponto, i) => {
      const salto = i === 0 || ponto[0] - pontos[i - 1][0] > 3 * historico.interval_s;
      return `${salto ? "M" : "L"}${x(ponto[0]).toFixed(1)},${y(ponto[indice]).toFixed(1)}`;
    }).join("");
    partes.push(svg("path", { d: caminho, class: `linha ${serie}` }));
  }
  const atual = pontos[cursor ?? pontos.length - 1];
  if (cursor !== null) {
    partes.push(svg("line", { x1: x(atual[0]), x2: x(atual[0]), y1: MARGEM.topo, y2: MARGEM.topo + h, class: "mira" }));
  }
  partes.push(
    svg("circle", { cx: x(atual[0]), cy: y(atual[1]), r: 4, class: "marca cpu" }),
    svg("circle", { cx: x(atual[0]), cy: y(atual[2]), r: 4, class: "marca ram" }),
  );
  grafico.replaceChildren(...partes);
  escala = { esquerda: MARGEM.esquerda, w, inicio, fim };

  $("hist-hora").textContent = cursor === null ? "agora" : hora(atual[0]);
  $("hist-cpu").textContent = `${numero(atual[1])}%`;
  $("hist-ram").textContent = `${numero(atual[2])}%`;
  const completo = fim - inicio >= 23.5 * 3600;
  $("hist-periodo").textContent = completo ? "· últimas 24 h" : `· desde ${hora(inicio)}`;
  grafico.setAttribute("aria-label", `Histórico de CPU e RAM ${$("hist-periodo").textContent.slice(2)}: `
    + `${resumo(pontos, 1, "CPU")}; ${resumo(pontos, 2, "RAM")}. Setas mostram cada minuto.`);
}

function apontar(evento) {
  if (!escala) return;
  const caixa = $("grafico").getBoundingClientRect();
  const parte = (evento.clientX - caixa.left - escala.esquerda) / escala.w;
  const alvo = escala.inicio + Math.min(1, Math.max(0, parte)) * (escala.fim - escala.inicio);
  let melhor = 0;
  historico.points.forEach((ponto, i) => {
    if (Math.abs(ponto[0] - alvo) < Math.abs(historico.points[melhor][0] - alvo)) melhor = i;
  });
  cursor = melhor;
  desenharHistorico();
}

function teclado(evento) {
  const ultimo = historico.points.length - 1;
  if (ultimo < 1) return;
  const agora = cursor ?? ultimo;
  const destino = {
    ArrowLeft: Math.max(0, agora - 1),
    ArrowRight: Math.min(ultimo, agora + 1),
    Home: 0,
    End: ultimo,
    Escape: null,
  }[evento.key];
  if (destino === undefined) return;
  evento.preventDefault();
  cursor = destino;
  desenharHistorico();
}

async function buscarHistorico() {
  try {
    const resposta = await fetch("/api/historico", { cache: "no-store" });
    if (resposta.ok) {
      historico = await resposta.json();
      if (cursor !== null) cursor = Math.min(cursor, historico.points.length - 1);
      desenharHistorico();
    }
  } catch {
    // O relógio do topo já avisa quando a Pi não responde.
  } finally {
    setTimeout(buscarHistorico, HISTORICO_MS);
  }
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

const grafico = $("grafico");
grafico.addEventListener("pointermove", apontar);
grafico.addEventListener("pointerdown", apontar);
grafico.addEventListener("pointerleave", () => { cursor = null; desenharHistorico(); });
grafico.addEventListener("keydown", teclado);
grafico.addEventListener("blur", () => { cursor = null; desenharHistorico(); });
new ResizeObserver(desenharHistorico).observe(grafico);

atualizar();
buscarHistorico();
