-- Episódio: resumo de um trecho da conversa que já saiu da janela do histórico.
-- Cada tentativa é uma linha: a reserva conta no orçamento de fundo até o custo real
-- chegar, e uma tentativa que falhou também fica, com o que gastou.
CREATE TABLE episodes (
    id                 INTEGER PRIMARY KEY,
    session_id         TEXT NOT NULL REFERENCES sessions (id),
    first_message_id   INTEGER NOT NULL,
    last_message_id    INTEGER NOT NULL,
    ended_at           TEXT NOT NULL,
    status             TEXT NOT NULL CHECK (status IN ('pending', 'done', 'failed')),
    summary            TEXT,
    importance         INTEGER CHECK (importance BETWEEN 1 AND 5),
    external           INTEGER NOT NULL CHECK (external IN (0, 1)),
    created_at         TEXT NOT NULL,
    reserved_cost_usd  REAL NOT NULL CHECK (reserved_cost_usd >= 0),
    model              TEXT,
    input_tokens       INTEGER,
    output_tokens      INTEGER,
    cached_tokens      INTEGER,
    cost_usd           REAL,
    error_code         TEXT,
    CHECK (first_message_id <= last_message_id),
    CHECK (status != 'done' OR (summary IS NOT NULL AND importance IS NOT NULL))
);
CREATE INDEX episodes_session ON episodes (session_id, id);

-- Resposta escrita com conteúdo de fora no contexto, com quantos saltos a marca ainda
-- passa adiante (0: limpa). O histórico e o episódio que a resumir herdam a marca.
-- Antes desta coluna não se sabia; na dúvida, as respostas antigas levam o máximo.
ALTER TABLE messages ADD COLUMN derived INTEGER NOT NULL DEFAULT 0
    CHECK (derived BETWEEN 0 AND 2);
UPDATE messages SET derived = 2 WHERE role = 'assistant';
CREATE INDEX episodes_created ON episodes (created_at);
