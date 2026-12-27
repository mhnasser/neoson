# Sandbox da Pi (terminal, Python, arquivos, coding e navegador)

Decisão na [ADR-026](../decisions/ADR-026-Sandbox-na-Pi.md). As ferramentas são estas:

| Ferramenta | O que faz |
|---|---|
| `shell_run` | Terminal livre (bash) |
| `python_run` | Roda Python 3 |
| `file_read` e `file_write` | Lê e grava arquivos de texto |
| `code_check` | Confere uma pasta pelos padrões do projeto: Ruff, formatação, mypy estrito e pytest |
| `browser_read` | Abre uma página no Chromium (com JavaScript) e devolve o texto; captura opcional |
| `browser_fill` | Confere um formulário **sem digitar nem enviar**: captura, destino, extras e impressão |
| `browser_submit` | Envia o formulário; pede o sim do dono e nunca roda em tarefa de fundo |

Tudo roda como o usuário `neoson-sandbox`, numa unidade transitória do systemd por job, com as
seguintes condições:

- **Workspace:** só a pasta da conversa (`/var/lib/neoson-sandbox/ws/<sessão>`) é gravável e
  visível; as das outras conversas somem do job. Ela dura um dia sem uso.
- **Sem segredos:** o job não vê o home do dono, o banco, o `server.env` nem os outros processos.
- **Rede:** a internet pública está liberada (só IPv4). A rede da casa, a própria Pi
  (`localhost`), link-local, multicast e todo o IPv6 ficam bloqueados. O DNS vai a resolvedores
  públicos por um `resolv.conf` próprio, porque o da Pi aponta para o roteador.
- **Tarefas de fundo:** rodam sem rede nenhuma, porque ninguém está olhando.
- **Limites:** 512 MB de memória (1 GB e até 256 tarefas no navegador), até 120 s por job, um
  núcleo, `Nice=15` e disco em prioridade baixa. O job também para uns 15 s antes do prazo da
  execução, para o NeoSon responder com o que ele já mostrou.
- **Voz primeiro:** um job novo espera a fala terminar, e os que estão rodando ficam congelados
  durante um turno de voz. As ferramentas não são oferecidas na voz.
- **Saída:** é conteúdo de fora. Trava as escritas internas na mesma execução e volta cortada se
  for grande. Acima de 16 MB, o wrapper encerra a unidade.

## Instalar (uma vez, com sudo)

Na Pi, no checkout:

```bash
sudo infra/install_sandbox.sh "$USER"
```

O script faz cinco coisas:

1. cria o usuário sem login;
2. cria as pastas e o `/etc/neoson-sandbox/resolv.conf`;
3. instala o wrapper em `/usr/local/bin/neoson-sandbox-run`;
4. instala e liga o `neoson-sandbox.socket` (`/run/neoson-sandbox.sock`, só o grupo primário do
   usuário do gateway abre) e o `neoson-sandbox@.service`, que atende cada conexão como root;
5. monta o harness de coding: o venv `/opt/neoson-sandbox/coding` (Ruff, mypy, pytest e o
   `neoson-core` do checkout) e o `pyproject.toml` com os padrões do projeto.

Rode de novo depois de um deploy que mude o `neoson-core`, para o mypy do harness ver a versão
nova.

O gateway roda com `NoNewPrivileges` e por isso não usa `sudo`: cada conexão manda uma linha JSON
(`op` = `run`, `freeze`, `thaw` ou `clean`) e recebe outra, com o código de saída e o começo de
cada saída. O script apaga a regra de `sudoers` da versão anterior, se existir.

Para o navegador, rode de novo com `--browser`:

```bash
sudo infra/install_sandbox.sh "$USER" --browser
```

Ele instala o Chromium do sistema (`apt`), cria o venv `/opt/neoson-sandbox/venv` com o
Playwright e copia o script fixo para `/usr/local/lib/neoson-sandbox/browser.py`. O Playwright
fala com o Chromium por pipe, então o bloqueio de `localhost` continua valendo.

Depois, ligue no `server.env` e reinicie o gateway:

```dotenv
NEOSON_SANDBOX_ENABLED=true
# Só depois de medir CPU e RAM do navegador na Pi:
NEOSON_SANDBOX_BROWSER_ENABLED=true
```

### Harness de coding

O NeoSon escreve o código e os testes numa pasta do workspace (`file_write`) e chama `code_check`.
Cada gate é um job com o `pyproject.toml` do projeto passado explicitamente (a pasta não troca as
regras) e o veredito sai do código de saída. Roda, sem rede, `ruff check`, `ruff format --check`,
`mypy` estrito e `pytest`. Sem testes, o pytest falha. O resultado volta gate a gate, com as últimas
linhas de cada um.

No construtor de funções, `function_request` aceita `draft_folder`: o rascunho só vai junto do
pedido se passar nos gates, e o agente de código o vê no `show`, marcado como dado. Publicar
continua pelo PR e pelo sim do dono (ADR-007).

### Envio de formulário

1. `browser_fill` confere o formulário sem digitar nada e tira a captura, que vai junto com a
   resposta no WhatsApp, com o destino do envio e o que mais vai junto (pré-preenchidos,
   marcados e ocultos). A impressão cobre a URL, os campos com os valores pedidos, o botão e o
   formulário dele (destino, método e cada controle).
2. `browser_submit` leva a URL, os campos e a impressão, e o cartão de aprovação mostra tudo.
3. Aprovado, o job carrega a página de novo, confere a impressão antes de digitar, digita,
   confere que o destino não mudou e clica. Se a página mudou, nada é digitado nem enviado; se
   ela tentar navegar para outro destino, a navegação é bloqueada.

Sites com proteção contra robôs (Cloudflare, por exemplo) podem bloquear o navegador; o NeoSon
não tenta contornar.

## Conferir

O wrapper recusa pedido fora do contrato. Para testar à mão, como o usuário do gateway (a sessão
precisa ser um UUID):

```bash
python3 -c 'import json, socket, sys
s = socket.socket(socket.AF_UNIX); s.connect("/run/neoson-sandbox.sock")
s.sendall(sys.argv[1].encode() + b"\n"); print(json.loads(s.makefile("rb").readline()))' \
  '{"session":"00000000-0000-4000-8000-000000000000","kind":"shell","command":"id; curl -sI https://example.com | head -1"}'
```

Alguns testes devem falhar, porque é o isolamento funcionando:

- ler o home do dono;
- falar com o gateway em `127.0.0.1:8000`;
- falar com o roteador.

Para o navegador:

```bash
python3 -c 'import json, socket, sys
s = socket.socket(socket.AF_UNIX); s.connect("/run/neoson-sandbox.sock")
s.sendall(sys.argv[1].encode() + b"\n"); print(json.loads(s.makefile("rb").readline()))' \
  '{"session":"00000000-0000-4000-8000-000000000000","kind":"browser","url":"https://example.com","content":"{\"action\":\"read\"}"}'
```

Para limpar os workspaces parados, mande `{"op":"clean"}` pelo mesmo socket.

## Remover

```bash
sudo systemctl disable --now neoson-sandbox.socket
sudo rm /etc/systemd/system/neoson-sandbox.socket /etc/systemd/system/neoson-sandbox@.service \
  /usr/local/bin/neoson-sandbox-run
sudo rm -rf /var/lib/neoson-sandbox /etc/neoson-sandbox /opt/neoson-sandbox \
  /usr/local/lib/neoson-sandbox
sudo userdel neoson-sandbox
```

Depois, apague `NEOSON_SANDBOX_ENABLED` e `NEOSON_SANDBOX_BROWSER_ENABLED` do `server.env`.
