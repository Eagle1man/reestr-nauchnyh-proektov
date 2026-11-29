-- M3: проекция каталога журналов и полнотекстовый поиск ru/en.
-- Индексация/APC/метрики НЕ дублируются здесь: они всегда разрешаются из claims.
-- Проекция содержит только идентичность, описание и поисковые субъекты.

CREATE TABLE IF NOT EXISTS publication_journals (
    id               TEXT PRIMARY KEY,
    title            TEXT NOT NULL,
    issn_primary     TEXT,
    issn_electronic  TEXT,
    publisher        TEXT,
    country          TEXT,
    language         TEXT,
    country_key      TEXT,
    language_key     TEXT,
    title_claim_id   TEXT NOT NULL REFERENCES publication_claims(id),
    created_at       TEXT NOT NULL,
    updated_at       TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS ix_publication_journals_title
    ON publication_journals(title);

CREATE TABLE IF NOT EXISTS publication_journal_identifiers (
    id          TEXT PRIMARY KEY,
    journal_id  TEXT NOT NULL REFERENCES publication_journals(id) ON DELETE CASCADE,
    scheme      TEXT NOT NULL,
    value       TEXT NOT NULL,
    claim_id    TEXT REFERENCES publication_claims(id),
    UNIQUE (journal_id, scheme, value)
);

CREATE TABLE IF NOT EXISTS publication_journal_subjects (
    id          TEXT PRIMARY KEY,
    journal_id  TEXT NOT NULL REFERENCES publication_journals(id) ON DELETE CASCADE,
    scheme      TEXT NOT NULL,
    code        TEXT NOT NULL,
    label       TEXT NOT NULL,
    claim_id    TEXT REFERENCES publication_claims(id),
    UNIQUE (journal_id, scheme, code, label)
);

CREATE INDEX IF NOT EXISTS ix_publication_journal_subjects_scheme
    ON publication_journal_subjects(scheme, code);

CREATE VIRTUAL TABLE IF NOT EXISTS publication_journal_fts USING fts5(
    id UNINDEXED,
    title,
    keywords,
    subjects,
    publisher,
    tokenize='unicode61'
);

CREATE TABLE IF NOT EXISTS publication_journal_aliases (
    alias      TEXT PRIMARY KEY,
    journal_id TEXT NOT NULL REFERENCES publication_journals(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS publication_catalog_meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
