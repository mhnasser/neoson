-- Fatos com tipo, confiança e evidências (quantas vezes o dono disse o mesmo), e busca
-- textual nos fatos para levar ao prompt os ligados à mensagem, não só os mais recentes.

ALTER TABLE memory_facts ADD COLUMN kind TEXT NOT NULL DEFAULT 'fact'
    CHECK (kind IN ('preference', 'habit', 'need', 'fact', 'reflection',
                    'autobiographical'));
ALTER TABLE memory_facts ADD COLUMN confidence REAL NOT NULL DEFAULT 1.0
    CHECK (confidence > 0 AND confidence <= 1);
ALTER TABLE memory_facts ADD COLUMN evidence_count INTEGER NOT NULL DEFAULT 1
    CHECK (evidence_count >= 1);
ALTER TABLE memory_facts ADD COLUMN confirmed_at TEXT;
UPDATE memory_facts SET confirmed_at = created_at;

CREATE VIRTUAL TABLE memory_facts_fts USING fts5 (
    content,
    content = 'memory_facts',
    content_rowid = 'id',
    tokenize = 'unicode61 remove_diacritics 2'
);

INSERT INTO memory_facts_fts (rowid, content) SELECT id, content FROM memory_facts;

-- O texto de um fato nunca muda (esquecer só troca o status): basta indexar a inclusão.
CREATE TRIGGER memory_facts_fts_insert AFTER INSERT ON memory_facts
BEGIN
    INSERT INTO memory_facts_fts (rowid, content) VALUES (new.id, new.content);
END;
