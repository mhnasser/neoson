# Outlook MCP local

O provedor opcional `outlook_mcp` consulta metadados do inbox/agenda e, após
aprovação persistente, cria, altera ou exclui compromissos sem convidados (também
séries) ou cria rascunhos sem envio.
Leitura e escrita continuam `disabled` por padrão. O Robot não instala o SDK.
Consulte o [ADR-020](../decisions/ADR-020-Outlook-MCP.md) e o
[fluxo de revisão de ações](action-approvals.md).

## Instalar e autenticar

No computador que executa o gateway, instale o extra do workspace:

```bash
uv sync --locked --all-packages --extra outlook
```

Se também usa documentos, acrescente `--extra documents`. Instale o servidor
externo em ambiente separado, fixando a versão revisada:

```bash
uv tool install --python 3.13 outlook-graph-mcp==1.33.0
outlook-mcp --help
```

No Linux, o Python desse ambiente precisa conseguir importar `gi`/libsecret e
acessar um Secret Service desbloqueado na sessão do usuário do gateway. A
instalação isolada com `uv tool` pode precisar de `--with PyGObject` e das
bibliotecas de desenvolvimento correspondentes da distribuição. Teste o login
nessa mesma sessão; executar por SSH ou serviço sem D-Bus/keyring não equivale
ao desktop autenticado. Não habilite cache de tokens sem criptografia.

Numa Raspberry com login automático na sessão gráfica, o chaveiro padrão continua
trancado (o login sem senha não o destranca). Um serviço de usuário pode pedir a
senha na própria tela a cada boot, depois que o rosto abriu:

```ini
# ~/.config/systemd/user/neoson-chaveiro.service
[Unit]
After=neoson-robot-touch.service

[Service]
Type=oneshot
ExecStartPre=/bin/sleep 75
ExecStart=/usr/bin/python3 -I %h/neoson-ferramentas/destravar_chaveiro.py
# O script tira o rosto da frente enquanto pede a senha; aqui ele volta.
ExecStopPost=/usr/bin/systemctl --user start neoson-robot-touch
TimeoutStartSec=600

[Install]
WantedBy=default.target
```

O script usa o Python do sistema (`gi`, `Secret`): se a coleção `default` estiver
trancada, para o `neoson-robot-touch` (o rosto em tela cheia cobre a janela de senha)
e chama `Secret.Service.unlock_sync` com um `Gio.Cancellable` cancelado após 5
minutos; o `gcr-prompter` mostra a janela na tela (o ambiente do systemd do usuário
precisa ter `WAYLAND_DISPLAY`/`DISPLAY`) e o teclado da tela aparece no campo. O
`ExecStopPost` traz o rosto de volta, destrancado ou não; sem escuta nesse
intervalo. Sem resposta, o Outlook falha até o próximo pedido. Nesse estado o
NeoSon responde que o chaveiro está bloqueado e pede a senha na tela. Para pedir
de novo sem reiniciar: `systemctl --user start neoson-chaveiro` (espera os 75 s)
ou rode o script com `systemd-run --user` e o mesmo `ExecStopPost`.

Se ninguém souber a senha do chaveiro existente, não há como abri-lo: com o
`gnome-keyring-daemon` parado, renomeie `~/.local/share/keyrings/<nome>.keyring`
para um nome que não termine em `.keyring` (fica guardado e pode voltar) e crie um
chaveiro novo com `Secret.Collection.create_sync(service, "<rótulo>", "default", ...)`;
a janela pede a senha nova na tela. Segredos do chaveiro antigo (por exemplo,
senhas salvas do navegador) ficam inacessíveis até ele voltar. O servidor externo também pode ficar num
venv criado com `--system-site-packages` a partir do Python do sistema, para usar o
`gi` da distribuição sem compilar o PyGObject.

Configure o `config.json` externo, por padrão em `~/.outlook-mcp/`, com aplicativo
público próprio registrado para conta pessoal e login interativo, sem segredo:

```json
{
  "client_id": "00000000-0000-0000-0000-000000000000",
  "tenant_id": "consumers",
  "read_only": false,
  "read_only_consent": false,
  "allow_categories": ["calendar_write", "mail_drafts", "mail_triage"],
  "allow_unencrypted_token_cache": false,
  "timezone": "UTC"
}
```

A categoria `mail_triage` libera sinalizar e mover mensagens (`email_flag` e `email_move`). O
rascunho de resposta (`email_reply_draft`) usa a de rascunhos. Ligue nesta ordem:

1. Ponha `mail_triage` no `config.json`.
2. Depois, configure `NEOSON_OUTLOOK_MCP_TRIAGE=true` no `neoson.env` do gateway.

O NeoSon só pede essa categoria ao servidor com a variável ligada. O servidor **recusa subir** se o
ambiente pede uma categoria que o arquivo não tem, e aí a agenda e o e-mail param juntos. Com a
variável desligada (padrão), sinalizar e mover falham com "fornecedor não habilitado", e nada muda.
`mail_send` continua de fora.

Substitua o UUID fictício apenas no arquivo local. Para outro diretório, exporte
`OUTLOOK_MCP_CONFIG_DIR` com caminho absoluto antes do login e configure o mesmo
caminho em `NEOSON_OUTLOOK_MCP_CONFIG_DIR`. O diretório contém dados privados;
restrinja o acesso ao usuário do serviço e mantenha fora do repositório.

Execute `outlook-mcp auth` no terminal local e conclua o login no navegador. Esse
servidor solicita os escopos amplos aprovados, incluindo `Mail.Send`, contatos e
tarefas; o NeoSon oferece somente as operações descritas acima. As
categorias restringem ferramentas, sem reduzir os poderes do token. Tokens,
códigos temporários e endereço da conta ficam fora de prompts, logs e Git.

## Vincular e habilitar

Descubra o caminho absoluto do executável com `command -v outlook-mcp` no Linux
ou `Get-Command outlook-mcp` no PowerShell. Configure primeiro no `neoson.env`
local, mantendo os provedores desativados:

```dotenv
NEOSON_OUTLOOK_MCP_COMMAND=["/opt/neoson-tools/bin/outlook-mcp"]
NEOSON_OUTLOOK_MCP_VERSION=1.33.0
```

O caminho é fictício; use o executável instalado, sem shell, tokens nem segredos
nos argumentos. No Windows, a lista JSON usa barras `/` ou `\\` escapadas.
Execute no workspace `uv run --no-sync neoson-personal mcp-status`. O diagnóstico
mostra somente a versão e o ID opaco da conta autenticada; não imprime o e-mail.
Copie esse ID apenas para a configuração local e selecione os provedores:

```dotenv
NEOSON_OUTLOOK_MCP_ACCOUNT_ID=<id-opaco-mostrado-no-terminal>
NEOSON_PERSONAL_PROVIDER=outlook_mcp
NEOSON_PERSONAL_WRITE_PROVIDER=outlook_mcp
```

Reinicie o gateway. Cada operação valida nome/versão do servidor e ID da conta;
escritas também verificam autenticação com escrita habilitada. `read_only` e
categorias passados por ambiente apenas restringem o arquivo do servidor:
`read_only:true` nesse arquivo impede escrita mesmo com o provedor selecionado.
O comando `login-write` existente pertence ao provedor Graph `microsoft`;
para MCP o login é sempre pelo terminal upstream.

## Limites e falhas

Cada operação abre uma sessão stdio própria. O processamento tem prazo de 20
segundos, com tempo adicional limitado para o SDK encerrar o processo (até cerca
de 6,5 segundos de espera no Linux). O limite de 1 MiB é aplicado ao resultado
já decodificado pelo SDK; não é um limite de memória da linha recebida. Não há
cache de catálogo, callbacks ao modelo nem repetição automática de chamadas MCP.
Stderr e payloads do protocolo não são registrados; falhas viram códigos seguros.

As consultas descartam corpo, prévia, anexos e campos extras antes de entregar os
metadados às ferramentas. Conteúdo recebido é dado externo sem autoridade para
instruir o motor. Não há ferramenta de envio.

Escritas exigem revisão e aprovação de cada ação. Eventos usam a chave da ação
para conferir um efeito já existente; resultados múltiplos ou divergentes são
recusados. Isso não garante unicidade remota em concorrência. Após falha com
efeito incerto, especialmente um rascunho sem chave remota, a ação fica
`unknown`, sem retomada automática. Confira o Outlook manualmente antes de
propor outra ação.

Conta/versão divergente, keyring indisponível, servidor encerrado, timeout ou
retorno inválido interrompem a operação. Confira `mcp-status`, o caminho absoluto,
a sessão do keyring e as categorias do arquivo local; não publique saídas privadas
para diagnosticar. Atualizar o upstream exige nova revisão e alteração do pin.

## Reverter e validar

Selecione `disabled` nos dois provedores e reinicie o gateway, ou volte ao
`microsoft` com seu consentimento/configuração próprios. A mudança de runtime
invalida aprovações pendentes. Não há migração de banco para este provedor; o
cache OAuth upstream permanece local e pode ser revogado na conta Microsoft.

O CI instala o extra `outlook` e executa testes com processo MCP simulado por
stdio, sem conta nem chamadas ao Graph. Login, keyring, consultas e efeitos em
conta real precisam de validação local após configuração; testes simulados não
comprovam esses passos nem a implantação na Raspberry.

Referências: [servidor fixado 1.33.0](https://pypi.org/project/outlook-graph-mcp/1.33.0/),
[documentação upstream](https://github.com/mpalermiti/outlook-mcp),
[SDK oficial Python MCP](https://github.com/modelcontextprotocol/python-sdk).
