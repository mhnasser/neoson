# NeoSon — Arquitetura em camadas v2.0

Visão de uma página do que o NeoSon tem hoje: componentes por camada, as trocas entre eles em
execução e onde cada parte roda.

## 0. Ponto de partida

- **Data:** 2026-12-22.
- **Código:** `main` em `5cd179e`; no mesmo dia, a linha "Outros servidores MCP" entrou em
  Integrações, com o MCP por configuração, e "Rosto do dono" entrou no cartão do robô, com a
  presença pela câmera; os sinais da agenda e da saúde entraram no relógio, sem caixa nova.
- **Fontes:** código de `apps/` e `packages/`; ADR-001 a ADR-025 ([índice](../../decisions/README.md));
  runbooks em [`docs/runbooks/`](../../runbooks/); [`.env.example`](../../../.env.example) e
  `infrastructure/config.py` para o que vem ligado ou desligado por padrão; as chaves de recurso
  (sem valores secretos) da implantação na Raspberry Pi; especificação técnica v1.0, seções 3, 3.1
  e 4, só como vocabulário.
- **Substitui:** a [v1.0](../NeoSon_Arquitetura_Camadas_v1.0/) (retrato de 2026-11-27), que fica
  como histórico. Complementa os [diagramas Mermaid v2.0](../NeoSon_Diagramas_Mermaid_v2.0/).

## 1. Diagrama

![Arquitetura NeoSon – visão geral](NeoSon_Arquitetura_Camadas.png)

Versão navegável: [NeoSon_Arquitetura_Camadas.html](NeoSon_Arquitetura_Camadas.html)
(1500 × 820 px, autocontida, ajusta à largura da janela).

**Convenções:** caixa com borda cinza é componente; borda azul é componente de IA; "(opcional)"
marca o que existe no código, vem desligado por padrão e está fora da implantação atual. Seta de
uma ponta é leitura ou escrita; de duas pontas, leitura e escrita. Cada seta é uma troca em
execução, não uma dependência de import.

**Ícones:** todos genéricos, desenhados em linha no próprio HTML. Nenhum logo oficial foi usado
(OpenAI, Raspberry Pi, Obsidian, SQLite, Neo4j, Microsoft e WhatsApp ficam com ícone genérico).

## 2. Mapeamento por camada

### Canais

| Componente | O que faz | Origem |
|---|---|---|
| NeoSon Robot | Rosto na tela touch, wake word «Ei NeoSon» (modelo local, borda de IA), microfone e alto-falante pelo PipeWire, LCD do peito e câmera. "Rosto do dono (opcional)": YuNet e SFace locais dizem se o dono está sozinho na frente da tela antes de um lembrete falado; só liga com o rosto cadastrado ([presença pela câmera](../../runbooks/presenca-camera.md)) | `apps/robot/` (`touch_voice.py`, `wake.py`, `face.py`, `chest_display.py`), [robot-voice](../../runbooks/robot-voice.md), [rosto](../../runbooks/rosto-do-robo.md), [display do peito](../../runbooks/display-do-peito.md), [câmera](../../runbooks/camera-look.md) |
| WhatsApp · ponte local | Recebe texto e áudio do dono; envia respostas, áudio, figurinhas, imagens e a foto da câmera; entrega as notificações | `integrations/whatsapp/` (Node.js, Baileys), [mensagens](../../runbooks/mensagens.md) |
| Navegador | Painel web do gateway (token, só `127.0.0.1` e túnel), painel do sistema e página do jogo (Wi-Fi, só leitura) | `apps/gateway/.../panel.py`, `apps/worker/.../dashboard.py`, [painel](../../runbooks/painel.md), [painel do sistema](../../runbooks/painel-do-sistema.md) |
| Cliente HTTP | `neoson-robot` em texto e qualquer cliente da API v1 | `apps/robot/.../main.py`, README raiz |

### Gateway

| Componente | O que faz | Origem |
|---|---|---|
| API v1 · FastAPI | Mensagens, consultas, tarefas, notificações, mídia e saúde, com token Bearer | `apps/gateway/src/neoson_gateway/app.py`, [ADR-005](../../decisions/ADR-005-API-Contracts.md) |
| Voz em stream | WAV do robô ou nota do WhatsApp entra; resposta falada sai, em partes NDJSON | `voice.py`, [voz](../../runbooks/voice.md), [ADR-010](../../decisions/ADR-010-Voice.md) |
| Aprovação de ações | Ação sensível vira pendência durável; aprovar ou negar e retomar | `actions.py`, [aprovações](../../runbooks/action-approvals.md), [ADR-003](../../decisions/ADR-003-Seguranca-Tools.md) |
| Relógio de tarefas e notificações | Tarefa no `lifespan` que executa tarefas vencidas e o fechamento do jogo; os sinais leem a agenda pelo mesmo outlook-mcp (sem seta própria, para o desenho continuar legível) e a saúde do sistema, e avisam por regra; notificações reservadas por canal | `app.py` (`clock.run`), `engine/task_clock.py`, `engine/game_clock.py`, `engine/signals.py`, `notifications.py`, [sinais](../../runbooks/sinais.md), [ADR-023](../../decisions/ADR-023-Companion.md) |

### Motor

| Componente | O que faz | Origem |
|---|---|---|
| Router | Escolhe rota e modelo pela política aprovada | `routing/session_router.py`, `routing/rules.py`, [ADR-009](../../decisions/ADR-009-Router-Lab.md) |
| Agent Loop | Laço com limites de passos, tempo e tokens; suspende para aprovação | `engine/loop.py` |
| Persona e contexto | Persona versionada, nota do canal e da hora, perfil do dono e fatos e documentos recuperados | `gateway/persona.md`, `engine/profile.py`, `engine/recall.py` |
| Skills | Instruções versionadas, avaliadas e aprovadas | `skills/`, `engine/skills.py`, [ADR-007](../../decisions/ADR-007-Skills.md) |
| Pipeline de voz | STT, motor e TTS em streaming | `engine/voice.py` |
| Delegação interna (opcional) | Um nível de subagente, sem ferramentas; `NEOSON_DELEGATION_ENABLED` | `engine/delegation.py`, [ADR-013](../../decisions/ADR-013-Delegation.md) |
| Tool Registry + Policy Engine | Valida e executa ferramentas; risco e aprovação por ação | `tools/registry.py`, `engine/tools.py`, [ADR-003](../../decisions/ADR-003-Seguranca-Tools.md) |

### Memória e armazenamento

| Componente | O que faz | Origem |
|---|---|---|
| SQLite | Sessões, traces, outbox, FTS5, fatos, perfil, grafo, tarefas, notificações, ações, skills, jogo e mídia | `infrastructure/db.py`, `infrastructure/migrations/`, [ADR-002](../../decisions/ADR-002-Persistencia.md) |
| Vault do Obsidian | Painéis e notas geradas, só agregados | `memory/vault_export.py`, `telemetry/vault.py` |
| Documentos e mídia | Originais dos documentos e ativos de mídia em disco | `memory/documents.py`, `media/assets.py`, [documentos](../../runbooks/documentos.md), [mídia](../../runbooks/media-stickers.md) |
| Neo4j (opcional) | Backend alternativo do grafo; `NEOSON_GRAPH_BACKEND=neo4j`, sem servidor hoje | `memory/neo4j_graph.py`, [ADR-017](../../decisions/ADR-017-Neo4j-Adapter.md) |

Backups diários verificados ficam na Pi e o PC copia o mais novo; estão no rodapé do Worker e na
faixa de Plataforma ([backup](../../runbooks/backup-restauracao.md)).

### Worker (assíncrono)

| Componente | O que faz | Origem |
|---|---|---|
| Uso e custo | Registra uso e custo de cada execução a partir da outbox | `apps/worker/.../main.py`, `telemetry/usage.py` |
| Painéis do vault | Regera os painéis do Obsidian | `apps/worker/.../panels.py` |
| Documentos e OCR | Extrai texto de PDFs e imagens (Tesseract local, prioridade baixa) | `docs_main.py process`, `memory/document_jobs.py` |
| Extração do grafo (opcional) | Propõe fatos do grafo com o modelo; `NEOSON_MEMORY_GRAPH_ENABLED` | `graph_main.py`, `memory/graph_extraction.py`, [ADR-015](../../decisions/ADR-015-Graph-Extraction.md) |
| Curadoria de skills (opcional) | Propõe melhorias de skills; `NEOSON_CURATION_ENABLED` | `curation_main.py`, `skills/curation.py`, [ADR-008](../../decisions/ADR-008-Propostas-Skills.md) |

No rodapé: a outbox com lease, retry e dead letter (`infrastructure/outbox.py`), o backup diário
por timer (`backup_main.py`) e o servidor do painel do sistema e do jogo (`dashboard.py`, porta 8090).

### Integrações

| Componente | O que faz | Origem |
|---|---|---|
| Outlook · outlook-mcp | Agenda e e-mail por um servidor MCP local (stdio); escrita só com aprovação | `tools/outlook_mcp.py`, `tools/mcp_stdio.py`, [ADR-020](../../decisions/ADR-020-Outlook-MCP.md) |
| Outros servidores MCP (opcional) | Servidores stdio declarados num arquivo do dono; só as ferramentas declaradas chegam ao modelo; `NEOSON_MCP_SERVERS_FILE` | `tools/mcp_tools.py`, [MCP](../../runbooks/mcp.md), emenda da [ADR-020](../../decisions/ADR-020-Outlook-MCP.md) |
| Previsão do tempo · Open-Meteo | Tempo para o lugar fixo da configuração | `tools/weather.py`, [previsão](../../runbooks/previsao-do-tempo.md) |
| Web · web_fetch (opcional) | Lê uma página com proteção de rede; `NEOSON_WEB_FETCH_ENABLED` | `tools/web_fetch.py`, [ADR-018](../../decisions/ADR-018-Web-Fetch.md) |
| Microsoft Graph (opcional) | Provedor alternativo de agenda e e-mail; `NEOSON_PERSONAL_PROVIDER=microsoft` | `tools/microsoft_read.py`, `tools/microsoft_write.py`, [ADR-011](../../decisions/ADR-011-Personal-Integrations.md) |

### Provedores de IA e modelos

| Componente | O que faz | Origem |
|---|---|---|
| OpenAI API | Chat, transcrição, imagens e visão | `providers/openai_provider.py`, `openai_speech.py`, `openai_images.py` |
| Piper local | Fala em pt-BR na própria Pi | `providers/piper_speech.py` |
| faster-whisper (opcional) | Transcrição local; `NEOSON_VOICE_STT_PROVIDER=whisper` | `providers/whisper_speech.py` |
| LLM de chat | Modelo de `NEOSON_LLM_MODEL` (sem padrão versionado); a câmera usa `NEOSON_CAMERA_LOOK_MODEL` ou este | `config.py` |
| gpt-4o-mini-transcribe | Padrão de `NEOSON_VOICE_STT_MODEL` | `config.py` |
| Voz pt-BR do Piper | Modelo de voz configurado no Piper | [voz](../../runbooks/voice.md) |
| gpt-image-2.5-sunburst | Padrão de `NEOSON_MEDIA_MODEL` (figurinhas e imagens) | `config.py`, [mídia](../../runbooks/media-stickers.md) |
| gpt-4.1-mini · visão | Padrão de `NEOSON_MEDIA_VISION_MODEL` (revisão das figurinhas) | `config.py` |
| Whisper (opcional) | Modelo de `NEOSON_WHISPER_MODEL` | [voz](../../runbooks/voice.md) |

Fora do desenho para simplificar: `gpt-4o-mini-tts` (padrão de `NEOSON_VOICE_TTS_MODEL`, sem uso
com o Piper ligado).

### Segurança e governança

Token Bearer (`NEOSON_API_TOKEN`); aprovação concreta de cada ação sensível (ADR-003, ADR-012);
remetente autorizado no WhatsApp (só o número do dono); segredos mascarados nos logs
(`infrastructure/logs.py`); circuit breaker nos provedores; limites de passos, tempo, tokens e o
teto mensal do trabalho de fundo (`NEOSON_BACKGROUND_MONTHLY_USD`, `memory/background_budget.py`).

### Plataforma

A Raspberry Pi 5 roda tudo: robô, gateway, motor, SQLite, worker, documentos, ponte do WhatsApp e
painéis, como serviços do usuário ([serviços contínuos](../../runbooks/servicos-continuos.md),
[ADR-022](../../decisions/ADR-022-Pi-Core-Compute-Node.md)). O PC serve ao desenvolvimento e
guarda a cópia diária do backup. Python 3.13 em monólito modular
([ADR-001](../../decisions/ADR-001-monolito-modular.md)); Node.js só na ponte do WhatsApp.

### Setas

| Seta | Troca real | Onde |
|---|---|---|
| Canais ↔ Gateway | Mensagens, voz e consultas entram; respostas e notificações saem | rotas de `app.py`, `voice.py`, `notifications.py` |
| Gateway ↔ Motor | O gateway e o relógio chamam o motor; a resposta volta | `composition.build_engine`, `task_clock.py` |
| Gateway ↔ SQLite | Ações, tarefas, notificações e consultas | `actions.py`, `tasks.py`, `queries.py` |
| Motor ↔ SQLite | Histórico, traces, outbox, fatos e perfil | `memory/session_store.py`, `engine/loop.py` |
| SQLite ↔ Worker | O worker consome a outbox e grava efeitos | `infrastructure/outbox.py`, `apps/worker/.../main.py` |
| Painéis do vault → Vault | Exportação dos painéis | `panels.py`, `memory/vault_export.py` |
| Documentos e mídia → Documentos e OCR | O worker lê os originais para extrair | `memory/document_jobs.py` |
| Neo4j → Tool Registry | `memory_search` lê o grafo quando o Neo4j é o backend | `tools/memory_search.py`, `memory/neo4j_graph.py` |
| Tool Registry ↔ Integrações | Ferramentas leem e, com aprovação, escrevem | `tools/` |
| Motor ↔ Provedores de IA | Chamadas de chat, fala e imagem | `providers/` |
| Extração e curadoria ↔ OpenAI API | Jobs de fundo com orçamento próprio | `graph_extraction.py`, `skills/curation.py` |
| Provedores ↔ Modelos | Cada provedor executa os modelos listados | `config.py` |

## 3. Conformidade com a especificação v1.0 (D01/D02)

- **Segue:** monólito modular, gateway, Agent Loop, Tool Registry com Policy Engine, skills,
  outbox com worker, SQLite como fonte, vault do Obsidian com métricas.
- **Diverge:** não há Context Builder nem Subagent Manager com esses nomes: o contexto é montado no
  Agent Loop e a delegação é de um nível, sem ferramentas. Neo4j é opcional e o grafo fica no
  SQLite. MCP existe para o Outlook e para servidores declarados pelo dono, nunca com o
  catálogo do servidor. Não há interface web de conversa: o painel web é de
  observação e aprovação. D02 previa o núcleo num notebook; hoje tudo roda na Pi.
- **Acrescentado depois da especificação:** WhatsApp, relógio de tarefas e notificações, mídia e
  figurinhas, painel do sistema e jogo pessoal.

## 4. Pontos pendentes (em 2026-12-22)

- **Voz do dono.** Qualquer voz perto do robô usa as ferramentas pessoais; o reconhecimento está
  decidido ([ADR-024](../../decisions/ADR-024-Reconhecimento-de-Pessoas.md)), mas não implementado.
  O rosto do dono já decide os lembretes falados, mas ainda não reforça o nível da voz.
- **Custo de mídia.** Geração e visão de imagens ainda não entram na conta de uso e custo.
- **Logos oficiais.** O desenho usa ícones genéricos; para trocar, os arquivos oficiais precisam
  ser fornecidos.
