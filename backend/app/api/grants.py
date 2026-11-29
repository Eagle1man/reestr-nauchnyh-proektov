# -*- coding: utf-8 -*-
"""Грантовый навигатор: официальные конкурсы, сроки, закладки и подбор под проект.

Автоматического парсинга сайтов здесь нет. Администратор вносит конкурс из
официального объявления, указывает ссылку и дату проверки источника. Система
помогает находить, сравнивать и не пропускать сроки.
"""
from __future__ import annotations

import json
import re
from datetime import date, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from .. import audit
from ..access import AccessDenied, attach_relations, can_view_project
from ..db import execute, query, query_one, scalar
from ..domain.taxonomy import ROLE_PRORECTOR, ROLE_SECRETARY, ROLE_SYSADMIN
from ..utils import new_id, now_iso, today_iso
from .deps import CurrentActor, Pagination

router = APIRouter(prefix="/api/grants", tags=["Грантовый навигатор"])

MANAGE_ROLES = {ROLE_SECRETARY, ROLE_PRORECTOR, ROLE_SYSADMIN}
STOPWORDS = {
    "проект", "проекта", "проекты", "научный", "научная", "научные", "исследование",
    "исследований", "исследования", "разработка", "разработки", "программа", "программы",
    "конкурс", "конкурсы", "грант", "гранты", "the", "and", "for", "project", "research",
}


class GrantBody(BaseModel):
    funder: str = Field(min_length=2, max_length=300)
    title: str = Field(min_length=3, max_length=500)
    short_description: str | None = Field(default=None, max_length=4000)
    url: str | None = Field(default=None, max_length=2000)
    status: str = Field(default="draft", pattern="^(draft|open|closed|archived)$")
    starts_at: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    deadline_at: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    funding_min: int | None = Field(default=None, ge=0)
    funding_max: int | None = Field(default=None, ge=0)
    currency: str = Field(default="RUB", pattern="^[A-Z]{3}$")
    eligibility: str | None = Field(default=None, max_length=4000)
    required_documents: str | None = Field(default=None, max_length=8000)
    requirements: str | None = Field(default=None, max_length=8000)
    keywords: list[str] = Field(default_factory=list, max_length=50)
    contact: str | None = Field(default=None, max_length=1000)
    source_verified_at: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")


class GrantUpdate(BaseModel):
    funder: str | None = Field(default=None, min_length=2, max_length=300)
    title: str | None = Field(default=None, min_length=3, max_length=500)
    short_description: str | None = Field(default=None, max_length=4000)
    url: str | None = Field(default=None, max_length=2000)
    status: str | None = Field(default=None, pattern="^(draft|open|closed|archived)$")
    starts_at: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    deadline_at: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    funding_min: int | None = Field(default=None, ge=0)
    funding_max: int | None = Field(default=None, ge=0)
    currency: str | None = Field(default=None, pattern="^[A-Z]{3}$")
    eligibility: str | None = Field(default=None, max_length=4000)
    required_documents: str | None = Field(default=None, max_length=8000)
    requirements: str | None = Field(default=None, max_length=8000)
    keywords: list[str] | None = Field(default=None, max_length=50)
    contact: str | None = Field(default=None, max_length=1000)
    source_verified_at: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")


def _loads(value: str | None, default):
    try:
        parsed = json.loads(value or "")
    except (TypeError, ValueError):
        return default
    return parsed if isinstance(parsed, type(default)) else default


def _grant_dict(row, actor_id: str) -> dict:
    item = dict(row)
    item["keywords"] = _loads(item.get("keywords"), [])
    item["is_bookmarked"] = bool(query_one(
        "SELECT 1 FROM grant_bookmarks WHERE grant_id=? AND user_id=?",
        (item["id"], actor_id),
    ))
    try:
        item["days_left"] = (date.fromisoformat(item["deadline_at"]) - date.today()).days
    except ValueError:
        item["days_left"] = None
    return item


def _require_manage(actor: CurrentActor) -> None:
    if not actor.global_roles & MANAGE_ROLES:
        raise AccessDenied("Управление грантами: секретарь, проректор или администратор",
                           required=sorted(MANAGE_ROLES))


def _tokens(value: str) -> set[str]:
    words = re.findall(r"[a-zа-яё0-9]+", (value or "").lower())
    return {word for word in words if len(word) >= 4 and word not in STOPWORDS}


def _project_text(project: dict) -> str:
    return " ".join(str(project.get(key) or "") for key in (
        "title", "short_title", "problem", "question", "goal", "methods",
        "data_basis", "planned_result_type", "public_annotation",
    ))


def _match(grant: dict, project: dict) -> dict:
    project_tokens = _tokens(_project_text(project))
    grant_keywords = [str(value).strip() for value in grant.get("keywords", []) if str(value).strip()]
    grant_tokens = _tokens(" ".join([grant["title"], grant.get("short_description") or "",
                                      *grant_keywords]))
    overlap = sorted(project_tokens & grant_tokens)
    phrase_hits = [tag for tag in grant_keywords
                   if tag.lower() in _project_text(project).lower()]
    score = min(100, len(overlap) * 7 + len(phrase_hits) * 12)
    return {"match_score": score,
            "matched_terms": list(dict.fromkeys(overlap + phrase_hits))}


def _visible_project(project_id: str, actor: CurrentActor) -> dict:
    project = query_one("SELECT * FROM projects WHERE id=? AND archived_at IS NULL",
                        (project_id,))
    if project is None:
        raise HTTPException(status_code=404, detail="Проект не найден")
    if not can_view_project(attach_relations(actor, project_id), project_id):
        raise AccessDenied("Проект недоступен вашей роли")
    return dict(project)


@router.get("")
def list_grants(
    actor: CurrentActor,
    page: Annotated[Pagination, Depends()],
    q: str = "",
    funder: str = "",
    status: str = "",
    days: int | None = Query(default=None, ge=0, le=365),
    mine: bool = False,
    project_id: str = "",
):
    where = ["g.status <> 'archived'"]
    params: list = []
    if q:
        where.append("(lower(g.title) LIKE ? OR lower(g.funder) LIKE ? OR "
                     "lower(g.short_description) LIKE ? OR lower(g.keywords) LIKE ?)")
        params.extend([f"%{q.lower()}%"] * 4)
    if funder:
        where.append("g.funder = ?")
        params.append(funder)
    if status:
        where.append("g.status = ?")
        params.append(status)
    if days is not None:
        where.append("g.deadline_at BETWEEN ? AND ?")
        params.extend([today_iso(), (date.today() + timedelta(days=days)).isoformat()])
    if mine:
        where.append("EXISTS (SELECT 1 FROM grant_bookmarks b "
                     "WHERE b.grant_id=g.id AND b.user_id=?)")
        params.append(actor.id)
    clause = " AND ".join(where)
    rows = query(
        f"SELECT g.* FROM grants g WHERE {clause} ORDER BY g.deadline_at, g.title",
        tuple(params),
    )
    items = [_grant_dict(row, actor.id) for row in rows]
    project = _visible_project(project_id, actor) if project_id else None
    if project:
        for item in items:
            item.update(_match(item, project))
        items = [item for item in items if item["match_score"] > 0]
        items.sort(key=lambda item: item["match_score"], reverse=True)
    total = len(items)
    return {"items": items[page.offset:page.offset + page.limit],
            "total": total, "limit": page.limit, "offset": page.offset,
            "funders": [row["funder"] for row in query(
                "SELECT DISTINCT funder FROM grants WHERE status<>'archived' ORDER BY funder")],
            "project": ({"id": project["id"], "code": project["code"],
                         "title": project["title"]} if project else None)}


@router.get("/upcoming")
def upcoming(actor: CurrentActor, limit: int = Query(default=5, ge=1, le=20)):
    rows = query(
        "SELECT * FROM grants WHERE status='open' AND deadline_at >= ? "
        "ORDER BY deadline_at LIMIT ?", (today_iso(), limit))
    return {"items": [_grant_dict(row, actor.id) for row in rows]}


@router.get("/match/{project_id}")
def match_project(project_id: str, actor: CurrentActor,
                  limit: int = Query(default=50, ge=1, le=200)):
    project = _visible_project(project_id, actor)
    rows = query("SELECT * FROM grants WHERE status='open' AND deadline_at >= ? "
                 "ORDER BY deadline_at", (today_iso(),))
    items = []
    for row in rows:
        item = _grant_dict(row, actor.id)
        item.update(_match(item, project))
        if item["match_score"] > 0:
            items.append(item)
    items.sort(key=lambda item: item["match_score"], reverse=True)
    return {"project": {"id": project["id"], "code": project["code"],
                        "title": project["title"]},
            "items": items[:limit], "total": len(items)}


@router.get("/{grant_id}")
def get_grant(grant_id: str, actor: CurrentActor):
    row = query_one("SELECT * FROM grants WHERE id=? AND status<>'archived'", (grant_id,))
    if row is None:
        raise HTTPException(status_code=404, detail="Конкурс не найден")
    return _grant_dict(row, actor.id)


@router.post("/{grant_id}/bookmark")
def toggle_bookmark(grant_id: str, actor: CurrentActor):
    row = query_one("SELECT 1 FROM grants WHERE id=? AND status<>'archived'", (grant_id,))
    if row is None:
        raise HTTPException(status_code=404, detail="Конкурс не найден")
    existing = query_one("SELECT id FROM grant_bookmarks WHERE grant_id=? AND user_id=?",
                         (grant_id, actor.id))
    if existing:
        execute("DELETE FROM grant_bookmarks WHERE id=?", (existing["id"],))
        return {"bookmarked": False}
    execute("INSERT INTO grant_bookmarks(id,grant_id,user_id,created_at) VALUES(?,?,?,?)",
            (new_id(), grant_id, actor.id, now_iso()))
    return {"bookmarked": True}


def _validate_dates(data: dict) -> None:
    for key in ("starts_at", "deadline_at", "source_verified_at"):
        value = data.get(key)
        if value:
            try:
                date.fromisoformat(value)
            except ValueError:
                raise HTTPException(status_code=400, detail=f"{key}: некорректная дата") from None
    if data.get("starts_at") and data.get("deadline_at") and data["starts_at"] > data["deadline_at"]:
        raise HTTPException(status_code=400, detail="Дата начала позже даты завершения")
    if (data.get("funding_min") is not None and data.get("funding_max") is not None
            and data["funding_min"] > data["funding_max"]):
        raise HTTPException(status_code=400, detail="Минимальный бюджет больше максимального")


@router.post("", status_code=201)
def create_grant(body: GrantBody, actor: CurrentActor):
    _require_manage(actor)
    data = body.model_dump()
    _validate_dates(data)
    grant_id = new_id()
    now = now_iso()
    execute(
        "INSERT INTO grants(id,funder,title,short_description,url,status,starts_at,deadline_at,"
        " funding_min,funding_max,currency,eligibility,required_documents,requirements,keywords,"
        " contact,source_verified_at,created_at,updated_at,created_by)"
        " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (grant_id, data["funder"], data["title"], data["short_description"], data["url"],
         data["status"], data["starts_at"], data["deadline_at"], data["funding_min"],
         data["funding_max"], data["currency"], data["eligibility"],
         data["required_documents"], data["requirements"],
         json.dumps(data["keywords"], ensure_ascii=False), data["contact"],
         data["source_verified_at"], now, now, actor.id),
    )
    audit.record(group_name="admin", object_type="grant", object_id=grant_id,
                 action="Создан конкурс гранта", user_id=actor.id, user_login=actor.login,
                 new_value={"funder": data["funder"], "title": data["title"]})
    return _grant_dict(query_one("SELECT * FROM grants WHERE id=?", (grant_id,)), actor.id)


@router.patch("/{grant_id}")
def update_grant(grant_id: str, body: GrantUpdate, actor: CurrentActor):
    _require_manage(actor)
    row = query_one("SELECT * FROM grants WHERE id=?", (grant_id,))
    if row is None:
        raise HTTPException(status_code=404, detail="Конкурс не найден")
    data = body.model_dump(exclude_unset=True)
    if not data:
        raise HTTPException(status_code=400, detail="Нет полей для изменения")
    merged = dict(row)
    merged.update(data)
    _validate_dates(merged)
    if "keywords" in data:
        data["keywords"] = json.dumps(data["keywords"], ensure_ascii=False)
    assignments = ", ".join(f"{key}=?" for key in data)
    execute(f"UPDATE grants SET {assignments}, updated_at=? WHERE id=?",
            tuple(data.values()) + (now_iso(), grant_id))
    audit.record(group_name="admin", object_type="grant", object_id=grant_id,
                 action="Изменён конкурс гранта", user_id=actor.id, user_login=actor.login,
                 old_value={"status": row["status"]},
                 new_value={"status": merged["status"]})
    return _grant_dict(query_one("SELECT * FROM grants WHERE id=?", (grant_id,)), actor.id)


@router.post("/{grant_id}/archive")
def archive_grant(grant_id: str, actor: CurrentActor):
    _require_manage(actor)
    row = query_one("SELECT id,status FROM grants WHERE id=?", (grant_id,))
    if row is None:
        raise HTTPException(status_code=404, detail="Конкурс не найден")
    now = now_iso()
    execute("UPDATE grants SET status='archived', archived_at=?, updated_at=? WHERE id=?",
            (now, now, grant_id))
    audit.record(group_name="admin", object_type="grant", object_id=grant_id,
                 action="Конкурс гранта архивирован", user_id=actor.id, user_login=actor.login,
                 old_value={"status": row["status"]}, new_value={"status": "archived"})
    return {"archived": True}
