-- Trace por passo, motivo da falha, tempos da voz e mudanças de configuração.
-- Sem argumentos, textos ou valores: só tipos, nomes, estados, durações e códigos.

CREATE TABLE run_spans (
    run_id       TEXT NOT NULL REFERENCES runs (id),
    seq          INTEGER NOT NULL CHECK (seq >= 0),
    kind         TEXT NOT NULL CHECK (
        kind IN ('route', 'recall', 'model_call', 'tool_call', 'delegation', 'approval')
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

ALTER TABLE runs ADD COLUMN error_code TEXT;

ALTER TABLE speech_usage_records ADD COLUMN stt_ms INTEGER CHECK (stt_ms >= 0);
ALTER TABLE speech_usage_records ADD COLUMN first_text_ms INTEGER CHECK (first_text_ms >= 0);
ALTER TABLE speech_usage_records ADD COLUMN first_audio_ms INTEGER CHECK (first_audio_ms >= 0);
ALTER TABLE speech_usage_records ADD COLUMN answer_ms INTEGER CHECK (answer_ms >= 0);
ALTER TABLE speech_usage_records ADD COLUMN total_ms INTEGER CHECK (total_ms >= 0);

CREATE TABLE config_changes (
    id            INTEGER PRIMARY KEY,
    changed_at    TEXT NOT NULL,
    runtime_hash  TEXT NOT NULL,
    keys_json     TEXT NOT NULL,
    digests_json  TEXT NOT NULL
);
