"use strict";

// Só leitura: os números chegam de /api/jogo e entram na página como texto.
const INTERVALO_MS = 60000;
const BLOCOS = 10;
const TIPOS = { mission: "Missão", consume: "Consumo", withdraw: "Saque", interest: "Juros", reversal: "Estorno" };
const GRUPOS = { main: "Principais", side: "Secundárias" };
const MESES = ["jan", "fev", "mar", "abr", "mai", "jun", "jul", "ago", "set", "out", "nov", "dez"];
const filtros = document.getElementById("filtros");
let filtrado = false; // até o dono mexer nos filtros, vale o padrão do servidor (esta semana)
let pedidos = 0;
let missoesNoFiltro = "";

function numero(valor) {
  return valor.toLocaleString("pt-BR");
}

function sinal(valor) {
  return valor > 0 ? `+${numero(valor)}` : numero(valor);
}

let comAno = false; // período que atravessa anos: o dia leva o ano, senão 03/01 seria ambíguo

function dia(iso) {
  const [ano, mes, d] = iso.split("-");
  return comAno ? `${d}/${mes}/${ano.slice(2)}` : `${d}/${mes}`;
}

function semana(iso) {
  const [ano, numeroDaSemana] = iso.split("-W");
  const rotulo = `Semana ${Number(numeroDaSemana)}`;
  return Number(ano) === new Date().getFullYear() ? rotulo : `${rotulo}/${ano}`;
}

function el(tag, classe, texto) {
  const elemento = document.createElement(tag);
  if (classe) elemento.className = classe;
  if (texto !== undefined) elemento.textContent = texto;
  return elemento;
}

function figura(tag, classe, rotulo, ...partes) {
  // Como em panel.js: o leitor de tela lê o aria-label com os números, não os blocos.
  const elemento = el(tag, classe);
  elemento.setAttribute("role", "img");
  elemento.setAttribute("aria-label", rotulo);
  elemento.append(...partes);
  return elemento;
}

function blocos(valor, maximo, largura = BLOCOS) {
  const parte = maximo > 0 ? Math.min(Math.max(valor, 0), maximo) / maximo : 0;
  const cheios = valor > 0 ? Math.max(1, Math.round(parte * largura)) : 0;
  const barra = el("span", "blocos");
  barra.setAttribute("aria-hidden", "true");
  barra.append(el("span", "cheio", "■".repeat(cheios)), el("span", "vazio", "□".repeat(largura - cheios)));
  return barra;
}

function grupo(titulo, lista) {
  const caixa = el("div", "grupo");
  caixa.append(el("h3", "", titulo), lista);
  return caixa;
}

function vazio(mensagem) {
  return el("p", "vazio", mensagem);
}

function trocarTexto(id, valor) {
  const elemento = document.getElementById(id);
  if (elemento.textContent !== valor) elemento.textContent = valor; // sem repetir o aviso
}

function mostrarStatus(dados) {
  trocarTexto("saldo", numero(dados.balance));
  document.getElementById("saldo").classList.toggle("negativo", dados.balance < 0);
  trocarTexto("divida", numero(dados.debt));
  trocarTexto("juros", numero(dados.next_interest));
  const ativas = dados.missions.filter((missao) => missao.active);
  const meta = ativas.reduce((soma, missao) => soma + missao.weekly_target * missao.coins, 0);
  const ganho = dados.week.reduce((soma, linha) => soma + linha.earned, 0);
  trocarTexto("semana", `${numero(ganho)} de ${numero(meta)}`);
}

function mostrarMissoes(linhas) {
  const partes = [];
  for (const [tipo, titulo] of Object.entries(GRUPOS)) {
    const doTipo = linhas.filter((linha) => linha.kind === tipo);
    if (!doTipo.length) continue;
    const lista = el("ul", "barras");
    for (const linha of doTipo) {
      const item = el("li", linha.done >= linha.target ? "completa" : "");
      item.append(figura("div", "linha", `${linha.mission}: ${linha.done} de ${linha.target} vezes, ${sinal(linha.earned)} moedas`,
        el("span", "nome", linha.mission),
        blocos(linha.done, linha.target, Math.min(linha.target, BLOCOS)),
        el("span", "conta", `${linha.done}/${linha.target}`),
        el("span", "num ganho", sinal(linha.earned))));
      lista.append(item);
    }
    partes.push(grupo(titulo, lista));
  }
  document.getElementById("missoes").replaceChildren(...(partes.length ? partes : [vazio("Nenhuma missão ativa. Crie uma pela conversa.")]));
}

function rotuloDoGrupo(inicio, grupo) {
  const [ano, mes] = inicio.split("-");
  if (grupo === "day") return dia(inicio);
  if (grupo === "week") return `Semana de ${dia(inicio)}`;
  return `${MESES[Number(mes) - 1]}/${ano}`;
}

function mostrarHistorico(baldes, grupo) {
  const maximo = Math.max(1, ...baldes.flatMap((b) => [b.earned, b.spent, b.interest]));
  const itens = baldes.map((balde) => {
    const rotulo = rotuloDoGrupo(balde.start, grupo);
    const topo = el("p", "balde-topo");
    topo.append(el("span", "", rotulo), el("strong", `num ${balde.net < 0 ? "gasto" : "ganho"}`, sinal(balde.net)));
    const linhas = [topo, linhaDaSerie("ganhos", "Ganhos", balde.earned, maximo), linhaDaSerie("gastos", "Gastos", balde.spent, maximo)];
    if (balde.interest) linhas.push(linhaDaSerie("juros", "Juros", balde.interest, maximo));
    const item = el("li");
    item.append(figura("div", "balde",
      `${rotulo}: ganhou ${numero(balde.earned)}, gastou ${numero(balde.spent)}, juros ${numero(balde.interest)}, saldo do período ${sinal(balde.net)}`,
      ...linhas));
    return item;
  });
  document.getElementById("historico").replaceChildren(...(itens.length ? itens : [el("li", "vazio", "Nada no período.")]));
}

function linhaDaSerie(classe, nome, valor, maximo) {
  const linha = el("p", `serie ${classe}`);
  linha.append(el("span", "", nome), blocos(valor, maximo), el("span", "num", numero(valor)));
  return linha;
}

function mostrarCrescimento(linhas) {
  const porMissao = new Map();
  for (const linha of linhas) {
    if (!porMissao.has(linha.mission)) porMissao.set(linha.mission, []);
    porMissao.get(linha.mission).push(linha);
  }
  const partes = [];
  for (const [missao, semanas] of porMissao) {
    const lista = el("ul", "barras");
    for (const linha of semanas) {
      const porcento = Math.round((100 * linha.done) / linha.target);
      const item = el("li", linha.done >= linha.target ? "completa" : "");
      item.append(figura("div", "linha semana", `${missao}, ${semana(linha.week)}: ${linha.done} de ${linha.target}, ${porcento}% da meta`,
        el("span", "nome", semana(linha.week)),
        blocos(linha.done, linha.target),
        el("span", "num", `${porcento}%`)));
      lista.append(item);
    }
    partes.push(grupo(missao, lista));
  }
  document.getElementById("crescimento").replaceChildren(...(partes.length ? partes : [vazio("Nenhuma missão cumprida no período.")]));
}

function mostrarExtrato(lancamentos, limite) {
  const linhas = lancamentos.map((lancamento) => {
    const linha = el("tr", lancamento.reversed ? "estornado" : "");
    const nome = el("td", "", lancamento.label);
    if (lancamento.reversed) nome.append(el("span", "marca", " (estornado)"));
    linha.append(
      el("td", "", dia(lancamento.day)),
      nome,
      el("td", "", TIPOS[lancamento.kind] ?? lancamento.kind),
      el("td", `num ${lancamento.amount < 0 ? "gasto" : "ganho"}`, sinal(lancamento.amount)));
    return linha;
  });
  document.getElementById("extrato").replaceChildren(...linhas);
  const nota = document.getElementById("extrato-nota");
  nota.hidden = lancamentos.length > 0 && lancamentos.length < limite;
  nota.textContent = lancamentos.length ? `Mostrando os ${limite} lançamentos mais recentes do período.` : "Nenhum lançamento no período.";
}

function mostrarMissoesNoFiltro(missoes) {
  const chave = JSON.stringify(missoes);
  if (chave === missoesNoFiltro) return; // refazer a lista fecharia o seletor aberto
  missoesNoFiltro = chave;
  const seletor = filtros.elements.missao;
  const atual = seletor.value;
  seletor.replaceChildren(new Option("Todas", ""),
    ...missoes.map((missao) => new Option(missao.active ? missao.name : `${missao.name} (inativa)`, String(missao.id))));
  seletor.value = atual;
  if (seletor.selectedIndex < 0) seletor.value = "";
}

function mostrar(dados) {
  comAno = dados.query.start.slice(0, 4) !== dados.query.end.slice(0, 4);
  if (!filtrado) {
    filtros.elements.de.value = dados.query.start;
    filtros.elements.ate.value = dados.query.end;
    filtros.elements.agrupar.value = dados.query.group;
  }
  mostrarMissoesNoFiltro(dados.missions);
  mostrarStatus(dados);
  mostrarMissoes(dados.week);
  mostrarHistorico(dados.history, dados.query.group);
  mostrarCrescimento(dados.growth);
  mostrarExtrato(dados.entries, dados.query.entries_limit);
}

function endereco() {
  if (!filtrado) return "/api/jogo";
  const parametros = new URLSearchParams();
  for (const [nome, valor] of new FormData(filtros)) if (valor) parametros.set(nome, valor);
  return `/api/jogo?${parametros}`;
}

function falha(mensagem) {
  document.body.classList.add("sem-resposta");
  document.getElementById("relogio").textContent = mensagem;
}

async function carregar() {
  const pedido = ++pedidos;
  try {
    const resposta = await fetch(endereco(), { cache: "no-store" });
    const dados = await resposta.json();
    if (pedido !== pedidos) return; // chegou depois de um pedido mais novo
    if (resposta.status === 400) {
      trocarTexto("aviso", dados.erro);
      return;
    }
    if (!resposta.ok) {
      falha(`${dados.erro ?? "Jogo indisponível."} Tentando de novo…`);
      return;
    }
    trocarTexto("aviso", "");
    mostrar(dados);
    document.body.classList.remove("sem-resposta");
    document.getElementById("relogio").textContent = `Atualizado às ${new Date().toLocaleTimeString("pt-BR")}`;
  } catch {
    if (pedido === pedidos) falha("Pi sem resposta, tentando de novo…");
  }
}

async function ciclo() {
  await carregar();
  setTimeout(ciclo, INTERVALO_MS);
}

filtros.addEventListener("change", () => {
  filtrado = true;
  carregar();
});
filtros.addEventListener("submit", (evento) => evento.preventDefault());

// Setas andam entre as janelas, como num menu de jogo; dentro dos campos, ficam com eles.
document.addEventListener("keydown", (evento) => {
  const janelas = [...document.querySelectorAll(".janela")];
  const atual = janelas.indexOf(evento.target);
  if (atual < 0 || evento.altKey || evento.ctrlKey || evento.metaKey) return;
  const passo = { ArrowDown: 1, ArrowRight: 1, ArrowUp: -1, ArrowLeft: -1 }[evento.key];
  let destino;
  if (passo) destino = (atual + passo + janelas.length) % janelas.length;
  else if (evento.key === "Home") destino = 0;
  else if (evento.key === "End") destino = janelas.length - 1;
  else return;
  evento.preventDefault();
  janelas[destino].focus();
});

ciclo();
