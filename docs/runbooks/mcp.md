# Servidores MCP por configuração

Além do [Outlook](outlook-mcp.md), o NeoSon pode usar outros servidores MCP locais (stdio)
sem código novo: basta declará-los num arquivo JSON. Só as ferramentas declaradas chegam ao
modelo, com a descrição e o esquema escritos pelo dono; o catálogo que o servidor anuncia
nunca é lido. Decisão na emenda de 2026-12-22 da [ADR-020](../decisions/ADR-020-Outlook-MCP.md).

## Ligar

1. Instale o servidor MCP na máquina do gateway e anote o caminho absoluto do executável.
2. Escreva o arquivo de servidores (formato abaixo), fora do Git e sem segredos.
3. No ambiente privado do gateway, aponte para ele e, se o servidor precisar, acrescente as
   variáveis que ele usa:

   ```bash
   NEOSON_MCP_SERVERS_FILE=/home/<usuario>/.config/neoson/mcp-servers.json
   NOTAS_TOKEN=<token do servidor de notas>
   ```

4. O gateway precisa do extra opcional `outlook` (`uv sync --extra outlook`), o mesmo do
   Outlook. Reinicie o gateway. Um arquivo inválido impede a subida, com o motivo.

Mudar o arquivo muda o `runtime_hash`: até uma nova política de roteamento ser aprovada, as
sessões novas usam `fallback:runtime_changed`, com o mesmo modelo. Ações à espera de aprovação
criadas antes da mudança deixam de ser retomáveis (o contexto delas mudou) e não têm efeito.

## Formato

```json
[
  {
    "name": "notas",
    "command": ["/opt/notas-mcp/bin/notas-mcp", "--stdio"],
    "server_name": "notas-mcp",
    "server_version": "1.0.0",
    "env": ["NOTAS_TOKEN"],
    "timeout_seconds": 20,
    "tools": [
      {
        "name": "search",
        "description": "Busca nas notas do dono e devolve título e trecho.",
        "risk": "read",
        "parameters": {
          "type": "object",
          "properties": {"query": {"type": "string", "maxLength": 200}},
          "required": ["query"],
          "additionalProperties": false
        }
      },
      {
        "name": "add_note",
        "description": "Cria uma nota com o texto pedido pelo dono.",
        "risk": "sensitive_write",
        "parameters": {
          "type": "object",
          "properties": {"text": {"type": "string", "maxLength": 2000}},
          "required": ["text"],
          "additionalProperties": false
        }
      }
    ]
  }
]
```

| Campo | Regra |
|---|---|
| `name` | Minúsculas e dígitos, até 20; vira o prefixo `mcp_<name>_` das ferramentas |
| `command` | Executável com caminho absoluto e argumentos |
| `server_name`, `server_version` | Precisam ser iguais aos que o servidor informa ao conectar; outra versão é recusada sem chamar nada |
| `env` | Nomes das variáveis passadas ao servidor, lidas do ambiente do gateway. `NEOSON_*` e `OPENAI_API_KEY` são recusadas |
| `timeout_seconds` | Prazo de cada chamada (padrão 20 s, até 120 s) |
| `tools[].name` | Nome da ferramenta no servidor (letras, dígitos, `_` e `-`, até 39) |
| `tools[].description` | O que o modelo lê; escreva para o modelo saber quando usar |
| `tools[].risk` | `read` executa direto; `sensitive_write` pede aprovação de cada chamada |
| `tools[].parameters` | JSON Schema dos argumentos (objeto). Sem ele, a ferramenta não recebe argumentos |

O modelo vê `mcp_notas_search` e `mcp_notas_add_note`. Uma ferramenta que o servidor tenha e
o arquivo não declare não aparece nem pode ser chamada.

## Segurança

- **Argumentos conferidos antes de sair:** cada chamada é validada contra o esquema do dono
  (e limitada a 16 KB). Fora do esquema, o modelo recebe o erro e o servidor não é chamado.
- **Escrita com aprovação:** `sensitive_write` passa pela mesma aprovação concreta das outras
  ferramentas (prévia com ferramenta e argumentos, uso único). Tarefas de fundo, sem dono
  presente, nunca criam ação aprovável.
- **Resposta é conteúdo externo:** depois de uma ferramenta MCP, a mesma execução não grava
  memória, perfil, tarefas nem jogo, como acontece com e-mail e páginas web. Nos turnos
  seguintes, enquanto a resposta estiver no histórico, memória, perfil e tarefas pedem o sim do
  dono. A resposta vai ao modelo cortada em 8.000 caracteres; acima de 1 MB é recusada.
- **Ambiente mínimo:** o servidor recebe só as variáveis listadas em `env`, as básicas que o
  SDK do MCP sempre repassa (`HOME`, `PATH`, `USER`, `SHELL`, `TERM`, `LOGNAME`) e as da sessão
  do usuário (`XDG_RUNTIME_DIR`, `XDG_CONFIG_HOME`, `DBUS_SESSION_BUS_ADDRESS`). Os segredos do
  NeoSon nunca vão para ele.
- **Um processo por chamada:** cada chamada abre o servidor, confere nome e versão, chama e
  fecha. A saída de erro do servidor é descartada.

Não instale na Pi servidores que você não confia: o processo roda com o usuário do NeoSon.

## Limites

- Só servidores locais por stdio; MCP remoto (HTTP) não é aceito.
- Skills ainda não podem declarar ferramentas MCP em `allowed_tools`.
- O Outlook continua no adaptador próprio, com tipos e prévias específicas
  ([outlook-mcp](outlook-mcp.md)); ele não entra neste arquivo.

## Desligar

Remova `NEOSON_MCP_SERVERS_FILE` do ambiente e reinicie o gateway.
