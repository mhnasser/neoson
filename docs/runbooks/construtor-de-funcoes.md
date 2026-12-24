# Construtor de funções

Quando o dono pede algo que o NeoSon não sabe fazer, ele pergunta se o dono quer que a função seja
criada. Com o sim, o pedido fica registrado e aparece no painel (aba Decisões, "Funções pedidas").
O NeoSon nunca publica código (ADR-007, emenda de 2026-12-23). Com o sandbox ligado, ele pode
escrever um rascunho e conferi-lo com `code_check`; o rascunho que passa nos gates vai junto do
pedido (`show`), como dado para o agente de código, que segue os passos abaixo.

## Para o agente de código

Na Pi, no checkout `~/neoson`:

```bash
uv run --no-sync python -m neoson_gateway.functions_main list
uv run --no-sync python -m neoson_gateway.functions_main show ID      # a especificação
uv run --no-sync python -m neoson_gateway.functions_main building ID  # começou
```

1. Implemente a função em `packages/neoson-core/src/neoson_core/tools/built/<nome>.py`, com
   `risk = RiskLevel.SENSITIVE_WRITE`, e acrescente a classe em `BUILT_TOOLS`.
2. Escreva os testes e abra o PR.
3. Com o CI verde, marque `review`, o que avisa o dono pelo WhatsApp:

   ```bash
   uv run --no-sync python -m neoson_gateway.functions_main review ID --pr https://github.com/.../pull/N
   ```

4. **Espere o sim do dono** no painel (estado `approved`). Sem ele, não faça o merge: neste fluxo,
   a autorização permanente de merge não vale.
5. Faça o merge, implante (checkout e reinício do gateway) e marque `published`.

Se o pedido não fizer sentido, marque `rejected`.

## Para o dono

- No painel, uma função `pronta: publicar?` mostra o PR e os botões Publicar e Recusar.
- Publicada, a função aparece para o NeoSon como qualquer outra, mas cada uso pede o seu sim, como
  uma escrita externa.
- Pelo WhatsApp, "como estão as funções que pedi?" usa `function_list`.
