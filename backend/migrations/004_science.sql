-- Раздел «Научная деятельность»: схема для боевой базы (004).
--
-- ЗАЧЕМ. До этой миграции раздел существовал только в демонстрации. Чтобы
-- автоматическая загрузка из eLIBRARY API имела куда складывать данные,
-- нужны таблицы: участники и идентификаторы, издания, публикации, авторство,
-- тематические решения и снимки показателей авторов.
--
-- Схема повторяет проект из docs/НАУЧНАЯ-ДЕЯТЕЛЬНОСТЬ.md. Отличие одно:
-- добавлена таблица снимков показателей авторов (science_author_metrics) —
-- именно её заполняет загрузчик eLIBRARY. Снимки хранятся отдельными
-- строками с датой: показатель за год не перезаписывается «текущим», иначе
-- история теряется (D-07, I-13).

-- --- Участники: интервалы и внешние идентификаторы ---------------------

CREATE TABLE IF NOT EXISTS science_person_periods (
    id          TEXT PRIMARY KEY,
    person_id   TEXT NOT NULL REFERENCES persons(id) ON DELETE CASCADE,
    category    TEXT NOT NULL,
    unit        TEXT,
    valid_from  TEXT NOT NULL,
    valid_to    TEXT,
    source      TEXT NOT NULL,
    created_at  TEXT NOT NULL,
    CHECK (category IN ('staff', 'aspirant', 'student'))
);
CREATE INDEX IF NOT EXISTS ix_science_person_periods_person
    ON science_person_periods(person_id);

CREATE TABLE IF NOT EXISTS science_person_ids (
    id           TEXT PRIMARY KEY,
    person_id    TEXT NOT NULL REFERENCES persons(id) ON DELETE CASCADE,
    system       TEXT NOT NULL,
    value        TEXT NOT NULL,
    status       TEXT NOT NULL DEFAULT 'unverified',
    source       TEXT NOT NULL DEFAULT 'manual',  -- demo|elibrary_api|manual
    verified_by  TEXT,
    verified_at  TEXT,
    created_at   TEXT NOT NULL,
    UNIQUE (system, value),
    CHECK (status IN ('confirmed', 'unverified', 'conflict'))
);
CREATE INDEX IF NOT EXISTS ix_science_person_ids_person
    ON science_person_ids(person_id);

-- --- Издания ------------------------------------------------------------

CREATE TABLE IF NOT EXISTS science_venues (
    id            TEXT PRIMARY KEY,
    title         TEXT NOT NULL,
    title_history TEXT,
    publisher     TEXT,
    venue_type    TEXT NOT NULL,
    issn          TEXT,
    eissn         TEXT,
    isbn          TEXT,
    subjects      TEXT,
    created_at    TEXT NOT NULL,
    archived_at   TEXT
);

CREATE TABLE IF NOT EXISTS science_venue_statuses (
    id            TEXT PRIMARY KEY,
    venue_id      TEXT NOT NULL REFERENCES science_venues(id) ON DELETE CASCADE,
    list_code     TEXT NOT NULL,
    valid_year    INTEGER,
    level         INTEGER,
    source        TEXT NOT NULL,
    received_at   TEXT NOT NULL,
    availability  TEXT NOT NULL,
    is_current    INTEGER NOT NULL DEFAULT 1,
    UNIQUE (venue_id, list_code, valid_year),
    CHECK (availability IN ('confirmed', 'not_found', 'error', 'stale'))
);

-- --- Публикации ---------------------------------------------------------

CREATE TABLE IF NOT EXISTS science_publications (
    id              TEXT PRIMARY KEY,
    title_ru        TEXT NOT NULL,
    title_en        TEXT,
    pub_type        TEXT NOT NULL,
    year            INTEGER NOT NULL,
    date_precision  TEXT NOT NULL,
    stage           TEXT NOT NULL,
    stage_submitted_at TEXT,
    stage_accepted_at  TEXT,
    stage_published_at TEXT,
    doi             TEXT,
    edn             TEXT,
    source_record_id TEXT NOT NULL,
    source_system   TEXT NOT NULL,
    imported_at     TEXT NOT NULL,
    venue_id        TEXT REFERENCES science_venues(id) ON DELETE SET NULL,
    university_owned INTEGER NOT NULL DEFAULT 0,
    ownership_basis TEXT,
    abstract_ru     TEXT,
    abstract_en     TEXT,
    keywords_ru     TEXT,
    -- Происхождение записи отдельно от source_system: по нему интерфейс
    -- показывает, реальная это выгрузка или демонстрационный набор (AC-01).
    source_kind     TEXT NOT NULL DEFAULT 'demo',
    registration    TEXT,               -- свидетельство о регистрации программы для ЭВМ
    citations_elibrary INTEGER,         -- цитирований в eLIBRARY на дату выгрузки
    scopus_eid      TEXT,
    volume          TEXT,
    pages           TEXT,
    open_access     INTEGER,
    url             TEXT,
    needs_author    INTEGER NOT NULL DEFAULT 0,
    source_notes    TEXT,               -- JSON-массив замечаний к записи
    created_at      TEXT NOT NULL,
    archived_at     TEXT,
    CHECK (stage IN ('manuscript', 'submitted', 'accepted', 'published')),
    CHECK (date_precision IN ('year', 'month', 'day')),
    CHECK (source_kind IN ('demo', 'elibrary', 'scopus'))
);
CREATE INDEX IF NOT EXISTS ix_science_publications_year
    ON science_publications(year);
CREATE INDEX IF NOT EXISTS ix_science_publications_stage
    ON science_publications(stage);
CREATE INDEX IF NOT EXISTS ix_science_publications_source
    ON science_publications(source_system, source_record_id);
CREATE UNIQUE INDEX IF NOT EXISTS ux_science_publications_source
    ON science_publications(source_system, source_record_id);

CREATE TABLE IF NOT EXISTS science_publication_authors (
    id              TEXT PRIMARY KEY,
    publication_id  TEXT NOT NULL REFERENCES science_publications(id) ON DELETE CASCADE,
    person_id       TEXT REFERENCES persons(id) ON DELETE SET NULL,
    raw_name        TEXT,
    author_order    INTEGER NOT NULL,
    affiliation     TEXT,
    confirmation    TEXT NOT NULL,
    confirmed_by    TEXT,
    confirmed_at    TEXT,
    UNIQUE (publication_id, author_order),
    CHECK (confirmation IN ('source', 'participant', 'coordinator'))
);
CREATE INDEX IF NOT EXISTS ix_science_publication_authors_person
    ON science_publication_authors(person_id);

CREATE TABLE IF NOT EXISTS science_publication_projects (
    publication_id TEXT NOT NULL REFERENCES science_publications(id) ON DELETE CASCADE,
    project_id     TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    PRIMARY KEY (publication_id, project_id)
);

-- --- Тематическая оценка -----------------------------------------------

CREATE TABLE IF NOT EXISTS science_topic_passports (
    id          TEXT PRIMARY KEY,
    title       TEXT NOT NULL,
    version     INTEGER NOT NULL,
    status      TEXT NOT NULL,
    approved_by TEXT,
    approved_at TEXT,
    directions  TEXT NOT NULL,
    categories  TEXT NOT NULL,
    examples    TEXT,
    UNIQUE (version)
);

CREATE TABLE IF NOT EXISTS science_topic_decisions (
    id               TEXT PRIMARY KEY,
    publication_id   TEXT NOT NULL REFERENCES science_publications(id) ON DELETE CASCADE,
    text_checksum    TEXT NOT NULL,
    text_version     INTEGER NOT NULL DEFAULT 1,
    passport_version INTEGER NOT NULL,
    category_code    TEXT NOT NULL,
    direction_codes  TEXT NOT NULL,
    explanation      TEXT NOT NULL,
    fragments        TEXT,
    state            TEXT NOT NULL,
    kind             TEXT NOT NULL,
    model_version    TEXT,
    analyzed_at      TEXT,
    decided_by       TEXT,
    decided_at       TEXT,
    -- Ответ модели сохраняется до правки эксперта: иначе решение эксперта
    -- затрёт основание, по которому выставлялась машинная оценка (T-07).
    machine_json     TEXT,
    expert_note      TEXT,
    CHECK (state IN ('pending', 'auto', 'awaiting_expert', 'confirmed',
                     'expert_changed', 'recheck', 'error')),
    CHECK (kind IN ('machine', 'expert'))
);
CREATE INDEX IF NOT EXISTS ix_science_topic_decisions_pub
    ON science_topic_decisions(publication_id);

-- --- Повторы, отсечённые при импорте (D-06) -----------------------------
-- Строки, которые источник отдал дважды. Они не загружаются как публикации,
-- но показываются в интерфейсе: молча выброшенный повтор выглядит как потеря.

CREATE TABLE IF NOT EXISTS science_import_exclusions (
    id           TEXT PRIMARY KEY,
    source_system TEXT NOT NULL,
    reason       TEXT NOT NULL,
    source_title TEXT NOT NULL,
    kept_as      TEXT NOT NULL,
    created_at   TEXT NOT NULL
);

-- --- Снимки показателей авторов (заполняет загрузчик eLIBRARY) ----------

CREATE TABLE IF NOT EXISTS science_author_metrics (
    id           TEXT PRIMARY KEY,
    person_id    TEXT REFERENCES persons(id) ON DELETE SET NULL,
    author_id    TEXT NOT NULL,          -- AuthorID eLIBRARY
    source       TEXT NOT NULL,          -- elibrary_api | ручной ввод
    collected_at TEXT NOT NULL,          -- дата снимка, не «текущее значение»
    documents    INTEGER,                -- число публикаций
    citations    INTEGER,                -- цитирований
    h_index      INTEGER,                -- индекс Хирша
    raw          TEXT,                   -- ответ источника как есть (JSON)
    CHECK (h_index IS NULL OR h_index >= 0),
    CHECK (citations IS NULL OR citations >= 0)
);
CREATE INDEX IF NOT EXISTS ix_science_author_metrics_person
    ON science_author_metrics(person_id, collected_at DESC);
CREATE INDEX IF NOT EXISTS ix_science_author_metrics_author
    ON science_author_metrics(author_id, collected_at DESC);

-- Журнал запусков загрузчика: когда, сколько получено, что не удалось.
-- Без него «загрузка идёт» — утверждение без доказательства (I-14).
CREATE TABLE IF NOT EXISTS science_import_runs (
    id           TEXT PRIMARY KEY,
    source       TEXT NOT NULL,
    started_at   TEXT NOT NULL,
    finished_at  TEXT,
    status       TEXT NOT NULL,          -- running|ok|partial|failed
    received     INTEGER NOT NULL DEFAULT 0,
    saved        INTEGER NOT NULL DEFAULT 0,
    failed       INTEGER NOT NULL DEFAULT 0,
    note         TEXT,
    CHECK (status IN ('running', 'ok', 'partial', 'failed'))
);
