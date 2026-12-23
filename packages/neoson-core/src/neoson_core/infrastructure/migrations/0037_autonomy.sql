-- Autonomia por categoria de escrita interna, registro de decisões e feedback do dono
-- sobre as iniciativas (decisões e avisos). Categoria sem linha fica no nível padrão.
CREATE TABLE autonomy_levels (
    category    TEXT PRIMARY KEY
        CHECK (category IN ('memory', 'profile', 'tasks', 'documents', 'game')),
    level       TEXT NOT NULL CHECK (level IN ('ask', 'notify', 'silent')),
    updated_at  TEXT NOT NULL
);
CREATE TABLE decisions (
    id             INTEGER PRIMARY KEY,
    run_id         TEXT NOT NULL,
    session_id     TEXT NOT NULL,
    title          TEXT NOT NULL CHECK (length(trim(title)) > 0),
    alternatives   TEXT NOT NULL,
    chosen         INTEGER NOT NULL CHECK (chosen >= 0),
    urgency        TEXT NOT NULL CHECK (urgency IN ('low', 'normal', 'high')),
    confidence     REAL NOT NULL CHECK (confidence BETWEEN 0 AND 1),
    reason         TEXT,
    created_at     TEXT NOT NULL,
    feedback       TEXT CHECK (feedback IN ('useful', 'not_useful')),
    feedback_note  TEXT,
    feedback_at    TEXT
);
CREATE INDEX decisions_recent ON decisions (created_at);
ALTER TABLE notifications ADD COLUMN feedback TEXT
    CHECK (feedback IN ('useful', 'not_useful'));
ALTER TABLE notifications ADD COLUMN feedback_note TEXT;
ALTER TABLE notifications ADD COLUMN feedback_at TEXT;
