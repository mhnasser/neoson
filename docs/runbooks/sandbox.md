# Sandbox da Pi (terminal, Python e arquivos)

Decisão na [ADR-026](../decisions/ADR-026-Sandbox-na-Pi.md). As ferramentas são estas:

| Ferramenta | O que faz |
|---|---|
| `shell_run` | Terminal livre (bash) |
| `python_run` | Roda Python 3 |
| `file_read` e `file_write` | Lê e grava arquivos de texto |

Tudo roda como o usuário `neoson-sandbox`, numa unidade transitória do systemd por job, com as
seguintes condições:

- **Workspace:** só a pasta da conversa (`/var/lib/neoson-sandbox/ws/<sessão>`) é gravável. Ela
  dura um dia sem uso.
- **Sem segredos:** o job não vê o home do dono, o banco, o `server.env` nem os outros processos.
- **Rede:** a internet pública está liberada (só IPv4). A rede da casa, a própria Pi
  (`localhost`), link-local, multicast e todo o IPv6 ficam bloqueados. O DNS vai a resolvedores
  públicos por um `resolv.conf` próprio, porque o da Pi aponta para o roteador.
- **Tarefas de fundo:** rodam sem rede nenhuma, porque ninguém está olhando.
- **Limites:** 512 MB de memória, até 120 s por job, um núcleo, `Nice=15` e disco em prioridade
  baixa.
- **Voz primeiro:** um job novo espera a fala terminar, e os que estão rodando ficam congelados
  durante um turno de voz. As ferramentas não são oferecidas na voz.
- **Saída:** é conteúdo de fora. Trava as escritas internas na mesma execução e volta cortada se
  for grande. Acima de 16 MB, o wrapper encerra a unidade.

## Instalar (uma vez, com sudo)

Na Pi, no checkout:

```bash
sudo infra/install_sandbox.sh "$USER"
```

O script faz quatro coisas:

1. cria o usuário sem login;
2. cria as pastas e o `/etc/neoson-sandbox/resolv.conf`;
3. instala o wrapper em `/usr/local/bin/neoson-sandbox-run`;
4. grava a regra do `sudoers`, conferida com `visudo -c`.

A regra só libera esse wrapper com os subcomandos `run`, `freeze`, `thaw` e `clean`.

Depois, ligue no `server.env` e reinicie o gateway:

```dotenv
NEOSON_SANDBOX_ENABLED=true
```

## Conferir

O wrapper recusa pedido fora do contrato. Para testar à mão, a sessão precisa ser um UUID:

```bash
echo '{"session":"00000000-0000-4000-8000-000000000000","kind":"shell","command":"id; curl -sI https://example.com | head -1"}' \
  | sudo -n /usr/local/bin/neoson-sandbox-run run
```

Alguns testes devem falhar, porque é o isolamento funcionando:

- ler o home do dono;
- falar com o gateway em `127.0.0.1:8000`;
- falar com o roteador.

Para limpar os workspaces parados, rode `sudo -n /usr/local/bin/neoson-sandbox-run clean`.

## Remover

```bash
sudo rm /etc/sudoers.d/neoson-sandbox /usr/local/bin/neoson-sandbox-run
sudo rm -rf /var/lib/neoson-sandbox /etc/neoson-sandbox
sudo userdel neoson-sandbox
```

Depois, apague `NEOSON_SANDBOX_ENABLED` do `server.env`.
