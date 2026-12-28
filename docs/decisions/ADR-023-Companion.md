# ADR-023 — Companheiro proativo: relógio, tarefas, notificações e níveis de acesso

- **Status:** accepted
- **Data:** 2026-12-08
- **Aceite:** 2026-12-08, pelo dono, com o plano das fases F9–F15.
- **Referências:** [ADR-003](ADR-003-Seguranca-Tools.md), [ADR-006](ADR-006-Import-Boundaries.md),
  [ADR-007](ADR-007-Skills.md), [ADR-012](ADR-012-Personal-Writes.md),
  [ADR-013](ADR-013-Delegation.md), [ADR-022](ADR-022-Pi-Core-Compute-Node.md);
  especificação §2, §5, §14 e §15.

## Contexto

O NeoSon só responde. Nenhum canal inicia uma conversa, e o único gatilho por horário é o
backup diário. Para virar um companheiro proativo, ele precisa de quatro peças que não existem:

- um relógio;
- tarefas que sobrevivam a conversas e reinícios;
- uma saída que ele mesmo inicie;
- saber quem está falando.

Hoje a rota de voz trata qualquer pessoa como o dono. Quem fala perto do robô usa as ferramentas
pessoais e o histórico do dono.

Restrições que continuam valendo:

- a voz não pode piorar (ADR-022);
- o modelo propõe e a política decide (ADR-003);
- o NeoSon não publica o próprio código (ADR-007);
- o worker não importa o gateway (ADR-006).

## Decisão

### Relógio no gateway

Uma task asyncio no `lifespan` do gateway reserva as tarefas vencidas com lease, como as filas do
grafo e da curadoria. Ela roda num engine próprio, montado por `build_engine`, com `Budget` e
circuit breaker separados: uma falha de fundo não abre o circuito da conversa. Nenhuma transação
fica aberta durante uma chamada ao modelo.

O relógio fica no gateway porque é ele que já tem a sessão do Outlook MCP e o chaveiro destravado.
O worker não serve: os handlers dele rodam dentro da transação e não podem esperar o modelo, e ele
não pode importar a composição do gateway.

### Tarefa como unidade persistente

Lembrete, rotina, ciclo noturno, pesquisa e passo de objetivo são tarefas:

- **Formato:** tipo, regra de recorrência (parser próprio com `zoneinfo`), próxima execução,
  estado, prioridade, prazo, lease e tentativas.
- **Histórico:** cada tarefa com modelo tem a própria sessão, com canal `task`. As execuções dessa
  sessão são o histórico e o checkpoint dela, e a origem de uma execução vem do canal da sessão.
- **Aprovação:** execuções de fundo rodam sem principal e nunca criam ação aprovável, como os canais
  sem identidade confiável da ADR-003. A tarefa propõe; a aprovação acontece numa conversa normal
  com o dono. Depois de uma ação aprovada, a nota do desfecho no histórico inclui o resumo do
  resultado, e a próxima execução da tarefa continua dali. A retomada continua sem nova chamada ao
  modelo.

Emenda (2026-12-24): uma tarefa `agent` com resultado esperado passa por verificação antes de
concluir.

- **Verificação:** uma chamada sem ferramentas compara a resposta com o esperado e devolve
  `ok`/`reason`. Resposta fora do formato conta como reprovada.
- **Refazer:** se for reprovada, a execução continua uma vez com o motivo (mensagem marcada como
  conteúdo de fora).
- **Falhar:** na segunda reprovação, a execução falha com `verify_failed`, e o relógio trata como
  as outras falhas (nova tentativa, pausa).
- **Trace e custo:** cada conferência vira um passo `verify` no trace, e o custo dela entra no uso
  da execução, logo no orçamento de fundo.
- **Delegação:** com a delegação ligada, a nota do canal de tarefa sugere dividir as partes
  independentes em delegações (ADR-013).

### Notificações e entrega

Uma notificação tem texto, urgência, chave de deduplicação e momento de entrega.

- **Claim por canal:** cada canal (`voice`, `whatsapp`) busca a sua com lease e confirma a entrega.
  A confirmação grava a mensagem na sessão do canal, para a resposta do dono ter contexto.
- **Janela de voz:** o claim de voz só vale numa janela curta depois do momento de entrega, e o
  robô só o faz quando o dono está presente. Se a janela passa, a notificação vai para o WhatsApp.
  O servidor não guarda estado de presença.
  Emenda (2026-12-12): a ponte só espera a janela de voz enquanto o robô está buscando (uma busca
  de voz nos últimos 30 s, guardada na memória do processo do gateway e perdida ao reiniciar).
  Sem isso, todo lembrete pelo WhatsApp atrasaria a janela inteira, mesmo com o robô desligado.
  Não é presença: quem decide a presença é o robô, que só busca com alguém perto. Um lembrete
  buscado pela voz fica com ela por 2 min; sem confirmação nesse prazo, a ponte manda. Só
  lembretes (urgência `high`) vão para a voz. Até a verificação do falante (ADR-024), "presente"
  é qualquer pedido respondido ou toque na tela nos últimos 10 min.
- **Horário de silêncio e limite diário:** viram o momento de entrega, calculado na criação.

### Níveis de acesso

A composição monta dois engines:

| Nível | Como é reconhecido | O que pode |
|---|---|---|
| **Dono** | Token do HTTP/painel; número do dono no WhatsApp; voz verificada no robô (regras na ADR-024, a escrever) | Todas as ferramentas, a memória, o perfil e o próprio histórico |
| **Convidado** | Voz não reconhecida | Conversa e ferramentas sem dados pessoais. Sem memória, perfil ou fatos do dono, em sessão separada e sem principal |

Atualizado pela [ADR-024](ADR-024-Reconhecimento-de-Pessoas.md): um terceiro nível, família, para
pessoas da casa cadastradas.

Reconhecimento dá **acesso**, nunca aprovação: escrita externa continua pedindo a decisão concreta
da ADR-003 e da ADR-012.

### Orçamento do trabalho de fundo

O teto mensal é configurável; o dono escolheu US$ 15.

- **O que conta:** o gasto do mês soma o uso das sessões `task` com as reservas da curadoria e do
  grafo. Emenda (2026-12-23): soma também o custo dos resumos de episódios (o real, ou a reserva
  enquanto a chamada não termina), que param no teto como o resto do fundo. Emenda (2026-12-23):
  e o ciclo de sono (o custo real de cada passo, ou a reserva enquanto o worker não grava).
- **Reserva:** antes de cada trabalho, uma reserva de pior caso (`max_tokens` e preço) precisa
  caber no saldo. No teto, o fundo para e avisa o dono.
- **Uma execução por vez:** o custo real chega atrasado, pelo worker.
- **Regras antes do modelo:** lembrete antes de compromisso, conflito de agenda e serviço caído
  vêm de regras determinísticas, sem custo.

### Autonomia

O fundo pode fazer escrita interna sem pedir: memória, tarefas, perfil e notificações. Ele avisa
quando for relevante. Emenda (2026-12-12): uma execução de tarefa (canal `task`) roda sem ninguém
olhando e continua a mesma sessão, cujo histórico pode trazer conteúdo externo de execuções
anteriores; por isso ela nunca grava memória, perfil ou tarefas. As notificações continuam, criadas
pelo relógio com o resultado da execução. `sensitive_write` sempre pede aprovação. Níveis de autonomia por categoria,
no futuro, valem só para escrita interna.

Emenda (2026-12-23): os níveis existem, escolhidos pelo dono no painel, por categoria de escrita
interna (memória, perfil, tarefas e objetivos, documentos, jogo):

- **Perguntar:** a gravação vira ação aprovável, como `sensitive_write`.
- **Fazer e avisar:** grava e acrescenta um aviso fixo ao fim da resposta (e da fala em
  streaming). Não é notificação: um aviso entregue entra no histórico como conteúdo de fora e
  faria as gravações seguintes pedirem o sim.
- **Silencioso:** grava sem aviso extra; é o padrão, igual ao comportamento anterior.

Um nível só pode apertar a política: nunca dispensa a aprovação de escrita externa, a trava
depois de conteúdo externo na mesma execução nem o sim de `CONFIRMED_WRITES` com histórico
contaminado, e o canal `task` continua sem gravar memória, perfil ou tarefas.

O modelo registra as decisões que toma por iniciativa própria ou entre caminhos com risco
(`decision_record`): alternativas com risco, custo, benefício e reversibilidade; urgência e
confiança. É só um registro para o dono ler no painel, como texto; não entra em prompt nem
libera ação, e fica fora da voz para não somar uma ida ao modelo na fala. O dono avalia decisões
e avisos entregues (útil ou não) no painel ou pela conversa (`initiative_feedback`, só o último
aviso da própria conversa nas últimas 24 h, travado depois de conteúdo externo na mesma
execução).

Aprovar falando, com a voz do dono reconhecida, continua fora: depende da escolha do dono e de
uma nova decisão.

Emenda (2026-12-23): às segundas, o ciclo de sono ganha o passo de autoavaliação, antes do
briefing.

- **Métricas:** números agregados dos traces dos 7 dias anteriores, com a semana de antes ao
  lado. O pedido ao modelo não leva conversa nem conteúdo de fora e roda no engine de fundo sem
  ferramentas, dentro do orçamento.
  Emenda (2026-12-28): o tempo de resposta (`reply_p95_ms`, antes `run_p95_ms`) não conta
  execuções que geram imagem, e a falha de skill conta só a versão em uso.
- **Propostas:** até 3 (prompt, persona, skill, configuração ou recuperação da memória), cada
  uma presa a uma métrica da lista e com a direção esperada. Proposta com métrica inventada é
  descartada. As semanas seguintes medem a métrica de novo, por até 8 semanas.
- **Decisão:** o dono aceita ou recusa no painel. Nada é aplicado sozinho: prompt, persona e
  configuração mudam por PR (ADR-007), e skill pela curadoria, com avaliação e aprovação
  (ADR-008).

### Identidade e observação

- **Persona:** a personalidade, os valores e o estilo ficam num arquivo versionado, carregado como
  prompt de sistema. Mudar a persona é uma mudança de código normal (ADR-007), e trocar o modelo
  não muda quem o NeoSon é. Emenda (2026-12-23): a evolução parte das reflexões do NeoSon sobre
  si. Uma CLI gera a candidata a partir delas, sem fatos do dono, recusando a que perde títulos,
  perde o nome, cresce demais ou parece ter contato ou documento. A candidata passa pelo dataset
  de preservação no Router Lab (`--persona`) e vira PR; o merge é o sim do dono
  ([runbook](../runbooks/evolucao-da-persona.md)).
- **Perfil do dono:** fica só no banco, nunca no Git.
- **Trace:** cada execução grava um trace por passo, sem argumentos privados em logs, eventos ou
  vault.

### Condição da voz

Nada de fundo entra no caminho da fala. A verificação do falante roda em paralelo com a
transcrição. Antes de ligar cada fase, o tempo do fim da fala até o primeiro áudio (p50/p95) é
comparado com a linha de base da ADR-022.

## Alternativas consideradas

| Alternativa | Por que não |
|---|---|
| Relógio no worker da outbox | Handlers síncronos dentro da transação; o worker não pode importar o gateway |
| Processo separado para o relógio | Duplicaria a sessão do Outlook MCP e o destrave do chaveiro |
| Um timer do systemd por tarefa | Estado e lease fora do banco; sem deduplicação nem orçamento |
| Push por WebSocket/SSE | O robô e a ponte já consultam o gateway em laço; o push só acrescentaria conexão longa |
| Presença guardada no servidor | Estado duplicado; a janela de voz resolve sem ele |
| Retomada que chama o modelo de novo | Contradiz a ADR-003; a nota com o resultado no histórico basta |
| Aprovar pela voz reconhecida | Uma gravação poderia aprovar; fica como opção futura com nova decisão |

## Consequências

- Novas migrations para trace, tarefas e notificações.
- Registrar ferramentas de tarefa sobe a versão das ferramentas no `runtime_hash`, o que invalida
  aprovações pendentes.
- Com uma execução de fundo por vez, tarefas podem atrasar.
- O gateway passa a ter trabalho de fundo. Cada volta do relógio trata as próprias exceções, e uma
  falha não derruba o servidor nem a voz.
- O painel web fica em loopback, com acesso por túnel SSH, CSP restrita e conteúdo só como texto.
