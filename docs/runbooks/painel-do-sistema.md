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
aprovações, fica só em `127.0.0.1` e pede o token. Este mostra apenas números do hardware.

## Como funciona

- **Pi:** `neoson-dashboard serve` escuta em `0.0.0.0:8090`. Lê a própria máquina na hora,
  com a leitura guardada por 2 s, e guarda na memória o último envio do notebook. Nada é
  gravado em disco.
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
   # Só no notebook:
   NEOSON_DASHBOARD_URL=http://<ip-da-pi>:8090
   ```

   Sem a chave (ou com menos de 16 caracteres), os dois comandos recusam iniciar. Use o
   IP da Pi em vez do nome `.local`, que pode falhar quando o mDNS conflita.

2. Depois de atualizar o checkout, crie as unidades de usuário. Na Pi:

   ```bash
   python infra/install.py --checkout <checkout> --environment <ambiente> \
     --services dashboard --no-sync
   systemctl --user enable --now neoson-dashboard
   ```

   No notebook, o mesmo comando com `--services dashboard-send` e
   `systemctl --user enable --now neoson-dashboard-send`.

3. Para testar antes de criar o serviço: `uv run --no-sync python -m neoson_worker.dashboard
   serve --host 127.0.0.1` e abra `http://127.0.0.1:8090`.

## Segurança

- **Leitura sem senha.** A página e o `GET /api/estado` mostram só números do hardware e
  nomes de serviços `neoson-*`. Não há dados do NeoSon (conversas, memória, aprovações)
  nem nenhum botão.
- **Envio do notebook.** O `POST` exige a chave, comparada em tempo constante, e aceita
  no máximo 16 KB de JSON validado. O que fugir disso é recusado (401, 413 ou 422) sem
  mudar o que a página mostra.
- **Risco aceito.** A chave trafega em HTTP dentro da rede de casa. Quem já está no Wi-Fi
  e capturar o tráfego consegue enviar números falsos do notebook; o efeito é só número
  errado na página.
- **Cabeçalhos.** As respostas usam `Content-Security-Policy: default-src 'self'` com
  `frame-ancestors 'none'`, sem script ou estilo inline, além de `nosniff`, `no-referrer`
  e `no-store`. Todo dado entra na página como texto (`textContent`).
- **Rede.** Não abra a porta 8090 no roteador: o painel é para a rede de casa. Se um
  firewall for ligado na Pi, libere a 8090 só para a rede local.

## Reversão

`systemctl --user disable --now neoson-dashboard` na Pi e
`systemctl --user disable --now neoson-dashboard-send` no notebook. O resto do NeoSon não
depende do painel.
