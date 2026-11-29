-- M9: напоминания и уведомления.
--
-- Секреты (пароль SMTP, токен Telegram, ключ подписи ICS) в этих таблицах НЕ
-- хранятся: они приходят только из окружения. config_json содержит лишь
-- несекретные параметры канала (адрес отправителя, хост, порт, chat_id).
--
-- Каналы намеренно не засеваются: получателей добавляет администратор.
-- Иначе установка «из коробки» начинала бы рассылать письма на выдуманные
-- адреса. Правила засеваются выключенными для отправки по умолчанию:
-- NOTIFICATIONS_ENABLED=false останавливает весь конвейер.

CREATE TABLE IF NOT EXISTS notification_channels (
    id          TEXT PRIMARY KEY,
    kind        TEXT NOT NULL CHECK (kind IN ('email', 'telegram')),
    title       TEXT NOT NULL,
    enabled     INTEGER NOT NULL DEFAULT 0,
    config_json TEXT NOT NULL DEFAULT '{}',
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL,
    UNIQUE (kind)
);

CREATE INDEX IF NOT EXISTS ix_notification_channels_enabled
    ON notification_channels(enabled, kind);

CREATE TABLE IF NOT EXISTS notification_rules (
    code        TEXT PRIMARY KEY,
    title       TEXT NOT NULL,
    description TEXT,
    severity    TEXT NOT NULL DEFAULT 'normal'
                CHECK (severity IN ('critical', 'high', 'normal')),
    lead_days   INTEGER NOT NULL DEFAULT 0,
    enabled     INTEGER NOT NULL DEFAULT 1,
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS notification_outbox (
    id                 TEXT PRIMARY KEY,
    rule_code          TEXT NOT NULL,
    channel_id         TEXT,
    channel_kind       TEXT NOT NULL,
    recipient_user_id  TEXT,
    recipient_email    TEXT,
    recipient_telegram TEXT,
    entity_type        TEXT NOT NULL,
    entity_id          TEXT NOT NULL,
    title              TEXT NOT NULL,
    body               TEXT,
    due_at             TEXT,
    slot_date          TEXT,
    dedupe_key         TEXT NOT NULL UNIQUE,
    status             TEXT NOT NULL DEFAULT 'queued'
                       CHECK (status IN ('queued','sending','sent','failed','skipped','dry_run')),
    attempts           INTEGER NOT NULL DEFAULT 0,
    last_error         TEXT,
    created_at         TEXT NOT NULL,
    updated_at         TEXT NOT NULL,
    claimed_at         TEXT,
    sent_at            TEXT
);

CREATE INDEX IF NOT EXISTS ix_notification_outbox_status
    ON notification_outbox(status, created_at);
CREATE INDEX IF NOT EXISTS ix_notification_outbox_recipient
    ON notification_outbox(recipient_user_id, created_at DESC);
CREATE INDEX IF NOT EXISTS ix_notification_outbox_channel
    ON notification_outbox(channel_id, status);

CREATE TABLE IF NOT EXISTS notification_runs (
    id          TEXT PRIMARY KEY,
    mode        TEXT NOT NULL,
    dry_run     INTEGER NOT NULL DEFAULT 0,
    status      TEXT NOT NULL DEFAULT 'running'
                CHECK (status IN ('running','ok','error','disabled')),
    queued      INTEGER NOT NULL DEFAULT 0,
    sent        INTEGER NOT NULL DEFAULT 0,
    skipped     INTEGER NOT NULL DEFAULT 0,
    failed      INTEGER NOT NULL DEFAULT 0,
    error       TEXT,
    created_by  TEXT,
    started_at  TEXT NOT NULL,
    finished_at TEXT
);

CREATE INDEX IF NOT EXISTS ix_notification_runs_started
    ON notification_runs(started_at DESC);

-- Правила соответствуют пяти видам напоминаний M9. lead_days — за сколько
-- РАБОЧИХ дней до срока начинать напоминать (слот считается по московскому
-- календарю). Для completeness_overdue срок уже вычислен в сервисе, поэтому
-- lead_days=0.
INSERT OR IGNORE INTO notification_rules
    (code, title, description, severity, lead_days, enabled, created_at, updated_at)
VALUES
    ('review_due',
     'Срок экспертного заключения',
     'Назначенный эксперт не завершил заключение; срок 10 рабочих дней (п.5.5).',
     'high', 2, 1, strftime('%Y-%m-%dT%H:%M:%SZ','now'), strftime('%Y-%m-%dT%H:%M:%SZ','now')),
    ('milestone_due',
     'Срок контрольной точки',
     'Контрольная точка проекта не завершена к плановой дате (FR-12, п.5.4).',
     'high', 3, 1, strftime('%Y-%m-%dT%H:%M:%SZ','now'), strftime('%Y-%m-%dT%H:%M:%SZ','now')),
    ('publication_task_due',
     'Срок задачи публикационного цикла',
     'Открытая задача рукописи приближается к сроку или просрочена (M4).',
     'normal', 2, 1, strftime('%Y-%m-%dT%H:%M:%SZ','now'), strftime('%Y-%m-%dT%H:%M:%SZ','now')),
    ('completeness_overdue',
     'Просрочена проверка комплектности',
     'Карточка ждёт проверки комплектности дольше 3 рабочих дней (п.5.5).',
     'high', 0, 1, strftime('%Y-%m-%dT%H:%M:%SZ','now'), strftime('%Y-%m-%dT%H:%M:%SZ','now')),
    ('risk_signal',
     'Сигнал индикатора риска',
     'У проекта жёлтый или красный индикатор; требуется реакция по п.5.4.',
     'critical', 0, 1, strftime('%Y-%m-%dT%H:%M:%SZ','now'), strftime('%Y-%m-%dT%H:%M:%SZ','now'));
