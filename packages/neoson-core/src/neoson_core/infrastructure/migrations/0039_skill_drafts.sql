-- Skill nova a partir de conversas: cada descoberta (uma por semana) grava a reserva do
-- orçamento da curadoria; o rascunho só vira skill avaliado e aprovado pelo dono.
CREATE TABLE skill_discoveries (
    id                 TEXT PRIMARY KEY,
    started_at         TEXT NOT NULL,
    reserved_tokens    INTEGER NOT NULL,
    reserved_cost_usd  REAL,
    input_tokens       INTEGER,
    output_tokens      INTEGER,
    cached_tokens      INTEGER,
    cost_usd           REAL,
    error_code         TEXT,
    draft_id           TEXT
);
CREATE TABLE skill_drafts (
    id                  TEXT PRIMARY KEY,
    skill_id            TEXT NOT NULL,
    files_json          TEXT NOT NULL,
    checksum            TEXT NOT NULL,
    sources_json        TEXT NOT NULL,
    status              TEXT NOT NULL
        CHECK (status IN ('pending', 'evaluated', 'approved', 'rejected')),
    passed_cases        INTEGER,
    total_cases         INTEGER,
    evaluated_checksum  TEXT,
    created_at          TEXT NOT NULL,
    decided_at          TEXT
);
CREATE UNIQUE INDEX skill_drafts_open ON skill_drafts (skill_id)
    WHERE status IN ('pending', 'evaluated');
