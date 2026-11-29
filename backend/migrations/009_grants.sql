-- Обработка 009: грантовый навигатор.
--
-- Конкурсы добавляются вручную из официальных объявлений. Автоматический
-- парсинг сайтов не выполняется: источник, дата проверки и ссылка обязательны.

CREATE TABLE IF NOT EXISTS grants (
    id                 TEXT PRIMARY KEY,
    funder             TEXT NOT NULL,
    title              TEXT NOT NULL,
    short_description  TEXT,
    url                TEXT,
    status             TEXT NOT NULL DEFAULT 'draft'
                       CHECK (status IN ('draft','open','closed','archived')),
    starts_at          TEXT,
    deadline_at        TEXT NOT NULL,
    funding_min        INTEGER,
    funding_max        INTEGER,
    currency           TEXT NOT NULL DEFAULT 'RUB',
    eligibility        TEXT,
    required_documents TEXT,
    requirements       TEXT,
    keywords           TEXT NOT NULL DEFAULT '[]',  -- JSON-массив тегов
    contact            TEXT,
    source_verified_at TEXT,
    created_at         TEXT NOT NULL,
    updated_at         TEXT NOT NULL,
    created_by         TEXT,
    archived_at        TEXT
);

CREATE INDEX IF NOT EXISTS ix_grants_deadline
    ON grants(status, deadline_at);
CREATE INDEX IF NOT EXISTS ix_grants_funder
    ON grants(funder, status);

CREATE TABLE IF NOT EXISTS grant_bookmarks (
    id         TEXT PRIMARY KEY,
    grant_id   TEXT NOT NULL REFERENCES grants(id) ON DELETE CASCADE,
    user_id    TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    created_at TEXT NOT NULL,
    UNIQUE (grant_id, user_id)
);

CREATE INDEX IF NOT EXISTS ix_grant_bookmarks_user
    ON grant_bookmarks(user_id, created_at DESC);
