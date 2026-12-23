-- Ciclo de sono: uma linha por tentativa de cada passo do dia (checkpoint). A reserva
-- conta no orçamento de fundo até o worker gravar o custo real da execução.
CREATE TABLE sleep_steps (
    id                 INTEGER PRIMARY KEY,
    day                TEXT NOT NULL,
    step               TEXT NOT NULL,
    status             TEXT NOT NULL
        CHECK (status IN ('running', 'done', 'failed', 'skipped')),
    run_id             TEXT,
    reserved_cost_usd  REAL NOT NULL CHECK (reserved_cost_usd >= 0),
    output             TEXT,
    error_code         TEXT,
    started_at         TEXT NOT NULL,
    finished_at        TEXT
);
CREATE INDEX sleep_steps_day ON sleep_steps (day, step, id);
CREATE INDEX sleep_steps_started ON sleep_steps (started_at);
