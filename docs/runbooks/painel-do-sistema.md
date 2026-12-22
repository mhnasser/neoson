# Painel do sistema

Uma página escura, só de leitura, mostra como está a Raspberry Pi. Ela abre em qualquer
aparelho do Wi-Fi de casa, sem senha:

```
http://<ip-da-pi>:8090
```

O bloco da Pi mostra:

- CPU por núcleo;
- medidores de memória e de disco;
- temperatura da CPU;
- frequência atual e máxima da CPU;
- tempo ligado, processos, threads e carga média;
- um aviso único. `[OK]` quando está tudo certo; senão, a lista de problemas: serviço
  `neoson-*` parado, temperatura a partir de 75 °C, disco a partir de 90% e subtensão ou
  limitação desde o boot (`vcgencmd get_throttled`).

A página se atualiza a cada 5 s e não guarda histórico. Se a Pi não responder, a página
avisa no topo e continua tentando.

Este painel é separado do [painel web](painel.md) do gateway. Aquele mostra conversas e
aprovações, fica só em `127.0.0.1` e pede o token. Este mostra números do hardware e, em
`/jogo`, o jogo pessoal, só para leitura.

Um menu no topo das duas páginas troca entre **Sistema** (`/`) e **Momo's quest** (`/jogo`).
O Painel web continua no gateway, fora deste menu: só abre no PC, com o túnel SSH.

## Página do jogo

`http://<ip-da-pi>:8090/jogo` mostra o jogo pessoal ([ADR-025](../decisions/ADR-025-Jogo-Pessoal.md))
como um menu de RPG retrô, no celular e no computador:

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
  `NEOSON_DASHBOARD_URL` na Pi**, com o mesmo endereço que o celular e o PC usam; sem ela, a página do jogo só abre por `<nome-da-pi>.local`. A página do sistema não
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

- **Pi:** `neoson-dashboard serve` escuta em `0.0.0.0:8090` e lê a própria máquina na hora,
  com a leitura guardada por 2 s. Nada é gravado em disco. Para o jogo, lê o banco do NeoSon
  em modo só leitura.
- **Leituras:** vêm de `/proc` (stat, meminfo, uptime, loadavg), de `statvfs("/")`, do `/sys`
  (zonas térmicas e `cpufreq`) e de `systemctl --user show 'neoson-*.service'`.
  A temperatura usa a zona da CPU (`cpu-thermal`); sem ela, usa a zona mais quente.

## Instalação

1. No arquivo de ambiente privado da Pi, o endereço em que a página do jogo responde
   (também usado pela nota do Obsidian):

   ```bash
   NEOSON_DASHBOARD_URL=http://<ip-da-pi>:8090
   ```

   Com uma URL inválida, o comando recusa iniciar. Use o IP da Pi em vez do nome `.local`,
   que pode falhar quando o mDNS conflita. A página do jogo usa o `NEOSON_DB_PATH`, o `NEOSON_TIMEZONE` e o
   `NEOSON_GAME_INTEREST_PCT` do mesmo ambiente do gateway.

2. Depois de atualizar o checkout, crie a unidade de usuário na Pi:

   ```bash
   python infra/install.py --checkout <checkout> --environment <ambiente> \
     --services dashboard --no-sync
   systemctl --user enable --now neoson-dashboard
   ```

3. Para testar antes de criar o serviço: `uv run --no-sync python -m neoson_worker.dashboard
   serve --host 127.0.0.1` e abra `http://127.0.0.1:8090` e `http://127.0.0.1:8090/jogo`.

## Segurança

- **Leitura sem senha.** A página do sistema e o `GET /api/estado` mostram só números do
  hardware e nomes de serviços `neoson-*`. Do NeoSon, só o jogo aparece, em `/jogo` e
  `GET /api/jogo`; conversas, memória e aprovações não. Não há nenhum botão.
- **Quem está no Wi-Fi vê o jogo.** Qualquer aparelho conectado à rede de casa abre `/jogo`
  e vê saldo, dívida, consumo e missões, sem senha. É um risco aceito pelo dono
  (ADR-025), limitado à leitura: nada do jogo se escreve por este servidor.
- **Nada entra.** O servidor só aceita `GET`; não há rota de envio.
- **Cabeçalhos.** As respostas usam `Content-Security-Policy: default-src 'self'` com
  `frame-ancestors 'none'`, sem script ou estilo inline, além de `nosniff`, `no-referrer`
  e `no-store`. As páginas e arquivos do sistema e do jogo trocam só o `frame-ancestors`,
  para `app://obsidian.md`. Todo dado entra na página como texto (`textContent`).
- **Rede.** Não abra a porta 8090 no roteador: o painel é para a rede de casa. Se um
  firewall for ligado na Pi, libere a 8090 só para a rede local.

## Reversão

`systemctl --user disable --now neoson-dashboard` na Pi. O resto do NeoSon não depende do
painel. Uma `NEOSON_DASHBOARD_KEY` que sobrar no ambiente é ignorada.
