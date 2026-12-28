# NeoSon — Diagramas Mermaid v2.0

O NeoSon como está implementado em 2026-12-22 (`main` em `5cd179e`). Cada diagrama foi
conferido no código citado abaixo dele. Os arquivos `.mmd` são a fonte: se alterar algum,
atualize também o bloco correspondente aqui. A visão de uma página está no
[diagrama de camadas v2.0](../NeoSon_Arquitetura_Camadas_v2.0/); a proposta original da
especificação continua nos [diagramas v1.0](../NeoSon_Diagramas_Mermaid_v1.0/).

## Índice

- [01 — Componentes e trocas](#01--componentes-e-trocas)
- [02 — Implantação física](#02--implantação-física)
- [03 — Mensagem com ferramenta e aprovação](#03--mensagem-com-ferramenta-e-aprovação)
- [04 — Conversa por voz no robô](#04--conversa-por-voz-no-robô)
- [05 — Relógio, tarefas e notificações](#05--relógio-tarefas-e-notificações)
- [06 — Memória e recuperação](#06--memória-e-recuperação)
- [07 — Outbox e worker](#07--outbox-e-worker)
- [08 — Ciclo de vida das skills](#08--ciclo-de-vida-das-skills)
- [09 — Estados de uma execução](#09--estados-de-uma-execução)
- [10 — Publicação e implantação](#10--publicação-e-implantação)

## 01 — Componentes e trocas

Uma caixa por camada; cada seta é uma troca em execução. O navegador abre o painel web pelo gateway e o painel do sistema direto no serviço de apoio. O detalhe de cada componente está no [diagrama de camadas](../NeoSon_Arquitetura_Camadas_v2.0/). Origem: `apps/gateway`, `engine/loop.py`, `tools/registry.py`, `apps/worker`.

Fonte: [01-componentes.mmd](01-componentes.mmd)

```mermaid
flowchart TB
    CANAIS["<b>Canais</b><br/>NeoSon Robot · ponte do WhatsApp · navegador"]
    GW["<b>Gateway</b><br/>API v1 · voz em stream · aprovação de ações · relógio de tarefas"]
    CORE["<b>Motor</b><br/>Router · Agent Loop · persona e contexto · skills<br/>Tool Registry e Policy Engine"]
    DATA[("<b>Memória e armazenamento</b><br/>SQLite · documentos e mídia · vault do Obsidian")]
    SUPPORT["<b>Serviços de apoio</b><br/>worker · painel do sistema e jogo"]
    EXT["<b>Integrações</b><br/>Outlook e outros servidores MCP · Open-Meteo · web"]
    AI["<b>Provedores de IA</b><br/>OpenAI · Piper"]
    CANAIS <--> GW
    GW --> CORE
    GW <--> DATA
    CORE <--> DATA
    DATA <--> SUPPORT
    CANAIS -.->|painel do sistema| SUPPORT
    CORE <-->|ferramentas| EXT
    CORE <-->|modelos| AI
```

## 02 — Implantação física

A Pi roda tudo; o PC desenvolve e guarda a cópia do backup. Origem: [ADR-022](../../decisions/ADR-022-Pi-Core-Compute-Node.md), [serviços contínuos](../../runbooks/servicos-continuos.md).

Fonte: [02-implantacao.mmd](02-implantacao.mmd)

```mermaid
flowchart LR
    subgraph PI[Raspberry Pi 5 - 8 GB, roda tudo]
      ROBOT[Robô: microfone, câmera, tela touch e LCD do peito]
      BRIDGE[Ponte do WhatsApp]
      CORE[Gateway, relógio, motor e Piper]
      DATA[(SQLite, vault, documentos e mídia)]
      SUPPORT[Worker, OCR, backup diário e painel do sistema]
      ROBOT <--> CORE
      BRIDGE <--> CORE
      CORE <--> DATA
      DATA <--> SUPPORT
    end
    WHATS[WhatsApp] <--> BRIDGE
    CORE <--> EXTERNAL["<b>Serviços externos</b><br/>OpenAI: chat, transcrição, imagens e visão<br/>Outlook · Open-Meteo · web"]
    DATA -.->|cópia por SSH iniciada no PC| PC[PC: desenvolvimento e cópia do backup]
```

## 03 — Mensagem com ferramenta e aprovação

Escrita externa nunca roda sem o sim do dono; a ação aprovada roda uma única vez. Origem: `engine/loop.py`, `engine/actions.py`, `integrations/whatsapp/src/bridge.mjs`, [ADR-003](../../decisions/ADR-003-Seguranca-Tools.md), [ADR-012](../../decisions/ADR-012-Personal-Writes.md).

Fonte: [03-mensagem-com-aprovacao.mmd](03-mensagem-com-aprovacao.mmd)

```mermaid
sequenceDiagram
    actor Dono
    participant Ponte as Ponte do WhatsApp
    participant GW as Gateway
    participant AL as Agent Loop
    participant LLM as OpenAI
    participant Tools as Tool Registry e Policy Engine
    participant DB as SQLite
    Dono->>Ponte: pedido em texto ou áudio
    Ponte->>GW: POST /api/v1/messages
    GW->>AL: executa no canal whatsapp
    AL->>DB: histórico, fatos e perfil
    AL->>LLM: prompt e ferramentas oferecidas
    LLM-->>AL: chamada de calendar_create
    AL->>Tools: valida argumentos e risco
    Tools-->>AL: escrita externa pede aprovação
    AL->>DB: ação pendente e execução em waiting_approval
    GW-->>Ponte: resposta com a prévia da ação
    Ponte-->>Dono: ferramenta, argumentos e validade
    Dono->>Ponte: sim
    Ponte->>GW: POST actions/ID/decision
    Ponte->>GW: POST actions/ID/resume
    GW->>Tools: executa a ação aprovada uma vez
    Tools->>DB: resultado e evento na outbox
    GW-->>Ponte: resultado
    Ponte->>GW: POST actions/ID/finish
    GW->>AL: faz o que falta do pedido
    AL->>LLM: histórico com o desfecho da ação
    LLM-->>AL: o resto, outra ação ou nada
    GW-->>Ponte: resposta, nova prévia ou vazio
    Ponte-->>Dono: resultado e o resto do pedido
```

## 04 — Conversa por voz no robô

A fala começa antes de a resposta terminar: cada trecho vira áudio do Piper. Origem: `apps/robot/src/neoson_robot/touch_voice.py`, `apps/gateway/src/neoson_gateway/voice.py`, `engine/voice.py`, [voz](../../runbooks/voice.md).

Fonte: [04-voz.mmd](04-voz.mmd)

```mermaid
sequenceDiagram
    participant Robo as Robô na Pi
    participant GW as Gateway
    participant STT as Transcrição
    participant AL as Agent Loop
    participant Piper
    Robo->>Robo: wake word Ei NeoSon ou toque
    Robo->>Robo: grava até o silêncio, rosto escutando
    Robo->>GW: POST /api/v1/voice/stream com o WAV
    GW-->>Robo: progresso sem conteúdo
    GW->>STT: áudio
    STT-->>GW: texto
    GW->>AL: executa no canal voice
    loop cada trecho da resposta
      AL-->>GW: trecho do texto
      GW->>Piper: sintetiza o trecho
      GW-->>Robo: parte com áudio e expressão do rosto
      Robo->>Robo: toca e mexe a boca
    end
    GW-->>Robo: evento final com o resultado
    Robo->>Robo: janela curta sem wake word, depois repouso
```

## 05 — Relógio, tarefas e notificações

O relógio roda no gateway; tarefas de fundo nunca criam ação aprovável. Origem: `engine/task_clock.py`, `engine/game_clock.py`, `engine/notifications.py`, `apps/gateway/src/neoson_gateway/notifications.py`, [ADR-023](../../decisions/ADR-023-Companion.md).

Fonte: [05-relogio-tarefas-notificacoes.mmd](05-relogio-tarefas-notificacoes.mmd)

```mermaid
flowchart TB
    CHAT[Conversa: task_create] --> TASKS[(Tarefas)]
    PANEL[Painel web: criar, pausar e cancelar] --> TASKS
    CLOCK[Relógio no gateway] -->|reserva as vencidas com lease| TASKS
    CLOCK -->|lembrete| NOTIF[(Notificações)]
    CLOCK -->|tarefa agent| BUDGET{Orçamento do mês comporta?}
    BUDGET -->|não| STOP[Aviso no WhatsApp, lembretes continuam]
    BUDGET -->|sim| BG[Motor de fundo: canal task, sem principal]
    BG -->|resultado| NOTIF
    GAME[Relógio do jogo: lembretes e fechamento] --> NOTIF
    AGENDA[(Agenda no Outlook, a cada 10 min)] --> SIGNALS[Sinais por regra: lembrete antes, mudança, conflito]
    HEALTH[Saúde a cada 5 min: serviço caído, fila, backup] --> SIGNALS
    SIGNALS -->|chave única por aviso| NOTIF
    ROBOT[Robô com o dono por perto: rosto na câmera ou, sem cadastro, toque e voz] -->|claim voice, só lembretes| NOTIF
    BRIDGE[Ponte do WhatsApp a cada 30 s] -->|claim whatsapp| NOTIF
    ROBOT -->|fala com o Piper e confirma| ACK[Mensagem gravada na sessão do canal]
    BRIDGE -->|envia e confirma| ACK
    NOTIF -.->|voz sem confirmação em 2 min| BRIDGE
```

## 06 — Memória e recuperação

O início do prompt leva o contexto fixo, igual entre turnos para aproveitar o cache do provedor; o que saiu da janela do histórico volta como resumo (episódios que o gateway faz em segundo plano), antes do histórico; os fatos ligados à mensagem entram depois dele, e o resto o modelo busca com ferramentas, inclusive o começo da conversa atual. Depois de conteúdo externo na mesma execução, a escrita de memória e perfil fica travada; nos turnos seguintes, enquanto essa saída (ou um aviso entregue pelo NeoSon) estiver no histórico, guardar ou esquecer memória e perfil, e mexer em tarefas, pede o sim do dono. Origem: `engine/loop.py`, `engine/recall.py`, `engine/episodes.py`, `tools/memory_search.py`, `tools/memory_facts.py`, `tools/owner_profile.py`, [ADR-016](../../decisions/ADR-016-Hybrid-Retrieval.md).

Fonte: [06-memoria.mmd](06-memoria.mmd)

```mermaid
flowchart LR
    subgraph PROMPT[Em todo pedido]
      PERSONA[Persona e nota do canal]
      HOUR[Hora local]
      PROFILE[Perfil do dono]
      FACTS[Fatos fixos: preferências, necessidades e os mais recentes]
      SKILL[Skill ativa]
      EPIS[Resumo do que saiu da janela]
      HIST[Histórico da sessão]
      RELATED[Fatos ligados à mensagem]
    end
    subgraph TOOLS[Ferramentas de memória]
      SEARCH[memory_search]
      SAVE[memory_save e profile_save]
      FORGET[memory_forget e profile_forget]
    end
    DB[(SQLite)]
    FTS[Histórico com FTS5]
    DOCS[Trechos de documentos]
    GRAPH[Grafo, opcional]
    LOCK{Conteúdo externo já entrou nesta execução?}
    DB --> PROFILE
    DB --> FACTS
    DB --> HIST
    DB -->|dois últimos episódios| EPIS
    CLOCK[Gateway: resumo a cada 5 min] -->|mensagens fora da janela| DB
    DB -->|FTS5 nos fatos| RELATED
    SEARCH --> FTS
    SEARCH --> DOCS
    SEARCH --> GRAPH
    SAVE --> LOCK
    FORGET --> LOCK
    LOCK -->|sim| DENY[Escrita recusada]
    LOCK -->|não| TAINT{Saída externa ou aviso ainda no histórico?}
    TAINT -->|não| DB
    TAINT -->|sim| ASK[Pede o sim do dono] --> DB
    WORKER[Worker: extração opcional] -->|fatos pendentes de revisão| GRAPH
```

## 07 — Outbox e worker

Entrega pelo menos uma vez, com efeito único por evento. Origem: `infrastructure/outbox.py`, `apps/worker/src/neoson_worker/worker.py`, [ADR-002](../../decisions/ADR-002-Persistencia.md).

Fonte: [07-outbox-worker.mmd](07-outbox-worker.mmd)

```mermaid
sequenceDiagram
    participant Core as Gateway e motor
    participant DB as SQLite
    participant W as Worker
    Core->>DB: transação com a execução e o evento na outbox
    loop enquanto houver eventos
      W->>DB: reserva um evento com lease
      W->>DB: aplica o efeito uma vez, em worker_effects
      alt efeito concluído
        W->>DB: marca o evento como entregue
      else falha
        W->>DB: nova tentativa com backoff exponencial
        W->>DB: tentativas esgotadas vão para dead_letter
      end
    end
    Note over W,DB: Efeitos: uso e custo, painéis do vault e jobs agendados
```

## 08 — Ciclo de vida das skills

Nada vira ativo sem avaliação e aprovação; a versão anterior volta com rollback. Origem: `skills/loader.py`, `skills/evaluation.py`, `skills/review.py`, `skills/registry.py`, [ADR-007](../../decisions/ADR-007-Skills.md), [ADR-008](../../decisions/ADR-008-Propostas-Skills.md).

Fonte: [08-skills.mmd](08-skills.mmd)

```mermaid
flowchart LR
    DRAFT[SKILL.md com metadados e fixtures] --> LOAD[Loader e validador]
    LOAD --> EVAL[Avaliação com fixtures em banco descartável]
    EVAL --> REVIEW{Dono aprova?}
    REVIEW -->|não| KEEP[Versão anterior continua]
    REVIEW -->|sim| ACTIVE[Versão ativa no registro]
    ACTIVE --> RUN[Agent Loop usa a skill com as permissões declaradas]
    RUN --> METRICS[Execuções e custo por versão]
    ACTIVE --> NOTE[Nota da skill no vault]
    ACTIVE -->|rollback| PREV[Versão aprovada anterior]
    CUR[Curadoria, opcional] -->|proposta| EVAL
    METRICS --> CUR
```

## 09 — Estados de uma execução

Qualquer estado não final pode ir para failed (erro ou limite) ou cancelled (cancelamento ou aprovação negada); o diagrama mostra essas saídas só a partir de running. Origem: `engine/run.py`.

Fonte: [09-estados-execucao.mmd](09-estados-execucao.mmd)

```mermaid
stateDiagram-v2
    [*] --> received
    received --> routing
    routing --> context_ready
    context_ready --> running
    running --> waiting_approval
    waiting_approval --> running
    running --> completed
    running --> failed
    running --> cancelled
    completed --> [*]
    failed --> [*]
    cancelled --> [*]
```

## 10 — Publicação e implantação

A main é protegida: só entra commit com o check verde. Origem: `.github/workflows/`, [serviços contínuos](../../runbooks/servicos-continuos.md), [backup](../../runbooks/backup-restauracao.md).

Fonte: [10-publicacao.mmd](10-publicacao.mmd)

```mermaid
flowchart LR
    BRANCH[Branch de trabalho] --> PR[Pull request]
    PR --> CI[CI: Ruff, mypy, Import Linter e pytest]
    CI -->|falha| BRANCH
    CI -->|verde| MAIN[main por fast-forward]
    MAIN -->|com migração| BACKUP[Backup verificado]
    BACKUP --> PI[Pi: checkout do commit]
    MAIN -->|sem migração| PI
    PI --> RESTART[Reinício só dos serviços afetados]
    RESTART --> CHECK[Readiness e conferência real]
    CHECK -->|problema| REVERT[Revert por novo PR]
```
