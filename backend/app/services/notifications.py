# -*- coding: utf-8 -*-
"""M9: сбор напоминаний, идемпотентная очередь и безопасная отправка.

Модуль решает три задачи:

1. собрать открытые элементы, по которым нужен срок (экспертизы, контрольные
   точки, задачи публикационного цикла, проверка комплектности, сигналы риска);
2. положить их в outbox ровно один раз — ключ ``dedupe_key`` уникален, повторный
   запуск не создаёт дублей;
3. отправить очередь через канал доставки, заранее «застолбив» строку
   (status='sending'), чтобы два параллельных запуска не отправили два письма.

Секреты здесь не читаются из БД и не пишутся в неё: доступы SMTP/Telegram —
только из окружения (см. notification_delivery.py).
"""
from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from typing import Any

from ..config import env_bool
from ..db import execute, query, query_one
from ..domain.risk import required_response
from ..domain.taxonomy import RISK_TITLES
from ..utils import (
    MOSCOW, add_working_days, new_id, now_iso, now_msk, to_date, to_datetime,
)
from . import notification_delivery

RULE_REVIEW_DUE = "review_due"
RULE_MILESTONE_DUE = "milestone_due"
RULE_PUBLICATION_TASK_DUE = "publication_task_due"
RULE_COMPLETENESS_OVERDUE = "completeness_overdue"
RULE_RISK_SIGNAL = "risk_signal"

RULE_CODES = (
    RULE_REVIEW_DUE, RULE_MILESTONE_DUE, RULE_PUBLICATION_TASK_DUE,
    RULE_COMPLETENESS_OVERDUE, RULE_RISK_SIGNAL,
)

#: Срок проверки комплектности — 3 рабочих дня (п.5.5).
COMPLETENESS_DAYS = 3
#: Срок реакции на индикатор риска — 5 рабочих дней (п.5.4).
RISK_RESPONSE_DAYS = 5

MAX_ERROR_LEN = 500


def enabled() -> bool:
    """Общий выключатель. По умолчанию выключен — безопасная установка."""
    return env_bool("NOTIFICATIONS_ENABLED", False)


def parse_now(value: str | datetime | date | None) -> datetime:
    """Момент запуска в московском времени; нужен для --now и тестов."""
    if value is None:
        return now_msk()
    if isinstance(value, datetime):
        parsed = value if value.tzinfo else value.replace(tzinfo=MOSCOW)
        return parsed.astimezone(MOSCOW)
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day, tzinfo=MOSCOW)
    parsed = to_datetime(str(value))
    if parsed is None:
        raise ValueError(f"Не удалось разобрать дату/время: {value!r}")
    return parsed.astimezone(MOSCOW)


def _loads(value: str | None, default: Any) -> Any:
    try:
        parsed = json.loads(value or "")
    except (TypeError, ValueError):
        return default
    return parsed


def _dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


# ---------------------------------------------------------------------------
#  Настройки в таблице settings (несекретные параметры и счётчик ротации ICS)
# ---------------------------------------------------------------------------

def setting_get(key: str, default: str | None = None) -> str | None:
    row = query_one("SELECT value FROM settings WHERE key = ?", (key,))
    return row["value"] if row else default


def setting_set(key: str, value: str, actor_id: str | None = None) -> None:
    execute(
        "INSERT INTO settings (key, value, updated_at, updated_by) VALUES (?, ?, ?, ?)"
        " ON CONFLICT(key) DO UPDATE SET value = excluded.value,"
        " updated_at = excluded.updated_at, updated_by = excluded.updated_by",
        (key, value, now_iso(), actor_id),
    )


# ---------------------------------------------------------------------------
#  Каналы и правила
# ---------------------------------------------------------------------------

def _channel(row) -> dict:
    item = dict(row)
    item["config"] = _loads(item.pop("config_json", "{}"), {})
    item["enabled"] = bool(item.get("enabled"))
    return item


def channels(*, only_enabled: bool = False) -> list[dict]:
    sql = "SELECT * FROM notification_channels"
    params: tuple = ()
    if only_enabled:
        sql += " WHERE enabled = 1"
    sql += " ORDER BY kind"
    return [_channel(row) for row in query(sql, params)]


def channel(kind: str) -> dict | None:
    row = query_one("SELECT * FROM notification_channels WHERE kind = ?", (kind,))
    return _channel(row) if row else None


def save_channel(kind: str, *, title: str, enabled: bool, config: dict,
                 actor_id: str | None = None) -> dict:
    """Создать/обновить канал. config обязан быть несекретным (проверяет API)."""
    now = now_iso()
    existing = channel(kind)
    if existing is None:
        execute(
            "INSERT INTO notification_channels"
            " (id, kind, title, enabled, config_json, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (new_id(), kind, title, 1 if enabled else 0, _dumps(config), now, now),
        )
    else:
        execute(
            "UPDATE notification_channels SET title = ?, enabled = ?, config_json = ?,"
            " updated_at = ? WHERE kind = ?",
            (title, 1 if enabled else 0, _dumps(config), now, kind),
        )
    return channel(kind) or {}


def rules() -> list[dict]:
    return [dict(row) for row in query("SELECT * FROM notification_rules ORDER BY code")]


def rule(code: str) -> dict | None:
    row = query_one("SELECT * FROM notification_rules WHERE code = ?", (code,))
    return dict(row) if row else None


def save_rule(code: str, *, enabled: bool | None = None,
              lead_days: int | None = None) -> dict:
    if rule(code) is None:
        raise ValueError("Правило не найдено")
    sets: list[str] = []
    params: list[Any] = []
    if enabled is not None:
        sets.append("enabled = ?")
        params.append(1 if enabled else 0)
    if lead_days is not None:
        sets.append("lead_days = ?")
        params.append(max(0, int(lead_days)))
    if sets:
        sets.append("updated_at = ?")
        params.append(now_iso())
        params.append(code)
        execute(f"UPDATE notification_rules SET {', '.join(sets)} WHERE code = ?",
                tuple(params))
    return rule(code) or {}


# ---------------------------------------------------------------------------
#  Сбор открытых элементов
# ---------------------------------------------------------------------------

def _user_by_person(person_id: str | None) -> tuple[str | None, str | None]:
    if not person_id:
        return None, None
    row = query_one(
        "SELECT id, email FROM users WHERE person_id = ? AND is_active = 1"
        " ORDER BY created_at LIMIT 1", (person_id,))
    return (row["id"], row["email"]) if row else (None, None)


def _user_by_id(user_id: str | None) -> tuple[str | None, str | None]:
    if not user_id:
        return None, None
    row = query_one("SELECT id, email FROM users WHERE id = ? AND is_active = 1",
                    (user_id,))
    return (row["id"], row["email"]) if row else (None, None)


def _working_days_before(start: date, days: int) -> date:
    """Дата за N рабочих дней до start (add_working_days умеет только вперёд)."""
    current = start
    remaining = max(0, int(days))
    while remaining > 0:
        current -= timedelta(days=1)
        if current.weekday() < 5:
            remaining -= 1
    return current


def slot_date(due: date, lead_days: int) -> date:
    """Дата, с которой напоминание считается наступившим (рабочие дни, МСК)."""
    if lead_days <= 0:
        return due
    return _working_days_before(due, lead_days)


def _item(*, rule_code: str, entity_type: str, entity_id: str, title: str,
          body: str, due: date | None, lead_days: int, severity: str,
          recipient_user_id: str | None, recipient_email: str | None) -> dict:
    slot = slot_date(due, lead_days) if due else None
    return {
        "rule_code": rule_code,
        "entity_type": entity_type,
        "entity_id": entity_id,
        "title": title,
        "body": body,
        "due_at": due.isoformat() if due else None,
        "slot_date": slot.isoformat() if slot else None,
        "severity": severity,
        "recipient_user_id": recipient_user_id,
        "recipient_email": recipient_email,
    }


def _collect_reviews(rule_row: dict) -> list[dict]:
    items = []
    for row in query(
        "SELECT r.id, r.due_at, r.project_id, p.code, p.title AS project_title,"
        " r.expert_person_id"
        " FROM reviews r JOIN projects p ON p.id = r.project_id"
        " WHERE r.finalized_at IS NULL AND r.recused_at IS NULL"
        " AND r.due_at IS NOT NULL AND r.due_at <> ''"
        " AND p.archived_at IS NULL ORDER BY r.due_at"):
        due = to_date(row["due_at"])
        if due is None:
            continue
        user_id, email = _user_by_person(row["expert_person_id"])
        items.append(_item(
            rule_code=RULE_REVIEW_DUE, entity_type="review", entity_id=row["id"],
            title=f"Экспертное заключение: {row['code']}",
            body=(f"Проект «{row['project_title']}». Заключение не завершено; "
                  f"срок {due.strftime('%d.%m.%Y')} (10 рабочих дней, п.5.5)."),
            due=due, lead_days=int(rule_row["lead_days"] or 0),
            severity=rule_row["severity"], recipient_user_id=user_id,
            recipient_email=email,
        ))
    return items


def _collect_milestones(rule_row: dict) -> list[dict]:
    items = []
    for row in query(
        "SELECT m.id, m.title, m.planned_date, m.project_id,"
        " COALESCE(m.responsible_person_id, p.leader_person_id) AS person_id,"
        " p.code, p.title AS project_title"
        " FROM milestones m JOIN projects p ON p.id = m.project_id"
        " WHERE m.archived_at IS NULL AND p.archived_at IS NULL"
        " AND m.status NOT IN ('done','cancelled')"
        " AND m.planned_date IS NOT NULL AND m.planned_date <> ''"
        " ORDER BY m.planned_date"):
        due = to_date(row["planned_date"])
        if due is None:
            continue
        user_id, email = _user_by_person(row["person_id"])
        items.append(_item(
            rule_code=RULE_MILESTONE_DUE, entity_type="milestone", entity_id=row["id"],
            title=f"Контрольная точка: {row['code']}",
            body=(f"Проект «{row['project_title']}». «{row['title']}» — "
                  f"плановый срок {due.strftime('%d.%m.%Y')}."),
            due=due, lead_days=int(rule_row["lead_days"] or 0),
            severity=rule_row["severity"], recipient_user_id=user_id,
            recipient_email=email,
        ))
    return items


def _collect_publication_tasks(rule_row: dict) -> list[dict]:
    items = []
    for row in query(
        "SELECT t.id, t.title, t.due_at, t.manuscript_id, m.title AS manuscript_title,"
        " m.created_by AS user_id"
        " FROM publication_manuscript_tasks t"
        " JOIN publication_manuscripts m ON m.id = t.manuscript_id"
        " WHERE t.status = 'open' AND t.due_at IS NOT NULL AND t.due_at <> ''"
        " ORDER BY t.due_at"):
        due = to_date(row["due_at"])
        if due is None:
            continue
        user_id, email = _user_by_id(row["user_id"])
        items.append(_item(
            rule_code=RULE_PUBLICATION_TASK_DUE, entity_type="publication_task",
            entity_id=row["id"],
            title="Задача публикационного цикла",
            body=(f"«{row['manuscript_title']}»: {row['title']}; "
                  f"срок {due.strftime('%d.%m.%Y')}."),
            due=due, lead_days=int(rule_row["lead_days"] or 0),
            severity=rule_row["severity"], recipient_user_id=user_id,
            recipient_email=email,
        ))
    return items


def _collect_completeness(rule_row: dict) -> list[dict]:
    items = []
    for row in query(
        "SELECT p.id, p.code, p.title,"
        " COALESCE(p.status_changed_at, p.updated_at, p.created_at) AS changed_at,"
        " p.leader_person_id"
        " FROM projects p WHERE p.archived_at IS NULL AND p.status = 'ST-02'"):
        base = to_date(row["changed_at"])
        if base is None:
            continue
        due = add_working_days(base, COMPLETENESS_DAYS)
        user_id, email = _user_by_person(row["leader_person_id"])
        items.append(_item(
            rule_code=RULE_COMPLETENESS_OVERDUE, entity_type="project",
            entity_id=row["id"],
            title=f"Проверка комплектности: {row['code']}",
            body=(f"Карточка «{row['title']}» ждёт проверки с "
                  f"{base.strftime('%d.%m.%Y')}; срок — 3 рабочих дня (п.5.5)."),
            due=due, lead_days=int(rule_row["lead_days"] or 0),
            severity=rule_row["severity"], recipient_user_id=user_id,
            recipient_email=email,
        ))
    return items


def _collect_risks(rule_row: dict) -> list[dict]:
    items = []
    for row in query(
        "SELECT p.id, p.code, p.title, p.risk_level,"
        " COALESCE(p.risk_changed_at, p.updated_at, p.created_at) AS changed_at,"
        " p.leader_person_id"
        " FROM projects p WHERE p.archived_at IS NULL"
        " AND p.risk_level IN ('yellow','red')"
        " AND p.status NOT IN ('ST-11','ST-12') ORDER BY p.risk_level, p.code"):
        base = to_date(row["changed_at"])
        if base is None:
            continue
        level = row["risk_level"]
        action = required_response(level)
        due = add_working_days(base, action["days"] or RISK_RESPONSE_DAYS)
        user_id, email = _user_by_person(row["leader_person_id"])
        items.append(_item(
            rule_code=RULE_RISK_SIGNAL, entity_type="project", entity_id=row["id"],
            title=f"{RISK_TITLES.get(level, level)} риск: {row['code']}",
            body=(f"Проект «{row['title']}». {action['action']}. "
                  f"Срок реакции — {due.strftime('%d.%m.%Y')}."),
            due=due, lead_days=int(rule_row["lead_days"] or 0),
            severity=rule_row["severity"], recipient_user_id=user_id,
            recipient_email=email,
        ))
    return items


def collect(*, now: str | datetime | date | None = None,
            only_due: bool = True) -> list[dict]:
    """Открытые элементы по всем включённым правилам.

    only_due=True отбирает только те, чей слот уже наступил (для очереди).
    Календарь ICS запрашивает only_due=False и показывает будущие сроки.
    """
    current = parse_now(now)
    today = current.date()
    by_code = {row["code"]: row for row in rules() if row["enabled"]}
    items: list[dict] = []
    collectors = {
        RULE_REVIEW_DUE: _collect_reviews,
        RULE_MILESTONE_DUE: _collect_milestones,
        RULE_PUBLICATION_TASK_DUE: _collect_publication_tasks,
        RULE_COMPLETENESS_OVERDUE: _collect_completeness,
        RULE_RISK_SIGNAL: _collect_risks,
    }
    for code, collector in collectors.items():
        rule_row = by_code.get(code)
        if rule_row is None:
            continue
        for item in collector(rule_row):
            if only_due and item["slot_date"] and item["slot_date"] > today.isoformat():
                continue
            items.append(item)
    items.sort(key=lambda i: (i["due_at"] or "9999-12-31", i["rule_code"], i["entity_id"]))
    return items


# ---------------------------------------------------------------------------
#  Очередь
# ---------------------------------------------------------------------------

def _start_run(mode: str, *, dry_run: bool, actor_id: str | None) -> str:
    run_id = new_id()
    execute(
        "INSERT INTO notification_runs (id, mode, dry_run, status, created_by,"
        " started_at) VALUES (?, ?, ?, 'running', ?, ?)",
        (run_id, mode, 1 if dry_run else 0, actor_id, now_iso()),
    )
    return run_id


def _finish_run(run_id: str, *, status: str, queued: int = 0, sent: int = 0,
                skipped: int = 0, failed: int = 0, error: str | None = None) -> None:
    execute(
        "UPDATE notification_runs SET status = ?, queued = ?, sent = ?, skipped = ?,"
        " failed = ?, error = ?, finished_at = ? WHERE id = ?",
        (status, queued, sent, skipped, failed,
         notification_delivery.sanitize(error)[:MAX_ERROR_LEN] if error else None,
         now_iso(), run_id),
    )


def _dedupe(rule_code: str, entity_type: str, entity_id: str,
            due_at: str | None, channel_id: str) -> str:
    return f"{rule_code}|{entity_type}|{entity_id}|{due_at or ''}|{channel_id}"


def queue(*, now: str | datetime | date | None = None, dry_run: bool = False,
          limit: int = 500, actor_id: str | None = None) -> dict:
    """Собрать очередь. Повторный запуск не создаёт дублей (UNIQUE dedupe_key)."""
    current = parse_now(now)
    run_id = _start_run("queue", dry_run=dry_run, actor_id=actor_id)
    try:
        items = collect(now=current, only_due=True)
        channel_rows = channels(only_enabled=True)
        rule_map = {row["code"]: row for row in rules()}
        queued = skipped = 0
        inserted_ids: list[str] = []
        if not channel_rows:
            _finish_run(run_id, status="ok", queued=0, skipped=0,
                        error="Каналы уведомлений не настроены")
            return {"run_id": run_id, "mode": "queue", "dry_run": dry_run,
                    "candidates": len(items), "queued": 0, "skipped": 0,
                    "channels": 0,
                    "note": "Каналы не настроены: очередь пуста"}

        for item in items:
            rule_row = rule_map.get(item["rule_code"])
            if rule_row is None or not rule_row["enabled"]:
                continue
            for channel_row in channel_rows:
                if queued >= limit:
                    break
                kind = channel_row["kind"]
                target_email = item["recipient_email"] if kind == "email" else None
                target_telegram = (channel_row.get("config") or {}).get("chat_id") \
                    if kind == "telegram" else None
                if kind == "email" and not target_email:
                    skipped += 1
                    continue
                if kind == "telegram" and not target_telegram:
                    skipped += 1
                    continue
                dedupe_key = _dedupe(item["rule_code"], item["entity_type"],
                                     item["entity_id"], item["due_at"],
                                     channel_row["id"])
                if dry_run:
                    row = query_one(
                        "SELECT id FROM notification_outbox WHERE dedupe_key = ?",
                        (dedupe_key,))
                    if row is None:
                        queued += 1
                    else:
                        skipped += 1
                    continue
                outbox_id = new_id()
                cursor = execute(
                    "INSERT OR IGNORE INTO notification_outbox"
                    " (id, rule_code, channel_id, channel_kind, recipient_user_id,"
                    " recipient_email, recipient_telegram, entity_type, entity_id,"
                    " title, body, due_at, slot_date, dedupe_key, status, created_at,"
                    " updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,"
                    " 'queued', ?, ?)",
                    (outbox_id, item["rule_code"], channel_row["id"], kind,
                     item["recipient_user_id"], target_email, target_telegram,
                     item["entity_type"], item["entity_id"], item["title"],
                     item["body"], item["due_at"], item["slot_date"], dedupe_key,
                     now_iso(), now_iso()),
                )
                if cursor.rowcount:
                    queued += 1
                    inserted_ids.append(outbox_id)
                else:
                    skipped += 1
            if queued >= limit:
                break
        _finish_run(run_id, status="ok", queued=queued, skipped=skipped)
        return {"run_id": run_id, "mode": "queue", "dry_run": dry_run,
                "candidates": len(items), "queued": queued, "skipped": skipped,
                "channels": len(channel_rows), "ids": inserted_ids[:50],
                "note": "Повторный запуск не создаёт дублей: ключ dedupe_key уникален"}
    except Exception as exc:  # noqa: BLE001 — журнал запуска должен закрыться
        _finish_run(run_id, status="error", error=f"{type(exc).__name__}: {exc}")
        raise


def queue_test(actor) -> dict:
    """Положить одно пробное уведомление в очередь (без отправки)."""
    channel_rows = channels(only_enabled=True)
    if not channel_rows:
        return {"queued": 0, "channels": 0,
                "note": "Включённых каналов нет: добавьте канал в настройках"}
    email = (actor.user or {}).get("email")
    queued = 0
    ids: list[str] = []
    for channel_row in channel_rows:
        kind = channel_row["kind"]
        target_email = email if kind == "email" else None
        target_telegram = (channel_row.get("config") or {}).get("chat_id") \
            if kind == "telegram" else None
        if kind == "email" and not target_email:
            continue
        if kind == "telegram" and not target_telegram:
            continue
        outbox_id = new_id()
        dedupe_key = f"test|{actor.id}|{outbox_id}|{channel_row['id']}"
        execute(
            "INSERT INTO notification_outbox"
            " (id, rule_code, channel_id, channel_kind, recipient_user_id,"
            " recipient_email, recipient_telegram, entity_type, entity_id, title,"
            " body, due_at, slot_date, dedupe_key, status, created_at, updated_at)"
            " VALUES (?, 'test', ?, ?, ?, ?, ?, 'test', ?, 'Проверка уведомлений',"
            " 'Пробное сообщение из настроек. Отправляется только при ручном"
            " запуске доставки.', NULL, NULL, ?, 'queued', ?, ?)",
            (outbox_id, channel_row["id"], kind, actor.id, target_email,
             target_telegram, actor.id, dedupe_key, now_iso(), now_iso()),
        )
        queued += 1
        ids.append(outbox_id)
    return {"queued": queued, "channels": len(channel_rows), "ids": ids,
            "note": "Пробное сообщение стоит в очереди; отправка — отдельным запуском"}


# ---------------------------------------------------------------------------
#  Доставка
# ---------------------------------------------------------------------------

def dispatch(*, now: str | datetime | date | None = None, dry_run: bool = False,
             limit: int = 50, actor_id: str | None = None) -> dict:
    """Отправить очередь. Строка «застолбляется» до отправки (claim guard)."""
    run_id = _start_run("dispatch", dry_run=dry_run, actor_id=actor_id)
    if dry_run:
        rows = query(
            "SELECT * FROM notification_outbox WHERE status = 'queued'"
            " ORDER BY created_at LIMIT ?", (max(1, int(limit)),))
        _finish_run(run_id, status="ok", sent=0, skipped=len(rows))
        return {"run_id": run_id, "mode": "dispatch", "dry_run": True,
                "status": "ok", "would_send": len(rows), "sent": 0,
                "skipped": len(rows), "failed": 0,
                "note": "Пробный прогон: письма не отправлялись"}
    if not enabled():
        _finish_run(run_id, status="disabled",
                    error="NOTIFICATIONS_ENABLED=false")
        return {"run_id": run_id, "mode": "dispatch", "dry_run": dry_run,
                "status": "disabled", "sent": 0, "skipped": 0, "failed": 0,
                "note": "Отправка выключена: NOTIFICATIONS_ENABLED=false"}
    try:
        rows = query(
            "SELECT * FROM notification_outbox WHERE status = 'queued'"
            " ORDER BY created_at LIMIT ?", (max(1, int(limit)),))
        sent = skipped = failed = 0
        for row in rows:
            cursor = execute(
                "UPDATE notification_outbox SET status = 'sending',"
                " attempts = attempts + 1, claimed_at = ?, updated_at = ?"
                " WHERE id = ? AND status = 'queued'",
                (now_iso(), now_iso(), row["id"]),
            )
            if cursor.rowcount != 1:
                skipped += 1
                continue
            channel_row = query_one(
                "SELECT * FROM notification_channels WHERE id = ?",
                (row["channel_id"],))
            if channel_row is None:
                execute(
                    "UPDATE notification_outbox SET status = 'skipped',"
                    " last_error = ?, updated_at = ? WHERE id = ?",
                    ("Канал удалён", now_iso(), row["id"]))
                skipped += 1
                continue
            result = notification_delivery.deliver(dict(row), _channel(channel_row))
            status = result.get("status", "failed")
            if status == "sent":
                sent += 1
                execute(
                    "UPDATE notification_outbox SET status = 'sent', sent_at = ?,"
                    " last_error = NULL, updated_at = ? WHERE id = ?",
                    (now_iso(), now_iso(), row["id"]))
            elif status == "skipped":
                skipped += 1
                execute(
                    "UPDATE notification_outbox SET status = 'skipped', last_error = ?,"
                    " updated_at = ? WHERE id = ?",
                    (notification_delivery.sanitize(result.get("detail"))[:MAX_ERROR_LEN],
                     now_iso(), row["id"]))
            else:
                failed += 1
                execute(
                    "UPDATE notification_outbox SET status = 'failed', last_error = ?,"
                    " updated_at = ? WHERE id = ?",
                    (notification_delivery.sanitize(result.get("detail"))[:MAX_ERROR_LEN],
                     now_iso(), row["id"]))
        _finish_run(run_id, status="ok", sent=sent, skipped=skipped, failed=failed)
        return {"run_id": run_id, "mode": "dispatch", "dry_run": False,
                "status": "ok", "sent": sent, "skipped": skipped, "failed": failed,
                "note": "Повторная доставка не дублирует уже отправленные строки"}
    except Exception as exc:  # noqa: BLE001
        _finish_run(run_id, status="error", error=f"{type(exc).__name__}: {exc}")
        raise


def run(mode: str = "all", *, now: str | datetime | date | None = None,
        dry_run: bool = False, limit: int = 200,
        actor_id: str | None = None) -> dict:
    """Один запуск: queue, dispatch или оба действия подряд."""
    if mode not in {"queue", "dispatch", "all"}:
        raise ValueError("Режим должен быть queue, dispatch или all")
    result: dict[str, Any] = {"mode": mode, "dry_run": dry_run}
    if mode in {"queue", "all"}:
        result["queue"] = queue(now=now, dry_run=dry_run, limit=limit,
                                actor_id=actor_id)
    if mode in {"dispatch", "all"}:
        result["dispatch"] = dispatch(now=now, dry_run=dry_run, limit=limit,
                                      actor_id=actor_id)
    return result


# ---------------------------------------------------------------------------
#  Чтение журналов для API
# ---------------------------------------------------------------------------

def outbox(*, status: str | None = None, limit: int = 100) -> list[dict]:
    sql = "SELECT * FROM notification_outbox"
    params: list[Any] = []
    if status:
        sql += " WHERE status = ?"
        params.append(status)
    sql += " ORDER BY created_at DESC LIMIT ?"
    params.append(max(1, min(int(limit), 500)))
    return [dict(row) for row in query(sql, tuple(params))]


def runs(limit: int = 50) -> list[dict]:
    return [dict(row) for row in query(
        "SELECT * FROM notification_runs ORDER BY started_at DESC LIMIT ?",
        (max(1, min(int(limit), 500)),))]


def pending_count() -> int:
    row = query_one("SELECT COUNT(*) AS n FROM notification_outbox WHERE status = 'queued'")
    return int(row["n"]) if row else 0
