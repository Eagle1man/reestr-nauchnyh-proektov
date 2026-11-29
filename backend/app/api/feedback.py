# -*- coding: utf-8 -*-
"""Обратная связь: ошибки, предложения и вопросы пользователей.

Пользователь нажимает «Сообщить разработчику», описывает ситуацию — и может
сохранить отчёт в системе. Текст, ошибки браузера и серверные ошибки ложатся
в feedback_reports; администратор видит очередь и отмечает, что разобрано.

ПОЧЕМУ В БАЗЕ, А НЕ ВО ВНЕШНЕМ СЕРВИСЕ. Система работает с данными вуза;
отправка во внешний мир без явного решения человека была бы утечкой
(SEC-05). Здесь данные остаются на ВМ, а пользователь по-прежнему может
скопировать отчёт или отправить письмом.
"""
from __future__ import annotations

import json
import threading
import time
from typing import Literal

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field

from .. import audit
from ..access import AccessDenied
from ..db import execute, query, query_one, scalar
from ..domain.taxonomy import ROLE_SYSADMIN, ROLE_TECH_ADMIN
from ..utils import new_id, now_iso
from .deps import CurrentActor

router = APIRouter(prefix="/api", tags=["Обратная связь"])

FEEDBACK_KINDS = ("error", "idea", "question", "other")
FEEDBACK_STATUSES = ("new", "in_progress", "fixed", "rejected")

#: Простое ограничение частоты: одно обращение — не повод блокировать, но
#: публичный стенд не должен превращаться в свалку. Живёт в памяти процесса;
#: после перезапуска счётчик обнуляется, и это приемлемо.
_RATE_LIMIT = 20
_RATE_WINDOW_SECONDS = 3600
_recent: dict[str, list[float]] = {}
_rate_lock = threading.Lock()


class FeedbackBody(BaseModel):
    kind: Literal["error", "idea", "question", "other"] = "error"
    note: str = Field(min_length=1, max_length=5000)
    report_text: str = Field(default="", max_length=50000)
    page_url: str | None = Field(default=None, max_length=2000)
    user_agent: str | None = Field(default=None, max_length=1000)
    app_version: str | None = Field(default=None, max_length=50)
    client_errors: list[dict] = Field(default_factory=list, max_length=50)
    server_errors: str | None = Field(default=None, max_length=20000)


class FeedbackUpdate(BaseModel):
    status: Literal["new", "in_progress", "fixed", "rejected"]
    resolution: str | None = Field(default=None, max_length=5000)


def _require_feedback_admin(actor) -> None:
    if not actor.global_roles & {ROLE_SYSADMIN, ROLE_TECH_ADMIN}:
        raise AccessDenied(
            "Обращения пользователей доступны администратору",
            required=[ROLE_SYSADMIN, ROLE_TECH_ADMIN],
        )


def _loads(value: str | None, default):
    if not value:
        return default
    try:
        parsed = json.loads(value)
    except (TypeError, ValueError):
        return default
    return parsed if isinstance(parsed, type(default)) else default


def _public(row) -> dict:
    item = dict(row)
    item["roles"] = _loads(item.get("roles"), [])
    item["client_errors"] = _loads(item.get("client_errors"), [])
    return item


def _check_rate(actor) -> None:
    now = time.monotonic()
    with _rate_lock:
        stamps = [stamp for stamp in _recent.get(actor.id, [])
                  if now - stamp < _RATE_WINDOW_SECONDS]
        if len(stamps) >= _RATE_LIMIT:
            raise HTTPException(
                status_code=429,
                detail="Слишком много обращений за час. Попробуйте позже "
                       "или пришлите отчёт письмом.",
            )
        stamps.append(now)
        _recent[actor.id] = stamps


@router.post("/feedback", status_code=201)
def create_feedback(body: FeedbackBody, request: Request, actor: CurrentActor):
    """Сохранить обращение пользователя. Внешних отправок нет."""
    _check_rate(actor)
    note = body.note.strip()
    if not note:
        raise HTTPException(status_code=422, detail="Опишите, что произошло")
    feedback_id = new_id()
    now = now_iso()
    execute(
        "INSERT INTO feedback_reports "
        "(id, created_at, updated_at, user_id, login, roles, kind, note, "
        " report_text, page_url, user_agent, app_version, client_errors, "
        " server_errors, status) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?, 'new')",
        (
            feedback_id, now, now, actor.id, actor.login,
            json.dumps(sorted(actor.global_roles), ensure_ascii=False),
            body.kind, note, body.report_text,
            body.page_url, body.user_agent, body.app_version,
            json.dumps(body.client_errors, ensure_ascii=False)[:100000],
            body.server_errors,
        ),
    )
    audit.record(
        group_name="admin", object_type="feedback", object_id=feedback_id,
        action="Обращение пользователя", user_id=actor.id, user_login=actor.login,
        new_value={"kind": body.kind, "note": note[:500]},
        ip_address=request.client.host if request.client else None,
    )
    return {"ok": True, "id": feedback_id, "created_at": now, "status": "new"}


@router.get("/feedback")
def list_feedback(
    actor: CurrentActor,
    status: str = "",
    kind: str = "",
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
):
    """Очередь обращений для администратора."""
    _require_feedback_admin(actor)
    where = ["1 = 1"]
    params: list = []
    if status:
        if status not in FEEDBACK_STATUSES:
            raise HTTPException(status_code=400, detail="Неизвестный статус обращения")
        where.append("status = ?")
        params.append(status)
    if kind:
        if kind not in FEEDBACK_KINDS:
            raise HTTPException(status_code=400, detail="Неизвестный тип обращения")
        where.append("kind = ?")
        params.append(kind)
    clause = " AND ".join(where)
    total = scalar(f"SELECT COUNT(*) FROM feedback_reports WHERE {clause}",
                   tuple(params), 0)
    rows = query(
        f"SELECT * FROM feedback_reports WHERE {clause} "
        "ORDER BY created_at DESC LIMIT ? OFFSET ?",
        tuple(params) + (limit, offset),
    )
    counts = {
        row["status"]: row["n"]
        for row in query(
            "SELECT status, COUNT(*) AS n FROM feedback_reports GROUP BY status"
        )
    }
    return {"items": [_public(row) for row in rows], "total": total,
            "counts": counts, "limit": limit, "offset": offset}


@router.get("/feedback/export")
def export_feedback(actor: CurrentActor):
    """Выгрузка всех обращений: для разбора разработчиком.

    Отдельный адрес, а не «list с limit=500»: разбору нужен весь журнал,
    и лучше явно назвать операцию выгрузкой.
    """
    _require_feedback_admin(actor)
    rows = query("SELECT * FROM feedback_reports ORDER BY created_at")
    return {"exported_at": now_iso(), "count": len(rows),
            "items": [_public(row) for row in rows]}


@router.get("/feedback/{feedback_id}")
def get_feedback(feedback_id: str, actor: CurrentActor):
    _require_feedback_admin(actor)
    row = query_one("SELECT * FROM feedback_reports WHERE id = ?", (feedback_id,))
    if row is None:
        raise HTTPException(status_code=404, detail="Обращение не найдено")
    return _public(row)


@router.patch("/feedback/{feedback_id}")
def update_feedback(feedback_id: str, body: FeedbackUpdate,
                    request: Request, actor: CurrentActor):
    """Отметить, что обращение разобрано, и записать решение."""
    _require_feedback_admin(actor)
    row = query_one("SELECT * FROM feedback_reports WHERE id = ?", (feedback_id,))
    if row is None:
        raise HTTPException(status_code=404, detail="Обращение не найдено")
    resolution = (body.resolution or "").strip() or None
    if body.status in ("fixed", "rejected") and not resolution:
        raise HTTPException(
            status_code=422,
            detail="Для статуса «исправлено» или «отклонено» нужен комментарий",
        )
    execute(
        "UPDATE feedback_reports SET status = ?, resolution = ?, updated_at = ? "
        "WHERE id = ?",
        (body.status, resolution, now_iso(), feedback_id),
    )
    audit.record(
        group_name="admin", object_type="feedback", object_id=feedback_id,
        action="Разбор обращения", user_id=actor.id, user_login=actor.login,
        old_value={"status": row["status"], "resolution": row["resolution"]},
        new_value={"status": body.status, "resolution": resolution},
        ip_address=request.client.host if request.client else None,
    )
    return _public(query_one("SELECT * FROM feedback_reports WHERE id = ?",
                             (feedback_id,)))
