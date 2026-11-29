# -*- coding: utf-8 -*-
"""M9: API напоминаний и уведомлений.

Раздел полностью административный: настройка каналов, правила, журналы и
ручной запуск. Пользователю доступны только его напоминания через
``GET /api/reminders``; персональные настройки каналов здесь не хранятся.

Секреты не принимаются и не возвращаются: пароль SMTP, токен Telegram и ключ
подписи ICS живут в окружении. Настройки принимают только несекретные поля
(адрес отправителя, хост, порт, chat_id).
"""
from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from .. import audit
from ..access import ROLE_SYSADMIN, ROLE_TECH_ADMIN
from ..services import notification_delivery, notifications
from . import calendar as calendar_api
from .deps import CurrentActor

router = APIRouter(prefix="/api/notifications", tags=["Уведомления"])

CHANNEL_TITLES = {"email": "Электронная почта", "telegram": "Telegram"}
ALLOWED_CONFIG = {
    "email": {"from_address", "smtp_host", "smtp_port", "use_tls"},
    "telegram": {"chat_id"},
}
FORBIDDEN_PARTS = ("password", "passwd", "token", "secret", "api_key", "apikey",
                   "authorization", "private_key")


def _require_admin(actor) -> None:
    if not (actor.global_roles & {ROLE_SYSADMIN, ROLE_TECH_ADMIN}):
        raise HTTPException(status_code=403,
                            detail="Раздел доступен техническому администратору")


def _check_config(kind: str, config: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(config, dict):
        raise HTTPException(status_code=400, detail="config должен быть объектом")
    clean: dict[str, Any] = {}
    allowed = ALLOWED_CONFIG[kind]
    for raw_key, value in config.items():
        key = str(raw_key).strip().lower()
        if any(part in key for part in FORBIDDEN_PARTS):
            raise HTTPException(
                status_code=400,
                detail=("Секреты в настройках канала не хранятся. Пароль SMTP и "
                        "токен Telegram задаются в окружении (.env)."),
            )
        if key not in allowed:
            raise HTTPException(
                status_code=400,
                detail=f"Поле {raw_key!r} не поддерживается для канала {kind}",
            )
        if key in {"from_address", "smtp_host"}:
            text = str(value or "").strip()
            if len(text) > 300:
                raise HTTPException(status_code=400, detail=f"{key}: слишком длинное значение")
            clean[key] = text
        elif key == "smtp_port":
            try:
                port = int(value)
            except (TypeError, ValueError):
                raise HTTPException(status_code=400, detail="smtp_port: нужно целое число") from None
            if not 1 <= port <= 65535:
                raise HTTPException(status_code=400, detail="smtp_port: 1…65535")
            clean[key] = port
        elif key == "use_tls":
            if isinstance(value, bool):
                clean[key] = value
            else:
                clean[key] = str(value).strip().lower() in {"1", "true", "yes", "on", "да"}
        elif key == "chat_id":
            text = str(value or "").strip()
            if len(text) > 100:
                raise HTTPException(status_code=400, detail="chat_id: слишком длинное значение")
            clean[key] = text
    return clean


class ChannelBody(BaseModel):
    enabled: bool = False
    config: dict[str, Any] = Field(default_factory=dict)


class SettingsBody(BaseModel):
    email: ChannelBody | None = None
    telegram: ChannelBody | None = None


class RuleBody(BaseModel):
    enabled: bool | None = None
    lead_days: int | None = Field(default=None, ge=0, le=60)


class RunBody(BaseModel):
    mode: Literal["queue", "dispatch", "all"] = "all"
    dry_run: bool = False
    limit: int = Field(default=200, ge=1, le=1000)
    now: str | None = Field(default=None, max_length=40)


def _channel_payload(kind: str) -> dict:
    stored = notifications.channel(kind) or {
        "kind": kind, "title": CHANNEL_TITLES[kind], "enabled": False, "config": {},
    }
    status = notification_delivery.channel_status(stored)
    return {
        "kind": kind,
        "title": stored.get("title") or CHANNEL_TITLES[kind],
        "enabled": bool(stored.get("enabled")),
        "config": stored.get("config") or {},
        "status": status,
    }


def _settings_payload() -> dict:
    rotation = calendar_api.rotation()
    return {
        "enabled": notifications.enabled(),
        "channels": {
            kind: _channel_payload(kind) for kind in ("email", "telegram")
        },
        "ics": {
            "rotation": rotation,
            "rotated_at": calendar_api.rotated_at(),
            "token_present": rotation > 0,
            "feed_path": "/api/calendar/feed.ics",
            "note": "Ссылка календаря показывается один раз при ротации; "
                    "старая ссылка после ротации не действует.",
        },
        "rules": notifications.rules(),
        "pending": notifications.pending_count(),
        "note": "Пароль SMTP, токен Telegram и ключ ICS задаются только в "
                "окружении. Здесь хранятся несекретные адреса и chat_id.",
    }


@router.get("/settings")
def get_settings(actor: CurrentActor):
    _require_admin(actor)
    return _settings_payload()


@router.put("/settings")
def put_settings(body: SettingsBody, actor: CurrentActor):
    _require_admin(actor)
    if body.email is None and body.telegram is None:
        raise HTTPException(status_code=400, detail="Передайте настройки email или telegram")
    changed = False
    for kind, channel_body in (("email", body.email), ("telegram", body.telegram)):
        if channel_body is None:
            continue
        config = _check_config(kind, channel_body.config)
        existing = notifications.channel(kind)
        merged = dict((existing or {}).get("config") or {})
        # Пустые значения удаляют поле, чтобы канал можно было очистить.
        for key, value in config.items():
            if value in {"", None}:
                merged.pop(key, None)
            else:
                merged[key] = value
        notifications.save_channel(
            kind, title=CHANNEL_TITLES[kind], enabled=channel_body.enabled,
            config=merged, actor_id=actor.id,
        )
        changed = True
    if changed:
        audit.record(
            group_name=audit.GROUP_ADMIN, object_type="notification_settings",
            object_id="channels", action="Изменение каналов уведомлений",
            user_id=actor.id, user_login=actor.login,
            new_value={"email": body.email is not None,
                       "telegram": body.telegram is not None},
            basis="M9: несекретные параметры каналов; доступы — в окружении",
        )
    return _settings_payload()


@router.post("/test-queue")
def test_queue(actor: CurrentActor):
    """Поставить пробное уведомление в очередь. Отправка — отдельным запуском."""
    _require_admin(actor)
    result = notifications.queue_test(actor)
    audit.record(
        group_name=audit.GROUP_ADMIN, object_type="notification_outbox",
        object_id="test", action="Пробная постановка уведомления",
        user_id=actor.id, user_login=actor.login, new_value=result,
        basis="M9: проверка очереди без отправки",
    )
    return result


@router.post("/ics/rotate")
def rotate_ics(actor: CurrentActor):
    """Выпустить новую ссылку календаря. Токен возвращается один раз."""
    _require_admin(actor)
    result = calendar_api.rotate()
    audit.record(
        group_name=audit.GROUP_ADMIN, object_type="notification_settings",
        object_id="ics", action="Ротация ссылки календаря",
        user_id=actor.id, user_login=actor.login,
        new_value={"rotation": result["rotation"], "rotated_at": result["rotated_at"]},
        basis="M9: HMAC-подпись ссылки; токен в журнал не пишется",
    )
    return result


@router.get("/deliveries")
def deliveries(actor: CurrentActor, limit: int = Query(default=100, ge=1, le=500),
               status: str | None = Query(default=None, max_length=20)):
    _require_admin(actor)
    return {"items": notifications.outbox(status=status, limit=limit)}


@router.get("/outbox")
def outbox(actor: CurrentActor, limit: int = Query(default=100, ge=1, le=500),
           status: str | None = Query(default=None, max_length=20)):
    _require_admin(actor)
    return {"items": notifications.outbox(status=status, limit=limit)}


@router.get("/runs")
def runs(actor: CurrentActor, limit: int = Query(default=50, ge=1, le=500)):
    _require_admin(actor)
    return {"items": notifications.runs(limit=limit)}


@router.get("/rules")
def get_rules(actor: CurrentActor):
    _require_admin(actor)
    return {"items": notifications.rules()}


@router.put("/rules/{code}")
def put_rule(code: str, body: RuleBody, actor: CurrentActor):
    _require_admin(actor)
    if body.enabled is None and body.lead_days is None:
        raise HTTPException(status_code=400, detail="Передайте enabled или lead_days")
    try:
        updated = notifications.save_rule(code, enabled=body.enabled,
                                          lead_days=body.lead_days)
    except ValueError:
        raise HTTPException(status_code=404, detail="Правило не найдено") from None
    audit.record(
        group_name=audit.GROUP_ADMIN, object_type="notification_rule",
        object_id=code, action="Изменение правила напоминаний",
        user_id=actor.id, user_login=actor.login, new_value=updated,
        basis="M9: правила напоминаний",
    )
    return updated


@router.post("/run")
def manual_run(body: RunBody, actor: CurrentActor):
    """Ручной запуск очереди/доставки. При выключенном конвейере — отказ."""
    _require_admin(actor)
    if not notifications.enabled() and not body.dry_run:
        raise HTTPException(
            status_code=409,
            detail="Уведомления выключены: NOTIFICATIONS_ENABLED=false. "
                   "Включите переменную окружения или используйте dry_run.",
        )
    try:
        result = notifications.run(body.mode, now=body.now, dry_run=body.dry_run,
                                   limit=body.limit, actor_id=actor.id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    audit.record(
        group_name=audit.GROUP_ADMIN, object_type="notification_run",
        object_id="manual", action="Ручной запуск уведомлений",
        user_id=actor.id, user_login=actor.login,
        new_value={"mode": body.mode, "dry_run": body.dry_run},
        basis="M9: ручной запуск администратором",
    )
    return result
