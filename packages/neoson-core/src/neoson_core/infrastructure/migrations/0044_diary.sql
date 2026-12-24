-- Diário: cada anotação pertence a um dia (AAAA-MM-DD no fuso do dono) e o vault junta
-- as do mesmo dia numa página. As notas anteriores ganham o dia ao abrir o armazenamento,
-- que conhece o fuso.

ALTER TABLE notes ADD COLUMN day TEXT;

CREATE INDEX notes_day ON notes (day, status);

-- Relatos do dia. Se o dono já criou uma categoria com esse nome, fica a dele.
INSERT OR IGNORE INTO note_categories (name, key, created_at) VALUES
    ('Acontecimentos', 'acontecimentos', strftime('%Y-%m-%dT%H:%M:%f+00:00', 'now'));
