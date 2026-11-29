-- Обработка 010: provenance для модуля подбора журналов (M1).
--
-- Любое значение индексации, APC, срока и т.п. хранится как claim со
-- источником и снапшотом. Текущее значение вычисляется resolver'ом.

CREATE TABLE IF NOT EXISTS publication_sources (
    id                 TEXT PRIMARY KEY,
    title              TEXT NOT NULL,
    base_url           TEXT,
    docs_url           TEXT,
    priority           INTEGER NOT NULL DEFAULT 0,
    auth_type          TEXT NOT NULL DEFAULT 'none',
    rate_limit_per_sec REAL NOT NULL DEFAULT 1,
    ttl_seconds        INTEGER NOT NULL DEFAULT 2592000,
    license_note       TEXT,
    allowed_use        TEXT,
    enabled            INTEGER NOT NULL DEFAULT 1,
    created_at         TEXT NOT NULL,
    updated_at         TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS publication_source_snapshots (
    id           TEXT PRIMARY KEY,
    source_id    TEXT NOT NULL REFERENCES publication_sources(id) ON DELETE CASCADE,
    request_url  TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    content_type TEXT,
    body         TEXT NOT NULL,
    status_code  INTEGER NOT NULL DEFAULT 200,
    method       TEXT NOT NULL DEFAULT 'api',
    license_note TEXT,
    retrieved_at TEXT NOT NULL,
    created_at   TEXT NOT NULL,
    UNIQUE (source_id, request_url, content_hash)
);

CREATE INDEX IF NOT EXISTS ix_publication_snapshots_source
    ON publication_source_snapshots(source_id, retrieved_at DESC);

CREATE TABLE IF NOT EXISTS publication_claims (
    id           TEXT PRIMARY KEY,
    entity_type  TEXT NOT NULL,
    entity_id    TEXT NOT NULL,
    field        TEXT NOT NULL,
    value_json   TEXT NOT NULL,
    source_id    TEXT NOT NULL REFERENCES publication_sources(id),
    snapshot_id  TEXT NOT NULL REFERENCES publication_source_snapshots(id),
    url          TEXT,
    retrieved_at TEXT NOT NULL,
    method       TEXT NOT NULL DEFAULT 'api',
    license_note TEXT,
    confidence   REAL NOT NULL DEFAULT 1,
    verified_by  TEXT,
    status       TEXT NOT NULL DEFAULT 'active'
                 CHECK (status IN ('active','superseded','conflicted','rejected')),
    created_at   TEXT NOT NULL,
    updated_at   TEXT NOT NULL,
    UNIQUE (entity_type, entity_id, field, source_id, snapshot_id)
);

CREATE INDEX IF NOT EXISTS ix_publication_claims_entity
    ON publication_claims(entity_type, entity_id, field, status);

CREATE TABLE IF NOT EXISTS publication_conflicts (
    id                 TEXT PRIMARY KEY,
    entity_type        TEXT NOT NULL,
    entity_id          TEXT NOT NULL,
    field              TEXT NOT NULL,
    claim_ids          TEXT NOT NULL,  -- JSON-массив
    status             TEXT NOT NULL DEFAULT 'open'
                       CHECK (status IN ('open','resolved','manual_override')),
    resolution_claim_id TEXT REFERENCES publication_claims(id),
    reason             TEXT,
    resolved_by        TEXT,
    resolved_at        TEXT,
    created_at         TEXT NOT NULL,
    updated_at         TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS ix_publication_conflicts_entity
    ON publication_conflicts(entity_type, entity_id, field, status);
