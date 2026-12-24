-- Anotações do dono por categoria (pastas em `Notas/` no vault). Os assuntos de cada
-- nota ligam as notas entre si no grafo do Obsidian.

CREATE TABLE note_categories (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    key TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL
);

INSERT INTO note_categories (name, key, created_at) VALUES
    ('Ideias', 'ideias', strftime('%Y-%m-%dT%H:%M:%f+00:00', 'now')),
    ('Reflexões', 'reflexoes', strftime('%Y-%m-%dT%H:%M:%f+00:00', 'now'));

CREATE TABLE notes (
    id INTEGER PRIMARY KEY,
    category_id INTEGER NOT NULL REFERENCES note_categories (id),
    title TEXT NOT NULL,
    body TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'deleted')),
    source_session_id TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX notes_category ON notes (category_id, status);

CREATE TABLE note_topics (
    note_id INTEGER NOT NULL REFERENCES notes (id),
    key TEXT NOT NULL,
    name TEXT NOT NULL,
    PRIMARY KEY (note_id, key)
);

CREATE INDEX note_topics_key ON note_topics (key);

-- Índice próprio (não externo): título, texto e assuntos vêm de duas tabelas, e o
-- armazenamento o regrava na mesma transação de cada mudança.
CREATE VIRTUAL TABLE notes_fts USING fts5 (
    title,
    body,
    topics,
    tokenize = 'unicode61 remove_diacritics 2'
);
