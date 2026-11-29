-- Обработка 006: список AuthorID организации, полученный сервисом 013 eLIBRARY.
--
-- Зачем отдельная таблица: демо-идентификаторы в science_person_ids не должны
-- уходить в eLIBRARY — ошибочные запросы идут в общий зачёт лицензии. Список
-- организации (до 200 авторов) хранится здесь, и --sync опрашивает только его.

CREATE TABLE IF NOT EXISTS science_elibrary_authors (
    author_id    TEXT PRIMARY KEY,
    org_id       TEXT NOT NULL,
    collected_at TEXT NOT NULL,
    raw          TEXT
);

CREATE INDEX IF NOT EXISTS ix_elibrary_authors_org
    ON science_elibrary_authors(org_id, collected_at DESC);
