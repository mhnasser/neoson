-- Autoavaliação semanal: propostas presas a uma métrica dos traces, medida de novo nas
-- semanas seguintes. Nada é aplicado sozinho; o dono aceita ou recusa no painel.
CREATE TABLE improvement_proposals (
    id          INTEGER PRIMARY KEY,
    run_id      TEXT NOT NULL,
    week        TEXT NOT NULL,
    kind        TEXT NOT NULL
        CHECK (kind IN ('prompt', 'persona', 'skill', 'config', 'retrieval')),
    title       TEXT NOT NULL CHECK (length(trim(title)) > 0),
    evidence    TEXT NOT NULL,
    metric      TEXT NOT NULL,
    direction   TEXT NOT NULL CHECK (direction IN ('down', 'up')),
    baseline    REAL NOT NULL,
    latest      REAL,
    latest_at   TEXT,
    status      TEXT NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'accepted', 'rejected')),
    decided_at  TEXT,
    note        TEXT,
    created_at  TEXT NOT NULL,
    UNIQUE (week, metric)
);
