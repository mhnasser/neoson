-- Objetivos de curto, médio e longo prazo, com tarefas ligadas e dependências entre
-- tarefas: uma tarefa com `depends_on` só roda depois que a outra estiver concluída.
CREATE TABLE goals (
    id           INTEGER PRIMARY KEY,
    title        TEXT NOT NULL,
    horizon      TEXT NOT NULL CHECK (horizon IN ('short', 'medium', 'long')),
    status       TEXT NOT NULL DEFAULT 'active'
        CHECK (status IN ('active', 'done', 'dropped')),
    progress     INTEGER NOT NULL DEFAULT 0 CHECK (progress BETWEEN 0 AND 100),
    blocker      TEXT,
    target_date  TEXT,
    created_at   TEXT NOT NULL,
    updated_at   TEXT NOT NULL
);
ALTER TABLE tasks ADD COLUMN goal_id INTEGER REFERENCES goals (id);
ALTER TABLE tasks ADD COLUMN depends_on INTEGER REFERENCES tasks (id);
CREATE INDEX tasks_goal ON tasks (goal_id);
