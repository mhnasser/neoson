-- Construtor de funções: o pedido do dono vira especificação; o agente de código
-- implementa por PR, o dono decide publicar e cada uso da função nova pede aprovação.
CREATE TABLE function_requests (
    id          INTEGER PRIMARY KEY,
    name        TEXT NOT NULL UNIQUE,
    summary     TEXT NOT NULL,
    inputs      TEXT NOT NULL,
    output      TEXT NOT NULL,
    example     TEXT NOT NULL,
    external    INTEGER NOT NULL CHECK (external IN (0, 1)),
    status      TEXT NOT NULL DEFAULT 'requested' CHECK (status IN
        ('requested', 'building', 'review', 'approved', 'published', 'rejected')),
    pr_url      TEXT,
    run_id      TEXT NOT NULL,
    session_id  TEXT NOT NULL,
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);
