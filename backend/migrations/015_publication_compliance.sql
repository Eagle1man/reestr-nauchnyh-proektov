-- M5: версионируемые требования журналов и compliance-отчёты.
-- Каждое срабатывание правила ссылается на source claim/snapshot требования.

CREATE TABLE IF NOT EXISTS publication_requirement_sets (
    id               TEXT PRIMARY KEY,
    journal_id       TEXT NOT NULL REFERENCES publication_journals(id) ON DELETE CASCADE,
    version          TEXT NOT NULL,
    title            TEXT NOT NULL,
    status           TEXT NOT NULL DEFAULT 'draft' CHECK (status IN ('draft','published','archived')),
    source_claim_id  TEXT NOT NULL REFERENCES publication_claims(id),
    source_snapshot_id TEXT NOT NULL REFERENCES publication_source_snapshots(id),
    source_url       TEXT,
    license_note     TEXT,
    rules_json       TEXT NOT NULL,
    rules_yaml       TEXT,
    created_by       TEXT NOT NULL,
    created_at       TEXT NOT NULL,
    updated_at       TEXT NOT NULL,
    published_at     TEXT,
    UNIQUE (journal_id, version)
);

CREATE INDEX IF NOT EXISTS ix_publication_requirements_journal
    ON publication_requirement_sets(journal_id, status, created_at DESC);

CREATE TABLE IF NOT EXISTS publication_compliance_reports (
    id                 TEXT PRIMARY KEY,
    manuscript_id      TEXT NOT NULL REFERENCES publication_manuscripts(id) ON DELETE CASCADE,
    version_id         TEXT NOT NULL REFERENCES publication_manuscript_versions(id) ON DELETE CASCADE,
    requirement_set_id TEXT NOT NULL REFERENCES publication_requirement_sets(id),
    status             TEXT NOT NULL CHECK (status IN ('passed','failed','manual_review')),
    passed             INTEGER NOT NULL,
    blocker_count      INTEGER NOT NULL DEFAULT 0,
    warning_count      INTEGER NOT NULL DEFAULT 0,
    info_count         INTEGER NOT NULL DEFAULT 0,
    summary_json       TEXT NOT NULL,
    created_by         TEXT NOT NULL,
    created_at         TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS ix_publication_compliance_manuscript
    ON publication_compliance_reports(manuscript_id, created_at DESC);

CREATE TABLE IF NOT EXISTS publication_compliance_checks (
    id                  TEXT PRIMARY KEY,
    report_id           TEXT NOT NULL REFERENCES publication_compliance_reports(id) ON DELETE CASCADE,
    rule_id             TEXT NOT NULL,
    title               TEXT NOT NULL,
    severity            TEXT NOT NULL CHECK (severity IN ('blocker','warning','info','manual')),
    result              TEXT NOT NULL CHECK (result IN ('pass','fail','manual','not_applicable')),
    evidence_json       TEXT NOT NULL,
    fix_hint            TEXT,
    requirement_set_id  TEXT NOT NULL REFERENCES publication_requirement_sets(id),
    requirement_version TEXT NOT NULL,
    source_claim_id     TEXT NOT NULL REFERENCES publication_claims(id),
    source_snapshot_id  TEXT NOT NULL REFERENCES publication_source_snapshots(id),
    source_url          TEXT,
    source_title        TEXT,
    rule_source_quote   TEXT,
    created_at          TEXT NOT NULL,
    UNIQUE (report_id, rule_id)
);
