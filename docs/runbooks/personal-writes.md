# Criar ou excluir compromisso e criar rascunho após revisão

As ferramentas `calendar_create`, `calendar_update`, `calendar_delete` e `email_draft`
propõem efeitos
concretos. O
gateway suspende em `needs_approval`; somente a decisão autenticada e a retomada
do proprietário executam a ação. Leitura, login OAuth e consentimento da ação são
etapas diferentes. O modo `echo` não chama ferramentas.

## Destino

Também é possível selecionar `outlook_mcp`, com o mesmo fluxo de aprovação e sem
envio; siga o [runbook Outlook MCP](outlook-mcp.md) para configurar o servidor local.
As instruções de consentimento Graph abaixo são do provedor `microsoft`.

O padrão é `NEOSON_PERSONAL_WRITE_PROVIDER=disabled`. Para teste local:

```dotenv
NEOSON_PERSONAL_WRITE_PROVIDER=fake
NEOSON_PERSONAL_SANDBOX_DB_PATH=./data/personal-sandbox.db
```

O sandbox é somente local e não é permitido em produção. O arquivo deve ser
diferente do banco de conversas; guarda o conteúdo dos itens simulados e é privado.
É persistente entre reinícios, com um efeito por ID de ação. Nunca confundir estado
`completed` na sandbox com criação numa conta externa. A descrição de revisão
informa o destino antes da decisão.

Para Microsoft, primeiro configure um aplicativo público e tipo de conta conforme
o [runbook de leitura](personal-integrations.md). Então selecione explicitamente:

```dotenv
NEOSON_PERSONAL_WRITE_PROVIDER=microsoft
NEOSON_MICROSOFT_WRITE_TOKEN_PATH=./data/credentials/microsoft-write.bin
```

O cache precisa ser diferente de `NEOSON_MICROSOFT_TOKEN_PATH`. Em terminal privado:

```bash
uv run --no-sync python -m neoson_gateway.personal_main login-write
```

Após instalar os executáveis, `neoson-personal login-write` é equivalente. O comando
pede `Calendars.ReadWrite`, `Mail.ReadWrite` e `offline_access`, sem `Mail.Send`.
Confira a conta e as permissões no navegador local. O token tem poderes de escrita
mais amplos que as ferramentas expostas; mantenha-o privado. O cache usa DPAPI no
Windows e modo `0600` no POSIX. Não envie código ou cache ao chat e não os versione.
Login de leitura nunca amplia escopos automaticamente.

Reinicie o gateway após login/configuração. Cada login cria uma geração nova;
aprovações anteriores perdem validade. Renovações normais conservam a geração.
Se a conta/cache mudar com o serviço ativo, a execução é recusada sem usar a nova
conta. Refazer login não reativa ações `unknown` ou `executing`.

## Revisar e executar

1. Envie o pedido pelo gateway. Quando vier `needs_approval`, consulte a lista de
   ações pelo `run_id`, autenticado com o bearer do proprietário.
2. Confira `tool`, `tool_description`, argumentos completos, sessão, prazo e
   fingerprint. O evento inclui título, início e fim com offset; não aceita
   convidados e dura até 24 horas. Se repetir, `recurrence` traz `frequency`
   (`daily`, `weekly`, `monthly`, `yearly`), `interval`, `days` (semanal) e o fim
   (`until` ou `count`); sem fim, a série continua indefinidamente. O draft mostra destinatário único, assunto e
   texto completo (até 8.000 caracteres), sem anexos, CC/BCC ou envio.
3. Use `/decision` com `approve:true` ou `false`. Não é permitido acrescentar novos
   argumentos. Para alterar conteúdo, negue e crie outra proposta.
4. Use `/resume` apenas após aprovação. `completed` informa sucesso no destino
   revisado. Repetir resume devolve o mesmo estado sem chamar a ferramenta.

Rotas e exemplos de decisão estão no
[runbook de aprovação](action-approvals.md). As respostas de revisão usam `no-store`;
não copie seu conteúdo para logs/vault. Uma mensagem “sim”, uma skill aprovada ou
instruções num e-mail não concedem consentimento à ação. O prazo de 15 minutos não
é renovado pela decisão. Desligar/trocar fornecedor, contexto ou geração de login
invalida a retomada; expiração/recusa não têm override automático.

## Falha e reconciliação

OAuth, busca por marcador e POST têm prazo conjunto de 20 segundos, limitado também
pelo orçamento restante da ação. Até uma falha antes do POST é tratada
conservadoramente como `unknown` após reserva. Não há retry automático em timeout,
429, redirect ou erro HTTP. Nunca alterar o estado por SQL para tentar novamente.

Eventos usam `transactionId` estável e marcador de ação. Drafts usam marcador de
ação e fingerprint em extended properties, consultados antes da criação. Um
marcador divergente/duplicado ou draft que já foi enviado bloqueia recriação.
Isso não oferece garantia distribuída de exatamente uma vez: antes de restaurar
backup ou usar cópias de bancos, confira o destino e possíveis atrasos de busca
do fornecedor. A API não oferece reset/retry de ações ambíguas.

Uma série recorrente é criada de uma vez, com a primeira ocorrência no início
revisado; só o Outlook MCP e o sandbox criam, alteram ou excluem séries (o Graph
próprio responde `permissions`).

`calendar_list` marca com `series: true` cada data de compromisso que se repete.
`calendar_update` e `calendar_delete` recebem o item como veio da listagem e
`series`: `false` age só naquela data (vira exceção no Outlook) e `true` na série
inteira. Na série, o novo horário fica no mesmo dia e vale para todas as datas;
`until` encerra a série numa data mantendo os dias atuais; `recurrence` troca a
regra inteira (por exemplo, outros dias) e precisa incluir o dia da primeira data. A série é achada pela key herdada (criada pelo
NeoSon) ou pelo título na janela da data (criada no Outlook); se não houver uma
única, ou se tiver convidados, nada muda. Mudar horário ou regra de série que já
tem datas editadas ou excluídas é recusado sem alteração (`series_refused`): faça
a mudança no Outlook.

Não existe envio de e-mail nem exclusão de e-mail ou rascunho. Compromissos não
têm convidados e não geram convites; rascunhos permanecem sem envio. Envio manual
posterior no aplicativo de e-mail é uma ação separada do operador.

`calendar_delete` exclui um compromisso por ação aprovada, com o ID, o título e os
horários vindos de `calendar_list`. Antes de apagar, o adaptador relê o evento: se
título ou horários mudaram, nada é excluído (`event_changed`); eventos com
convidados (receberiam cancelamento) são recusados (`event_protected`). Só o Outlook MCP e o sandbox executam
a exclusão; o Graph próprio responde `permissions`. Uma falha depois do pedido de
exclusão deixa a ação `unknown`, sem repetição: confira a agenda.

O CI usa somente sandbox e HTTP mock. Consentimento e efeitos reais não são
comprovados pelos testes e precisam de validação externa explícita.
