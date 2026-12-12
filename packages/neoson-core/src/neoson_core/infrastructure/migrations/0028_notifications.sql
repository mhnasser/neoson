-- Notificações proativas (ADR-023). A ponte do canal busca as vencidas e confirma com ack;
-- o ack grava a mensagem na sessão do canal. `voice_until` é a janela da voz proativa.

CREATE TABLE notifications (
    id             TEXT PRIMARY KEY,
    channel        TEXT NOT NULL CHECK (channel IN ('whatsapp')),
    text           TEXT NOT NULL CHECK (length(trim(text)) > 0),
    urgency        TEXT NOT NULL CHECK (urgency IN ('low', 'normal', 'high')),
    dedup_key      TEXT UNIQUE,
    deliver_after  TEXT NOT NULL,
    voice_until    TEXT,
    task_id        INTEGER REFERENCES tasks (id),
    created_at     TEXT NOT NULL,
    claimed_at     TEXT,
    attempts       INTEGER NOT NULL DEFAULT 0,
    acked_at       TEXT,
    session_id     TEXT REFERENCES sessions (id)
);
CREATE INDEX notifications_due ON notifications (channel, acked_at, deliver_after);
