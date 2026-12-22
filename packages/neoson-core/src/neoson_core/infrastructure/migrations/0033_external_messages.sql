-- Mensagens gravadas fora de uma execução com texto de fora (aviso de tarefa de fundo ou
-- da agenda): contam como conteúdo externo no histórico, como a saída de uma ferramenta.
ALTER TABLE messages ADD COLUMN external INTEGER NOT NULL DEFAULT 0
    CHECK (external IN (0, 1));

-- Avisos confirmados antes desta migração (sem execução, mesmo texto e sessão do aviso).
UPDATE messages SET external = 1
WHERE run_id IS NULL AND role = 'assistant' AND EXISTS (
    SELECT 1 FROM notifications n
    WHERE n.session_id = messages.session_id AND n.text = messages.content
);
