# ADR-025 — Jogo pessoal: missões, moedas e extrato

- **Status:** accepted
- **Data:** 2026-12-12
- **Aceite:** 2026-12-12, pelo dono, incluindo a página de leitura no Wi-Fi.
- **Referências:** [ADR-002](ADR-002-Persistencia.md), [ADR-003](ADR-003-Seguranca-Tools.md),
  [ADR-006](ADR-006-Import-Boundaries.md), [ADR-022](ADR-022-Pi-Core-Compute-Node.md),
  [ADR-023](ADR-023-Companion.md), [ADR-024](ADR-024-Reconhecimento-de-Pessoas.md).

## Contexto

O dono quer acompanhar hábitos como um jogo: missões com metas semanais rendem moedas, e as moedas
compram itens de um catálogo ou viram dinheiro. Ele registra pela conversa e quer ver o andamento
por texto e numa página. Os valores (missões, preços, catálogo) são pessoais e ficam só no banco.

O jogo é dinheiro de brincadeira, mas o saldo precisa ser confiável: uma mensagem reentregue não
pode creditar duas vezes, e nenhum registro some sem rastro.

## Decisão

- **Extrato só cresce.** Todo lançamento é uma linha em SQLite (ADR-002); corrigir é gravar um
  estorno que aponta para o original. O saldo é a soma do extrato.
- **Moeda única.** Missões creditam; itens do catálogo e saques em reais debitam, com a taxa de
  moedas por real configurável. O saque exige saldo.
- **Dívida é saldo negativo.** Os juros semanais, arredondados para cima, são cobrados no
  fechamento e uma única vez por semana, mesmo se o gateway estiver desligado na hora.
- **Ferramentas do jogo** (`game_log`, `game_spend`, `game_correct`, `game_report`, `game_setup`)
  são escrita interna, risco `read`, como memória e tarefas (ADR-003, ADR-023). Ficam fora da voz,
  até existir reconhecimento do dono (ADR-024), não gravam no canal `task` (o `game_report`, só
  leitura, é permitido) e não gravam em respostas que leram conteúdo externo.
- **Lembretes determinísticos**, sem modelo: aprendem o horário típico só com registros
  espontâneos, não com respostas a um lembrete.
- **Página do jogo só de leitura**, servida pelo servidor do painel do sistema, no Wi-Fi. É uma
  exceção à regra "sem dados do NeoSon" daquele servidor, aceita pelo dono. O gateway não muda:
  continua em `127.0.0.1`, com token em todas as rotas. Conversa e página usam a mesma consulta de
  relatório, para os totais coincidirem.
- Adaptadores de ferramentas usam o jogo pela porta `GameStore` do motor, sem importar a memória
  (ADR-006).

## Alternativas consideradas

| Alternativa | Por que não |
|---|---|
| Nota no vault de notas | Sem transação: reentrega duplica crédito, e o saldo não é auditável |
| Painel com DataviewJS | Cálculo de saldo e juros espalhado em scripts, sem teste nem idempotência |
| Rota sem token no gateway | Enfraquece a regra de token em todas as rotas |
| Gateway escutando no Wi-Fi | Expõe a API inteira à rede para servir uma página |
| Editar e apagar lançamentos | Perde o rastro; estorno mantém o histórico |

## Consequências

- O saldo é sempre reconstruível a partir do extrato; estornos aparecem como lançamentos próprios.
- A voz não registra nem consulta o jogo até haver reconhecimento do dono.
- A página no Wi-Fi mostra os dados do jogo a quem estiver na rede local; o risco foi aceito e
  limitado ao modo leitura.
- Mudar missões e catálogo é feito pelo dono na conversa (`game_setup`); nada disso vai para o Git.
- Uma missão pedida como diária é salva com meta de 7 por semana; pode ser concluída no dia
  da criação e só credita uma vez por data. Preço do item e recompensa da missão vêm do dono;
  se faltarem, o assistente pergunta antes de cadastrar. O cadastro de item não registra consumo.
