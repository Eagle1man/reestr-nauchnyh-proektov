-- M3 upgrade: aliases/meta могли отсутствовать в базах, уже применивших 012.
-- Отдельная миграция обязательна: изменённый 012 такие базы пропустят.
CREATE TABLE IF NOT EXISTS publication_journal_aliases (
    alias      TEXT PRIMARY KEY,
    journal_id TEXT NOT NULL REFERENCES publication_journals(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS publication_catalog_meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
