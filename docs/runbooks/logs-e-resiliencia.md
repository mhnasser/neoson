# Logs e resiliência do modelo

## Logs

Gateway e worker usam a mesma configuração de logs.

```dotenv
NEOSON_LOG_LEVEL=INFO
# text (padrão, como antes) ou json (um objeto por linha)
NEOSON_LOG_FORMAT=json
# Opcional: também grava em arquivo, com rotação por tamanho
NEOSON_LOG_FILE=./data/logs/neoson.log
NEOSON_LOG_MAX_BYTES=5000000
NEOSON_LOG_BACKUPS=5
```

No formato `json`, cada linha traz `time` (UTC), `level`, `logger`, `process`
(`gateway` ou `worker`), `message` e, quando houver, `run_id`, `error` (tipo
da exceção) e `traceback`. Exemplo para filtrar uma execução:

```bash
grep '"run_id": "<id>"' data/logs/neoson.log
```

Os módulos registram IDs, estados e contagens, nunca conversas, transcrições ou
argumentos de ferramentas. Como segunda barreira, os dois formatos mascaram padrões
conhecidos de segredo (chaves `sk-`, `Bearer`, token de bot, `token=`/`senha=` em URLs).
As bibliotecas HTTP, o SDK da OpenAI e o driver Neo4j ficam em WARNING, porque registram
URLs. O arquivo de log é local e privado: não envie para tickets ou chats sem revisar.
Com mais de um processo, use um arquivo por processo (rotação simultânea no mesmo
arquivo não é segura).

## Circuit breaker do modelo

```dotenv
# Falhas temporárias seguidas que abrem o circuito (0 desliga)
NEOSON_LLM_CIRCUIT_FAILURES=5
NEOSON_LLM_CIRCUIT_RESET_SECONDS=30
```

Depois dessa quantidade de falhas temporárias seguidas do modelo (indisponibilidade,
limite de taxa, timeout), o circuito abre. Os pedidos seguintes falham na hora, sem
chamar o fornecedor e sem custo, com a resposta de "não consegui falar com o modelo
agora". Passado o tempo de espera, um único pedido de teste vai ao fornecedor: se der
certo, o circuito fecha; se falhar, reabre. Erros definitivos, como um pedido inválido,
não contam e zeram a sequência. O log registra a abertura (WARNING) e o fechamento
(INFO).

O circuito vale para o motor de conversas (gateway e bot), inclusive as análises
delegadas. Curadoria, extração do grafo e avaliação usam limites próprios de tentativa
e não passam por ele.

## Trace das execuções

Cada execução grava, na mesma transação da run, um passo por linha em `run_spans`:

| Tipo | O que registra |
|---|---|
| `route` | Política e decisão do roteador (intenção, complexidade, modo, perfil, confiança, código da razão) |
| `recall` | IDs dos fatos da memória curada que entraram no prompt |
| `model_call` | Modelo, tokens e duração; em falha, `timeout`, `cancelled` ou `error` (`retryable`/`failed`) |
| `tool_call` | Ferramenta e estado (`ok`, `error`, `denied`, `rejected`, `timeout`); no `memory_search`, contagem de conversas e IDs de fatos e documentos |
| `delegation` | Análise delegada, tokens e código da falha |
| `approval` | Ferramenta que ficou esperando aprovação |

Nunca entram argumentos, trechos, textos da conversa ou mensagens de erro do fornecedor. Uma
execução que falha grava em `runs.error_code` só o código (`deadline`, `tokens`, `max_steps`,
`llm_error`, `skill_integrity`, `too_many_actions`, `delegation`, `no_catalog`, `cancelled`). O
detalhe do erro do fornecedor continua apenas no log. Uma execução interrompida guarda no
histórico só o pedido e a resposta, mas as chamadas de ferramenta ficam no trace.

Na voz, `speech_usage_records` guarda também os tempos do turno, em ms desde o início:
`stt_ms`, `first_text_ms`, `first_audio_ms`, `answer_ms` e `total_ms`. São os mesmos tempos
da linha `Voz tempos` do log.

Na subida, o gateway compara o `runtime_hash` com o último registro de `config_changes`. Se
mudou, grava a data, o hash e o nome das partes alteradas (por exemplo `binding`, `prices`,
`steps`), sem os valores.

```sql
-- Passos da última execução
SELECT seq, kind, name, status, duration_ms, tokens, error_code, detail
FROM run_spans WHERE run_id = (SELECT id FROM runs ORDER BY started_at DESC LIMIT 1)
ORDER BY seq;
```
