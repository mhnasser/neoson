# ADR-026 — Sandbox isolado na Pi: navegador, arquivos e Python

- **Status:** accepted
- **Data:** 2026-12-23
- **Aceite:** 2026-12-24, pelo dono, com três mudanças (seção "Mudanças do aceite", que
  prevalece sobre o texto original onde os dois divergem).
- **Referências:** [ADR-003](ADR-003-Seguranca-Tools.md), [ADR-006](ADR-006-Import-Boundaries.md),
  [ADR-007](ADR-007-Skills.md), [ADR-012](ADR-012-Personal-Writes.md),
  [ADR-018](ADR-018-Web-Fetch.md), [ADR-022](ADR-022-Pi-Core-Compute-Node.md),
  [ADR-023](ADR-023-Companion.md).

## Contexto

Para operar ambientes digitais, o NeoSon só tem a `web_fetch` (leitura com proteção de rede) e as
integrações por API. Faltam três coisas:

- navegar em páginas que dependem de JavaScript;
- preencher formulários;
- manipular arquivos e rodar pequenas análises em Python.

O notebook saiu do projeto (2026-12-16). A Pi é o único host e roda a voz, que não pode piorar
(ADR-022).

O processo do gateway guarda os segredos (chave do modelo, tokens da Microsoft, chaveiro
destravado) e o banco do dono. Um navegador ou um código rodando dentro dele herdaria esse acesso.
Uma página maliciosa ou um código escrito a partir de conteúdo de fora poderiam ler o banco, mandar
os tokens para fora ou travar a Pi no meio de uma conversa.

## Decisão

### Usuário e workspace

- **Usuário Unix `neoson-sandbox`:**
  - sem shell de login, sem `sudo`, fora dos grupos do dono;
  - sem leitura do home do dono, do banco, do `server.env` ou do chaveiro (o home do dono fica
    `700`).
- **Workspace por job** em `/var/lib/neoson-sandbox/jobs/<id>`, apagado no fim:
  - dono `neoson-sandbox`, com cota de disco;
  - os arquivos de entrada entram por cópia;
  - os de saída voltam por cópia, com tamanho máximo.
- **Pasta de arquivos do dono** (`/var/lib/neoson-sandbox/files`): a mudança que trouxer os
  arquivos do dono decide se ela persiste entre jobs. Ela nunca contém o banco nem segredos.

### Execução

- **Unidade transitória por job.** Cada job vira uma unidade `systemd-run --uid=neoson-sandbox`,
  disparada por um único wrapper fixo (`/usr/local/bin/neoson-sandbox-run`).
  - O usuário do gateway só pode chamar esse wrapper, por uma regra de `sudoers` sem argumentos
    livres. (Trocado na implantação por um socket do systemd; veja a emenda de implantação.)
  - O pedido entra como JSON na entrada padrão, e o resultado sai como JSON, com tamanho máximo.
- **Proteções da unidade:**
  - `ProtectSystem=strict`, `ProtectHome=yes`, `PrivateTmp=yes`, `PrivateDevices=yes`,
    `NoNewPrivileges=yes`;
  - `ReadWritePaths` só no workspace do job, e `CapabilityBoundingSet=` vazio.
- **Limites** (padrões configuráveis):

  | Job | `MemoryMax` | `RuntimeMaxSec` |
  |---|---|---|
  | Python e arquivos | 512 MB | 60 s |
  | Navegador | 1 GB | 120 s |

  Além disso: `CPUQuota=100%` (um núcleo), `TasksMax`, `Nice=15` e `IOSchedulingClass=idle`.
- **Rede:**
  - Python e arquivos rodam sem rede (`IPAddressDeny=any`).
  - O navegador sai para a internet com as mesmas regras da `web_fetch` (ADR-018): sem
    `localhost`, faixas privadas, link-local ou multicast (`IPAddressDeny` dessas faixas), só
    `http`/`https` e sem downloads executáveis.
- **Sem shell genérico.** Só jobs tipados:

  | Job | Faz | Risco |
  |---|---|---|
  | `browser_read` | Abre uma URL, devolve texto e captura de tela | `read`; saída é conteúdo de fora |
  | `browser_fill` | Preenche campos de um formulário, sem enviar; devolve a captura | `read`; saída é conteúdo de fora |
  | `browser_submit` | Envia o formulário preenchido | `sensitive_write` |
  | `file_read` / `file_write` | Lê ou grava dentro do workspace | `read` (escrita só no sandbox) |
  | `python_run` | Roda um script sem rede sobre os arquivos do workspace | `read`; saída é conteúdo de fora |

### Política

- **Conteúdo de fora:** toda saída do sandbox entra em `EXTERNAL_CONTENT_TOOLS`. Ela trava as
  escritas internas na mesma execução e contamina o histórico, como `web_fetch` e e-mail.
- **Envio de formulário:** é uma ação aprovável concreta (ADR-003). A aprovação fica presa à URL,
  aos campos com os valores e ao hash da captura de tela mostrada ao dono. Se a página mudar antes
  do envio, a aprovação perde a validade.
- **Fundo:** tarefas de fundo (sem principal, ADR-023) podem ler e calcular, mas nunca enviam.
- **Cookies:** o sandbox não recebe sessões, senhas nem cookies do dono. Login em sites fica fora
  desta decisão.

### Voz

- **Sem disputar a fala:** um job só começa com a voz parada. Durante um turno de voz (do fim da
  fala ao último áudio), os jobs em andamento ficam congelados (`systemctl freeze` da unidade, pelo
  wrapper) e voltam depois.
- **Medição:** antes de ligar o sandbox, o tempo do fim da fala ao primeiro áudio (p50/p95) é
  comparado com a linha de base da ADR-022, como nas outras fases.

## Mudanças do aceite (2026-12-24)

1. **Terminal livre no sandbox.** Além dos jobs tipados, existe `shell_run`: um comando de shell
   qualquer no workspace do job, como o usuário `neoson-sandbox`.
   - Valem as mesmas proteções e limites: unidade transitória, `ProtectSystem=strict`,
     `ProtectHome`, sem segredos nem acesso ao home e ao banco do dono, e memória, tempo e CPU
     limitados.
   - O shell sai para a internet pública (instalar pacotes, baixar dados), com as mesmas faixas
     bloqueadas da `web_fetch`: rede da casa, `localhost`, link-local e multicast. Isso vale
     também para o Python.
   - O IPv6 fica desligado no sandbox, porque um prefixo global da rede da casa escaparia às
     faixas fixas.
   - **Tarefas de fundo rodam sem rede.** Ninguém está olhando, e o histórico pode trazer
     conteúdo de fora, então nada sai. Na conversa com o dono, o terminal segue livre, e o risco
     de uma página induzir o envio de dados é o mesmo aceito na leitura livre da web.
   - O próprio wrapper limita a saída da unidade (16 MB) e a encerra acima disso, porque o
     gateway não consegue matar o `sudo`.
   - A saída é conteúdo de fora. Como no navegador, enviar dados a terceiros que exijam o dono
     (formulário, compra, login) continua pedindo o sim.
2. **Harness de coding do NeoSon.** O código que o NeoSon gerar no sandbox segue os padrões do
   projeto: Python 3.13, tipagem estrita (mypy), Ruff com a configuração do repositório e testes
   com pytest. Um job de coding prepara um workspace com essa configuração e roda os gates. O
   resultado volta com o que passou e o que falhou.
   - O código continua sem ser publicado sozinho (ADR-007): rascunho no sandbox, PR pelo agente
     de código e o sim do dono.
3. **Pesquisa na internet livre.** Ler páginas públicas (`web_fetch`) não pede mais aprovação por
   domínio; a busca (`web_search`) já não pedia. Ficam a proteção de rede da ADR-018, o limite de
   tamanho e a marca de conteúdo de fora. Pesquisa de produtos (custo-benefício em OLX, Mercado
   Livre e Amazon) é um uso principal.

### Emenda de implementação (2026-12-24): impressão do formulário

A aprovação do envio fica presa à URL, aos campos com os valores e a uma impressão do formulário,
e não ao hash da captura de tela. Uma captura muda a cada carga (anúncios, animações, horário), o
que invalidaria quase toda aprovação.

- **Impressão:** SHA-256 da URL final, do HTML e do valor de cada campo, do HTML do botão e do
  formulário dele: destino (`action`/`formaction`), método, alvo e cada controle, com o valor dos
  visíveis (marcados, pré-preenchidos) e só nome e tipo dos ocultos, que mudam a cada carga. O
  formulário é lido pelos getters do protótipo, que um campo chamado `action` não sobrescreve.
- **À vista do dono:** o resumo mostra o destino e o que mais vai junto (pré-preenchidos,
  marcados e ocultos, com valor); o que for cortado aparece marcado ("…", "e mais N campos").
- **Conferir não digita:** `browser_fill` carrega a página, calcula a impressão, o destino e os
  extras e tira a captura **sem digitar nada**; os valores aparecem só no resumo e no cartão de
  aprovação. Nada do que o dono vai mandar chega à página antes do sim. Cortar a rede no meio do
  job não bastaria: conexões abertas pela página (WebSocket, workers) seguiriam vivas.
- **Envio:** o job carrega a página, confere a impressão **antes** de digitar, arma o guarda,
  digita, confere que destino, método, alvo e os outros controles (ocultos inclusive) não
  mudaram e clica. Com o guarda armado, nenhuma navegação passa antes do clique, e depois dele
  nenhum quadro ou pop-up navega para outro destino (o POST compara a URL inteira; o GET, sem a
  consulta, que é o próprio formulário); só a navegação do envio, com o mesmo método e no quadro
  esperado, o desarma. Outra é bloqueada e o envio volta como desviado. Service
  workers ficam bloqueados.
- **Limite:** JavaScript malicioso da própria página pode mexer no DOM que o job lê. O dono vê a
  captura, o destino e os extras antes de aprovar.
- **Sandbox do Chromium:** desligado, porque precisa de namespaces que a unidade proíbe. Quem isola
  é a unidade do systemd, e cada job (navegador ou terminal) só vê o workspace da própria conversa
  (`TemporaryFileSystem` sobre os workspaces e `BindPaths` do atual).

### Emenda de implantação (2026-12-24): socket em vez de `sudo`

Na Pi, o gateway roda com `NoNewPrivileges=true` (endurecimento do instalador), e com isso o
`sudo` não sobe para root: a regra de `sudoers` não serve. Em vez de tirar essa proteção do
processo que guarda os segredos, o wrapper passou a ser ativado pelo systemd por um socket Unix
(`/run/neoson-sandbox.sock`, dono root, grupo primário do usuário do gateway, `0660`,
`Accept=yes`). Cada conexão traz uma linha JSON (`run`, `freeze`, `thaw` ou `clean`) e recebe outra,
com o código de saída e o começo de cada saída. A regra de `sudoers` saiu. Junto, o kernel da Pi
precisou de `cgroup_enable=memory` no `cmdline.txt`: sem o controlador de memória, o `MemoryMax`
das unidades era ignorado.

Fica como estava: tarefas de fundo nunca enviam, o sandbox não recebe senhas nem cookies, e nada
disputa com a voz.

## Alternativas consideradas

| Alternativa | Por que não |
|---|---|
| Rodar no processo do gateway | Herdaria segredos, banco e chaveiro |
| Contêiner (Docker/Podman) | Mais memória e manutenção na Pi; o `systemd` já dá isolamento, limites e congelamento |
| `firejail`/`bubblewrap` | Isolam bem, mas não dão limite de CPU/RAM nem congelamento integrados; o `systemd` já está no sistema |
| Outra máquina | O notebook saiu do projeto; uma VM na nuvem exigiria conta e custo |
| Navegador de terceiros por API | As páginas e os dados do dono passariam por outro fornecedor |
| Shell com lista de comandos permitidos | Lista sempre incompleta; no aceite, o dono preferiu o terminal livre, contido pelo isolamento e pelos limites |

## Consequências

- **Instalação:** a Pi ganha o usuário `neoson-sandbox`, o wrapper, a regra de `sudoers` e o
  navegador headless (Chromium) no ambiente desse usuário. A instalação pede `sudo`, ou seja, uma
  ação do dono.
- **Implementação:** em três mudanças: primeiro arquivos e Python, depois o navegador, por
  último os arquivos do dono.
- **Memória:** o Chromium ocupa centenas de MB; com `MemoryMax`, um job pesado falha sozinho, em
  vez de derrubar a voz.
- **Atraso:** com a pausa durante a voz, jobs podem atrasar enquanto o dono conversa com o robô.
- **Testes:** o comportamento real do isolamento só é testável na Pi (sem rede, sem leitura fora
  do workspace, limites). O CI cobre o protocolo e a política com um executor falso.
