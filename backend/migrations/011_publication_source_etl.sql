-- M2: состояние источников, запуски ETL и диффы immutable-снапшотов.
-- Миграция дополняет M1 и не меняет существующие claims.
--
-- Снапшот представляет наблюдение, а не уникальное содержимое: последовательность
-- A→B→A должна создать третье наблюдение и снова активировать A. Поэтому убираем
-- content-addressed UNIQUE из M1. Идемпотентность обеспечивается сравнением с
-- последним наблюдением в коде коннектора, а не удалением истории.

CREATE TABLE publication_source_snapshots_v2 (
    id                  TEXT PRIMARY KEY,
    source_id           TEXT NOT NULL REFERENCES publication_sources(id) ON DELETE CASCADE,
    request_url         TEXT NOT NULL,
    content_hash        TEXT NOT NULL,
    content_type        TEXT,
    body                TEXT NOT NULL,
    status_code         INTEGER NOT NULL DEFAULT 200,
    method              TEXT NOT NULL DEFAULT 'api',
    license_note        TEXT,
    retrieved_at        TEXT NOT NULL,
    created_at          TEXT NOT NULL,
    etag                TEXT,
    last_modified       TEXT,
    headers_json        TEXT,
    previous_snapshot_id TEXT,
    parsed_json         TEXT
);

INSERT INTO publication_source_snapshots_v2
    (id,source_id,request_url,content_hash,content_type,body,status_code,method,
     license_note,retrieved_at,created_at)
SELECT id,source_id,request_url,content_hash,content_type,body,status_code,method,
       license_note,
       COALESCE(strftime('%Y-%m-%dT%H:%M:%SZ', retrieved_at),
                strftime('%Y-%m-%dT%H:%M:%SZ', created_at), retrieved_at) AS retrieved_at,
       created_at
FROM publication_source_snapshots;

DROP TABLE publication_source_snapshots;
ALTER TABLE publication_source_snapshots_v2 RENAME TO publication_source_snapshots;

CREATE INDEX ix_publication_snapshots_source
    ON publication_source_snapshots(source_id, retrieved_at DESC);
CREATE INDEX ix_publication_snapshots_content
    ON publication_source_snapshots(source_id, request_url, content_hash, retrieved_at DESC);

-- M1 допускал произвольный ISO-текст. Нормализуем и старые claims; для
-- некорректной собственной даты используем уже нормализованную дату снапшота.
UPDATE publication_claims
SET retrieved_at = COALESCE(
    strftime('%Y-%m-%dT%H:%M:%SZ', retrieved_at),
    (SELECT strftime('%Y-%m-%dT%H:%M:%SZ', s.retrieved_at)
     FROM publication_source_snapshots s WHERE s.id=publication_claims.snapshot_id),
    retrieved_at
);

CREATE TABLE IF NOT EXISTS publication_source_validators (
    source_id    TEXT NOT NULL REFERENCES publication_sources(id) ON DELETE CASCADE,
    request_url  TEXT NOT NULL,
    method       TEXT NOT NULL DEFAULT 'GET',
    etag         TEXT,
    last_modified TEXT,
    updated_at   TEXT NOT NULL,
    PRIMARY KEY (source_id, request_url, method)
);

CREATE TABLE IF NOT EXISTS publication_source_state (
    source_id           TEXT PRIMARY KEY REFERENCES publication_sources(id) ON DELETE CASCADE,
    last_attempt_at     TEXT,
    last_success_at     TEXT,
    last_error_at       TEXT,
    last_error          TEXT,
    consecutive_errors  INTEGER NOT NULL DEFAULT 0,
    last_http_status    INTEGER,
    last_request_url    TEXT,
    cursor_json         TEXT,
    etag                TEXT,
    last_modified       TEXT,
    updated_at          TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS publication_source_runs (
    id             TEXT PRIMARY KEY,
    source_id      TEXT NOT NULL REFERENCES publication_sources(id) ON DELETE CASCADE,
    connector      TEXT NOT NULL,
    trigger_type   TEXT NOT NULL DEFAULT 'manual',
    status         TEXT NOT NULL CHECK (status IN ('running','success','error','skipped','paused')),
    started_at     TEXT NOT NULL,
    finished_at    TEXT,
    request_count  INTEGER NOT NULL DEFAULT 0,
    snapshot_count INTEGER NOT NULL DEFAULT 0,
    claim_count    INTEGER NOT NULL DEFAULT 0,
    diff_count     INTEGER NOT NULL DEFAULT 0,
    error          TEXT,
    details_json   TEXT,
    actor_id       TEXT,
    actor_login    TEXT
);

CREATE INDEX IF NOT EXISTS ix_publication_runs_source
    ON publication_source_runs(source_id, started_at DESC);

CREATE TABLE IF NOT EXISTS publication_snapshot_diffs (
    id                  TEXT PRIMARY KEY,
    source_id           TEXT NOT NULL REFERENCES publication_sources(id) ON DELETE CASCADE,
    previous_snapshot_id TEXT REFERENCES publication_source_snapshots(id) ON DELETE SET NULL,
    snapshot_id         TEXT NOT NULL REFERENCES publication_source_snapshots(id) ON DELETE CASCADE,
    summary_json        TEXT NOT NULL,
    created_at          TEXT NOT NULL,
    UNIQUE (previous_snapshot_id, snapshot_id)
);

CREATE TABLE IF NOT EXISTS publication_file_imports (
    id               TEXT PRIMARY KEY,
    source_id        TEXT NOT NULL REFERENCES publication_sources(id) ON DELETE CASCADE,
    original_filename TEXT NOT NULL,
    content_hash     TEXT NOT NULL,
    request_url      TEXT NOT NULL,
    release_date     TEXT,
    status           TEXT NOT NULL CHECK (status IN ('success','partial','error')),
    row_count        INTEGER NOT NULL DEFAULT 0,
    accepted_count   INTEGER NOT NULL DEFAULT 0,
    rejected_count   INTEGER NOT NULL DEFAULT 0,
    errors_json      TEXT NOT NULL DEFAULT '[]',
    snapshot_id      TEXT REFERENCES publication_source_snapshots(id),
    imported_at      TEXT NOT NULL,
    imported_by      TEXT
);

CREATE INDEX IF NOT EXISTS ix_publication_file_imports_source
    ON publication_file_imports(source_id, imported_at DESC);
