-- foreign_keys: off
-- Trace ganha o passo `verify`: a conferência do resultado das tarefas de fundo com o
-- resultado esperado. A tabela é reconstruída só para ampliar o CHECK do tipo.
CREATE TABLE run_spans_new (
    run_id       TEXT NOT NULL REFERENCES runs (id),
    seq          INTEGER NOT NULL CHECK (seq >= 0),
    kind         TEXT NOT NULL CHECK (
        kind IN (
            'route', 'recall', 'model_call', 'tool_call', 'delegation', 'approval',
            'verify'
        )
    ),
    name         TEXT NOT NULL,
    status       TEXT NOT NULL,
    started_at   TEXT NOT NULL,
    duration_ms  INTEGER NOT NULL CHECK (duration_ms >= 0),
    tokens       INTEGER CHECK (tokens >= 0),
    error_code   TEXT,
    detail       TEXT,
    PRIMARY KEY (run_id, seq)
);
INSERT INTO run_spans_new (run_id, seq, kind, name, status, started_at, duration_ms,
    tokens, error_code, detail)
SELECT run_id, seq, kind, name, status, started_at, duration_ms, tokens, error_code,
    detail FROM run_spans;
DROP TABLE run_spans;
ALTER TABLE run_spans_new RENAME TO run_spans;
