"use strict";

// Só leitura: os números chegam de /api/estado e entram na página como texto.
const MAQUINAS = [
  { chave: "pi", nome: "Raspberry Pi", ligada: "ligada" },
  { chave: "notebook", nome: "Notebook", ligada: "ligado" },
];
const INTERVALO_MS = 5000;
const GIB = 1024 ** 3;
const DISCO_CHEIO = 90;
const blocos = new Map();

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

function duracao(segundos) {
  const dias = Math.floor(segundos / 86400);
  const horas = Math.floor((segundos % 86400) / 3600);
  const minutos = Math.floor((segundos % 3600) / 60);
  if (dias) return `${dias}d ${horas}h ${minutos}m`;
  if (horas) return `${horas}h ${minutos}m`;
  return `${minutos}m`;
}

function idade(segundos) {
  if (segundos < 60) return `${Math.round(segundos)} s`;
  if (segundos < 3600) return `${Math.floor(segundos / 60)} min`;
  return `${Math.floor(segundos / 3600)} h`;
}

function campo(bloco, nome) {
  return bloco.querySelector(`[data-campo="${nome}"]`);
}

function texto(bloco, nome, valor) {
  campo(bloco, nome).textContent = valor;
}

function montar() {
  const modelo = document.getElementById("maquina");
  const painel = document.getElementById("maquinas");
  for (const maquina of MAQUINAS) {
    const bloco = modelo.content.firstElementChild.cloneNode(true);
    texto(bloco, "nome", maquina.nome);
    texto(bloco, "ligada-rotulo", `${maquina.ligada[0].toUpperCase()}${maquina.ligada.slice(1)} há`);
    painel.append(bloco);
    blocos.set(maquina.chave, bloco);
  }
}

function nucleos(lista, cpu) {
  while (lista.children.length < cpu.length) {
    const item = document.createElement("li");
    item.append(document.createElement("span"), document.createElement("progress"), document.createElement("span"));
    item.children[1].max = 100;
    lista.append(item);
  }
  while (lista.children.length > cpu.length) lista.lastElementChild.remove();
  lista.classList.toggle("muitos", cpu.length > 8); // linhas mais juntas
  cpu.forEach((uso, indice) => {
    const [nome, barra, valor] = lista.children[indice].children;
    nome.textContent = String(indice + 1);
    barra.value = uso;
    barra.setAttribute("aria-label", `Núcleo ${indice + 1}: ${numero(uso)}%`);
    valor.textContent = `${numero(uso)}%`;
  });
}

function medidor(bloco, nome, usado, total, critico) {
  const arco = campo(bloco, nome);
  const parte = total ? Math.min(1, usado / total) : 0;
  // O arco tem 270° de 360°: 75 das 100 unidades do círculo.
  arco.querySelector(".valor").setAttribute("stroke-dasharray", `${(parte * 75).toFixed(2)} 100`);
  arco.classList.toggle("critico", critico);
  arco.setAttribute("aria-label", `${nome === "memoria" ? "Memória" : "Disco"}: ${gb(usado)} de ${gb(total)}`);
  texto(bloco, `${nome}-usado`, gb(usado));
  texto(bloco, `${nome}-total`, `/ ${gb(total)}`);
}

function aviso(icone, mensagem, classe) {
  const item = document.createElement("li");
  const simbolo = document.createElement("span");
  simbolo.className = "icone";
  simbolo.setAttribute("aria-hidden", "true");
  simbolo.textContent = icone;
  const frase = document.createElement("span");
  frase.textContent = mensagem;
  item.className = classe;
  item.append(simbolo, frase);
  return item;
}

function mostrar(maquina, dados) {
  const bloco = blocos.get(maquina.chave);
  const fora = !dados || dados.stale === true;
  bloco.classList.toggle("fora", fora);
  campo(bloco, "grade").hidden = fora;
  campo(bloco, "sem-sinal").hidden = !fora;
  if (fora) {
    const quando = dados ? ` há ${idade(dados.age_s)}` : "";
    texto(bloco, "estado", `Sem sinal${quando}`);
    texto(bloco, "sem-sinal", dados
      ? `${maquina.nome} sem sinal${quando}. Os números voltam sozinhos quando ele enviar de novo.`
      : `${maquina.nome} ainda não enviou números desde que o painel da Pi iniciou.`);
    bloco.classList.remove("alerta");
    return;
  }
  bloco.classList.toggle("alerta", dados.alerts.length > 0);
  texto(bloco, "estado", `No ar · ${maquina.ligada} há ${duracao(dados.uptime_s)}`);
  nucleos(campo(bloco, "nucleos"), dados.cpu);
  medidor(bloco, "memoria", dados.memory_used, dados.memory_total, false);
  const discoPorcento = dados.disk_total ? (100 * dados.disk_used) / dados.disk_total : 0;
  medidor(bloco, "disco", dados.disk_used, dados.disk_total, discoPorcento >= DISCO_CHEIO);

  const temperatura = campo(bloco, "temperatura-barra");
  const quente = dados.temperature_c !== null && dados.temperature_c >= dados.hot_c;
  temperatura.value = dados.temperature_c ?? 0;
  temperatura.classList.toggle("critico", quente);
  texto(bloco, "temperatura", dados.temperature_c === null ? "--" : `${numero(dados.temperature_c)} °C`);
  temperatura.setAttribute("aria-label", `Temperatura: ${campo(bloco, "temperatura").textContent}`);

  // Com bateria (notebook) mostra a carga; sem bateria (Pi), a frequência da CPU.
  const extra = campo(bloco, "extra-barra");
  if (dados.battery_percent !== null) {
    texto(bloco, "extra-rotulo", "Bateria");
    extra.value = dados.battery_percent;
    texto(bloco, "extra", `${numero(dados.battery_percent)}% · ${dados.on_battery ? "na bateria" : "na tomada"}`);
  } else {
    texto(bloco, "extra-rotulo", "Frequência da CPU");
    extra.value = dados.cpu_max_mhz ? Math.min(100, (100 * dados.cpu_mhz) / dados.cpu_max_mhz) : 0;
    texto(bloco, "extra", dados.cpu_mhz === null
      ? "--"
      : `${numero(dados.cpu_mhz / 1000, 1)} / ${numero(dados.cpu_max_mhz / 1000, 1)} GHz`);
  }
  extra.setAttribute("aria-label", `${campo(bloco, "extra-rotulo").textContent}: ${campo(bloco, "extra").textContent}`);

  texto(bloco, "uptime", duracao(dados.uptime_s));
  texto(bloco, "processos", numero(dados.processes));
  texto(bloco, "threads", numero(dados.threads));
  texto(bloco, "carga", numero(dados.load1, 2));
  const lista = dados.alerts.length
    ? dados.alerts.map((mensagem) => aviso("⚠", mensagem, "critico"))
    : [aviso("✓", "Tudo certo: serviços do NeoSon no ar", "ok")];
  campo(bloco, "avisos").replaceChildren(...lista);
}

async function atualizar() {
  const relogio = document.getElementById("relogio");
  try {
    const resposta = await fetch("/api/estado", { cache: "no-store" });
    if (!resposta.ok) throw new Error(`HTTP ${resposta.status}`);
    const estado = await resposta.json();
    for (const maquina of MAQUINAS) mostrar(maquina, estado[maquina.chave]);
    document.body.classList.remove("sem-resposta");
    relogio.textContent = `Atualizado às ${new Date().toLocaleTimeString("pt-BR")}`;
  } catch {
    document.body.classList.add("sem-resposta");
    relogio.textContent = "Pi sem resposta, tentando de novo…";
  } finally {
    setTimeout(atualizar, INTERVALO_MS);
  }
}

montar();
atualizar();
