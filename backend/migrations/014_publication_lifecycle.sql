-- M4: жизненный цикл рукописей, версии, согласование, события и каскад отказа.
-- Файлы рукописей хранятся вне git и вне веб-корня; в БД только file_uri/hash/text.

CREATE TABLE IF NOT EXISTS publication_manuscripts (
    id                  TEXT PRIMARY KEY,
    title               TEXT NOT NULL,
    abstract            TEXT,
    article_type        TEXT NOT NULL DEFAULT 'article',
    language            TEXT NOT NULL DEFAULT 'ru',
    journal_id          TEXT,
    project_id          TEXT,
    grant_id            TEXT,
    status              TEXT NOT NULL DEFAULT 'idea',
    round               INTEGER NOT NULL DEFAULT 1,
    current_version_id  TEXT,
    locked_version_id   TEXT,
    double_blind        INTEGER NOT NULL DEFAULT 1,
    doi                 TEXT,
    published_at        TEXT,
    indexing_evidence   TEXT,
    created_by          TEXT NOT NULL,
    created_at          TEXT NOT NULL,
    updated_at          TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS ix_publication_manuscripts_status
    ON publication_manuscripts(status, updated_at DESC);
CREATE INDEX IF NOT EXISTS ix_publication_manuscripts_owner
    ON publication_manuscripts(created_by);
CREATE INDEX IF NOT EXISTS ix_publication_manuscripts_project
    ON publication_manuscripts(project_id);

CREATE TABLE IF NOT EXISTS publication_manuscript_authors (
    id               TEXT PRIMARY KEY,
    manuscript_id    TEXT NOT NULL REFERENCES publication_manuscripts(id) ON DELETE CASCADE,
    person_id        TEXT NOT NULL REFERENCES persons(id),
    orcid            TEXT,
    is_corresponding INTEGER NOT NULL DEFAULT 0,
    approval_status  TEXT NOT NULL DEFAULT 'pending'
                     CHECK (approval_status IN ('pending','approved','rejected')),
    approved_version_id TEXT,
    approved_at      TEXT,
    sort_order       INTEGER NOT NULL DEFAULT 0,
    created_at       TEXT NOT NULL,
    UNIQUE (manuscript_id, person_id)
);

CREATE TABLE IF NOT EXISTS publication_manuscript_versions (
    id                    TEXT PRIMARY KEY,
    manuscript_id         TEXT NOT NULL REFERENCES publication_manuscripts(id) ON DELETE CASCADE,
    version_no            INTEGER NOT NULL,
    label                 TEXT NOT NULL,
    file_uri              TEXT NOT NULL,
    original_filename     TEXT NOT NULL,
    sha256                TEXT NOT NULL,
    mime_type             TEXT NOT NULL,
    size_bytes            INTEGER NOT NULL,
    text_content          TEXT,
    anonymized_text       TEXT,
    is_anonymized         INTEGER NOT NULL DEFAULT 0,
    anonymization_status  TEXT NOT NULL DEFAULT 'not_checked'
                          CHECK (anonymization_status IN ('not_checked','passed','failed')),
    anonymization_json    TEXT,
    diff_json             TEXT,
    created_by            TEXT NOT NULL,
    created_at            TEXT NOT NULL,
    UNIQUE (manuscript_id, version_no),
    UNIQUE (manuscript_id, sha256)
);

CREATE INDEX IF NOT EXISTS ix_publication_versions_manuscript
    ON publication_manuscript_versions(manuscript_id, version_no DESC);

CREATE TABLE IF NOT EXISTS publication_manuscript_events (
    id            TEXT PRIMARY KEY,
    manuscript_id TEXT NOT NULL REFERENCES publication_manuscripts(id) ON DELETE CASCADE,
    action        TEXT NOT NULL,
    from_status   TEXT,
    to_status     TEXT,
    comment       TEXT,
    actor_id      TEXT,
    actor_login   TEXT,
    metadata_json TEXT,
    created_at    TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS ix_publication_events_manuscript
    ON publication_manuscript_events(manuscript_id, created_at DESC);

CREATE TABLE IF NOT EXISTS publication_manuscript_tasks (
    id            TEXT PRIMARY KEY,
    manuscript_id TEXT NOT NULL REFERENCES publication_manuscripts(id) ON DELETE CASCADE,
    kind          TEXT NOT NULL,
    title         TEXT NOT NULL,
    due_at        TEXT,
    status        TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open','done','cancelled')),
    completed_at  TEXT,
    metadata_json TEXT,
    created_at    TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS ix_publication_tasks_due
    ON publication_manuscript_tasks(status, due_at);

CREATE TABLE IF NOT EXISTS publication_submissions (
    id            TEXT PRIMARY KEY,
    manuscript_id TEXT NOT NULL REFERENCES publication_manuscripts(id) ON DELETE CASCADE,
    journal_id    TEXT NOT NULL,
    round         INTEGER NOT NULL,
    version_id    TEXT,
    version_sha256 TEXT,
    external_id   TEXT,
    submitted_at  TEXT NOT NULL,
    status        TEXT NOT NULL DEFAULT 'submitted',
    decision      TEXT,
    decision_at   TEXT,
    revision_due  TEXT,
    created_at    TEXT NOT NULL,
    updated_at    TEXT NOT NULL,
    UNIQUE (manuscript_id, round)
);

CREATE TABLE IF NOT EXISTS publication_cascade_items (
    id            TEXT PRIMARY KEY,
    manuscript_id TEXT NOT NULL REFERENCES publication_manuscripts(id) ON DELETE CASCADE,
    round         INTEGER NOT NULL DEFAULT 1,
    code          TEXT NOT NULL,
    title         TEXT NOT NULL,
    status        TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open','done')),
    completed_at  TEXT,
    comment       TEXT,
    created_at    TEXT NOT NULL,
    UNIQUE (manuscript_id, round, code)
);
