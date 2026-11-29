-- Обратная связь: ошибки, предложения и вопросы пользователей (M-09).
--
-- ЗАЧЕМ. Кнопка «Сообщить разработчику» собирала отчёт только на машине
-- пользователя: чтобы что-то исправить, текст нужно было переслать вручную,
-- а сами обращения нигде не накапливались. Теперь отчёт можно сохранить в
-- системе: он ложится в эту таблицу и доступен администратору.
--
-- ЧЕГО ЗДЕСЬ НЕТ. Никакой внешней отправки: данные остаются в базе вуза.
-- Пользователь по-прежнему видит текст и сам решает, отправлять ли его.
--
-- Статусы: new → in_progress → fixed | rejected. Решение и комментарий
-- разработчика хранятся в resolution, чтобы по журналу было видно, что уже
-- разобрано, а что нет.

CREATE TABLE IF NOT EXISTS feedback_reports (
    id            TEXT PRIMARY KEY,
    created_at    TEXT NOT NULL,
    updated_at    TEXT NOT NULL,
    user_id       TEXT REFERENCES users(id) ON DELETE SET NULL,
    login         TEXT,
    roles         TEXT,                 -- JSON-массив ролей на момент отправки
    kind          TEXT NOT NULL DEFAULT 'error',
    note          TEXT NOT NULL,
    report_text   TEXT NOT NULL,
    page_url      TEXT,
    user_agent    TEXT,
    app_version   TEXT,
    client_errors TEXT,                 -- JSON: ошибки, записанные браузером
    server_errors TEXT,                 -- текст/JSON: ошибки сервера
    status        TEXT NOT NULL DEFAULT 'new',
    resolution    TEXT,
    CHECK (kind IN ('error', 'idea', 'question', 'other')),
    CHECK (status IN ('new', 'in_progress', 'fixed', 'rejected'))
);
CREATE INDEX IF NOT EXISTS ix_feedback_created
    ON feedback_reports(created_at DESC);
CREATE INDEX IF NOT EXISTS ix_feedback_status
    ON feedback_reports(status, created_at DESC);
