CREATE TABLE media_studio_drafts (
    session_id       TEXT PRIMARY KEY,
    current_asset_id TEXT NOT NULL REFERENCES media_assets (id),
    history_json     TEXT NOT NULL DEFAULT '[]',
    created_at       TEXT NOT NULL,
    updated_at       TEXT NOT NULL
);
