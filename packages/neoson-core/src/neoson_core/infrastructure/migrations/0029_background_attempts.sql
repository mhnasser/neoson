-- Reserva de pior caso de cada execução de fundo (ADR-023). Enquanto o worker não grava o
-- uso real da execução, a reserva conta inteira no orçamento do mês.

CREATE TABLE background_attempts (
    claim_id           TEXT PRIMARY KEY,
    task_id            INTEGER NOT NULL REFERENCES tasks (id),
    run_id             TEXT,
    started_at         TEXT NOT NULL,
    reserved_cost_usd  REAL NOT NULL
);
CREATE INDEX background_attempts_started ON background_attempts (started_at);
