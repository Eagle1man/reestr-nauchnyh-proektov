# -*- coding: utf-8 -*-
"""M9: напоминания, очередь, доставка и подписанный календарь.

Проверяются ровно те свойства, которые нельзя увидеть по коду:
идемпотентность очереди, claim-guard доставки, отсутствие секретов в БД/API,
ротация ICS-ссылки и расширение /api/reminders без изменения старых полей.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from app.db import execute, query, query_one
from app.services import notifications

PROJECT_DIR = Path(__file__).resolve().parents[2]


def _make_publication_task(user_id: str, *, due: str) -> str:
    manuscript_id = notifications.new_id()
    task_id = notifications.new_id()
    now = notifications.now_iso()
    execute(
        "INSERT INTO publication_manuscripts (id, title, article_type, language,"
        " status, round, double_blind, created_by, created_at, updated_at)"
        " VALUES (?, 'Рукопись для напоминания', 'article', 'ru', 'draft', 1, 1, ?, ?, ?)",
        (manuscript_id, user_id, now, now),
    )
    execute(
        "INSERT INTO publication_manuscript_tasks"
        " (id, manuscript_id, kind, title, due_at, status, created_at)"
        " VALUES (?, ?, 'revision', 'Подготовить ревизию', ?, 'open', ?)",
        (task_id, manuscript_id, due, now),
    )
    return task_id


def _make_review(project_id: str, person_id: str, *, due: str) -> str:
    review_id = notifications.new_id()
    now = notifications.now_iso()
    execute(
        "INSERT INTO reviews (id, project_id, object_type, stage, expert_person_id,"
        " assigned_at, due_at, created_at) VALUES (?, ?, 'project', 'preliminary',"
        " ?, ?, ?, ?)",
        (review_id, project_id, person_id, now, due, now),
    )
    return review_id


def _enable_email_channel(api) -> None:
    response = api.put("/api/notifications/settings", login="admin", json={
        "email": {"enabled": True, "config": {"from_address": "noreply@iubip.test"}},
    })
    assert response.status_code == 200, response.text


def _seed_items(users, project, make_milestone) -> None:
    make_milestone(
        project["id"], responsible_person_id=users["leader1"].person_id,
        planned_date="2026-11-20", created_by=users["leader1"].id,
        title="Просроченная точка",
    )
    _make_review(project["id"], users["expert1"].person_id, due="2026-11-25")
    _make_publication_task(users["leader1"].id, due="2026-11-26")


def test_migration_seeds_five_rules_and_no_channels(client) -> None:
    rules = query("SELECT code, enabled FROM notification_rules ORDER BY code")
    assert [row["code"] for row in rules] == [
        "completeness_overdue", "milestone_due", "publication_task_due",
        "review_due", "risk_signal",
    ]
    assert all(row["enabled"] == 1 for row in rules)
    # Получатели не засеваются: установка не должна рассылать письма сама себе.
    assert query("SELECT COUNT(*) AS n FROM notification_channels")[0]["n"] == 0


def test_queue_is_idempotent(api, users, project, make_milestone) -> None:
    _seed_items(users, project, make_milestone)
    _enable_email_channel(api)

    first = notifications.queue(now="2026-12-01T09:00:00+03:00")
    assert first["queued"] >= 3, first
    total = query("SELECT COUNT(*) AS n FROM notification_outbox")[0]["n"]
    assert total == first["queued"]

    second = notifications.queue(now="2026-12-01T09:05:00+03:00")
    assert second["queued"] == 0
    assert query("SELECT COUNT(*) AS n FROM notification_outbox")[0]["n"] == total

    keys = [row["dedupe_key"] for row in query(
        "SELECT dedupe_key FROM notification_outbox")]
    assert len(keys) == len(set(keys))


def test_dispatch_claim_guard_skips_without_config(
        api, users, project, make_milestone, monkeypatch) -> None:
    _seed_items(users, project, make_milestone)
    _enable_email_channel(api)
    notifications.queue(now="2026-12-01T09:00:00+03:00")

    # Канал включён, но SMTP_HOST не задан: доставка обязана пометить skipped.
    for name in ("SMTP_HOST", "SMTP_PORT", "SMTP_FROM", "SMTP_USER",
                 "SMTP_PASSWORD", "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("NOTIFICATIONS_ENABLED", "true")

    first = notifications.dispatch(limit=10)
    assert first["sent"] == 0
    assert first["skipped"] >= 1
    assert first["failed"] == 0
    statuses = {row["status"] for row in query(
        "SELECT status FROM notification_outbox")}
    assert statuses == {"skipped"}

    # Повторный запуск не отправляет и не меняет уже обработанные строки.
    second = notifications.dispatch(limit=10)
    assert second["sent"] == 0 and second["skipped"] == 0
    assert query("SELECT COUNT(*) AS n FROM notification_outbox"
                 " WHERE status = 'queued'")[0]["n"] == 0


def test_dispatch_disabled_by_default(api, users, project, make_milestone,
                                      monkeypatch) -> None:
    _seed_items(users, project, make_milestone)
    _enable_email_channel(api)
    notifications.queue(now="2026-12-01T09:00:00+03:00")
    monkeypatch.delenv("NOTIFICATIONS_ENABLED", raising=False)

    result = notifications.dispatch(limit=10)
    assert result["status"] == "disabled"
    assert query("SELECT COUNT(*) AS n FROM notification_outbox"
                 " WHERE status = 'queued'")[0]["n"] > 0


def test_settings_reject_and_never_store_secrets(api, users, monkeypatch) -> None:
    monkeypatch.setenv("SMTP_PASSWORD", "SuperSecret-Value-9x")
    rejected = api.put("/api/notifications/settings", login="admin", json={
        "email": {"enabled": True,
                  "config": {"smtp_password": "SuperSecret-Value-9x"}},
    })
    assert rejected.status_code == 400, rejected.text
    assert "окружении" in rejected.json()["detail"]

    accepted = api.put("/api/notifications/settings", login="admin", json={
        "email": {"enabled": True, "config": {
            "from_address": "noreply@iubip.test",
            "smtp_port": 2525,
            "use_tls": True,
        }},
        "telegram": {"enabled": False, "config": {"chat_id": "123456"}},
    })
    assert accepted.status_code == 200, accepted.text

    body = api.get("/api/notifications/settings", login="admin").text
    assert "SuperSecret-Value-9x" not in body
    stored = " ".join(
        str(row["config_json"]) for row in
        query("SELECT config_json FROM notification_channels"))
    assert "SuperSecret-Value-9x" not in stored
    assert "password" not in stored.lower()
    assert "token" not in stored.lower()


def test_test_queue_and_deliveries_do_not_leak_secrets(api, users, monkeypatch) -> None:
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123456:BotSecretToken")
    response = api.put("/api/notifications/settings", login="admin", json={
        "telegram": {"enabled": True, "config": {"chat_id": "987654"}},
    })
    assert response.status_code == 200, response.text

    queued = api.post("/api/notifications/test-queue", login="admin")
    assert queued.status_code == 200, queued.text
    assert queued.json()["queued"] == 1

    deliveries = api.get("/api/notifications/deliveries", login="admin")
    assert deliveries.status_code == 200
    assert "BotSecretToken" not in deliveries.text
    assert deliveries.json()["items"][0]["status"] == "queued"


def test_ics_rotation_invalidates_old_link(api, users, project, make_milestone) -> None:
    make_milestone(
        project["id"], responsible_person_id=users["leader1"].person_id,
        planned_date="2026-12-10", created_by=users["leader1"].id,
        title="Будущая точка",
    )
    rotated = api.post("/api/notifications/ics/rotate", login="admin")
    assert rotated.status_code == 200, rotated.text
    first_url = rotated.json()["url"]
    first_token = parse_qs(urlparse(first_url).query)["token"][0]

    feed = api.client.get(first_url)
    assert feed.status_code == 200
    assert "text/calendar" in feed.headers["content-type"]
    assert "BEGIN:VCALENDAR" in feed.text
    assert "Будущая точка" in feed.text

    bad = api.client.get("/api/calendar/feed.ics?token=not-a-token")
    assert bad.status_code == 404

    second = api.post("/api/notifications/ics/rotate", login="admin")
    assert second.status_code == 200
    old = api.client.get(f"/api/calendar/feed.ics?token={first_token}")
    assert old.status_code == 404
    new_url = second.json()["url"]
    assert api.client.get(new_url).status_code == 200


def test_reminders_extended_without_changing_existing_fields(
        api, users, project, make_milestone) -> None:
    _seed_items(users, project, make_milestone)
    response = api.get("/api/reminders", login="leader1")
    assert response.status_code == 200, response.text
    body = response.json()
    assert set(body) >= {"items", "counts", "note"}
    assert set(body["counts"]) == {"critical", "high", "normal"}
    kinds = {item["kind"] for item in body["items"]}
    assert "milestone" in kinds
    assert "publication_task" in kinds

    milestone = next(item for item in body["items"] if item["kind"] == "milestone")
    assert {"severity", "title", "detail", "due_at", "link", "project_id"} <= set(milestone)
    task = next(item for item in body["items"] if item["kind"] == "publication_task")
    assert task["link"] == "/manuscripts"


def test_calendar_token_is_redacted_from_access_log() -> None:
    import logging

    from app.api.calendar import _RedactCalendarToken

    record = logging.LogRecord(
        "uvicorn.access", logging.INFO, __file__, 1,
        '%s - "%s %s" %d',
        ("127.0.0.1", "GET",
         "/api/calendar/feed.ics?token=abc.def.secret", 200), None,
    )
    assert _RedactCalendarToken().filter(record) is True
    assert "abc.def.secret" not in str(record.args)
    assert "token=***" in str(record.args)


def test_admin_only_and_disabled_manual_run(api, users) -> None:
    for login in ("leader1", "curator", "expert1", "outsider"):
        assert api.get("/api/notifications/settings", login=login).status_code == 403
        assert api.get("/api/notifications/rules", login=login).status_code == 403
        assert api.post("/api/notifications/run", login=login,
                        json={"mode": "queue"}).status_code == 403

    disabled = api.post("/api/notifications/run", login="admin",
                        json={"mode": "queue"})
    assert disabled.status_code == 409
    assert "NOTIFICATIONS_ENABLED" in disabled.json()["detail"]

    dry = api.post("/api/notifications/run", login="admin",
                   json={"mode": "all", "dry_run": True})
    assert dry.status_code == 200, dry.text
    assert dry.json()["dry_run"] is True


def test_cli_is_safe_by_default(db_path) -> None:
    env = {
        **os.environ,
        "DEBUG": "true",
        "DATABASE_PATH": str(db_path),
        "PYTHONPATH": str(PROJECT_DIR / "backend"),
        "NOTIFICATIONS_ENABLED": "false",
    }
    script = PROJECT_DIR / "backend" / "scripts" / "notifications_run.py"

    dry = subprocess.run(
        [sys.executable, str(script), "--all", "--dry-run"],
        cwd=str(PROJECT_DIR), env=env, capture_output=True, text=True, timeout=120,
    )
    assert dry.returncode == 0, (dry.stdout, dry.stderr)
    assert "queue:" in dry.stdout

    blocked = subprocess.run(
        [sys.executable, str(script), "--all"],
        cwd=str(PROJECT_DIR), env=env, capture_output=True, text=True, timeout=120,
    )
    assert blocked.returncode == 2
    assert "NOTIFICATIONS_ENABLED=false" in blocked.stderr
