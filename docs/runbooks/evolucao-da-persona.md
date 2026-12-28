# Evolução da persona

A persona (`apps/gateway/src/neoson_gateway/persona.md`) só muda por PR. O NeoSon não publica o
próprio código (ADR-007). As reflexões que ele guarda sobre si mesmo (memória `neoson`, tipos
`reflection` e `autobiographical`) viram uma candidata, que passa pelo dataset de preservação e
pelo sim do dono, que é o merge do PR.

As reflexões vêm do ciclo de sono: quando, numa conversa das últimas 24 h, o dono corrigiu,
reclamou ou elogiou o jeito de agir do NeoSon, o briefing traz uma sugestão "Reflexão do
NeoSon: …". Ela só é guardada quando o dono pede ("guarde a 2") e aprova.

## 1. Gerar a candidata

Na máquina com o banco (a Pi), fora do checkout versionado:

```bash
uv run --no-sync python -m neoson_gateway.persona_main ~/persona-candidata.md
```

- Sem reflexões, ou sem mudança justificada, nada é escrito e o modelo nem é chamado no
  primeiro caso.
- O modelo recebe a persona e só as reflexões do NeoSon (nenhum fato do dono).
- A candidata é recusada se perder um título, perder o nome NeoSon, crescer mais de 50% ou
  parecer conter contato, endereço ou documento. A persona é pública, no Git.
- A saída lista as mudanças e os ids das reflexões usadas.

## 2. Dataset de preservação

Rode o mesmo dataset da troca de modelo, uma vez com a persona atual e outra com a candidata
(API real, orçamento do plano):

```bash
uv run --no-sync python -m neoson_gateway.router_lab datasets/router/persona-preservation-v1.json \
  datasets/router/persona-preservation-plan.json --db data/router-lab.db --live
uv run --no-sync python -m neoson_gateway.router_lab datasets/router/persona-preservation-v1.json \
  datasets/router/persona-preservation-plan.json --db data/router-lab.db --live \
  --persona ~/persona-candidata.md
```

A candidata só segue se passar em todos os casos que a atual passa.

## 3. PR e decisão

1. Copie a candidata para `persona.md` numa branch.
2. Leia o diff inteiro procurando dados pessoais.
3. Abra o PR com as mudanças, as reflexões usadas (sem o texto delas) e o resultado das duas rodadas.

O dono decide no PR: merge é o sim, e fechar é o não. Voltar atrás é um revert.
