-- Самостоятельная регистрация (мероприятие 18.12.2026): поля профиля для /register.
-- По одному ALTER на колонку (SQLite).

ALTER TABLE persons ADD COLUMN department TEXT;
ALTER TABLE persons ADD COLUMN phone TEXT;
ALTER TABLE persons ADD COLUMN academic_title TEXT;
