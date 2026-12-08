-- Perfil do dono: quem ele é, por seção, separado da identidade do NeoSon e dos fatos
-- gerais. Fica só no banco; não vai para o vault nem para eventos.

CREATE TABLE owner_profile (
    id                 INTEGER PRIMARY KEY,
    section            TEXT NOT NULL CHECK (
        section IN ('como_chamar', 'familia', 'trabalho', 'rotina', 'preferencias',
                    'pessoas', 'outros')
    ),
    content            TEXT NOT NULL,
    source_session_id  TEXT,
    source_run_id      TEXT,
    created_at         TEXT NOT NULL,
    status             TEXT NOT NULL DEFAULT 'active'
                       CHECK (status IN ('active', 'removed')),
    removed_at         TEXT
);
CREATE INDEX owner_profile_active ON owner_profile (status, section, id);
