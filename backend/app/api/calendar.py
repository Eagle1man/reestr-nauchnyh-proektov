# -*- coding: utf-8 -*-
"""M9: календарь сроков в формате ICS с подписанной ссылкой.

Ссылка содержит HMAC-SHA256-токен. Ротация увеличивает счётчик в settings и
тем самым мгновенно отзывает старую ссылку. Неверный или отозванный токен
отдаёт 404, а не 403: по ответу нельзя понять, существует ли календарь.

Токен намеренно не пишется в журналы приложения. Обратный прокси должен
настроить редактирование query-строки access-лога: стандартный access-log
uvicorn печатает полный путь вместе с query.
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import re
import secrets
from datetime import datetime, timezone
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Query, Response

from ..config import env, settings
from ..services import notifications

router = APIRouter(prefix="/api/calendar", tags=["Календарь"])

_TOKEN_IN_LOGS = re.compile(r"(token=)[^&\s\"']+", re.IGNORECASE)


class _RedactCalendarToken(logging.Filter):
    """Не пускать значение token из query в access-лог uvicorn."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = _TOKEN_IN_LOGS.sub(r"\1***", record.msg)
        if isinstance(record.args, tuple):
            record.args = tuple(
                _TOKEN_IN_LOGS.sub(r"\1***", item) if isinstance(item, str) else item
                for item in record.args
            )
        return True


def _install_log_redaction() -> None:
    logger = logging.getLogger("uvicorn.access")
    if not any(isinstance(item, _RedactCalendarToken) for item in logger.filters):
        logger.addFilter(_RedactCalendarToken())


_install_log_redaction()

SETTING_ROTATION = "notifications.ics.rotation"
SETTING_ROTATED_AT = "notifications.ics.rotated_at"

#: Ключ только для DEBUG без SECRET_KEY. В разных процессах он разный,
#: поэтому рабочая установка обязана задать SECRET_KEY или
#: NOTIFICATIONS_ICS_SECRET.
_FALLBACK_SECRET = secrets.token_urlsafe(48)


def _secret() -> str:
    explicit = env("NOTIFICATIONS_ICS_SECRET").strip()
    if explicit:
        return explicit
    if settings.secret_key:
        return settings.secret_key
    return _FALLBACK_SECRET


def rotation() -> int:
    try:
        return int(notifications.setting_get(SETTING_ROTATION, "0") or "0")
    except ValueError:
        return 0


def rotated_at() -> str | None:
    return notifications.setting_get(SETTING_ROTATED_AT)


def _sign(payload: str) -> str:
    return hmac.new(_secret().encode("utf-8"), payload.encode("utf-8"),
                    hashlib.sha256).hexdigest()


def make_token(counter: int | None = None) -> str:
    counter = rotation() if counter is None else counter
    payload = f"{counter}.{int(datetime.now(timezone.utc).timestamp())}"
    return f"{payload}.{_sign(payload)}"


def verify_token(token: str | None) -> bool:
    if not token or token.count(".") != 2:
        return False
    counter_text, _issued, signature = token.split(".")
    try:
        counter = int(counter_text)
    except ValueError:
        return False
    if counter != rotation() or counter <= 0:
        return False
    expected = _sign(f"{counter_text}.{_issued}")
    return hmac.compare_digest(expected, signature)


def rotate() -> dict:
    counter = rotation() + 1
    notifications.setting_set(SETTING_ROTATION, str(counter))
    notifications.setting_set(SETTING_ROTATED_AT,
                              datetime.now(timezone.utc).isoformat(timespec="seconds"))
    token = make_token(counter)
    return {
        "token": token,
        "url": f"/api/calendar/feed.ics?token={quote(token)}",
        "rotation": counter,
        "rotated_at": rotated_at(),
        "note": "Ссылка показывается один раз. Старая ссылка отозвана.",
    }


def _escape(value: object) -> str:
    text = str(value or "")
    text = text.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,")
    return text.replace("\r\n", "\\n").replace("\n", "\\n").replace("\r", "\\n")


def _fold(line: str) -> str:
    """RFC 5545: строки не длиннее 75 октетов, продолжение — с пробела."""
    raw = line.encode("utf-8")
    if len(raw) <= 75:
        return line
    parts: list[str] = []
    current = b""
    for char in line:
        chunk = char.encode("utf-8")
        if len(current) + len(chunk) > 73:
            parts.append(current.decode("utf-8"))
            current = b" " + chunk
        else:
            current += chunk
    if current:
        parts.append(current.decode("utf-8"))
    return "\r\n".join(parts)


def build_feed(*, now: str | None = None) -> str:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//Reestr nauchnyh proektov//M9 Reminders//RU",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
        "X-WR-CALNAME:Сроки реестра научных проектов",
        "X-WR-TIMEZONE:Europe/Moscow",
    ]
    for item in notifications.collect(now=now, only_due=False):
        due = item.get("due_at")
        if not due:
            continue
        try:
            day = datetime.strptime(due, "%Y-%m-%d").strftime("%Y%m%d")
        except ValueError:
            continue
        description = item.get("body") or ""
        lines.extend([
            "BEGIN:VEVENT",
            f"UID:{_escape(item['rule_code'])}-{_escape(item['entity_id'])}@reestr",
            f"DTSTAMP:{stamp}",
            f"DTSTART;VALUE=DATE:{day}",
            f"SUMMARY:{_escape(item['title'])}",
            f"DESCRIPTION:{_escape(description)}",
            f"CATEGORIES:{_escape(item['rule_code'])}",
            "TRANSP:TRANSPARENT",
            "STATUS:CONFIRMED",
            "END:VEVENT",
        ])
    lines.append("END:VCALENDAR")
    return "\r\n".join(_fold(line) for line in lines) + "\r\n"


@router.get("/feed.ics", include_in_schema=False)
def feed(token: str = Query(default="", max_length=500)):
    """Подписанный календарь. Токен в query, потому что ICS-клиенты не умеют
    произвольные заголовки авторизации."""
    if not verify_token(token):
        raise HTTPException(status_code=404, detail="Календарь не найден")
    return Response(
        content=build_feed(),
        media_type="text/calendar; charset=utf-8",
        headers={
            "Cache-Control": "no-store, private",
            "X-Robots-Tag": "noindex, nofollow",
            "Referrer-Policy": "no-referrer",
        },
    )
