# Painel do sistema

Uma página escura, só de leitura, mostra como estão a Raspberry Pi e o notebook. Ela abre
em qualquer aparelho do Wi-Fi de casa, sem senha:

```
http://<ip-da-pi>:8090
```

Cada máquina tem o seu bloco, com:

- CPU por núcleo;
- medidores de memória e de disco;
- temperatura da CPU;
- bateria, numa máquina que tenha (carga e se está na tomada); sem bateria, a frequência
  atual e a máxima da CPU. Por isso o notebook mostra a bateria e a Pi, a frequência;
- tempo ligado, processos, threads e carga média;
- um aviso único. `[OK]` quando está tudo certo; senão, a lista de problemas: serviço
  `neoson-*` parado, temperatura alta (75 °C na Pi, 85 °C no notebook), disco a partir de
  90% e, só na Pi, subtensão ou limitação desde o boot (`vcgencmd get_throttled`).

A página se atualiza a cada 5 s e não guarda histórico. Se o notebook ficar mais de 30 s
sem enviar, o bloco dele mostra "sem sinal há X". Se a própria Pi não responder, a página
avisa no topo e continua tentando.

Este painel é separado do [painel web](painel.md) do gateway. Aquele mostra conversas e
aprovações, fica só em `127.0.0.1` e pede o token. Este mostra números do hardware e, em
`/jogo`, o jogo pessoal, só para leitura.

Um menu no topo das duas páginas troca entre **Sistema** (`/`), **Jogo** (`/jogo`) e
**Painel web** (`http://127.0.0.1:8000/painel`). O Painel web continua no gateway: só abre no
notebook, com o túnel SSH, e o menu avisa isso.

## Página do jogo

`http://<ip-da-pi>:8090/jogo` mostra o jogo pessoal ([ADR-025](../decisions/ADR-025-Jogo-Pessoal.md))
como um menu de RPG retrô, no celular e no notebook:

- **Status:** saldo, dívida, juros previstos para o domingo e quanto a semana já rendeu, de
  quanto é possível;
- **Missões da semana:** progresso de cada missão, principais e secundárias;
- **Histórico:** ganhos, gastos e juros por dia, semana ou mês;
- **Crescimento:** quanto da meta de cada missão foi cumprido, semana a semana;
- **Extrato:** cada lançamento, com os estornados riscados (até 200 por consulta);
- **Filtros:** período, missão, tipo de lançamento e agrupamento.

Sem filtro, a página mostra a semana atual até hoje e se atualiza a cada 60 s. No teclado,
as setas trocam de janela.

- **Mesmos números da conversa.** A página usa o mesmo relatório do `game_report` no
  WhatsApp. O saldo é sempre o do extrato inteiro; com um período curto, o extrato filtrado
  mostra só uma parte dele.
- **Leitura direta do banco.** A cada `GET /api/jogo`, o `neoson-dashboard serve` abre o
  `NEOSON_DB_PATH` em modo só leitura e fecha ao fim. Sem o banco ou sem as tabelas do jogo,
  a página mostra "Jogo indisponível." (HTTP 503). Filtro inválido volta como HTTP 400, com a
  mensagem.
- **Nada se escreve pela página.** Registrar, gastar e corrigir continuam só pela conversa.
  A página não tem botões e `/api/jogo` só aceita `GET`.
- **Só no endereço da Pi.** As rotas do jogo (`/jogo`, os arquivos dela e `/api/jogo`) só
  respondem quando o navegador chama a Pi pelo próprio nome: o host do
  `NEOSON_DASHBOARD_URL`, o nome da máquina (com e sem `.local`), `localhost`, `127.0.0.1` e
  `::1`. Qualquer outro nome recebe HTTP 421 ("Host não permitido."), sem dados. O motivo é
  o DNS rebinding: um site de fora, aberto por uma visita no Wi-Fi, poderia apontar o próprio
  domínio para o IP da Pi e ler o jogo como se fosse dele. Por isso, **defina
  `NEOSON_DASHBOARD_URL` também na Pi**, com o mesmo endereço que o celular e o notebook
  usam; sem ela, a página do jogo só abre por `<nome-da-pi>.local`. A página do sistema não
  tem essa trava: mostra só números do hardware.
- **Obsidian.** As páginas (sistema e jogo) aceitam iframe, e só do Obsidian
  (`frame-ancestors app://obsidian.md`); os dados do sistema (`/api/estado`) continuam
  recusando. Aberto por um nome que a trava recusa, `/jogo` responde 421 com um texto
  curto em português. A nota do
  jogo no vault usa `NEOSON_DASHBOARD_URL` como endereço, por isso a variável também vai no
  ambiente da Pi (veja a instalação).
- **Fonte.** Press Start 2P, licença SIL Open Font License 1.1 (`OFL.txt` ao lado da fonte),
  servida pelo próprio painel, sem nada de fora.

## Como funciona

- **Pi:** `neoson-dashboard serve` escuta em `0.0.0.0:8090`. Lê a própria máquina na hora,
  com a leitura guardada por 2 s, e guarda na memória o último envio do notebook. Nada é
  gravado em disco. Para o jogo, lê o banco do NeoSon em modo só leitura.
- **Notebook:** `neoson-dashboard send` lê os números a cada 5 s e faz um `POST
  /api/notebook` para a Pi com a chave no cabeçalho `X-Dashboard-Key`. O notebook não
  abre porta nenhuma.
- **Leituras:** vêm de `/proc` (stat, meminfo, uptime, loadavg), de `statvfs("/")`, do `/sys`
  (zonas térmicas, `cpufreq` e `power_supply`) e de `systemctl --user show 'neoson-*.service'`.
  A bateria ignora as de `scope=Device` (mouse, fone).
  A temperatura usa a zona da CPU (`cpu-thermal` na Pi, `x86_pkg_temp` no notebook); sem
  ela, usa a zona mais quente.

## Instalação

1. Gere uma chave e coloque a mesma nos arquivos de ambiente privados das duas máquinas:

   ```bash
   python -c "import secrets; print(secrets.token_urlsafe(32))"
   ```

   ```bash
   NEOSON_DASHBOARD_KEY=<chave gerada>
   # No notebook (envio dos números) e na Pi (endereço em que a página do jogo
   # responde, também usado pela nota do Obsidian):
   NEOSON_DASHBOARD_URL=http://<ip-da-pi>:8090
   ```

   Sem a chave (ou com menos de 16 caracteres), os dois comandos recusam iniciar; com uma
   URL inválida também. Use o IP da Pi em vez do nome `.local`, que pode falhar quando o
   mDNS conflita. A página do jogo usa o `NEOSON_DB_PATH`, o `NEOSON_TIMEZONE` e o
   `NEOSON_GAME_INTEREST_PCT` do mesmo ambiente do gateway.

2. Depois de atualizar o checkout, crie as unidades de usuário. Na Pi:

   ```bash
   python infra/install.py --checkout <checkout> --environment <ambiente> \
     --services dashboard --no-sync
   systemctl --user enable --now neoson-dashboard
   ```

   No notebook, o mesmo comando com `--services dashboard-send` e
   `systemctl --user enable --now neoson-dashboard-send`.

3. Para testar antes de criar o serviço: `uv run --no-sync python -m neoson_worker.dashboard
   serve --host 127.0.0.1` e abra `http://127.0.0.1:8090` e `http://127.0.0.1:8090/jogo`.

## Segurança

- **Leitura sem senha.** A página do sistema e o `GET /api/estado` mostram só números do
  hardware e nomes de serviços `neoson-*`. Do NeoSon, só o jogo aparece, em `/jogo` e
  `GET /api/jogo`; conversas, memória e aprovações não. Não há nenhum botão.
- **Quem está no Wi-Fi vê o jogo.** Qualquer aparelho conectado à rede de casa abre `/jogo`
  e vê saldo, dívida, consumo e missões, sem senha. É um risco aceito pelo dono
  (ADR-025), limitado à leitura: nada do jogo se escreve por este servidor.
- **Envio do notebook.** O `POST` exige a chave, comparada em tempo constante, e aceita
  no máximo 16 KB de JSON validado. O que fugir disso é recusado (401, 413 ou 422) sem
  mudar o que a página mostra.
- **Risco aceito.** A chave trafega em HTTP dentro da rede de casa. Quem já está no Wi-Fi
  e capturar o tráfego consegue enviar números falsos do notebook; o efeito é só número
  errado na página.
- **Cabeçalhos.** As respostas usam `Content-Security-Policy: default-src 'self'` com
  `frame-ancestors 'none'`, sem script ou estilo inline, além de `nosniff`, `no-referrer`
  e `no-store`. As páginas e arquivos do sistema e do jogo trocam só o `frame-ancestors`,
  para `app://obsidian.md`. Todo dado entra na página como texto (`textContent`).
- **Rede.** Não abra a porta 8090 no roteador: o painel é para a rede de casa. Se um
  firewall for ligado na Pi, libere a 8090 só para a rede local.

## Reversão

`systemctl --user disable --now neoson-dashboard` na Pi e
`systemctl --user disable --now neoson-dashboard-send` no notebook. O resto do NeoSon não
depende do painel.
