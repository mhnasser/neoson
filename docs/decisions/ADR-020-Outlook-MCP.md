# ADR-020 — Outlook por servidor MCP local

- **Status:** accepted
- **Data:** 2026-11-28
- **Aprovação:** leitura e escrita com consentimento amplo aceitas em 2026-11-27;
  implementação reiterada em 2026-11-28.
- **Referências:** [ADR-003](ADR-003-Seguranca-Tools.md),
  [ADR-011](ADR-011-Personal-Integrations.md), [ADR-012](ADR-012-Personal-Writes.md).

## Decisão

Adicionar o provedor opcional `outlook_mcp`, mantendo `disabled` como padrão e o
provedor Graph `microsoft` disponível. Usar o SDK oficial Python MCP v2 no servidor
NeoSon e o servidor externo `outlook-graph-mcp==1.33.0`, instalado separadamente
do workspace. O Robot não ganha dependências. Atualizações de servidor exigem
revisão e novo pin, não atualização automática.

O transporte é stdio local, sem shell, com processo/contexto por operação e
encerramento ao terminar, falhar ou cancelar. O processamento tem prazo de 20
segundos, seguido do encerramento limitado do subprocesso pelo SDK. O retorno
aceito tem até 1 MiB após decodificação pelo SDK. Validar identidade `outlook-mcp`,
versão 1.33.0, autenticação e ID da conta esperada antes de consultar ou escrever. Configuração,
identidade, versão e permissões relevantes entram no hash do runtime.

## Escopos e autoridade

O consentimento upstream de escrita inclui `Mail.ReadWrite`, `Mail.Send`,
`Calendars.ReadWrite`, `Contacts.ReadWrite`, `Tasks.ReadWrite`,
`MailboxSettings.Read` e `User.Read`. Essa ampliação foi aceita para este provedor.
`read_only` e categorias limitam ferramentas do servidor, mas o token mantém os
escopos consentidos. O risco residual é uma credencial capaz de operações que o
NeoSon não oferece; protegê-la no keyring continua obrigatório.

O modelo recebe somente as seis ferramentas tipadas existentes: `email_list`,
`calendar_list`, `calendar_create`, `calendar_update`, `calendar_delete` e
`email_draft`. A camada MCP aceita apenas consultas correspondentes, criação,
alteração (`outlook_update_event`) e exclusão (`outlook_delete_event`) de evento sem
convidados, inclusive série ou uma data dela (atualizações de 2026-12-08 e
2026-12-11 no [ADR-012](ADR-012-Personal-Writes.md)), e rascunho sem envio, mais as
chamadas internas de autenticação, identidade, conferência de evento e
`outlook_list_events_delta` (toolset `delta`, só para achar a série-mãe).
Catálogo, instruções e demais ferramentas do servidor não entram no modelo.

Configurar categorias `calendar_write` e `mail_drafts`, sem `mail_send`, e restringir
o ambiente do processo por allowlist. Os overrides upstream só podem restringir
o arquivo local: escrita deve ser habilitada explicitamente nesse arquivo.
Chaves do LLM/gateway não são repassadas. Retornos e stderr não entram nos logs;
erros saem como códigos estáveis. Consultas projetam apenas os metadados do
ADR-011, descartando corpo, previews, anexos e campos extras. Conteúdo externo
continua sendo dado sem autoridade de instrução.

## Efeitos e credenciais

Escritas continuam exigindo ação durável aprovada, uso único, expiração e
revalidação do contexto. Eventos usam a chave da ação e consulta prévia por chave;
resultado ambíguo ou conteúdo divergente é recusado. Essa chave não é uma garantia
de unicidade remota. Rascunhos não têm marcador equivalente: após efeito incerto,
o estado fica `unknown`, sem repetição automática, para conferência manual.

O login é feito no terminal local por `outlook-mcp auth`, em conta pessoal.
Credenciais ficam no keyring; no Linux é necessário Secret Service funcional.
Não habilitar cache sem criptografia. O ID opaco da conta configura a vinculação;
nenhum token, código de login ou e-mail pessoal vai para Git, prompts ou registros.
Esta decisão não conecta uma conta nem executa chamadas reais.

## Alternativas, validação e reversão

Foram consideradas leitura MCP com escrita Graph e apps separados com
consentimento apenas de leitura. A opção escolhida mantém leitura/escrita MCP,
conforme a aprovação, e centraliza a autorização no NeoSon.

Validar com servidor MCP simulado por stdio real: allowlist, versão/conta errada,
limites, timeout, morte do processo, erros, projeção de dados e ações executadas
uma única vez. A conexão real é uma validação posterior, separada do CI.
Reversão seleciona `disabled` ou o Graph existente e reinicia o gateway; a mudança
de runtime invalida ações pendentes. Não há migração de banco para este provedor.

Fontes: [servidor Outlook MCP](https://github.com/mpalermiti/outlook-mcp),
[versão 1.33.0 no PyPI](https://pypi.org/project/outlook-graph-mcp/1.33.0/),
[SDK oficial MCP](https://github.com/modelcontextprotocol/python-sdk).

## Emenda (2026-12-22): outros servidores MCP por configuração

Outros servidores MCP locais (stdio) entram por um arquivo do dono
(`NEOSON_MCP_SERVERS_FILE`), sem código novo por servidor, mantendo a autoridade no NeoSon:

- **O catálogo do servidor não é confiável.** Nome, descrição, risco e JSON Schema de cada
  ferramenta vêm do arquivo do dono; o que o servidor anuncia nunca chega ao modelo, e uma
  ferramenta não declarada não pode ser chamada. Cada servidor é fixado por nome e versão.
- **Risco declarado pelo dono:** `read` ou `sensitive_write`. Escrita usa a aprovação concreta
  da ADR-003/ADR-012; não há risco implícito nem autoaprovação.
- **Argumentos validados antes de sair** contra o esquema do dono, com limite de tamanho.
- **Resposta é conteúdo externo:** trava as escritas internas na mesma execução e vai ao modelo
  limitada. Ambiente do processo só com as variáveis listadas; as do NeoSon são recusadas.
- **O Outlook continua no adaptador tipado** desta ADR: as prévias, a conta vinculada e as
  projeções de dados dependem dele.

Fora: servidores MCP remotos (HTTP) e ferramentas MCP declaradas por skills. Detalhes no
[runbook](../runbooks/mcp.md).

## Emenda (2026-12-23): triagem sem envio

O adaptador ganha três escritas, cada uma uma ação aprovável concreta (`sensitive_write`):

| Ferramenta do NeoSon | Ferramenta do servidor | Categoria |
|---|---|---|
| Rascunho de resposta | `outlook_create_draft` com `reply_to_message_id` | `mail_drafts` |
| Sinalizar ou tirar a sinalização | `outlook_flag_message` | `mail_triage` |
| Mover de pasta | `outlook_move_message` | `mail_triage` |

- **Conferência antes de agir:** o adaptador lê a mensagem (`outlook_read_message`, só no
  adaptador) e só age se o id, o assunto e o remetente forem os da aprovação. Assim, um id trocado
  não aplica a aprovação a outra mensagem.
- **Nunca enviar:** `outlook_reply`, `outlook_send_draft` e `outlook_send_message` continuam fora
  da lista. A categoria `mail_send` também, e `mail_triage` entra nas categorias do ambiente e do
  arquivo local.
- **Só para o remetente:** a resposta não tem a opção de responder a todos. Se o servidor endereçar
  o rascunho a outro lugar (um `Reply-To` da mensagem, cópias), o adaptador apaga o rascunho que
  acabou de criar e recusa.
- **Mover não é excluir:** a lixeira, a pasta de recuperáveis e o spam ficam de fora, com os nomes
  do Graph e os traduzidos, e um id cru de pasta também. Assim, o dono sempre aprova um nome que
  reconhece.
- **Graph direto:** o adaptador Graph direto responde "não suportado" a essas três escritas.
