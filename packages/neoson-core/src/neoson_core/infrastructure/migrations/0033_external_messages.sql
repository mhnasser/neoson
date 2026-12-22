-- Mensagens gravadas fora de uma execução com texto de fora (aviso de tarefa de fundo ou
-- da agenda): contam como conteúdo externo no histórico, como a saída de uma ferramenta.
ALTER TABLE messages ADD COLUMN external INTEGER NOT NULL DEFAULT 0
    CHECK (external IN (0, 1));
