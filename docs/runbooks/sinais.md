# Sinais da agenda e da saúde

O NeoSon avisa sozinho, sem ser perguntado, por regras fixas (sem modelo de linguagem). Os
avisos viram notificações e chegam pelo WhatsApp; o lembrete antes de um compromisso também
pode ser falado pelo robô ([lembretes falados](robot-voice.md#lembretes-falados)). Decisão na
[ADR-023](../decisions/ADR-023-Companion.md) (eventos e notificações).

Roda no gateway junto com o relógio das tarefas (`NEOSON_CLOCK_ENABLED`), a cada
`NEOSON_CLOCK_INTERVAL_SECONDS`.

## Agenda

Liga quando o provedor pessoal está configurado (`NEOSON_PERSONAL_PROVIDER` diferente de
`disabled`). A agenda de hoje é lida a cada 10 min; os lembretes usam a última leitura.

| Aviso | Quando | Urgência |
|---|---|---|
| `📅 Daqui a 15 min: …` | `NEOSON_AGENDA_LEAD_MINUTES` antes de cada compromisso de hoje | alta: sai também no horário de silêncio e pode ir pela voz |
| `📅 … mudou para …` | um compromisso das próximas 24 h mudou de horário | normal |
| `📅 Saiu da agenda: …` | um compromisso das próximas 24 h foi cancelado ou apagado | normal |
| `📅 Conflito na agenda: …` | compromissos de hoje que ainda não acabaram se sobrepõem; um aviso só, com até 5 pares, repetido quando o conjunto muda | normal |

- **Só contam compromissos que o dono organizou ou aceitou** (inclusive como provisório).
  Convites sem resposta, recusados, marcados como "livre" ou de dia inteiro ficam de fora:
  qualquer pessoa pode mandar um convite, e ele cai na agenda sem resposta. Assim, um convite
  de fora não fura o silêncio, não enche os avisos nem põe o texto dele na conversa.
- **Primeira leitura depois de subir:** vira a base, sem avisos de mudança.
- **Mudanças feitas pelo próprio NeoSon** (uma ação de agenda aprovada nos últimos 10 min)
  não geram aviso: a leitura vira a nova base. Uma mudança feita por outra pessoa no mesmo
  intervalo também não é avisada.
- **Outlook fora do ar:** fica a última leitura, e os lembretes dela continuam.
- Títulos podem ter sido escritos por outras pessoas: saem entre « », numa linha só, com até
  80 caracteres, sem as próprias aspas nem caracteres invisíveis (quebras, controles de
  direção do texto). Ao ser entregue, o aviso entra no histórico da conversa como mensagem do
  NeoSon.
- `NEOSON_AGENDA_LEAD_MINUTES=0` desliga os sinais da agenda (padrão 15, até 120).

## Saúde

Verificada a cada 5 min. Os avisos são normais: respeitam o silêncio e o limite diário.

| Aviso | Quando | Repete |
|---|---|---|
| `⚠️ O serviço neoson-… caiu e não voltou sozinho.` | um serviço `neoson-*` do usuário está `failed` no systemd | uma vez por dia, por serviço |
| `⚠️ A fila do worker tem N evento(s) que falharam de vez.` | há eventos em `dead_letter` na outbox | a cada novo evento descartado |
| `⚠️ O backup diário está atrasado: …` | o backup mais novo em `NEOSON_BACKUP_PATH` terminou há mais de 36 h, ou não há nenhum | uma vez por dia |

- O systemd reinicia o serviço que cai; `failed` é o que não voltou. Um serviço parado à mão
  com `systemctl stop` pode ficar `failed` se sair com erro (o robô sai assim); nesse caso o
  aviso também chega.
- O backup conta como terminado quando o `manifest.json` dele existe.
- Tarefa concluída já avisava antes, pelo relógio das tarefas (resultado de cada tarefa de
  trabalho e pausa depois de três falhas).

## Repetição

Cada aviso tem uma chave única na tabela `notifications` (`agenda:lembrete:<id>:<início>`,
`agenda:conflito:…`, `saude:servico:<nome>:<dia>`, …). Depois de um reinício do gateway, nada se
repete; um compromisso remarcado ganha chave nova e novo lembrete.
