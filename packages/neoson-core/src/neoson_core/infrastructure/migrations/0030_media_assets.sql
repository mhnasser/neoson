CREATE TABLE media_assets (
    id              TEXT PRIMARY KEY,
    sha256          TEXT NOT NULL,
    path            TEXT NOT NULL,
    mime_type       TEXT NOT NULL,
    file_name       TEXT NOT NULL,
    kind            TEXT NOT NULL,
    parent_id       TEXT REFERENCES media_assets (id),
    run_id          TEXT,
    source          TEXT NOT NULL,
    size_bytes      INTEGER NOT NULL,
    created_at      TEXT NOT NULL
);
CREATE INDEX media_assets_run ON media_assets (run_id, created_at);
CREATE INDEX media_assets_parent ON media_assets (parent_id, created_at);

