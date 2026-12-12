-- Tarefas e lembretes persistentes (ADR-023). `session_id` é a sessão própria da tarefa
-- (canal `task`); claim, lease e tentativas servem ao relógio que executa as vencidas.

CREATE TABLE tasks (
    id                 INTEGER PRIMARY KEY,
    kind               TEXT NOT NULL CHECK (kind IN ('reminder', 'agent')),
    title              TEXT NOT NULL,
    rule               TEXT NOT NULL,
    next_run_at        TEXT,
    status             TEXT NOT NULL DEFAULT 'active'
                       CHECK (status IN ('active', 'paused', 'done', 'cancelled')),
    priority           TEXT NOT NULL DEFAULT 'normal'
                       CHECK (priority IN ('low', 'normal', 'high')),
    due_at             TEXT,
    expected_result    TEXT,
    session_id         TEXT REFERENCES sessions (id),
    source_session_id  TEXT,
    source_run_id      TEXT,
    claim_id           TEXT,
    lease_until        TEXT,
    attempts           INTEGER NOT NULL DEFAULT 0,
    last_error         TEXT,
    created_at         TEXT NOT NULL,
    updated_at         TEXT NOT NULL,
    CHECK (status != 'active' OR next_run_at IS NOT NULL)
);
CREATE INDEX tasks_due ON tasks (status, next_run_at);
