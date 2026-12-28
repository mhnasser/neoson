# NeoSon

Assistente pessoal de IA com interface física, motor Python próprio, memória, skills e melhoria
contínua. A especificação técnica e os diagramas estão em [`docs/architecture/`](docs/architecture/);
as decisões de arquitetura, em [`docs/decisions/`](docs/decisions/).

> **Estado:** em uso diário numa Raspberry Pi 5, que roda tudo sozinha
> ([ADR-022](docs/decisions/ADR-022-Pi-Core-Compute-Node.md)); o PC só guarda uma cópia do
> backup. Hoje o NeoSon:
>
> - conversa por voz no robô: wake word "Ei NeoSon", transcrição pela OpenAI ou por Whisper
>   local e fala local com Piper em streaming. Tem rosto animado na tela de 7", aprovação de
>   ações pelo toque, status no display do peito e a câmera, que mostra ao vivo ou descreve o
>   que vê quando pedido. Fala sozinho os lembretes quando a câmera vê o dono sozinho na
>   frente da tela, com reconhecimento do rosto feito só na Pi;
> - conversa pelo WhatsApp, por texto e áudio (e responde em áudio quando pedido), através de
>   uma ponte local; cria figurinhas e imagens, manda a foto da câmera e guarda PDFs,
>   arquivos de texto e fotos de documentos para consultar depois;
> - lê a agenda e o e-mail do Outlook, cria, altera ou exclui compromissos (inclusive
>   séries) e cria rascunhos, sempre com aprovação concreta de cada ação
>   ([ADR-003](docs/decisions/ADR-003-Seguranca-Tools.md)); outros servidores MCP entram por
>   configuração, só com as ferramentas que o dono declara ([MCP](docs/runbooks/mcp.md));
> - guarda tarefas e lembretes que sobrevivem a reinícios: um relógio próprio os executa no
>   horário e o NeoSon inicia a conversa pelo WhatsApp ou pela voz, com orçamento mensal
>   para o trabalho de fundo ([ADR-023](docs/decisions/ADR-023-Companion.md)); também avisa
>   sozinho antes de cada compromisso, quando a agenda muda ou conflita e quando um serviço
>   cai ou o backup atrasa ([sinais](docs/runbooks/sinais.md));
> - lembra conversas e fatos com a fonte, mantém o perfil do dono e um grafo de conhecimento e lê
>   textos, PDFs e imagens (OCR local);
> - usa skills versionadas e avaliadas por fixtures, e propõe melhorias sem ativá-las sozinho;
> - registra custo, uso e o trace de cada execução, com um painel web autenticado, painéis no
>   Obsidian e um painel do sistema na rede de casa; ali também fica a página do jogo pessoal
>   de missões e moedas ([ADR-025](docs/decisions/ADR-025-Jogo-Pessoal.md)).
>
> Por baixo há um Agent Loop próprio, com limites de passos, tempo e tokens, Policy Engine,
> outbox com worker, SQLite com migrações e CI com Ruff, mypy estrito, Import Linter e pytest.
> Próximos passos: memória em camadas com consolidação noturna, reconhecer a voz do dono,
> briefing diário e subagentes em paralelo com verificação do resultado. A arquitetura atual está desenhada em
> [`docs/architecture/`](docs/architecture/README.md).

## Requisitos

- Python 3.13, fixado em `.python-version` (a mesma versão da Raspberry Pi).
- [uv](https://docs.astral.sh/uv/) 0.12 (testado com 0.12.21).

## Setup

```bash
uv sync --all-packages
```

O comando cria `.venv/` com Python 3.13 e instala todos os membros do workspace em modo editável,
junto com as ferramentas de desenvolvimento, nas versões fixadas em `uv.lock`. Se o Python 3.13 não
estiver instalado, o uv faz o download.

Em pastas sincronizadas (OneDrive, Dropbox), use `UV_LINK_MODE=copy`: o uv não consegue criar
hardlinks nelas.

## Executar

```bash
uv run --package neoson-gateway neoson-gateway   # padrão: http://127.0.0.1:8000 (NEOSON_GATEWAY_*)
uv run --package neoson-worker neoson-worker    # consome a outbox (--once: processa e sai)
uv run --package neoson-robot neoson-robot "Olá, NeoSon"   # envia uma mensagem e mostra a resposta
```

O worker processa os eventos que o gateway grava junto com cada resposta (transactional outbox,
[ADR-002](docs/decisions/ADR-002-Persistencia.md)). A entrega é pelo menos uma vez: se o worker
cair, outro assume o evento quando o lease vence, e `worker_effects` garante que o efeito não se
repete. Falhas são refeitas com backoff exponencial e, esgotadas as tentativas, vão para
`dead_letter`. Os efeitos de hoje: registrar uso e custo de cada execução em `usage_records` e
atualizar o vault do Obsidian.

### Vault do Obsidian

O worker mantém em `NEOSON_VAULT_PATH` (padrão `data/NeoSon-Vault`) a nota diária
`Metricas/Diarias/AAAA-MM-DD.md` (YAML frontmatter com execuções, sucesso, tokens, cache e custo) e
os painéis `Dashboard/Home.md`, `Dashboard/LLM-Custos.md` e `Dashboard/NeoSon-System.md` (fila,
dead letters e atraso do worker). Só agregados: nenhum texto de conversa, prompt ou segredo vai
para o vault. A escrita é atômica, e um arquivo só é regravado quando os dados mudam. Para
regerar tudo a partir do banco, use `neoson-worker --export-vault`; para desligar a exportação,
`NEOSON_METRICS_EXPORT_ENABLED=false`. O custo usa os preços de `NEOSON_LLM_PRICES` (USD por
milhão de tokens, por modelo); sem preço, aparece como —.

`Dashboard/Memory-Intelligence.md` mostra contagens da memória: memórias curadas, fatos do
grafo por estado e tipo de fonte, fila de revisão, contradições, jobs de extração e documentos,
sem nomes nem textos.

`Dashboard/Skills-Learning.md` mostra o histórico por versão das skills: estado, execuções,
sucesso, tokens, custo conhecido e última avaliação. Cada skill ativa tem uma nota com
frontmatter e as instruções (`SKILL.md`) da versão ativa em `Skills/Ativas/<id>.md`; rollback atualiza essa nota e retirada remove a nota
gerada, preservando o histórico no painel. Aprovações, rollback, retirada e avaliações
atualizam o painel pelo worker, assim como os resultados das execuções. A última avaliação
corresponde à mesma versão e checksum; seus tokens e custos ficam separados do uso normal.
O custo conhecido pode ser parcial: o painel também informa quantas execuções não têm custo.
Sem skills aprovadas, mostra o catálogo vazio. Nenhuma skill é aprovada pela exportação.

O mesmo painel reúne propostas por estado e as últimas comparações base/candidata,
incluindo regressões por caso. `Skills/Propostas/<uuid>.md` preserva cada proposta com
tokens, custo, duração e indicação de candidata ativa. Depois de rollback, a aprovação
continua no histórico, mas a nota indica que a candidata deixou de estar ativa. Conversas
e motivos textuais dos testes não são exportados; instruções geradas só aparecem, na nota da
skill ativa, depois que a proposta é aprovada. Veja o
[fluxo de aprendizado e revisão](docs/runbooks/revisao-skills.md).

O `neoson-robot` é o cliente da Raspberry Pi. Ele depende só de `neoson-contracts` e de um
cliente HTTP, sem nada do servidor; para instalar apenas ele:

```bash
uv sync --package neoson-robot --no-dev
```

No peito do Robot, o `neoson-chest` mostra uso e temperatura da CPU e uso da RAM num LCD 1602
por I2C; veja o [runbook do display do peito](docs/runbooks/display-do-peito.md). Na tela de 7",
o `neoson-face` mostra o rosto animado do robô em tela cheia; veja o
[runbook do rosto](docs/runbooks/rosto-do-robo.md).
Na rede de casa, um [painel do sistema](docs/runbooks/painel-do-sistema.md) sem senha mostra
CPU e memória (com o histórico de 24 h), disco, temperatura, Wi-Fi e serviços da Pi, o
uso do NeoSon no dia e os avisos e erros das últimas 24 h, só para leitura.
Para responder a pedidos de observação do entorno, o gateway pode analisar uma foto
da câmera da Pi sob demanda; a função vem desligada. Veja o
[runbook de visão pela câmera](docs/runbooks/camera-look.md).

O WhatsApp tem uma [ponte local com Baileys](docs/runbooks/mensagens.md), em processo
separado na Raspberry, com texto privado, remetente autorizado e aprovação de ações.
Ela também entrega as mensagens que o NeoSon inicia (notificações), sem repetir envios.
Exige configuração e pareamento da conta dedicada; a integração é não oficial.

O gateway exige `NEOSON_API_TOKEN`, e o robô envia o mesmo token (`Authorization: Bearer`). Para
continuar uma conversa, use `--show-session` e depois `--session-id <id>`.

Endereço do gateway: `--gateway-url` > `NEOSON_GATEWAY_URL` > `http://127.0.0.1:8000`. O robô lê
só variáveis do processo (não lê o `neoson.env`). Saída 0 em sucesso; 1 se o gateway falhar, não
responder ou responder fora do contrato; 2 para mensagem, opção ou URL inválida.

## API

O Robot possui uma [demonstração de voz e estados](docs/runbooks/robot-voice.md) com
captura/playback/display fake, ativação explícita e progresso recebido do servidor.
Ela preserva apenas a sessão entre reinícios e não abre dispositivos reais.

O gateway também possui um [pipeline de voz](docs/runbooks/voice.md) com portas STT/TTS
substituíveis e entrada WAV autenticada/limitada. A rota `/api/v1/voice` vem desativada;
o modo fake, restrito a echo fora de produção, valida o fluxo com texto constante e
silêncio. O modo `openai`, escolhido explicitamente, usa a API de áudio da OpenAI para
transcrever e falar. Decisão no [ADR-010](docs/decisions/ADR-010-Voice.md).

| Método e rota | Uso |
|---|---|
| `GET /api/v1/health/live` | Indica que o processo está ativo |
| `GET /api/v1/health/ready` | Banco acessível e migrações em dia (`503` se não); sem token e sem chamar o modelo |
| `GET /api/v1/runs` | Execuções mais recentes primeiro, com canal, duração, tokens, custo e código da falha (`limit` até 100, `before` para a página anterior) |
| `GET /api/v1/runs/{run_id}` | Estado, resposta final, modelo, tokens, custo e os passos do trace de uma execução |
| `GET /api/v1/observability` | Resumo do período (`days` de 1 a 31): custos, latência p50/p95, falhas, ferramentas, aprovações, skills e mudanças de configuração |
| `GET /api/v1/sessions/{id}` | Mensagens do usuário e do assistente, mais recentes primeiro (`limit` até 100, `before` para a página anterior) |
| `GET /api/v1/metrics/summary` | Agregados do dia (`day=AAAA-MM-DD` opcional): execuções, tokens, custo e fila |
| `POST /api/v1/messages` | Recebe `{"text": "..."}` (e `session_id` opcional) e devolve a resposta e o `session_id`; exige `Authorization: Bearer <NEOSON_API_TOKEN>` |
| `GET /api/v1/actions` | Lista as ações ainda pendentes ou aprovadas sem execução, inclusive de pedidos por voz |
| `GET /api/v1/runs/{run_id}/actions` | Lista ações pendentes da execução para revisão autenticada |
| `GET /api/v1/actions/{id}` | Consulta a ação concreta e seu estado |
| `POST /api/v1/actions/{id}/decision` | Aprova ou nega com `{"approve": true/false}` |
| `POST /api/v1/actions/{id}/resume` | Executa somente a ação aprovada e ainda válida |
| `GET /api/v1/tasks`, `POST /api/v1/tasks` | Lista e cria tarefas e lembretes (mesmas regras das ferramentas de conversa) |
| `POST /api/v1/tasks/{id}/status` | Pausa, retoma ou cancela uma tarefa |
| `GET /api/v1/notifications` | Histórico das notificações, com o estado de cada entrega |
| `POST /api/v1/notifications/claim` e `/voice/claim` | A ponte do WhatsApp ou o robô reserva as próximas notificações do canal |
| `POST /api/v1/notifications/{id}/ack` | Confirma a entrega; a mensagem entra na sessão do canal |
| `POST /api/v1/voice` e `/voice/stream` | Voz do robô: WAV de entrada, resposta falada (inteira ou em partes NDJSON) |
| `POST /api/v1/voice/notes` e `/voice/transcriptions` | Nota de voz do WhatsApp respondida pelo motor, ou só transcrita |
| `POST /api/v1/media/assets`, `GET /api/v1/media/assets/{id}` | Envia e baixa mídia (figurinhas, imagens, fotos) entre ponte e gateway |
| `GET /painel` | [Painel web](docs/runbooks/painel.md), só em `127.0.0.1`, com o mesmo token |
| `/api/v1/compute/*` | Fila de um nó de processamento remoto; desligada (`NEOSON_COMPUTE_ENABLED=false`) |

As rotas de ações exigem o mesmo bearer e estão disponíveis com o motor configurado
para OpenAI. Aprovações sobrevivem a reinícios e não autorizam outros argumentos ou
execuções. Falhas com efeito incerto bloqueiam repetição automática. Veja o
[procedimento de revisão e retomada](docs/runbooks/action-approvals.md).

O gateway também serve um [painel web](docs/runbooks/painel.md) em `/painel` com essas
consultas, as aprovações e o quadro de tarefas e notificações. Ele fica em loopback e é acessado por túnel SSH, inclusive
dentro do Obsidian pela nota `Dashboard/Painel-Web.md` gerada no vault.

A resposta vem do Agent Loop, pelo modelo configurado em `NEOSON_LLM_MODEL`. O modelo pode usar
ferramentas registradas; cada pedido é validado e passa pela Policy Engine, e ações sensíveis
suspendem a execução com `needs_approval` ([ADR-003](docs/decisions/ADR-003-Seguranca-Tools.md)).
Ferramentas disponíveis:

- `calendar_list` e `email_list`: leitura de agenda e metadados do inbox, desativada por padrão.
  Fornecedor fake explícito, Microsoft Graph com OAuth mínimo ou
  [Outlook MCP local](docs/runbooks/outlook-mcp.md); consulte o
  [runbook de integrações pessoais](docs/runbooks/personal-integrations.md).
- `calendar_create`, `calendar_update`, `calendar_delete` e `email_draft`: criar,
  alterar ou excluir compromisso sem convidados (único, uma data ou a série inteira)
  ou criar rascunho sem envio, com aprovação persistente por ação e
  destino separado, desativado por padrão.
  Veja o [runbook de escrita limitada](docs/runbooks/personal-writes.md).
- `email_reply_draft`, `email_flag` e `email_move`: triagem sem envio. São três ações: um
  rascunho de resposta a uma mensagem da caixa de entrada, sinalizar ou tirar a sinalização, e
  mover para outra pasta. Cada uma pede a aprovação concreta. O cartão mostra o assunto e o
  remetente da lista, e o fornecedor confere os dois contra o id antes de agir. Por enquanto,
  só pelo Outlook MCP, com a categoria `mail_triage` liberada.
- `web_fetch`: lê o texto de uma página http(s), bloqueando a rede interna; fora dos
  domínios liberados pede aprovação da URL. Desativada por padrão; veja o
  [runbook](docs/runbooks/web-fetch.md) e o [ADR-018](docs/decisions/ADR-018-Web-Fetch.md).
- `web_search`: busca na web pela Brave Search API e devolve título, link e trecho, com as
  fontes registradas; serve também para pesquisas em tarefas de fundo. Ligada só com
  `NEOSON_BRAVE_API_KEY`; veja o [runbook](docs/runbooks/web-search.md).
- `shell_run`, `python_run`, `file_read` e `file_write`: terminal livre, Python e arquivos num
  sandbox isolado da Pi, como um usuário sem segredos, com internet pública e sem a rede da casa.
  Os limites são de memória, tempo e CPU, e os jobs pausam durante a voz. Desativado por padrão;
  veja o [runbook](docs/runbooks/sandbox.md) e a [ADR-026](docs/decisions/ADR-026-Sandbox-na-Pi.md).
- `code_check`: harness de coding no mesmo sandbox. Confere uma pasta pelos padrões do
  projeto (Ruff, formatação, mypy estrito e pytest, com o `pyproject` do repositório) e devolve
  o resultado gate a gate; o rascunho aprovado nos gates pode ir junto de um pedido de função.
- `browser_read`, `browser_fill` e `browser_submit`: Chromium headless no mesmo sandbox, para
  páginas com JavaScript e formulários. Conferir o formulário não digita nada; enviar pede o
  sim do dono, preso à URL, aos valores e à impressão do formulário, e não roda em tarefa de
  fundo. Desativado por
  padrão (`NEOSON_SANDBOX_BROWSER_ENABLED`).
- `delegate`: análise delegada, só com a tarefa e o trecho escolhidos.
  - O subagente só lê: ferramentas de leitura, até 3 chamadas, sem escrita nem aprovação (na
    voz, sem ferramentas).
  - Vários pedidos na mesma resposta rodam em paralelo (até 2), dentro do orçamento do pai.
  - Tentativas, prazo e tokens são limitados por execução, e o custo é contabilizado inclusive
    em falhas. Desativada por padrão; veja o [runbook](docs/runbooks/delegation.md)
  e o [ADR-013](docs/decisions/ADR-013-Delegation.md).
- `memory_search`: busca em conversas anteriores e no começo da conversa atual que já saiu da
  janela do histórico (índice FTS5 no SQLite, sem diferenciar acentos) e devolve trechos com data
  e autor, para o modelo citar a fonte. Com o grafo de conhecimento
  ligado, acrescenta fatos revisados com fonte e data; veja o
  [runbook do grafo](docs/runbooks/knowledge-graph.md).

Quando uma conversa passa da janela do histórico (`NEOSON_HISTORY_MAX_MESSAGES`, 40 por padrão),
o gateway resume em segundo plano, a cada 5 minutos, até as 40 mensagens que saíram dela num
episódio (resumo, importância de 1 a 5 e as mensagens de origem). Os dois últimos episódios entram
no prompt da mesma conversa, antes do histórico, como histórico comprimido (papel de assistente,
em JSON). Um trecho com conteúdo de fora, ou com respostas escritas quando havia conteúdo de fora
no contexto, conta como o histórico: enquanto ele aparece, gravar memória ou tarefa pede o sim do
dono. Cada resumo
grava tokens e custo e entra no orçamento mensal de fundo; sem preço do modelo, nada é resumido.

De madrugada (a partir das 3h; com a Pi desligada à noite, até o meio-dia), o ciclo de sono roda
em passos, um por minuto, e grava cada tentativa; depois de um reinício, retoma do passo que
faltava, com até 3 tentativas por passo:
1. resume o que faltava dos episódios;
2. revê a memória com as conversas das últimas 24 h, por voz e WhatsApp: contradições, fatos novos,
   mudanças no perfil e, quando o dono corrigiu ou elogiou, uma lição do NeoSon sobre o próprio
   jeito de agir, só como sugestão;
3. lista tarefas atrasadas, pausadas ou com erro;
4. faz a triagem dos e-mails recentes;
5. às segundas, faz a autoavaliação da semana: métricas dos traces (falhas por código e por
   ferramenta, latência, custo, cache, aprovações negadas, avisos que não foram úteis) viram até 3
   propostas de mudança de prompt, persona, skill, configuração ou recuperação da memória, cada
   uma presa a uma métrica que as semanas seguintes medem de novo. O modelo só vê números. O dono
   aceita ou recusa na aba Decisões do painel, e nada é aplicado sozinho: prompt, persona e
   configuração mudam por PR, e skill pela curadoria, com avaliação e aprovação;
6. escreve o briefing da manhã, que sai pelo WhatsApp quando termina o horário de silêncio.

Os passos com modelo rodam sem ferramentas, com os dados no pedido: um e-mail malicioso não tem o
que acionar, e nada é gravado sem o dono (ele responde "guarde a 1"). Cada passo aparece no painel
como execução de fundo, com custo, e conta no mesmo orçamento mensal.

A persona evolui a partir das reflexões que o NeoSon guarda sobre si. Uma CLI gera uma candidata
(sem fatos do dono), que passa pelo dataset de preservação no Router Lab (`--persona`) e vira PR
no `persona.md`. O merge é o sim do dono ([runbook](docs/runbooks/evolucao-da-persona.md)).

- `game_log`, `game_spend`, `game_correct`, `game_report` e `game_setup`: jogo pessoal de missões
  com moedas, consumo, saque e relatório, só pelo chat (fora do microfone do robô e do canal
  `task`); veja o [ADR-025](docs/decisions/ADR-025-Jogo-Pessoal.md).
  Pelo WhatsApp, texto ou mensagem de áudio transcrita, o dono pode pedir, por exemplo,
  "crie o objetivo diário de ler 20 minutos, valendo 10 moedas" ou
  "adicione suco aos gastos por 50 moedas". A missão fica disponível hoje; para marcá-la
  como feita, basta dizer que a concluiu. Cadastrar um item não debita moedas; o consumo
  é registrado quando o dono disser que o comprou. Se faltar recompensa ou preço,
  o NeoSon pergunta o valor ao dono. Ele também pode listar objetivos de hoje e itens cadastrados.
- `memory_save` e `memory_forget`: memória curada. Guardam fatos que o usuário pediu para lembrar,
  com a origem (sessão e data), um tipo (preferência, hábito, necessidade, fato, reflexão ou
  autobiográfico) e a confiança. Guardar de novo o mesmo fato soma uma evidência, sem criar
  cópia. O prompt leva, marcados como dados, as preferências e necessidades e os fatos mais
  recentes (`NEOSON_MEMORY_MAX_FACTS`) e, à parte, até 8 fatos com palavras da mensagem atual
  (busca FTS5). Com o grafo ligado, o vault ganha também a pasta `Wiki/`: uma página por pessoa,
  projeto, assunto, decisão ou evento com fatos ativos, cada fato com a fonte e a data e um aviso
  quando tem mais de 180 dias; a pasta é gerada e refeita a cada mudança (edições nela são
  sobrescritas). O perfil do dono não entra. Os fatos aparecem no vault em `Memoria/Usuario/` e
  `Memoria/NeoSon/` para revisão; para corrigir, diga ao NeoSon o que mudou: ele troca o fato antigo
  pelo novo numa gravação só (`replaces`; o perfil do dono funciona igual). Se a conversa ainda
  tiver no histórico conteúdo de fora (resposta de e-mail, agenda, páginas ou servidores MCP, ou
  um aviso entregue pelo NeoSon), ou uma resposta do NeoSon escrita com esse conteúdo à vista,
  guardar ou esquecer memória e perfil, e criar, mudar ou cancelar tarefas, pede o seu sim.
- `note_save`, `note_update`, `note_delete`, `note_search` e `note_category_create`: o
  Diário do dono, como "anota no diário que a ceia foi ótima", "anota a ideia de uma viagem ao
  Japão" ou "reflexão: quero viajar mais". Cada entrada tem uma categoria (`Acontecimentos`,
  `Ideias` e `Reflexões` já existem; outras são criadas por comando), um dia (hoje, ou um dia
  passado como "ontem"; nunca um dia futuro) e de 1 a 5 assuntos, que o modelo da conversa dá
  ao guardar. O texto é o do dono: o NeoSon só corrige ortografia e pontuação. Cada dia com
  alguma entrada vira `Notas/Diário/<AAAA-MM-DD>.md` no vault, com as entradas inteiras por
  categoria (Acontecimentos primeiro), links para o dia anterior e o seguinte e, em
  `Relacionadas`, os dias com assunto em comum. A comparação dos assuntos ignora caixa e
  acento. O NeoSon busca (também por dia: "o que escrevi no dia 20?"), lê, corrige (inclusive
  acrescentando ao fim) e apaga entradas. Apagar tira a entrada do vault e da busca, mas ela
  continua no banco. A pasta é gerada: para mudar uma entrada, peça ao NeoSon. Gravar segue a
  mesma guarda da memória diante de conteúdo de fora.
- `profile_save` e `profile_forget`: perfil do dono, por seção (como chamar, família, trabalho,
  rotina, preferências, pessoas). Fica só no banco, separado da persona do NeoSon, e entra no
  prompt apenas no engine do dono; veja o [runbook do perfil](docs/runbooks/perfil-do-dono.md).
- `task_create`, `task_list`, `task_update` e `task_cancel`: tarefas e lembretes que sobrevivem a
  conversas e reinícios, guardados na tabela `tasks`. A regra fica no horário local do dono:
  `once 2026-12-12 15:00`, `daily 09:00`, `weekdays 09:00`, `weekly mon,thu 09:00` ou `every 30m`
  (de 5 a 1440 minutos). Dá para pausar, retomar e cancelar pelo número. O relógio do gateway
  verifica as tarefas a cada 30 s: um lembrete vira mensagem no WhatsApp no horário, mesmo depois
  de um reinício; uma tarefa de trabalho (`agent`) roda no fundo, sem poder aprovar ações, e o
  resultado chega pelo WhatsApp. Com "resultado esperado", a resposta passa por uma verificação
  antes de concluir. Reprovada, é refeita uma vez com o motivo. Na segunda reprovação, a execução
  falha (`verify_failed`), e o custo da verificação conta no orçamento de fundo. O trabalho de fundo tem teto mensal (`NEOSON_BACKGROUND_MONTHLY_USD`,
  US$ 15): cada execução reserva o pior caso antes de rodar e, sem espaço, para e avisa uma vez.
  Numa conversa que ainda traz conteúdo de fora no histórico, criar, mudar ou cancelar tarefa
  pede o seu sim (veja a memória curada acima).
- `goal_create`, `goal_update` e `goal_list`: objetivos de curto, médio ou longo prazo, com
  progresso (0–100), impedimento e data-alvo. Uma tarefa pode servir a um objetivo (`goal_id`) e
  esperar outra (`depends_on`): ela só roda depois que a outra estiver concluída, e a dependência
  não pode apontar para ela mesma nem fechar um ciclo. A lista mostra quantas tarefas de cada
  objetivo estão concluídas e quantas esperam outra; às segundas, o briefing da manhã traz a
  revisão dos objetivos. Criar e atualizar objetivos seguem a mesma regra de confirmação das
  tarefas.
- `function_request` e `function_list`: quando o NeoSon não sabe fazer algo, ele pergunta se o dono
  quer que a função seja criada. Com o sim, registra a especificação para o agente de código, que
  implementa por PR com testes e CI. O dono decide publicar no painel, e cada uso da função nova
  pede o sim dele ([construtor de funções](docs/runbooks/construtor-de-funcoes.md)).
- `decision_record` e `initiative_feedback`: o NeoSon registra as decisões que toma por
  iniciativa própria (alternativas com risco, custo, benefício e reversibilidade; urgência e
  confiança) e guarda o que o dono achou do último aviso ou de uma decisão. Na aba Decisões do
  painel, o dono escolhe, por categoria de escrita interna, se ele pergunta antes, faz e avisa ou
  faz sem avisar; escrita externa sempre pede o sim.

Para desenvolver sem
chave da OpenAI, use `NEOSON_LLM_PROVIDER=echo`: o motor devolve o próprio texto recebido. Os
schemas ficam em
`neoson-contracts` ([ADR-005](docs/decisions/ADR-005-API-Contracts.md)). Toda resposta fora de 2xx
segue o formato `ErrorResponse`:

```json
{"protocol_version": 1, "code": "invalid_request", "message": "Requisição inválida.",
 "details": [{"location": "body.text", "message": "String should have at least 1 character"}]}
```

Documentação interativa (OpenAPI) em `/docs`.

### Documentos

`neoson-docs` ingere texto e enfileira PDFs e fotos com o extra opcional `documents`:
preserva o original pelo hash, extrai em processo separado e cria uma nota inerte
com qualidade e página de origem. Fotos têm localização removida e OCR local. Com o grafo ligado, propõe fatos para revisão.
Pelo WhatsApp, o dono manda o PDF, o `.txt`/`.md` ou a foto e o NeoSon o guarda na mesma fila
com a ferramenta `document_save`. Veja
[`docs/runbooks/documentos.md`](docs/runbooks/documentos.md).

### Logs e resiliência

Gateway, bot e worker podem registrar logs em JSON, com segredos conhecidos mascarados e
arquivo com rotação. Um circuit breaker para de chamar o modelo depois de falhas
temporárias seguidas e testa de novo após um intervalo. Veja
[`docs/runbooks/logs-e-resiliencia.md`](docs/runbooks/logs-e-resiliencia.md).

### Backup e restauração

```bash
uv run --package neoson-worker neoson-backup create          # banco, vault, documentos, mídia e manifesto
uv run --package neoson-worker neoson-backup verify <pasta>  # integridade e hashes
uv run --package neoson-worker neoson-backup restore <pasta> # pare gateway e worker antes
```

O banco é copiado pela API de backup do SQLite (consistente mesmo em uso). A restauração
verifica o backup antes e, com `--force`, guarda os dados atuais de lado em vez de apagá-los.
O `neoson.env` não entra no backup. Passo a passo em
[`docs/runbooks/backup-restauracao.md`](docs/runbooks/backup-restauracao.md).

### Skills

Procedimentos versionados em [`skill_library/`](skill_library/), um por pasta: `SKILL.md`
(quando usar, passos, restrições e saída) e `metadata.yaml` (versão, gatilhos, ferramentas
permitidas e risco). Só arquivos de texto; scripts de skill ainda não são aceitos.

```bash
uv run --package neoson-gateway neoson-skills validate            # toda a biblioteca
uv run --package neoson-gateway neoson-skills validate <pasta>    # uma skill
uv run --package neoson-gateway neoson-skills approve <pasta>     # aprova e ativa a versão
uv run --package neoson-gateway neoson-skills list                # versões e estados
uv run --package neoson-gateway neoson-skills rollback <id>       # aprovação anterior
uv run --package neoson-gateway neoson-skills retire <id>         # retira a versão ativa
uv run --package neoson-gateway neoson-skills eval <id>           # avalia a versão aprovada
```

Validar não aprova. A aprovação explícita guarda no SQLite a cópia integral da skill e seu
checksum, junto com um evento na outbox. Editar a pasta depois não altera a versão aprovada;
aprovar conteúdo diferente exige um número de versão novo. Só uma versão por skill fica ativa.
O rollback volta à aprovação anterior disponível (ordem de aprovação), e a retirada desativa
a versão sem apagar o histórico. O registro confere a integridade da cópia antes de carregá-la.

O modelo recebe um índice das skills ativas e pode carregar uma com a ação `skill_load`.
O procedimento aprovado entra como instrução apenas na execução atual. Depois do carregamento,
só as ferramentas declaradas pela skill ficam disponíveis; a política de segurança continua
valendo, e `requires_approval` exige aprovação também das leituras. Cada execução registra a
skill e sua versão na mesma transação da conversa e do evento de conclusão.

As fixtures YAML em `tests/fixtures/` definem a entrada, o relógio, respostas simuladas de
ferramentas e critérios objetivos. `eval` usa as fixtures do snapshot aprovado, o provedor
configurado e um banco temporário por caso. As ferramentas reais fornecem seus schemas e
riscos, mas sua implementação não é executada. Só as medições ficam no banco configurado:
casos aprovados/reprovados, motivos, tokens, modelo, latência e custo estimado. Sem preços
configurados, o custo fica desconhecido. Saída 0 quando todos os casos passam e 1 se algum
falhar. Avaliar não aprova nem altera a versão ativa.

O formato e a governança estão no [ADR-007](docs/decisions/ADR-007-Skills.md).

O armazenamento de propostas de melhoria fica separado do catálogo aprovado e preserva a
versão de origem e suas evidências ([ADR-008](docs/decisions/ADR-008-Propostas-Skills.md)).
O executor opcional `neoson-curator` gera candidatos a partir de falhas de skills ou
avaliações reprovadas. A CLI `neoson-skills proposal` permite inspecionar, comparar,
rejeitar e aprovar explicitamente uma proposta. A aprovação exige evidência válida da
comparação atual, sem regressões e com todos os casos aprovados; ela preserva rollback.
Custos desconhecidos e aumentos de recursos exigem reconhecimento explícito. Veja o
[runbook de revisão](docs/runbooks/revisao-skills.md) para os comandos e bloqueios.

### Curadoria de skills

Desativada por padrão (`NEOSON_CURATION_ENABLED=false`). Para experimentar, configure essa
variável como `true` no ambiente do worker e do executor e execute:

```bash
uv run --package neoson-worker neoson-worker --once   # agenda sinais elegíveis da outbox
uv run --package neoson-worker neoson-curator --once  # tenta um job, sem ativar a proposta
```

Sem `--once`, os dois processos permanecem ativos. A conversa não espera a curadoria;
o worker só agenda e o executor chama o modelo fora das transações do SQLite. Para melhorar
uma skill, não são enviadas transcrições de conversas: o modelo recebe o procedimento e um
sinal de falha ou um resumo limitado da avaliação, tratados como dados não confiáveis.

Uma vez por semana, sem melhoria na fila, o executor procura **skills novas**. O modelo recebe
os pedidos que o dono digitou ou falou nos últimos 14 dias e que nenhuma skill atendeu: até 120,
de até 200 caracteres cada, sem respostas, conteúdo de fora nem tarefas de fundo. Se um padrão se
repete em pelo menos 3 conversas, ele escreve um rascunho com `SKILL.md` e fixtures. O rascunho só
vira skill depois de `neoson-skills draft eval` (todos os casos aprovados) e
`neoson-skills draft approve`. A reserva conta nos mesmos tetos diários da curadoria
([ADR-008](docs/decisions/ADR-008-Propostas-Skills.md)). Não há ferramentas
disponíveis nessa chamada, e candidatos só podem mudar o procedimento e a versão.

Os padrões são cinco jobs por dia UTC, três tentativas por job, 30 segundos por chamada,
12 mil caracteres de entrada, três mil tokens de saída e 60 mil tokens reservados por dia.
As reservas usam bytes UTF-8 da entrada, margem de protocolo e limite de saída; tentativas
interrompidas também consomem reserva. Apenas um job por skill fica pendente/em execução;
sinais adicionais são agrupados, e sinais além do teto diário não criam jobs.

`NEOSON_CURATION_MAX_DAILY_COST_USD` permite um teto estimado adicional. Ele exige preços
configurados em `NEOSON_LLM_PRICES`; sem preço, a execução fica pendente com `price_missing`.
Custos/reservas desconhecidos anteriores também impedem ultrapassar esse teto. Sem teto em
USD, os limites de volume, tokens e tempo continuam valendo, e custo desconhecido fica vazio.
Reservas persistem após reinício. Lease expirado pode ser retomado; resposta atrasada não
publica resultados. Erros são registrados por código, sem respostas ou mensagens privadas
do fornecedor. Esta opção permanece desativada até ser configurada explicitamente.

### Router Lab

O painel `Dashboard/Router-Lab.md` no Obsidian apresenta comparações, qualidade,
custo/cache, matrizes de confusão e histórico de promoção/rollback, sem textos privados.
Configure `NEOSON_ROUTER_LAB_DB_PATH` para o banco do benchmark; veja a
[atualização por eventos e reconstrução](docs/runbooks/router-lab.md#painel-no-obsidian).

O laboratório começa com um [dataset público sintético](datasets/router/README.md):
24 casos rotulados, separados em treino, validação e teste. O loader valida contratos,
recusa duplicatas entre splits e produz um hash reproduzível. Rótulos de roteamento e
expectativas de qualidade/segurança ficam separados. Baseline, métricas e critérios de
promoção estão no [ADR-009](docs/decisions/ADR-009-Router-Lab.md). A CLI
`python -m neoson_gateway.router_lab` compara regras com um perfil fixo, usando bancos
descartáveis e ferramentas simuladas. O relatório separa qualidade, acurácia e custo;
tentativas sem consumo conhecido não viram custo zero. Veja o
[runbook](docs/runbooks/router-lab.md) para executar sem rede ou com API e orçamento
explícitos. Benchmarks não alteram a política ativa.

Políticas podem ser aprovadas explicitamente pela CLI `python -m neoson_gateway.router_policy`,
com evidência de teste válida, contexto atual e limites de qualidade/segurança/recursos.
Snapshots e auditoria preservam rollback. Sessões mantêm o snapshot e o modelo vinculados
no primeiro turno; novas aprovações valem para novas sessões. Veja o
[runbook de revisão](docs/runbooks/routing-policies.md).

## Configuração

```bash
cp .env.example neoson.env
```

Preencha os valores em `neoson.env`. O arquivo está no `.gitignore` e não deve ir para o Git.

O servidor lê a configuração com `neoson_core.infrastructure.config.load_settings()`:

- **Precedência:** variáveis do processo > `neoson.env` no diretório atual > valores padrão.
- **Validação:** tipos e limites são conferidos na inicialização. Um valor inválido encerra o
  gateway com uma mensagem que cita a variável, sem mostrar o valor recebido.
- **Segredos:** `OPENAI_API_KEY` e `NEOSON_API_TOKEN` ficam ocultos em `repr`, logs e mensagens
  de erro.
- **Dados:** a conversa fica em `NEOSON_DB_PATH` (padrão `data/neoson.db`, fora do Git). O
  esquema é criado e migrado na inicialização ([ADR-002](docs/decisions/ADR-002-Persistencia.md)).
- Variáveis desconhecidas e valores em branco são ignorados (valem os padrões).

O [`.env.example`](.env.example) lista todas as variáveis, com os padrões e os valores aceitos.

## Testes e qualidade

Para preparar unidades de usuário no Linux, revisar a instalação com `--dry-run`
e gravar um corpus local de voz, consulte [serviços contínuos](docs/runbooks/servicos-continuos.md).

Para reproduzir a suíte completa do CI, instale também os extras opcionais:
`uv sync --locked --all-packages --extra documents --extra outlook`. Preserve
esses extras nos comandos de verificação abaixo, por exemplo
`uv run --no-sync pytest` após o sync. O servidor Outlook externo não é necessário
nos testes; eles usam um processo MCP simulado, sem conta nem rede.

```bash
uv run pytest                  # testes
uv run ruff check .            # lint
uv run ruff format --check .   # formatação
uv run mypy                    # tipagem (modo estrito, todos os membros e testes)
uv run lint-imports            # limites de importação entre pacotes (ADR-006)
```

Os testes marcados como `live` chamam a API real da OpenAI (custo de centavos) e ficam
desligados por padrão; o CI não os executa. Para rodá-los, com `OPENAI_API_KEY` e
`NEOSON_LLM_MODEL` no `neoson.env`:

```bash
NEOSON_LIVE_TESTS=1 uv run pytest -m live
```

O GitHub Actions ([`.github/workflows/ci.yml`](.github/workflows/ci.yml)) roda as mesmas verificações
a cada pull request e a cada push na `main`, com Python 3.13 e as versões do `uv.lock`.

## Estrutura

```text
packages/neoson-contracts/   schemas de transporte compartilhados (ADR-005)
packages/neoson-core/        motor do NeoSon
apps/gateway/                gateway HTTP (FastAPI)
apps/robot/                  cliente da Raspberry Pi (só contratos e HTTP)
apps/worker/                 worker da outbox
integrations/whatsapp/       ponte local do WhatsApp (Node, Baileys)
datasets/                    datasets sintéticos do Router Lab e da recuperação com grafo
skill_library/               skills versionadas (SKILL.md + metadata.yaml)
tests/                       testes automatizados
docs/                        arquitetura, diagramas, decisões e inventário de hardware
```

O workspace e as regras de dependência entre pacotes estão descritos no
[ADR-001](docs/decisions/ADR-001-monolito-modular.md) e no
[ADR-004](docs/decisions/ADR-004-Packaging.md).

## Licença

[MIT](LICENSE).
