# -*- coding: utf-8 -*-
"""Provenance-слой модуля подбора журналов (M1).

Claim — проверяемое утверждение о значении. У него обязательны источник и
неизменяемый снапшот. Текущее значение вычисляется resolver'ом: ручной override
→ приоритет источника → свежесть → ручное подтверждение. Конфликт не скрывается.
"""
from __future__ import annotations

import hashlib
import json
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import APIRouter, File, Form, HTTPException, Query, Response, UploadFile
from pydantic import BaseModel, Field

from .. import audit
from ..access import AccessDenied
from ..config import settings
from ..db import execute, query, query_one, transaction
from ..domain.taxonomy import ROLE_PRORECTOR, ROLE_SECRETARY, ROLE_SYSADMIN
from ..services import publication_currency, publication_finance, publication_finance_parser
from ..services import publication_analytics, publication_grants
from ..services import publication_journals as journal_catalog
from ..services import publication_ranking, publication_sources as source_etl
from ..services import publication_terms
from ..utils import new_id, now_iso
from .deps import CurrentActor

router = APIRouter(prefix="/api/publication-cycle", tags=["Подбор журналов: provenance"])

MANAGE_ROLES = {ROLE_SECRETARY, ROLE_PRORECTOR, ROLE_SYSADMIN}
ENTITY_TYPES = ("journal", "manuscript", "publication", "author", "grant", "source",
                "organization", "currency", "profile")


class SnapshotBody(BaseModel):
    source_id: str
    request_url: str = Field(min_length=3, max_length=4000)
    content_hash: str = Field(min_length=8, max_length=128)
    content_type: str | None = Field(default=None, max_length=200)
    body: str = Field(max_length=2_000_000)
    status_code: int = Field(default=200, ge=100, le=599)
    method: str = Field(default="api", pattern="^(api|file|manual)$")
    license_note: str | None = Field(default=None, max_length=2000)
    retrieved_at: str | None = None


class ClaimBody(BaseModel):
    entity_type: str = Field(pattern="^(" + "|".join(ENTITY_TYPES) + ")$")
    entity_id: str = Field(min_length=1, max_length=500)
    field: str = Field(min_length=1, max_length=200)
    value: Any
    source_id: str
    snapshot_id: str
    url: str | None = Field(default=None, max_length=4000)
    retrieved_at: str | None = None
    method: str = Field(default="api", pattern="^(api|file|manual)$")
    license_note: str | None = Field(default=None, max_length=2000)
    confidence: float = Field(default=1.0, ge=0, le=1)
    verified_by: str | None = Field(default=None, max_length=200)
    status: str = Field(default="active", pattern="^(active|superseded|conflicted|rejected)$")


class ConflictResolveBody(BaseModel):
    claim_id: str
    reason: str = Field(min_length=3, max_length=4000)


class ConnectorRunBody(BaseModel):
    doi: str = Field(default="", max_length=500)
    issn: str = Field(default="", max_length=20)
    orcid: str = Field(default="", max_length=30)
    query: str = Field(default="", max_length=500)
    currency_codes: list[str] = Field(default_factory=list, max_length=50)
    max_pages: int = Field(default=10, ge=1, le=50)


class JournalCompareBody(BaseModel):
    ids: list[str] = Field(min_length=2, max_length=4)


class JournalRankBody(BaseModel):
    profile_id: str = Field(min_length=1, max_length=50)
    ids: list[str] = Field(min_length=1, max_length=8)
    terms: str = Field(default="", max_length=500)
    budget_rub: float | None = Field(default=None, ge=0)


def _loads(value: str | None, default):
    try:
        parsed = json.loads(value or "")
    except (TypeError, ValueError):
        return default
    return parsed


def _source_dict(row) -> dict:
    return dict(row)


def _snapshot_dict(row) -> dict:
    return dict(row)


def _claim_dict(row) -> dict:
    item = dict(row)
    item["value"] = _loads(item.get("value_json"), None)
    return item


def _require_manage(actor) -> None:
    if not actor.global_roles & MANAGE_ROLES:
        raise AccessDenied("Управление provenance: секретарь, проректор или администратор",
                           required=sorted(MANAGE_ROLES))


def _parse_time(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _freshness(claim: dict, source: dict) -> str:
    retrieved = _parse_time(claim.get("retrieved_at"))
    if retrieved is None:
        return "unknown"
    ttl = int(source.get("ttl_seconds") or 0)
    if ttl <= 0:
        return "unknown"
    return "stale" if datetime.now(timezone.utc) - retrieved > timedelta(seconds=ttl) else "fresh"


def _same_value(left: str, right: str) -> bool:
    return _loads(left, None) == _loads(right, None)


def _detect_conflicts(claim: dict) -> None:
    # Единая с M2 логика: ручной override действует только пока его claim
    # активен; иначе конфликт снова открывается.
    source_etl._refresh_conflict(claim)


def resolve_claim(entity_type: str, entity_id: str, field: str) -> dict:
    rows = query(
        "SELECT c.*, s.priority AS source_priority, s.ttl_seconds AS source_ttl,"
        " s.title AS source_title FROM publication_claims c"
        " JOIN publication_sources s ON s.id=c.source_id"
        " WHERE c.entity_type=? AND c.entity_id=? AND c.field=?"
        " AND c.status='active' ORDER BY c.retrieved_at DESC",
        (entity_type, entity_id, field),
    )
    claims = []
    for row in rows:
        item = _claim_dict(row)
        item["source_priority"] = row["source_priority"]
        item["source_ttl"] = row["source_ttl"]
        item["source_title"] = row["source_title"]
        item["freshness"] = _freshness(item, {"ttl_seconds": row["source_ttl"]})
        claims.append(item)

    conflict = query_one(
        "SELECT * FROM publication_conflicts WHERE entity_type=? AND entity_id=?"
        " AND field=? ORDER BY updated_at DESC LIMIT 1",
        (entity_type, entity_id, field),
    )
    chosen = None
    override_valid = False
    if conflict and conflict["status"] == "manual_override" and conflict["resolution_claim_id"]:
        chosen = next((item for item in claims
                       if item["id"] == conflict["resolution_claim_id"]), None)
        override_valid = chosen is not None
    if chosen is None and claims:
        chosen = sorted(claims, key=lambda item: (
            item["source_priority"],
            _parse_time(item["retrieved_at"]) or datetime.min.replace(tzinfo=timezone.utc),
            bool(item.get("verified_by")),
        ), reverse=True)[0]

    distinct_values = {json.dumps(item["value"], sort_keys=True, ensure_ascii=False)
                       for item in claims}
    has_conflict = bool(conflict and conflict["status"] == "open")
    if len(distinct_values) > 1 and not override_valid:
        has_conflict = True
    return {
        "entity_type": entity_type,
        "entity_id": entity_id,
        "field": field,
        "value": chosen["value"] if chosen else None,
        "claim_id": chosen["id"] if chosen else None,
        "freshness": chosen["freshness"] if chosen else "unknown",
        "conflict": has_conflict,
        "conflict_status": conflict["status"] if conflict else None,
        "claims": claims,
    }


@router.get("/sources")
def list_sources(actor: CurrentActor):
    rows = query(
        "SELECT s.*, (SELECT retrieved_at FROM publication_source_snapshots"
        " WHERE source_id=s.id ORDER BY julianday(retrieved_at) DESC,rowid DESC LIMIT 1)"
        " AS last_snapshot_at,"
        " (SELECT status_code FROM publication_source_snapshots"
        " WHERE source_id=s.id ORDER BY julianday(retrieved_at) DESC,rowid DESC LIMIT 1) AS last_status_code"
        " FROM publication_sources s ORDER BY s.priority DESC, s.title"
    )
    return {"items": [_source_dict(row) for row in rows]}


@router.post("/snapshots", status_code=201)
def create_snapshot(body: SnapshotBody, actor: CurrentActor):
    _require_manage(actor)
    source = query_one("SELECT * FROM publication_sources WHERE id=? AND enabled=1",
                       (body.source_id,))
    if source is None:
        raise HTTPException(status_code=404, detail="Источник не найден или отключён")
    actual_hash = hashlib.sha256(body.body.encode("utf-8")).hexdigest()
    if actual_hash != body.content_hash.lower():
        raise HTTPException(status_code=400, detail="content_hash не соответствует телу снапшота")
    try:
        retrieved_at = source_etl.normalize_timestamp(body.retrieved_at) if body.retrieved_at else None
    except source_etl.SourceError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    with transaction():
        snapshot, created, _diff_id = source_etl.upsert_snapshot(
            source_id=body.source_id, request_url=body.request_url, body=body.body,
            content_hash=actual_hash, content_type=body.content_type,
            status_code=body.status_code, method=body.method,
            license_note=body.license_note or source["license_note"],
            retrieved_at=retrieved_at, parsed=_loads(body.body, None),
        )
        if created:
            audit.record(group_name="admin", object_type="source_snapshot", object_id=snapshot["id"],
                         action="Создан снапшот источника", user_id=actor.id, user_login=actor.login,
                         new_value={"source_id": body.source_id, "status_code": body.status_code})
    return _snapshot_dict(snapshot)


@router.post("/claims", status_code=201)
def create_claim(body: ClaimBody, actor: CurrentActor):
    _require_manage(actor)
    source = query_one("SELECT * FROM publication_sources WHERE id=? AND enabled=1",
                       (body.source_id,))
    if source is None:
        raise HTTPException(status_code=404, detail="Источник не найден или отключён")
    snapshot = query_one("SELECT * FROM publication_source_snapshots WHERE id=?",
                         (body.snapshot_id,))
    if snapshot is None or snapshot["source_id"] != body.source_id:
        raise HTTPException(status_code=400, detail="Снапшот не найден или принадлежит другому источнику")
    if body.method != snapshot["method"]:
        raise HTTPException(status_code=400, detail="Метод claim должен совпадать с методом снапшота")
    try:
        retrieved_at = source_etl.normalize_timestamp(body.retrieved_at) if body.retrieved_at else None
        claim_retrieved_at = retrieved_at or source_etl.normalize_timestamp(snapshot["retrieved_at"])
    except source_etl.SourceError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    if body.verified_by and body.verified_by not in {actor.id, actor.login}:
        raise HTTPException(status_code=400, detail="verified_by может содержать только текущего пользователя")
    if body.status != "active":
        raise HTTPException(status_code=400,
                            detail="Этот endpoint создаёт только активные claims; "
                                   "смена статуса выполняется отдельной аудируемой операцией")
    try:
        value_json = json.dumps(body.value, ensure_ascii=False, sort_keys=True, allow_nan=False)
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="Значение claim не является корректным JSON") from None
    claim_id = str(uuid.uuid5(
        uuid.NAMESPACE_URL,
        f"publication-claim:{body.entity_type}:{body.entity_id}:{body.field}:"
        f"{body.source_id}:{body.snapshot_id}",
    ))
    now = now_iso()
    with transaction():
        existing = query_one(
            "SELECT * FROM publication_claims WHERE entity_type=? AND entity_id=? AND field=?"
            " AND source_id=? AND snapshot_id=?",
            (body.entity_type, body.entity_id, body.field, body.source_id, body.snapshot_id),
        )
        if existing is not None:
            if existing["value_json"] != value_json:
                raise HTTPException(status_code=409,
                                    detail="Для этого снапшота уже существует другое значение claim")
            claim = _claim_dict(existing)
        else:
            execute(
                "UPDATE publication_claims SET status='superseded',updated_at=?"
                " WHERE entity_type=? AND entity_id=? AND field=? AND source_id=?"
                " AND status='active'", (now, body.entity_type, body.entity_id, body.field,
                                         body.source_id),
            )
            execute(
                "INSERT INTO publication_claims"
                " (id,entity_type,entity_id,field,value_json,source_id,snapshot_id,url,retrieved_at,"
                " method,license_note,confidence,verified_by,status,created_at,updated_at)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)"
                " ON CONFLICT(entity_type,entity_id,field,source_id,snapshot_id) DO NOTHING",
                (claim_id, body.entity_type, body.entity_id, body.field, value_json,
                 body.source_id, body.snapshot_id,
                 source_etl.redact_url(body.url or snapshot["request_url"]),
                 claim_retrieved_at, body.method,
                 body.license_note or snapshot["license_note"] or source["license_note"],
                 body.confidence, body.verified_by, body.status, now, now),
            )
            claim = _claim_dict(query_one("SELECT * FROM publication_claims WHERE id=?", (claim_id,)))
            _detect_conflicts(claim)
            audit.record(group_name="admin", object_type="claim", object_id=claim_id,
                         action="Создано проверяемое утверждение", user_id=actor.id,
                         user_login=actor.login,
                         new_value={"entity_type": body.entity_type, "entity_id": body.entity_id,
                                    "field": body.field, "source_id": body.source_id})
        journal_catalog.refresh_entity(body.entity_type, body.entity_id)
    return {"claim": claim, "resolution": resolve_claim(
        body.entity_type, body.entity_id, body.field)}


@router.get("/claims")
def list_claims(
    actor: CurrentActor,
    entity_type: str = Query(pattern="^(" + "|".join(ENTITY_TYPES) + ")$"),
    entity_id: str = Query(min_length=1),
    field: str = "",
):
    if field:
        return resolve_claim(entity_type, entity_id, field)
    rows = query(
        "SELECT DISTINCT field FROM publication_claims WHERE entity_type=? AND entity_id=?"
        " ORDER BY field", (entity_type, entity_id),
    )
    return {"items": [resolve_claim(entity_type, entity_id, row["field"]) for row in rows]}


@router.get("/claims/{claim_id}")
def get_claim(claim_id: str, actor: CurrentActor):
    row = query_one("SELECT * FROM publication_claims WHERE id=?", (claim_id,))
    if row is None:
        raise HTTPException(status_code=404, detail="Утверждение не найдено")
    return _claim_dict(row)


@router.get("/conflicts")
def list_conflicts(actor: CurrentActor, status: str = ""):
    where = "1=1"
    params: tuple = ()
    if status:
        if status not in ("open", "resolved", "manual_override"):
            raise HTTPException(status_code=400, detail="Неизвестный статус конфликта")
        where = "status=?"
        params = (status,)
    rows = query(
        f"SELECT * FROM publication_conflicts WHERE {where} ORDER BY updated_at DESC",
        params,
    )
    items = []
    for row in rows:
        item = dict(row)
        item["claim_ids"] = _loads(item.get("claim_ids"), [])
        items.append(item)
    return {"items": items, "total": len(items)}


@router.post("/conflicts/{conflict_id}/resolve")
def resolve_conflict(conflict_id: str, body: ConflictResolveBody, actor: CurrentActor):
    _require_manage(actor)
    now = now_iso()
    with transaction():
        conflict = query_one("SELECT * FROM publication_conflicts WHERE id=?", (conflict_id,))
        if conflict is None:
            raise HTTPException(status_code=404, detail="Конфликт не найден")
        claim = query_one("SELECT * FROM publication_claims WHERE id=?", (body.claim_id,))
        if claim is None or claim["entity_type"] != conflict["entity_type"] \
                or claim["entity_id"] != conflict["entity_id"] or claim["field"] != conflict["field"]:
            raise HTTPException(status_code=400, detail="Утверждение не относится к этому конфликту")
        if claim["status"] != "active" or body.claim_id not in _loads(conflict["claim_ids"], []):
            raise HTTPException(status_code=400,
                                detail="Разрешать конфликт можно только активным claim из его состава")
        execute(
            "UPDATE publication_conflicts SET status='manual_override', resolution_claim_id=?,"
            " reason=?, resolved_by=?, resolved_at=?, updated_at=? WHERE id=?",
            (body.claim_id, body.reason, actor.id, now, now, conflict_id),
        )
        audit.record(group_name="admin", object_type="claim_conflict", object_id=conflict_id,
                     action="Ручное разрешение конфликта источников", user_id=actor.id,
                     user_login=actor.login,
                     old_value={"status": conflict["status"]},
                     new_value={"status": "manual_override", "claim_id": body.claim_id,
                                "reason": body.reason})
        journal_catalog.refresh_entity(claim["entity_type"], claim["entity_id"])
    return resolve_claim(conflict["entity_type"], conflict["entity_id"], conflict["field"])


# ---------------------------------------------------------------------------
#  M2: коннекторы, официальные файлы, health и журнал запусков
# ---------------------------------------------------------------------------


@router.get("/source-health")
def source_health(actor: CurrentActor):
    return source_etl.health_report()


@router.post("/connectors/{source_id}/run")
def run_source_connector(source_id: str, body: ConnectorRunBody, actor: CurrentActor):
    _require_manage(actor)
    request = source_etl.ConnectorRequest(**body.model_dump())
    try:
        return source_etl.run_connector(
            source_id, request, actor_id=actor.id, actor_login=actor.login,
        )
    except source_etl.SourceError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from None


@router.post("/imports/{source_id}")
def import_source_file(
    source_id: str,
    actor: CurrentActor,
    file: UploadFile = File(...),
    verified: bool = Form(False),
    source_url: str = Form(..., min_length=8, max_length=4000),
    license_note: str = Form(..., min_length=3, max_length=2000),
    release_date: str = Form(..., pattern=r"^\d{4}-\d{2}-\d{2}$"),
):
    _require_manage(actor)
    raw = file.file.read(settings.upload_max_bytes + 1)
    if len(raw) > settings.upload_max_bytes:
        raise HTTPException(status_code=413, detail="Файл превышает допустимый размер")
    try:
        return source_etl.import_official_file(
            source_id, filename=file.filename or "official-file", raw=raw,
            source_url=source_url.strip(), license_note=license_note.strip(),
            release_date=release_date, verified=verified,
            actor_id=actor.id, actor_login=actor.login,
        )
    except source_etl.SourceError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from None


@router.get("/runs")
def source_runs(actor: CurrentActor, source_id: str = "", limit: int = Query(default=50, ge=1, le=500)):
    return {"items": source_etl.list_runs(source_id, limit)}


@router.get("/imports")
def source_imports(actor: CurrentActor, source_id: str = "", limit: int = Query(default=50, ge=1, le=500)):
    return {"items": source_etl.list_imports(source_id, limit)}


@router.get("/snapshots/{snapshot_id}/diff")
def source_snapshot_diff(snapshot_id: str, actor: CurrentActor):
    try:
        return source_etl.snapshot_diff_report(snapshot_id)
    except source_etl.SourceError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from None


# ---------------------------------------------------------------------------
#  M3: каталог, поиск, карточка и сравнение журналов
# ---------------------------------------------------------------------------


@router.get("/journals/filters")
def journal_filters(actor: CurrentActor):
    return journal_catalog.filters()


@router.post("/journals/compare")
def compare_journals(body: JournalCompareBody, actor: CurrentActor):
    try:
        return journal_catalog.compare_journals(body.ids)
    except journal_catalog.JournalNotFound:
        raise HTTPException(status_code=404, detail="Один из журналов не найден") from None
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None


@router.get("/currencies/rates")
def currency_rate(actor: CurrentActor, code: str = Query(default="EUR", min_length=3, max_length=3)):
    return publication_currency.rate(code)


@router.get("/journals/terms")
def journal_terms(actor: CurrentActor, q: str = Query(default="", max_length=500)):
    return publication_terms.expand(q)


@router.get("/journals/{journal_id}/apc/conversion")
def journal_apc_conversion(actor: CurrentActor, journal_id: str,
                           to: str = Query(default="RUB", pattern="^[A-Z]{3}$")):
    try:
        journal = journal_catalog.get_journal(journal_id)
    except journal_catalog.JournalNotFound:
        raise HTTPException(status_code=404, detail="Журнал не найден") from None
    converted = []
    for option in journal.get("apc", {}).get("converted", {}).get("options", []):
        converted.append({"field": option["field"], "original": option["original"],
                          "result": publication_currency.convert(
                              option["original"]["value"], option["original"]["currency"], to)})
    return {"journal_id": journal["id"], "to": to, "options": converted,
            "usable": any(item["result"].get("usable") for item in converted)}


@router.get("/journals/{journal_id}/finance/quote")
def journal_finance_quote(actor: CurrentActor, journal_id: str,
                          grant_id: str = Query(default="", max_length=100)):
    try:
        return publication_finance.quote(journal_id, grant_id or None)
    except publication_finance.FinanceError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from None
    except journal_catalog.JournalNotFound:
        raise HTTPException(status_code=404, detail="Журнал не найден") from None


@router.post("/finance/import/preview", status_code=200)
async def finance_import_preview(actor: CurrentActor, file: UploadFile = File(...)):
    _require_manage(actor)
    raw = await file.read(publication_finance_parser.MAX_BYTES + 1)
    try:
        return publication_finance_parser.parse(file.filename or "", raw)
    except publication_finance_parser.FinanceParseError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from None


@router.get("/reports/grants-kpi")
def grants_kpi(actor: CurrentActor):
    try:
        return publication_grants.report(actor)
    except AccessDenied as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from None


@router.get("/reports/analytics")
def publication_analytics_report(actor: CurrentActor):
    """M10: аналитика портфеля, compliance, APC и provenance. Только чтение."""
    publication_analytics.require_view(actor)
    return publication_analytics.build_report()


@router.get("/reports/analytics/export")
def publication_analytics_export(
    actor: CurrentActor,
    format: str = Query(default="csv", pattern="^(csv|xlsx)$"),
):
    """M10: выгрузка аналитики CSV/XLSX с записью факта в журнал аудита."""
    try:
        bundle = publication_analytics.build_export(actor, format)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    filename = "publication-analytics-" + bundle["as_of"][:10].replace("-", "") + "." + format
    headers = {
        "Content-Disposition": f'attachment; filename="{filename}"',
        "X-Analytics-Rows": str(bundle["rows"]),
        "X-Analytics-Total": str(bundle["total"]),
        "X-Analytics-Truncated": "true" if bundle["truncated"] else "false",
        "X-Analytics-As-Of": bundle["as_of"],
    }
    return Response(content=bundle["content"], media_type=bundle["media_type"],
                    headers=headers)


@router.post("/journals/rank")
def rank_journals(body: JournalRankBody, actor: CurrentActor):
    try:
        return publication_ranking.rank(body.profile_id, body.ids, body.terms, body.budget_rub)
    except publication_ranking.RankingError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from None
    except journal_catalog.JournalNotFound:
        raise HTTPException(status_code=404, detail="Один из журналов не найден") from None


@router.get("/journals")
def list_journals(
    actor: CurrentActor,
    q: str = Query(default="", max_length=500),
    vak_code: str = Query(default="", max_length=50),
    asjc: str = Query(default="", max_length=50),
    quartile: str = Query(default="", max_length=20),
    oa: bool | None = Query(default=None),
    max_apc: float | None = Query(default=None, ge=0),
    apc_currency: str = Query(default="EUR", pattern="^[A-Z]{3}$"),
    max_review_days: float | None = Query(default=None, ge=0),
    country: str = Query(default="", max_length=100),
    language: str = Query(default="", max_length=100),
    sort: str = Query(default="title", pattern="^(title|newest|apc|review)$"),
    expand_terms: bool = Query(default=False),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
):
    return journal_catalog.search_journals(
        q=q, vak_code=vak_code, asjc=asjc, quartile=quartile, oa=oa,
        max_apc=max_apc, apc_currency=apc_currency,
        max_review_days=max_review_days, country=country, language=language,
        sort=sort, expand_terms=expand_terms, limit=limit, offset=offset,
    )


@router.get("/journals/{journal_id:path}")
def get_journal(journal_id: str, actor: CurrentActor):
    try:
        return journal_catalog.get_journal(journal_id)
    except journal_catalog.JournalNotFound:
        raise HTTPException(status_code=404, detail="Журнал не найден") from None
