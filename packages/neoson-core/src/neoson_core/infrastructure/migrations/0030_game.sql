-- Jogo pessoal: missões, catálogo e extrato. O extrato só cresce; estorno é um lançamento novo.
CREATE TABLE game_missions (
    id INTEGER PRIMARY KEY, name TEXT NOT NULL, name_key TEXT NOT NULL UNIQUE,
    kind TEXT NOT NULL CHECK (kind IN ('main', 'side')),
    weekly_target INTEGER NOT NULL CHECK (weekly_target BETWEEN 1 AND 7),
    coins INTEGER NOT NULL CHECK (coins > 0),
    reminder TEXT NOT NULL DEFAULT 'learn' CHECK (reminder IN ('learn', 'evening')),
    active INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE TABLE game_items (
    id INTEGER PRIMARY KEY, name TEXT NOT NULL, name_key TEXT NOT NULL UNIQUE,
    price INTEGER NOT NULL CHECK (price > 0),
    active INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE TABLE game_entries (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL CHECK (kind IN ('mission', 'consume', 'withdraw', 'interest', 'reversal')),
    day TEXT NOT NULL, week TEXT NOT NULL, amount INTEGER NOT NULL,
    mission_id INTEGER REFERENCES game_missions (id), item_id INTEGER REFERENCES game_items (id),
    quantity INTEGER, reais INTEGER, minute INTEGER,
    reverses INTEGER UNIQUE REFERENCES game_entries (id),
    reversed_by INTEGER REFERENCES game_entries (id),
    session_id TEXT, run_id TEXT, created_at TEXT NOT NULL);
CREATE UNIQUE INDEX game_mission_once ON game_entries (mission_id, day)
    WHERE kind = 'mission' AND reversed_by IS NULL;
CREATE UNIQUE INDEX game_interest_once ON game_entries (week) WHERE kind = 'interest';
CREATE INDEX game_entries_day ON game_entries (day);
CREATE TABLE game_skips (day TEXT NOT NULL, mission_id INTEGER NOT NULL REFERENCES game_missions (id),
    PRIMARY KEY (day, mission_id));
CREATE TABLE game_reminders (day TEXT NOT NULL, mission_id INTEGER NOT NULL REFERENCES game_missions (id),
    sent_at TEXT NOT NULL, PRIMARY KEY (day, mission_id));
CREATE TABLE game_closes (week TEXT PRIMARY KEY, closed_at TEXT NOT NULL,
    interest INTEGER NOT NULL, balance INTEGER NOT NULL);
