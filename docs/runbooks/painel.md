# Painel web

O gateway serve um painel em `/painel` para ver o que o NeoSon fez e decidir aprovações:

- **Execuções:** lista das mais recentes, com canal, estado, duração e tokens. Ao escolher uma,
  aparecem a fita dos passos (cada passo com a sua duração real) e a tabela do trace: rota,
  memórias recuperadas, chamadas ao modelo, ferramentas, delegação e aprovações pendentes.
- **Visão geral:** últimos 7 dias, com execuções, falhas e custo por dia; latência mediana e dos
  5% piores (execução e voz até o primeiro áudio); falhas por código; uso das ferramentas;
  estados das autorizações; skills e versões; mudanças de configuração.
- **Autorizações:** ações esperando decisão, com os argumentos completos, e os botões Negar e
  Aprovar. Aprovar já executa a ação, como no painel da tela touch.

Os passos e códigos estão descritos em [logs e resiliência](logs-e-resiliencia.md#trace-das-execuções).

## Acesso

O modo padrão continua em loopback. Na instalação doméstica, o gateway pode escutar também na
rede com `NEOSON_GATEWAY_HOST=0.0.0.0` se o firewall permitir a porta 8000 somente para o IP do
notebook e para a própria Pi. Nesse modo, abra diretamente `http://<ip-da-pi>:8000/painel`.

Não use o IP da Pi em `NEOSON_GATEWAY_HOST`: o gateway deixa de escutar em `127.0.0.1` e o
robô, o worker e a ponte do WhatsApp, que usam `http://127.0.0.1:8000`, ficam sem servidor.

O token continua obrigatório para os dados. Use somente uma rede Wi-Fi confiável: HTTP não cifra
o token e essa porta não deve ser encaminhada para a internet.

Se preferir manter o gateway em loopback, abra um túnel e use o navegador local:

```bash
ssh -N -L 8000:127.0.0.1:8000 <usuario>@<host-da-pi>
```

Depois abra `http://localhost:8000/painel` e cole o `NEOSON_API_TOKEN`. O token fica só na aba
(`sessionStorage`) e some ao fechá-la; o botão Sair apaga na hora. O painel só aparece quando o
gateway tem as consultas ligadas (implantação normal).

## Segurança

- Os arquivos do painel não exigem token, mas todos os dados vêm da API com o bearer do dono.
- Respostas do painel trazem `Content-Security-Policy: default-src 'self'` sem scripts ou estilos
  inline, `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer` e `no-store`.
- Todo dado aparece como texto (`textContent`): um e-mail ou página com HTML ou script aparece
  escrito, não executa. Um teste impede `innerHTML` e código inline nos arquivos do painel.
- O modo LAN doméstico deve ser protegido por firewall com allowlist para os clientes autorizados;
  expor a porta na internet não faz parte deste desenho e exigiria TLS e outra forma de autenticação
  no navegador.
