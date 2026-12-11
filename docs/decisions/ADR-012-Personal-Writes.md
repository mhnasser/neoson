# ADR-012 — Compromissos e rascunhos com aprovação concreta

- **Status:** accepted
- **Data:** 2026-10-22
- **Referências:** [ADR-003](ADR-003-Seguranca-Tools.md),
  [ADR-011](ADR-011-Personal-Integrations.md); especificação §5, §10 e §14.

## Contexto

Leitura de agenda/inbox não autoriza escrita. A autorização durável já apresenta
os argumentos de uma ação concreta e reserva sua execução antes do efeito. As
primeiras escritas precisam preservar essa separação, inclusive em simulação.

## Decisão

Introduzir portas `CalendarWriter` e `EmailDraftWriter`. Ferramentas `calendar_create`
e `email_draft` têm risco `sensitive_write` e exigem `ToolContext.action_id` para
executar. Grants em memória, instruções do modelo e permissões de skill não bastam:
somente a retomada da ação durável fornece esse identificador.

O evento tem título limitado e horários com offset, intervalo positivo de até
24 horas, sem convidados, corpo ou anexos (recorrência entrou na atualização de
2026-12-10 abaixo). O draft tem um destinatário
ASCII simples, assunto limitado e até 8.000 caracteres de texto simples. Não há
ferramenta para enviar, alterar ou excluir itens (exceto excluir compromisso,
na atualização de 2026-12-08 abaixo). O adaptador não aceita URLs,
headers, parâmetros Graph ou tipos MIME fornecidos pelo modelo.

`NEOSON_PERSONAL_WRITE_PROVIDER` é separado da leitura e vem `disabled`. O modo
`fake` escreve apenas em banco de sandbox separado, fora de produção. A chave
`action_id` e o fingerprint do payload impedem duplicação e reutilização com outros
argumentos, inclusive entre instâncias da sandbox.

O modo Microsoft exige `login-write` local, solicitando `Calendars.ReadWrite`,
`Mail.ReadWrite` e `offline_access` em cache separado. Nunca pede `Mail.Send`.
Esses escopos concedem ao token mais capacidade que as duas operações expostas:
o código mantém uma allowlist fixa de endpoints e payloads. A conta precisa consentir
explicitamente; a autorização de desenvolver o software não concede esse consentimento.

Um UUID de geração de login é persistido no cache e preservado na renovação. O
runtime inclui essa geração; o OAuth do adaptador exige o mesmo valor observado
na composição. Login substituído ou cache antigo sem geração exigem novo login e
reinício, invalidando aprovações anteriores. A rotação normal de access/refresh
tokens conserva as aprovações ainda válidas.

A revisão autenticada apresenta ferramenta, argumentos completos, prazo e descrição
fixa do destino: desativado, sandbox simulado ou conta do consentimento Microsoft.
`tool_description` é um campo opcional adicional na resposta HTTP; se o contexto
atual divergir, não reutiliza a descrição de outro destino. Não inclui endereço da
conta, token ou conteúdo privado em logs ou eventos.

Antes de criar no Graph, uma consulta limitada procura o marcador do `action_id`.
Um resultado existente com fingerprint correspondente é recuperado; divergência,
mais de um resultado, paginação ou draft já enviado exigem reconciliação. Eventos
também usam `transactionId` estável. O POST de calendário sempre tem convidados
vazios, pois [convidados geram convites](https://learn.microsoft.com/en-us/graph/api/user-post-events?view=graph-rest-1.0).
O POST de mensagem apenas [salva draft](https://learn.microsoft.com/en-us/graph/api/user-post-messages?view=graph-rest-1.0);
nunca é seguido por send. Marcadores usam
[extended properties](https://learn.microsoft.com/en-us/graph/api/singlevaluelegacyextendedproperty-get?view=graph-rest-1.0).

O prazo inclui OAuth, preflight e POST. Não há retry de rede. Sucesso fica
`completed`; erro ou cancelamento após reserva fica `unknown`/`executing` e não
libera nova execução. O mecanismo ajuda a recuperar um efeito pelo mesmo ID, mas
não promete exatamente uma vez em cópias divergentes do banco ou durante atraso
de indexação do fornecedor. Nunca repetir automaticamente após falha ambígua ou
restauração de backup sem reconciliar o destino.

## Alternativas consideradas

- Reutilizar token de leitura com ampliação implícita: mistura consentimentos;
  manter seleção, comando e cache separados.
- Aprovar nome de ferramenta ou aceitar “sim” do modelo: não vincula efeito e
  argumentos à identidade/contexto; preservar autorização concreta do ADR-003.
- Retry de POST em timeout: pode duplicar drafts; reservar antes e bloquear
  repetição quando o efeito é incerto.

## Consequências

Nenhuma migration operacional nova: a sandbox usa arquivo próprio e as aprovações
usam o schema existente. Payloads privados ficam apenas nos bancos locais e no
destino escolhido; eventos de auditoria continuam contendo IDs e estados.
Testes usam sandbox e HTTP mock, sem conta real ou mensagens a terceiros.

Operação no [runbook](../runbooks/personal-writes.md).

## Atualização — 2026-12-08: excluir compromisso

A pedido do usuário, `calendar_delete` passa a existir; envio, alteração e exclusão
de e-mail ou rascunho continuam fora. Risco `sensitive_write`, ação durável e uso
único, como a criação. Os argumentos são o ID do evento mais título e horários com
offset, para que a revisão mostre o que será apagado. Antes de apagar, o adaptador
relê o evento e exige título e instantes iguais aos aprovados, nenhum convidado
(excluir uma reunião organizada envia cancelamento) e tipo `singleInstance`
(série, ocorrência ou exceção podem levar outras datas). Não há retry: falha
depois do pedido deixa a ação `unknown`. O provedor `outlook_mcp` usa
`outlook_delete_event`, já coberto pela categoria `calendar_write`; o sandbox
registra o efeito simulado; o Graph próprio (`microsoft`) recusa a operação.

## Atualização — 2026-12-10: compromisso recorrente

A pedido do usuário, `calendar_create` aceita `recurrence` opcional: frequência
diária, semanal, mensal ou anual, intervalo de 1 a 99, dias da semana (só semanal,
incluindo o dia do início) e fim por data (`until`) ou por número de vezes
(`count`, até 999); sem nenhum dos dois a série não tem fim, e a prévia diz isso.
A regra faz parte dos argumentos revisados e do fingerprint. O dia do mês e o mês
das séries mensal e anual saem do início, no fuso configurado. O `outlook_mcp`
envia o objeto `recurrence` do Graph ao `outlook_create_event` com o mesmo fuso,
e a conferência de idempotência exige `seriesMaster` (ou `singleInstance` sem
regra). O sandbox registra a regra; o Graph próprio (`microsoft`) recusa série.
Editar ou excluir série e ocorrência entrou na atualização de 2026-12-11 abaixo.

## Atualização — 2026-12-11: alterar e excluir série ou uma data

A pedido do usuário. `calendar_list` marca com `series` as datas de compromisso que
se repete. `calendar_delete` ganha `series`: `false` exclui só aquela data, `true`
a série inteira. A nova `calendar_update` (`sensitive_write`, ação durável e uso
único) altera título, horário e, só na série, a regra de repetição de um compromisso
sem convidados; os argumentos trazem o item atual (id, título e horários de
`calendar_list`) e as mudanças, que a prévia mostra, dizendo quando vale para todas
as datas. O adaptador relê o item e exige título e horários aprovados e nenhum
convidado. Para a série, acha a mãe pela `key` que as datas herdam (séries criadas
pelo NeoSon) ou, sem key, pela única `seriesMaster` com o mesmo título no delta da
janela daquela data; sem identificação única ou com convidados na mãe, nada é feito
(`series_unknown`, `event_protected`). Novo horário da série fica no mesmo dia e
desloca a primeira data pela mesma diferença no relógio local. `until` encerra a
série numa data mantendo a regra atual, lida da mãe (a listagem não mostra a regra,
então o modelo não a reescreve para só encerrar); `recurrence` troca a regra inteira
e precisa incluir o dia da primeira data. O `outlook-mcp` recusa, sem alterar nada, mudar
horário ou regra de série que já tem datas editadas ou excluídas (o Graph as
descartaria); o NeoSon informa `series_refused`. Comportamento conferido numa série
de teste real, criada e apagada. Sandbox registra; Graph próprio recusa.
Fora: transformar evento único em série, remover a recorrência e convidados.

## Provedor Outlook MCP

O provedor opcional `outlook_mcp` segue o [ADR-020](ADR-020-Outlook-MCP.md),
com consentimento amplo aprovado e ferramentas limitadas pelo NeoSon. As regras
de escopos do provedor Graph próprio continuam aplicáveis a `microsoft`.
