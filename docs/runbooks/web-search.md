# Busca na web (`web_search`)

Com a chave da Brave Search API, o modelo pode buscar na web e receber título, link e
trecho de cada resultado. O fornecedor foi escolhido pelo dono em 2026-12-23
([emenda do ADR-018](../decisions/ADR-018-Web-Fetch.md#emenda-2026-12-23-busca-na-brave)).

## Ligar

1. Crie a conta e a chave no painel da Brave Search API
   (<https://api-dashboard.search.brave.com/>). O plano e o limite mensal ficam lá.
2. Ponha a chave no ambiente do servidor:

   ```dotenv
   NEOSON_BRAVE_API_KEY=<sua chave>
   ```

3. Reinicie o gateway. Sem a chave, a ferramenta não é registrada.

## O que ela faz

- `GET https://api.search.brave.com/res/v1/web/search` com `country=BR`,
  `search_lang=pt-br` e `text_decorations=false`, até 10 resultados e filtro de data
  opcional (`pd`, `pw`, `pm`, `py`).
- Devolve só links `https://`, com título, idade e trecho limpos e cortados. A
  resposta da ferramenta lista as fontes em `sources`, que ficam no trace da execução.
- O resultado é conteúdo de terceiros, como `web_fetch` e e-mails: na mesma execução
  não grava memória, perfil, tarefas nem jogo, e depois pede o seu "sim" para isso.
- Limite do plano (HTTP 429) vira uma mensagem curta. Outras falhas viram erro da
  ferramenta, sem a chave nem o corpo da resposta.

A consulta vai para a Brave, que é um endereço fixo, então não precisa de aprovação. A
`web_fetch` continua pedindo aprovação para abrir páginas fora dos domínios liberados.

## Pesquisa em segundo plano

Peça uma tarefa, por exemplo: "toda segunda às 9h, pesquise novidades sobre energia
solar residencial e me mande um resumo com os links". A tarefa roda no relógio de
tarefas, com a busca, e o resultado chega pelo WhatsApp, com as fontes citadas.

- Tarefas de fundo não criam aprovações: lá, a `web_fetch` só abre domínios da lista,
  e o resto da pesquisa fica nos trechos da busca.
- O custo do modelo entra no orçamento de fundo (`NEOSON_BACKGROUND_MONTHLY_USD`). As
  buscas contam no plano da Brave, não nesse orçamento.

## Desligar

Apague `NEOSON_BRAVE_API_KEY` e reinicie o gateway.
