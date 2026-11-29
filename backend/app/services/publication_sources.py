# -*- coding: utf-8 -*-
"""M2: коннекторы официальных источников и файловые импортёры.

Модуль намеренно не содержит скрейпинга страниц. HTTP-запросы идут только к
официальным API из publication_sources. Лицензионные перечни принимаются как
проверенные человеком файлы. Каждый импортированный показатель создаёт claim,
ссылающийся на immutable-снапшот (M1).
"""
from __future__ import annotations

import base64
import csv
import hashlib
import io
import json
import math
import os
import re
import threading
import time
import uuid
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, Callable, Iterable
from urllib.parse import parse_qsl, quote, urlencode, urlsplit, urlunsplit

import httpx
from openpyxl import load_workbook

from .. import audit
from ..config import env, env_int, settings
from ..db import execute, query, query_one, transaction
from ..utils import new_id, now_iso
from . import publication_journals

API_CONNECTORS = {
    "crossref", "openalex", "doaj", "unpaywall", "ror", "orcid", "cbr",
}
MAX_IMPORT_ROWS = 100_000

FILE_EXTENSIONS: dict[str, set[str]] = {
    "vak-list": {".xlsx"},
    "scopus-sources": {".csv"},
    "sjr": {".csv"},
    "white-list-rcsi": {".csv", ".xlsx"},
    "hijacked-signals": {".csv", ".json", ".xlsx"},
    "wos-mjl": {".csv", ".xlsx"},
}

_RATE_LOCKS: dict[str, threading.Lock] = {}
_RATE_NEXT: dict[str, float] = {}
_RATE_GUARD = threading.Lock()


class SourceError(RuntimeError):
    """Ожидаемая ошибка коннектора/импорта без внутренних подробностей."""

    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.status_code = status_code


@dataclass(frozen=True)
class ClaimDraft:
    entity_type: str
    entity_id: str
    field: str
    value: Any
    url: str | None = None


@dataclass
class ConnectorRequest:
    doi: str = ""
    issn: str = ""
    orcid: str = ""
    query: str = ""
    currency_codes: list[str] | None = None
    max_pages: int = 10

    def __post_init__(self) -> None:
        if not 1 <= self.max_pages <= 50:
            raise ValueError("max_pages должен быть от 1 до 50")


def dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str, allow_nan=False)


def loads(value: str | None, default: Any = None) -> Any:
    try:
        return json.loads(value or "")
    except (TypeError, ValueError):
        return default


def parse_time(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def normalize_timestamp(value: str) -> str:
    """ISO timestamp → UTC seconds; будущие даты не принимаем."""
    parsed = parse_time(value)
    if parsed is None:
        raise SourceError("Некорректная дата получения", 400)
    if parsed > datetime.now(timezone.utc) + timedelta(minutes=5):
        raise SourceError("Дата получения не может быть в будущем", 400)
    return parsed.astimezone(timezone.utc).isoformat(timespec="seconds")


def reset_rate_limits() -> None:
    """Сброс in-memory лимитера для изолированных тестов."""
    with _RATE_GUARD:
        _RATE_NEXT.clear()


def _source(source_id: str) -> dict:
    row = query_one("SELECT * FROM publication_sources WHERE id=?", (source_id,))
    if row is None:
        raise SourceError("Источник не найден", 404)
    return dict(row)


def _state(source_id: str) -> dict:
    row = query_one("SELECT * FROM publication_source_state WHERE source_id=?", (source_id,))
    if row is not None:
        return dict(row)
    now = now_iso()
    execute(
        "INSERT OR IGNORE INTO publication_source_state(source_id,updated_at) VALUES(?,?)",
        (source_id, now),
    )
    return dict(query_one("SELECT * FROM publication_source_state WHERE source_id=?", (source_id,)))


def redact_url(url: str) -> str:
    """Секреты и userinfo не попадают в снапшот, claim, аудит или health."""
    try:
        parts = urlsplit(url)
        if parts.scheme.lower() not in {"http", "https"} or not parts.hostname:
            return "invalid://redacted"
        host = parts.hostname
        if ":" in host and not host.startswith("["):
            host = f"[{host}]"
        try:
            port = f":{parts.port}" if parts.port else ""
        except ValueError:
            return "invalid://redacted"
        sensitive_exact = {"key", "token", "password", "passwd", "secret", "sig"}
        sensitive_markers = (
            "apikey", "accesstoken", "refreshtoken", "securitytoken", "authorization",
            "email", "mailto", "password", "passwd", "secret", "signature", "credential",
            "token", "authcode", "accesskey", "sessionkey", "privatekey",
        )

        def is_sensitive(name: str) -> bool:
            normalized = re.sub(r"[^a-z0-9]", "", name.lower())
            return normalized in sensitive_exact or any(marker in normalized
                                                        for marker in sensitive_markers)

        kept = [(key, value) for key, value in parse_qsl(parts.query, keep_blank_values=True)
                if not is_sensitive(key)]
        # Fragment может содержать OAuth-код или подписанный токен; для
        # provenance он не нужен и всегда отбрасывается.
        return urlunsplit((parts.scheme, host + port, parts.path, urlencode(kept), ""))
    except (TypeError, ValueError):
        return "invalid://redacted"


def _normalise_issn(value: Any) -> str:
    text = re.sub(r"[^0-9Xx]", "", str(value or "")).upper()
    return text if len(text) == 8 else ""


def valid_issn(value: Any) -> bool:
    issn = _normalise_issn(value)
    if len(issn) != 8 or not issn[:7].isdigit():
        return False
    check = sum((8 - index) * int(char) for index, char in enumerate(issn[:7]))
    remainder = (11 - check % 11) % 11
    expected = "X" if remainder == 10 else str(remainder)
    return issn[-1] == expected


def _normalise_orcid(value: str) -> str:
    text = re.sub(r"[^0-9Xx]", "", value or "").upper()
    return text if len(text) == 16 else ""


def _doi(value: str) -> str:
    text = (value or "").strip()
    text = re.sub(r"^https?://(?:dx\.)?doi\.org/", "", text, flags=re.IGNORECASE)
    text = re.sub(r"^doi:\s*", "", text, flags=re.IGNORECASE)
    if not re.match(r"^10\.\d{4,9}/\S+$", text):
        raise SourceError("Некорректный DOI")
    return text.lower()


def _maybe_doi(value: Any) -> str:
    try:
        return _doi(str(value or ""))
    except SourceError:
        return ""


def _entity_key(prefix: str, value: str) -> str:
    return prefix + ":" + value.strip().lower()


def _required_env(source: dict) -> str | None:
    source_id = source["id"]
    if source_id == "unpaywall":
        return "UNPAYWALL_EMAIL" if not env("UNPAYWALL_EMAIL") else None
    if source_id == "sherpa-romeo":
        return "SHERPA_ROMEO_API_KEY" if not env("SHERPA_ROMEO_API_KEY") else None
    return None


def configuration_status(source: dict) -> tuple[str, str | None]:
    missing = _required_env(source)
    if missing:
        return "not_configured", f"Не задана переменная {missing}"
    if source.get("auth_type") in {"file", "licensed_file", "manual"}:
        return "file_required", "Требуется проверенный официальный файл"
    return "ready", None


def _latest_snapshot(source_id: str, request_url: str) -> dict | None:
    row = query_one(
        "SELECT * FROM publication_source_snapshots WHERE source_id=? AND request_url=?"
        " ORDER BY julianday(retrieved_at) DESC, rowid DESC LIMIT 1",
        (source_id, request_url),
    )
    return dict(row) if row else None


def _current_validator(source_id: str, request_url: str, method: str = "GET") -> dict | None:
    row = query_one(
        "SELECT * FROM publication_source_validators WHERE source_id=? AND request_url=? AND method=?",
        (source_id, redact_url(request_url), method.upper()),
    )
    return dict(row) if row else None


def _store_validator(source_id: str, request_url: str, method: str, *,
                     etag: str | None, last_modified: str | None) -> None:
    if not etag and not last_modified:
        return
    now = now_iso()
    execute(
        "INSERT INTO publication_source_validators"
        " (source_id,request_url,method,etag,last_modified,updated_at) VALUES(?,?,?,?,?,?)"
        " ON CONFLICT(source_id,request_url,method) DO UPDATE SET"
        " etag=COALESCE(excluded.etag,publication_source_validators.etag),"
        " last_modified=COALESCE(excluded.last_modified,publication_source_validators.last_modified),"
        " updated_at=excluded.updated_at",
        (source_id, redact_url(request_url), method.upper(), etag, last_modified, now),
    )


def _list_diff(before: list, after: list, path: str = "") -> dict:
    def base_key(item: Any) -> str:
        if isinstance(item, dict):
            if item.get("entity_id") and item.get("field"):
                return f"claim:{item['entity_id']}:{item['field']}"
            for name in ("id", "issn", "title", "put-code", "code", "CharCode"):
                if item.get(name) not in (None, ""):
                    return f"{name}:{item[name]}"
        return "value:" + dumps(item)

    def keyed(items: list) -> dict[str, Any]:
        counts: dict[str, int] = {}
        result = {}
        for item in items:
            base = base_key(item)
            occurrence = counts.get(base, 0)
            counts[base] = occurrence + 1
            result[f"{base}#{occurrence}"] = item
        return result

    old_map = keyed(before)
    new_map = keyed(after)
    added = [new_map[name] for name in new_map.keys() - old_map.keys()]
    removed = [old_map[name] for name in old_map.keys() - new_map.keys()]
    changed = []
    for name in old_map.keys() & new_map.keys():
        if old_map[name] != new_map[name]:
            nested = snapshot_diff(old_map[name], new_map[name], path + f"[{name}]")
            changed.append({"key": name, "before": old_map[name], "after": new_map[name],
                            "nested": nested})
    return {"added": added, "removed": removed, "modified": changed}


def snapshot_diff(before: Any, after: Any, path: str = "") -> dict:
    """Ограниченный структурный дифф; полные тела остаются в снапшотах."""
    if before == after:
        return {"changed": False, "added": 0, "removed": 0, "modified": 0, "changes": []}
    if isinstance(before, dict) and isinstance(after, dict):
        added_keys = after.keys() - before.keys()
        removed_keys = before.keys() - after.keys()
        common_changed = [name for name in before.keys() & after.keys()
                          if before[name] != after[name]]
        changes = ([{"path": f"{path}.{name}", "after": after[name]} for name in sorted(added_keys)]
                   + [{"path": f"{path}.{name}", "before": before[name]} for name in sorted(removed_keys)])
        modified = 0
        for name in sorted(common_changed):
            nested = snapshot_diff(before[name], after[name], f"{path}.{name}")
            modified += int(nested["added"]) + int(nested["removed"]) + int(nested["modified"])
            changes.extend(nested["changes"])
        return {"changed": True, "added": len(added_keys), "removed": len(removed_keys),
                "modified": modified, "changes": changes[:20]}
    if isinstance(before, list) and isinstance(after, list):
        if not any(isinstance(item, (dict, list)) for item in [*before, *after]):
            changes = []
            modified = 0
            for index in range(min(len(before), len(after))):
                if before[index] != after[index]:
                    modified += 1
                    changes.append({"path": f"{path}[{index}]", "before": before[index],
                                    "after": after[index]})
            added = max(0, len(after) - len(before))
            removed = max(0, len(before) - len(after))
            changes.extend({"path": f"{path}[{index}]", "after": after[index]}
                           for index in range(len(before), len(after)))
            changes.extend({"path": f"{path}[{index}]", "before": before[index]}
                           for index in range(len(after), len(before)))
            return {"changed": True, "added": added, "removed": removed,
                    "modified": modified, "changes": changes[:20]}
        diff = _list_diff(before, after, path)
        changes = ([{"kind": "added", "value": value} for value in diff["added"][:20]]
                   + [{"kind": "removed", "value": value} for value in diff["removed"][:20]]
                   + [{"kind": "modified", "path": f"{path}[{value['key']}]", "value": value}
                      for value in diff["modified"][:20]])
        return {"changed": True, "added": len(diff["added"]), "removed": len(diff["removed"]),
                "modified": len(diff["modified"]), "changes": changes}
    return {"changed": True, "added": 0, "removed": 0, "modified": 1,
            "changes": [{"path": path or "$", "before": before, "after": after}]}


def upsert_snapshot(
    *,
    source_id: str,
    request_url: str,
    body: str,
    content_hash: str,
    content_type: str | None = None,
    status_code: int = 200,
    method: str = "api",
    license_note: str | None = None,
    retrieved_at: str | None = None,
    etag: str | None = None,
    last_modified: str | None = None,
    headers: dict[str, str] | None = None,
    parsed: Any = None,
    force_observation: bool = False,
) -> tuple[dict, bool, str | None]:
    safe_url = redact_url(request_url)
    previous = _latest_snapshot(source_id, safe_url)
    # Идемпотентен только последний observation. Исторический A после A→B→A
    # нельзя считать no-op: иначе значение B останется активным.
    if previous is not None and previous["content_hash"] == content_hash and not force_observation:
        return previous, False, None
    snapshot_id = new_id()
    retrieved = normalize_timestamp(retrieved_at) if retrieved_at else now_iso()
    execute(
        "INSERT INTO publication_source_snapshots"
        " (id,source_id,request_url,content_hash,content_type,body,status_code,method,"
        " license_note,retrieved_at,created_at,etag,last_modified,headers_json,"
        " previous_snapshot_id,parsed_json) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (snapshot_id, source_id, safe_url, content_hash, content_type, body, status_code,
         method, license_note, retrieved, retrieved, etag, last_modified,
         dumps(headers or {}), previous["id"] if previous else None,
         dumps(parsed) if parsed is not None else None),
    )
    diff_id = None
    if previous is not None:
        summary = snapshot_diff(loads(previous.get("parsed_json")), parsed)
        if summary["changed"]:
            diff_id = new_id()
            execute(
                "INSERT INTO publication_snapshot_diffs"
                " (id,source_id,previous_snapshot_id,snapshot_id,summary_json,created_at)"
                " VALUES(?,?,?,?,?,?)",
                (diff_id, source_id, previous["id"], snapshot_id, dumps(summary), retrieved),
            )
    return dict(query_one("SELECT * FROM publication_source_snapshots WHERE id=?", (snapshot_id,))), True, diff_id


def _conflict_id(claim: dict) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL,
                          f"conflict:{claim['entity_type']}:{claim['entity_id']}:{claim['field']}"))


def _refresh_conflict(claim: dict) -> None:
    others = query(
        "SELECT * FROM publication_claims WHERE entity_type=? AND entity_id=? AND field=?"
        " AND status='active' AND id<>?",
        (claim["entity_type"], claim["entity_id"], claim["field"], claim["id"]),
    )
    conflicting = [row for row in others if loads(row["value_json"]) != claim["value"]]
    conflict_id = _conflict_id(claim)
    existing = query_one("SELECT * FROM publication_conflicts WHERE id=?", (conflict_id,))
    now = now_iso()
    if conflicting:
        ids = [claim["id"]] + [row["id"] for row in conflicting]
        preserve_override = bool(
            existing and existing["status"] == "manual_override"
            and existing["resolution_claim_id"] in ids
            and query_one("SELECT 1 FROM publication_claims WHERE id=? AND status='active'",
                          (existing["resolution_claim_id"],))
        )
        if preserve_override:
            execute(
                "UPDATE publication_conflicts SET claim_ids=?,updated_at=? WHERE id=?",
                (dumps(ids), now, conflict_id),
            )
        else:
            execute(
                "INSERT INTO publication_conflicts"
                " (id,entity_type,entity_id,field,claim_ids,status,created_at,updated_at)"
                " VALUES(?,?,?,?,?,'open',?,?)"
                " ON CONFLICT(id) DO UPDATE SET claim_ids=excluded.claim_ids,status='open',"
                " resolution_claim_id=NULL,reason=NULL,resolved_by=NULL,resolved_at=NULL,"
                " updated_at=excluded.updated_at",
                (conflict_id, claim["entity_type"], claim["entity_id"], claim["field"],
                 dumps(ids), now, now),
            )
        return
    active_values = query(
        "SELECT DISTINCT value_json FROM publication_claims WHERE entity_type=? AND entity_id=?"
        " AND field=? AND status='active'",
        (claim["entity_type"], claim["entity_id"], claim["field"]),
    )
    if existing and existing["status"] in {"open", "manual_override"} and len(active_values) <= 1:
        execute(
            "UPDATE publication_conflicts SET status='resolved',resolution_claim_id=NULL,reason=?,"
            " resolved_at=?,updated_at=? WHERE id=?",
            ("Активные источники согласованы после обновления", now, now, conflict_id),
        )


def _settle_conflict(entity_type: str, entity_id: str, field: str) -> None:
    conflict_id = str(uuid.uuid5(
        uuid.NAMESPACE_URL, f"conflict:{entity_type}:{entity_id}:{field}"))
    existing = query_one("SELECT * FROM publication_conflicts WHERE id=?", (conflict_id,))
    active_values = query(
        "SELECT DISTINCT value_json FROM publication_claims WHERE entity_type=? AND entity_id=?"
        " AND field=? AND status='active'", (entity_type, entity_id, field))
    if existing and existing["status"] in {"open", "manual_override"}:
        resolution_active = bool(existing["resolution_claim_id"] and query_one(
            "SELECT 1 FROM publication_claims WHERE id=? AND status='active'",
            (existing["resolution_claim_id"],)))
        now = now_iso()
        if len(active_values) <= 1:
            execute(
                "UPDATE publication_conflicts SET status='resolved',resolution_claim_id=NULL,reason=?,"
                " resolved_at=?,updated_at=? WHERE id=?",
                ("Активные источники согласованы после обновления", now, now, conflict_id),
            )
        elif existing["status"] == "manual_override" and not resolution_active:
            execute(
                "UPDATE publication_conflicts SET status='open',resolution_claim_id=NULL,"
                " reason=NULL,resolved_by=NULL,resolved_at=NULL,updated_at=? WHERE id=?",
                (now, conflict_id),
            )


def store_claims(snapshot: dict, drafts: Iterable[ClaimDraft], *, actor_id: str | None = None,
                 actor_login: str | None = None, complete: bool = False) -> int:
    """Пишет claims; для полного ответа снимает активные исчезнувшие поля.

    ``complete=True`` применяется к одной записи API или к полному файловому
    перечню. Для отдельной страницы cursorного списка это опасно: отсутствие
    записи на странице не означает удаление из источника.
    """
    source = _source(snapshot["source_id"])
    items = [draft for draft in drafts
             if draft.value is not None and draft.value != "" and draft.value != [] and draft.value != {}]
    current_keys = {(draft.entity_type, draft.entity_id, draft.field) for draft in items}
    touched_entities = {(draft.entity_type, draft.entity_id) for draft in items}
    if complete and snapshot.get("previous_snapshot_id"):
        previous_claims = query(
            "SELECT c.* FROM publication_claims c JOIN publication_source_snapshots s"
            " ON s.id=c.snapshot_id WHERE c.source_id=? AND s.request_url=?"
            " AND c.status='active'",
            (snapshot["source_id"], snapshot["request_url"]),
        )
        now = now_iso()
        removed_keys = set()
        for old in previous_claims:
            key = (old["entity_type"], old["entity_id"], old["field"])
            if key not in current_keys:
                execute("UPDATE publication_claims SET status='superseded',updated_at=? WHERE id=?",
                        (now, old["id"]))
                removed_keys.add(key)
                touched_entities.add((old["entity_type"], old["entity_id"]))
        for entity_type, entity_id, field in removed_keys:
            _settle_conflict(entity_type, entity_id, field)
    count = 0
    for draft in items:
        value_json = dumps(draft.value)
        claim_id = str(uuid.uuid5(
            uuid.NAMESPACE_URL,
            f"publication-claim:{draft.entity_type}:{draft.entity_id}:{draft.field}:"
            f"{snapshot['source_id']}:{snapshot['id']}",
        ))
        existing = query_one("SELECT id FROM publication_claims WHERE id=?", (claim_id,))
        if existing:
            continue
        now = now_iso()
        execute(
            "UPDATE publication_claims SET status='superseded',updated_at=?"
            " WHERE entity_type=? AND entity_id=? AND field=? AND source_id=?"
            " AND status='active' AND id<>?",
            (now, draft.entity_type, draft.entity_id, draft.field, snapshot["source_id"], claim_id),
        )
        execute(
            "INSERT INTO publication_claims"
            " (id,entity_type,entity_id,field,value_json,source_id,snapshot_id,url,retrieved_at,"
            " method,license_note,confidence,verified_by,status,created_at,updated_at)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,'active',?,?)"
            " ON CONFLICT(entity_type,entity_id,field,source_id,snapshot_id) DO NOTHING",
            (claim_id, draft.entity_type, draft.entity_id, draft.field, value_json,
             snapshot["source_id"], snapshot["id"], redact_url(draft.url or snapshot["request_url"]),
             snapshot["retrieved_at"], snapshot["method"],
             snapshot["license_note"] or source["license_note"], 1.0, actor_id, now, now),
        )
        claim = query_one("SELECT * FROM publication_claims WHERE id=?", (claim_id,))
        if claim is None:
            continue
        claim_dict = dict(claim)
        claim_dict["value"] = loads(claim["value_json"])
        _refresh_conflict(claim_dict)
        count += 1
    for entity_type, entity_id in touched_entities:
        publication_journals.refresh_entity(entity_type, entity_id)
    return count


def begin_run(source_id: str, connector: str, *, trigger_type: str = "manual",
              actor_id: str | None = None, actor_login: str | None = None) -> str:
    run_id = new_id()
    now = now_iso()
    execute(
        "INSERT INTO publication_source_runs"
        " (id,source_id,connector,trigger_type,status,started_at,actor_id,actor_login)"
        " VALUES(?,?,?,?,'running',?,?,?)",
        (run_id, source_id, connector, trigger_type, now, actor_id, actor_login),
    )
    state = _state(source_id)
    execute("UPDATE publication_source_state SET last_attempt_at=?,updated_at=? WHERE source_id=?",
            (now, now, source_id))
    return run_id


def finish_run(run_id: str, source_id: str, *, status: str, request_count: int = 0,
               snapshot_count: int = 0, claim_count: int = 0, diff_count: int = 0,
               error: str | None = None, details: dict | None = None, cursor: Any = None,
               etag: str | None = None, last_modified: str | None = None,
               last_request_url: str | None = None, http_status: int | None = None) -> dict:
    now = now_iso()
    with transaction():
        execute(
            "UPDATE publication_source_runs SET status=?,finished_at=?,request_count=?,"
            " snapshot_count=?,claim_count=?,diff_count=?,error=?,details_json=? WHERE id=?",
            (status, now, request_count, snapshot_count, claim_count, diff_count,
             error[:2000] if error else None, dumps(details or {}), run_id),
        )
        _state(source_id)
        if status in {"success", "paused"}:
            execute(
                "UPDATE publication_source_state SET last_http_status=COALESCE(?,last_http_status),"
                " last_request_url=COALESCE(?,last_request_url),cursor_json=?,"
                " etag=COALESCE(?,etag),last_modified=COALESCE(?,last_modified),updated_at=?"
                " WHERE source_id=?",
                (http_status, redact_url(last_request_url) if last_request_url else None,
                 dumps(cursor) if cursor is not None else None, etag, last_modified, now, source_id),
            )
            if status == "success":
                execute(
                    "UPDATE publication_source_state SET last_success_at=?,last_error=NULL,"
                    " consecutive_errors=0,updated_at=? WHERE source_id=?",
                    (now, now, source_id),
                )
        elif status == "error":
            execute(
                "UPDATE publication_source_state SET last_error_at=?,last_error=?,"
                " consecutive_errors=consecutive_errors+1,last_http_status=COALESCE(?,last_http_status),"
                " updated_at=? WHERE source_id=?",
                (now, error[:2000] if error else "Неизвестная ошибка", http_status, now, source_id),
            )
        run = query_one("SELECT * FROM publication_source_runs WHERE id=?", (run_id,))
        audit.record(
            group_name="admin", object_type="publication_source_run", object_id=run_id,
            action="Запуск обновления источника публикаций",
            user_id=run["actor_id"] if run else None,
            user_login=run["actor_login"] if run else None,
            new_value={"source_id": source_id, "status": status,
                       "requests": request_count, "snapshots": snapshot_count,
                       "claims": claim_count},
            outcome="ok" if status in {"success", "skipped", "paused"} else "error",
        )
    return dict(run)


def health_report() -> dict:
    now_dt = datetime.now(timezone.utc)
    rows = query(
        "SELECT s.*, st.last_attempt_at,st.last_success_at,st.last_error_at,st.last_error,"
        " st.consecutive_errors,st.last_http_status,st.last_request_url,st.cursor_json,"
        " st.etag,st.last_modified FROM publication_sources s"
        " LEFT JOIN publication_source_state st ON st.source_id=s.id"
        " ORDER BY s.priority DESC,s.title"
    )
    conflict_sources: dict[str, set[str]] = {}
    for conflict in query("SELECT id,claim_ids FROM publication_conflicts WHERE status='open'"):
        sources = set()
        for claim_id in loads(conflict["claim_ids"], []):
            claim = query_one("SELECT source_id FROM publication_claims WHERE id=?", (claim_id,))
            if claim:
                sources.add(claim["source_id"])
        for source_id in sources:
            conflict_sources.setdefault(source_id, set()).add(conflict["id"])
    latest_status: dict[str, str] = {}
    for run in query("SELECT source_id,status FROM publication_source_runs ORDER BY started_at DESC,rowid DESC"):
        latest_status.setdefault(run["source_id"], run["status"])
    items = []
    for row in rows:
        item = dict(row)
        config_state, config_note = configuration_status(item)
        last_success = parse_time(item.get("last_success_at"))
        lag = (now_dt - last_success).total_seconds() if last_success else None
        ttl = int(item.get("ttl_seconds") or 0)
        if not item["enabled"]:
            health = "disabled"
        elif config_state == "not_configured":
            health = "not_configured"
        elif lag is None:
            if int(item.get("consecutive_errors") or 0) > 0:
                health = "error"
            elif latest_status.get(item["id"]) == "paused":
                health = "paused"
            else:
                health = "awaiting_file" if config_state == "file_required" else "never"
        elif ttl > 0 and lag > ttl:
            health = "stale"
        elif latest_status.get(item["id"]) == "paused":
            health = "paused"
        elif int(item.get("consecutive_errors") or 0) > 0:
            health = "degraded"
        else:
            health = "fresh"
        item.update({
            "health": health,
            "configuration": config_state,
            "configuration_note": config_note,
            "lag_seconds": int(lag) if lag is not None else None,
            "ttl_remaining_seconds": int(ttl - lag) if lag is not None and ttl > 0 else None,
            "cursor": loads(item.get("cursor_json")),
            "open_conflicts": len(conflict_sources.get(item["id"], set())),
        })
        items.append(item)
    return {"items": items, "generated_at": now_iso(), "total": len(items)}


class SourceHttpClient:
    """Один HTTP-клиент на запуск, лимит и concurrency=1 на источник."""

    def __init__(self, source: dict, *, sleep: Callable[[float], None] = time.sleep,
                 timeout: float | None = None):
        self.source = source
        self.sleep = sleep
        self.timeout = timeout or float(env("PUBLICATION_HTTP_TIMEOUT_SECONDS", "20"))
        self.max_attempts = max(1, env_int("PUBLICATION_HTTP_RETRIES", 3))
        self.request_count = 0
        self._client = httpx.Client(follow_redirects=True, timeout=self.timeout)

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self._client.close()

    def _wait_for_slot(self) -> None:
        rate = max(0.1, float(self.source.get("rate_limit_per_sec") or 1))
        key = self.source["id"]
        with _RATE_GUARD:
            lock = _RATE_LOCKS.setdefault(key, threading.Lock())
            next_at = _RATE_NEXT.get(key, 0.0)
        with lock:
            delay = max(0.0, next_at - time.monotonic())
            if delay:
                self.sleep(delay)
            with _RATE_GUARD:
                _RATE_NEXT[key] = time.monotonic() + 1.0 / rate

    @staticmethod
    def _retry_after(response: httpx.Response) -> float | None:
        value = response.headers.get("Retry-After")
        if not value:
            return None
        try:
            return max(0.0, float(value))
        except ValueError:
            try:
                parsed = parsedate_to_datetime(value)
                if parsed.tzinfo is None:
                    parsed = parsed.replace(tzinfo=timezone.utc)
                return max(0.0, (parsed - datetime.now(timezone.utc)).total_seconds())
            except (TypeError, ValueError):
                return None

    def request(self, method: str, url: str, *, params: dict | None = None,
                headers: dict | None = None, conditional: bool = True,
                allow_status: set[int] | None = None) -> httpx.Response:
        request_headers = {
            "User-Agent": env("PUBLICATION_USER_AGENT", "reestr-science/1.0"),
            "Accept": "application/json, application/xml;q=0.9, */*;q=0.5",
        }
        request_headers.update(headers or {})
        # Валидатор принадлежит конкретному представлению, а не источнику или
        # голому endpoint: cursor-страницы и разные фильтры имеют свои ETag.
        effective_url = redact_url(str(httpx.URL(url, params=params or {})))
        validator = _current_validator(self.source["id"], effective_url, method) if conditional else None
        previous = _latest_snapshot(self.source["id"], effective_url) if conditional else None
        etag = (validator or {}).get("etag") or (previous or {}).get("etag")
        last_modified = ((validator or {}).get("last_modified")
                         or (previous or {}).get("last_modified"))
        if etag:
            request_headers["If-None-Match"] = etag
        if last_modified:
            request_headers["If-Modified-Since"] = last_modified
        last_error = ""
        last_status = None
        for attempt in range(self.max_attempts):
            response = None
            self._wait_for_slot()
            self.request_count += 1
            try:
                response = self._client.request(method, url, params=params, headers=request_headers)
            except httpx.HTTPError as exc:
                last_error = f"Сетевая ошибка: {type(exc).__name__}"
                last_status = None
            else:
                last_status = response.status_code
                if response.status_code == 304:
                    return response
                retryable = response.status_code in {408, 425, 429, 500, 502, 503, 504}
                if not retryable:
                    if response.status_code >= 400 and response.status_code not in (allow_status or set()):
                        raise SourceError(
                            f"Источник {self.source['title']} вернул HTTP {response.status_code}",
                            502 if response.status_code >= 500 else 400,
                        )
                    return response
                last_error = f"HTTP {response.status_code}"
            if attempt + 1 < self.max_attempts:
                delay = self._retry_after(response) if response is not None else None
                self.sleep(min(120.0, delay if delay is not None else 0.5 * (2 ** attempt)))
        raise SourceError(
            f"Источник {self.source['title']} недоступен после {self.max_attempts} попыток"
            f" ({last_error})", 502,
        )


def _safe_headers(response: httpx.Response) -> dict[str, str]:
    allowed = {"content-type", "etag", "last-modified", "link",
               "x-ratelimit-limit", "x-ratelimit-interval"}
    return {name: value for name, value in response.headers.items() if name.lower() in allowed}


def _capture_response(client: SourceHttpClient, response: httpx.Response, *, parsed: Any = None
                      ) -> tuple[dict, bool, str | None, bool]:
    url = redact_url(str(response.url))
    if response.status_code == 304:
        previous = _latest_snapshot(client.source["id"], url)
        if previous is None:
            raise SourceError("Сервер вернул 304 без локального снапшота; "
                              "повторите запуск без условного запроса", 502)
        _store_validator(client.source["id"], url, response.request.method,
                         etag=response.headers.get("ETag"),
                         last_modified=response.headers.get("Last-Modified"))
        return previous, False, None, True
    _store_validator(client.source["id"], url, response.request.method,
                     etag=response.headers.get("ETag"),
                     last_modified=response.headers.get("Last-Modified"))
    body = response.text
    snapshot, created, diff_id = upsert_snapshot(
        source_id=client.source["id"], request_url=url, body=body,
        content_hash=hashlib.sha256(body.encode("utf-8")).hexdigest(),
        content_type=response.headers.get("Content-Type"), status_code=response.status_code,
        method="api", license_note=client.source.get("license_note"), etag=response.headers.get("ETag"),
        last_modified=response.headers.get("Last-Modified"), headers=_safe_headers(response),
        parsed=parsed if parsed is not None else _parse_json(body),
    )
    return snapshot, created, diff_id, False


def _parse_json(body: str) -> Any:
    try:
        return json.loads(body)
    except (TypeError, ValueError):
        return {"text_sha256": hashlib.sha256(body.encode("utf-8")).hexdigest(),
                "text_length": len(body)}


def _persist_response(client: SourceHttpClient, response: httpx.Response, *, parsed: Any = None,
                      drafts: Iterable[ClaimDraft] | None = None,
                      complete: bool = False) -> tuple[dict, bool, str | None, bool, int]:
    """Снапшот, дифф и claims одной страницы фиксируются атомарно."""
    with transaction():
        snapshot, created, diff_id, not_modified = _capture_response(
            client, response, parsed=parsed)
        claim_count = 0 if not_modified else store_claims(
            snapshot, drafts or [], complete=complete)
    return snapshot, created, diff_id, not_modified, claim_count


def _crossref_claims(data: dict, url: str) -> list[ClaimDraft]:
    message = data.get("message") or {}
    doi = _maybe_doi(message.get("DOI"))
    if not doi:
        return []
    published = ((message.get("published") or {}).get("date-parts") or [[None]])[0]
    issued = ((message.get("issued") or {}).get("date-parts") or [[None]])[0]
    authors = []
    for author in message.get("author") or []:
        authors.append({"given": author.get("given"), "family": author.get("family"),
                        "ORCID": author.get("ORCID"), "affiliation": author.get("affiliation")})
    values = {
        "doi": doi,
        "title": (message.get("title") or [None])[0],
        "published": "-".join(str(part) for part in published) if published[0] else None,
        "issued": "-".join(str(part) for part in issued) if issued[0] else None,
        "container_title": (message.get("container-title") or [None])[0],
        "publisher": message.get("publisher"),
        "type": message.get("type"),
        "issn": message.get("ISSN"),
        "is_referenced_by_count": message.get("is-referenced-by-count"),
        "references_count": message.get("reference-count"),
        "license": message.get("license"),
        "authors": authors or None,
        "funder": message.get("funder"),
    }
    return [ClaimDraft("publication", _entity_key("doi", doi), field, value, url)
            for field, value in values.items() if value is not None]


def _openalex_work_claims(data: dict, url: str) -> list[ClaimDraft]:
    doi = _maybe_doi(data.get("doi"))
    if not doi:
        return []
    source = data.get("primary_location", {}).get("source") or {}
    values = {
        "doi": doi, "title": data.get("title"), "publication_date": data.get("publication_date"),
        "publication_year": data.get("publication_year"), "type": data.get("type"),
        "cited_by_count": data.get("cited_by_count"), "open_access": data.get("open_access"),
        "best_oa_location": data.get("best_oa_location"), "primary_source": source,
        "topics": data.get("topics"), "authorships": data.get("authorships"),
    }
    return [ClaimDraft("publication", _entity_key("doi", doi), field, value, url)
            for field, value in values.items() if value is not None]


def _openalex_source_claims(data: dict, url: str) -> list[ClaimDraft]:
    issn = next((_normalise_issn(value) for value in data.get("issn") or []
                 if valid_issn(value)), "")
    openalex_id = str(data.get("id") or hashlib.sha256(dumps(data).encode()).hexdigest())
    if openalex_id.startswith("https://openalex.org/"):
        openalex_id = openalex_id.rsplit("/", 1)[-1]
    entity = _entity_key("issn", issn) if issn else _entity_key("openalex-source", openalex_id)
    values = {
        "title": data.get("display_name") or data.get("title"),
        "openalex_id": data.get("id"),
        "issn": data.get("issn"), "publisher": (data.get("host_organization_name")
                                                or data.get("publisher")),
        "country": data.get("country_code"), "country_code": data.get("country_code"),
        "is_in_doaj": data.get("is_in_doaj"),
        "is_oa": data.get("is_oa"), "apc_prices": data.get("apc_prices"),
        "summary_stats": data.get("summary_stats"), "topics": data.get("topics"),
        "works_count": data.get("works_count"),
    }
    return [ClaimDraft("journal", entity, field, value, url)
            for field, value in values.items() if value is not None]


def _doaj_claims(data: dict, url: str) -> list[ClaimDraft]:
    bib = data.get("bibjson") or {}
    issn = next((_normalise_issn(value) for value in (bib.get("pissn"), bib.get("eissn"))
                 if valid_issn(value)), "")
    if not issn:
        return []
    editorial = bib.get("editorial") or {}
    values = {
        "title": bib.get("title"), "pissn": bib.get("pissn"), "eissn": bib.get("eissn"),
        "apc": bib.get("apc"), "license": bib.get("license"),
        "review_process": editorial.get("review_process"),
        "publication_time": editorial.get("publication_time"),
        "publisher": bib.get("publisher"), "country": bib.get("country"),
        "language": bib.get("language"), "preservation": bib.get("preservation"),
        "waiver": bib.get("waiver"), "keywords": bib.get("keywords"),
        "subject": bib.get("subject"), "doaj_listed": True,
    }
    return [ClaimDraft("journal", _entity_key("issn", issn), field, value, url)
            for field, value in values.items() if value is not None]


def _unpaywall_claims(data: dict, url: str) -> list[ClaimDraft]:
    doi = _maybe_doi(data.get("doi"))
    if not doi:
        return []
    values = {
        "doi": doi, "is_oa": data.get("is_oa"), "oa_status": data.get("oa_status"),
        "best_oa_location": data.get("best_oa_location"), "oa_locations": data.get("oa_locations"),
        "journal_name": data.get("journal_name"), "publisher": data.get("publisher"),
        "year": data.get("year"), "title": data.get("title"),
    }
    return [ClaimDraft("publication", _entity_key("doi", doi), field, value, url)
            for field, value in values.items() if value is not None]


def _orcid_claims(data: dict, orcid: str, url: str) -> list[ClaimDraft]:
    drafts = []
    for group in data.get("group") or []:
        for summary in group.get("work-summary") or []:
            put_code = str(summary.get("put-code") or "")
            if not put_code:
                continue
            external_ids = {str(item.get("external-id-type") or "").lower(): item.get("external-id-value")
                            for item in summary.get("external-ids", {}).get("external-id") or []}
            values = {
                "title": ((summary.get("title") or {}).get("title") or {}).get("value"),
                "type": summary.get("type"), "publication_date": summary.get("publication-date"),
                "journal_title": ((summary.get("journal-title") or {}).get("value")),
                "doi": external_ids.get("doi"), "external_ids": external_ids,
                "url": ((summary.get("url") or {}).get("value")),
            }
            entity = _entity_key("orcid-work", f"{orcid}:{put_code}")
            drafts.extend(ClaimDraft("publication", entity, field, value, url)
                          for field, value in values.items() if value is not None)
    return drafts


def _ror_claims(data: dict, url: str) -> list[ClaimDraft]:
    drafts = []
    for item in data.get("items") or []:
        ror_id = item.get("id") or ""
        if not ror_id:
            continue
        values = {"name": item.get("name"), "country": item.get("country"),
                  "links": item.get("links"), "aliases": item.get("aliases"),
                  "relationships": item.get("relationships"), "status": item.get("status")}
        drafts.extend(ClaimDraft("organization", ror_id, field, value, url)
                      for field, value in values.items() if value is not None)
    return drafts


def _cbr_claims(data: ET.Element, url: str, wanted: set[str]) -> list[ClaimDraft]:
    date = data.attrib.get("Date") or now_iso()[:10]
    drafts = []
    for item in data.findall("Valute"):
        code = item.findtext("CharCode") or ""
        if wanted and code not in wanted:
            continue
        if not code:
            raise SourceError("В ответе ЦБ есть валюта без CharCode", 502)
        try:
            nominal = int(item.findtext("Nominal") or "1")
            value = float((item.findtext("Value") or "").replace(",", "."))
            if nominal <= 0 or not math.isfinite(value) or value < 0:
                raise ValueError
        except ValueError:
            raise SourceError(f"Некорректный курс валюты {code} в ответе ЦБ", 502) from None
        drafts.append(ClaimDraft(
            "currency", _entity_key("currency", code), "rate_rub",
            {"date": date, "nominal": nominal, "value": value, "name": item.findtext("Name")},
            url,
        ))
    return drafts


def _saved_cursor(source_id: str, key: str) -> Any:
    saved = loads(_state(source_id).get("cursor_json"), {})
    if isinstance(saved, dict) and saved.get("key") == key:
        return saved.get("cursor")
    return None


def run_connector(source_id: str, request: ConnectorRequest, *, actor_id: str | None = None,
                  actor_login: str | None = None, trigger_type: str = "manual") -> dict:
    source = _source(source_id)
    if source_id not in API_CONNECTORS:
        raise SourceError("Для этого источника используется файловый импорт")
    if not source["enabled"]:
        raise SourceError("Источник отключён", 409)
    missing = _required_env(source)
    if missing:
        raise SourceError(f"Не задана переменная {missing}", 409)
    run_id = begin_run(source_id, source_id, trigger_type=trigger_type,
                       actor_id=actor_id, actor_login=actor_login)
    snapshots = claims_count = diffs = pages = 0
    cursor: Any = None
    cursor_key = ""
    paused = False
    notes: list[str] = []
    last_url = ""
    last_observed_url = ""
    last_status = None
    etag = last_modified = None
    client: SourceHttpClient | None = None
    try:
        with SourceHttpClient(source) as client:
            base = str(source["base_url"]).rstrip("/")

            def persist(response: httpx.Response, data: Any, drafts: Iterable[ClaimDraft],
                        *, complete: bool = False) -> tuple[dict, bool]:
                nonlocal snapshots, diffs, pages, claims_count, last_status, etag
                nonlocal last_modified, last_observed_url
                snapshot, created, diff_id, not_modified, added = _persist_response(
                    client, response, parsed=data, drafts=drafts, complete=complete)
                snapshots += int(created)
                diffs += int(bool(diff_id))
                pages += 1
                claims_count += added
                last_status = response.status_code
                etag = response.headers.get("ETag") or snapshot.get("etag")
                last_modified = response.headers.get("Last-Modified") or snapshot.get("last_modified")
                last_observed_url = redact_url(str(response.url))
                return snapshot, not_modified

            if source_id == "crossref":
                doi = _doi(request.doi)
                params = {"mailto": env("CROSSREF_MAILTO")} if env("CROSSREF_MAILTO") else None
                last_url = f"{base}/works/{quote(doi, safe='')}"
                response = client.request("GET", last_url, params=params)
                data = None if response.status_code == 304 else response.json()
                drafts = _crossref_claims(data, last_url) if data else []
                complete = (bool(drafts)
                            and any(draft.field == "doi" and draft.value == doi for draft in drafts)
                            and any(draft.field in {"title", "publisher", "type"} for draft in drafts))
                persist(response, data, drafts, complete=complete)
            elif source_id == "openalex":
                if request.doi:
                    target = _doi(request.doi)
                    last_url = base + "/works"
                    filters = f"doi:https://doi.org/{target}"
                elif request.issn:
                    if not valid_issn(request.issn):
                        raise SourceError("Некорректный ISSN")
                    target = _normalise_issn(request.issn)
                    last_url = base + "/sources"
                    filters = f"issn:{target}"
                elif request.query:
                    target = request.query
                    last_url = base + "/works"
                    filters = f"title.search:{target}"
                else:
                    raise SourceError("Укажите DOI, ISSN или поисковый запрос")
                cursor_key = f"openalex:{last_url}:{filters}"
                cursor = _saved_cursor(source_id, cursor_key)
                if cursor is None:
                    cursor = "*"
                if cursor != "*" and not env("OPENALEX_API_KEY"):
                    paused = True
                    notes.append("Сохранённый курсор OpenAlex требует бесплатного OPENALEX_API_KEY")
                else:
                    for offset in range(min(request.max_pages, 50)):
                        params = {"filter": filters, "per-page": 100, "cursor": cursor}
                        if env("OPENALEX_MAILTO"):
                            params["mailto"] = env("OPENALEX_MAILTO")
                        if env("OPENALEX_API_KEY"):
                            params["api_key"] = env("OPENALEX_API_KEY")
                        response = client.request("GET", last_url, params=params)
                        if response.status_code == 304:
                            snapshot, not_modified = persist(response, None, [])
                            data = loads(snapshot.get("parsed_json"), {}) or {}
                        else:
                            data = response.json()
                            drafts = []
                            for record in data.get("results") or []:
                                drafts.extend(_openalex_work_claims(record, last_url)
                                              if last_url.endswith("/works")
                                              else _openalex_source_claims(record, last_url))
                            if request.doi:
                                expected_entity = _entity_key("doi", target)
                            elif request.issn:
                                expected_entity = _entity_key("issn", target)
                            else:
                                expected_entity = ""
                            expected_drafts = [draft for draft in drafts
                                               if draft.entity_id == expected_entity]
                            complete = (bool(expected_entity) and bool(expected_drafts)
                                        and any(draft.field in {"title", "display_name", "publisher"}
                                                for draft in expected_drafts))
                            persist(response, data, drafts, complete=complete)
                        next_cursor = (data.get("meta") or {}).get("next_cursor")
                        if not next_cursor:
                            cursor = None
                            break
                        cursor = next_cursor
                        if not env("OPENALEX_API_KEY"):
                            paused = True
                            notes.append("Курсорная пагинация приостановлена: для следующих страниц "
                                         "нужен бесплатный OPENALEX_API_KEY")
                            break
                        if offset + 1 >= min(request.max_pages, 50):
                            paused = True
                            notes.append("Достигнут лимит страниц запуска; курсор сохранён")
                            break
            elif source_id == "doaj":
                if request.issn:
                    if not valid_issn(request.issn):
                        raise SourceError("Некорректный ISSN")
                    target = f"issn:{_normalise_issn(request.issn)}"
                elif request.query:
                    target = request.query
                else:
                    raise SourceError("Укажите ISSN или поисковый запрос")
                last_url = base + "/search/journals/" + quote(target, safe=":")
                cursor_key = f"doaj:{target}"
                saved_page = _saved_cursor(source_id, cursor_key)
                start_page = int(saved_page) if isinstance(saved_page, int) and saved_page > 0 else 1
                for offset in range(min(request.max_pages, 50)):
                    page = start_page + offset
                    response = client.request("GET", last_url, params={"page": page, "page-size": 100},
                                              headers={"Accept": "application/json"})
                    if response.status_code == 304:
                        snapshot, not_modified = persist(response, None, [])
                        data = loads(snapshot.get("parsed_json"), {}) or {}
                    else:
                        data = response.json()
                        total = int(data.get("total") or 0)
                        drafts = [claim for record in data.get("results") or []
                                  for claim in _doaj_claims(record, last_url)]
                        persist(response, data, drafts,
                                complete=bool(request.issn) and page * 100 >= total)
                    if response.status_code == 304:
                        total = int(data.get("total") or 0)
                    if page * 100 >= total:
                        cursor = None
                        break
                    cursor = page + 1
                    if offset + 1 >= min(request.max_pages, 50):
                        paused = True
                        notes.append("Достигнут лимит страниц запуска; курсор сохранён")
                        break
            elif source_id == "unpaywall":
                doi = _doi(request.doi)
                last_url = f"{base}/{quote(doi, safe='')}"
                response = client.request("GET", last_url, params={"email": env("UNPAYWALL_EMAIL")})
                data = None if response.status_code == 304 else response.json()
                drafts = _unpaywall_claims(data, last_url) if data else []
                complete = (bool(drafts)
                            and any(draft.field == "doi" and draft.value == doi for draft in drafts)
                            and any(draft.field in {"is_oa", "oa_status", "title", "journal_name"}
                                    for draft in drafts))
                persist(response, data, drafts, complete=complete)
            elif source_id == "orcid":
                orcid = _normalise_orcid(request.orcid)
                if len(orcid) != 16:
                    raise SourceError("Некорректный ORCID")
                formatted = "-".join((orcid[:4], orcid[4:8], orcid[8:12], orcid[12:]))
                last_url = f"{base}/{formatted}/works"
                cursor_key = f"orcid:{orcid}"
                saved_page = _saved_cursor(source_id, cursor_key)
                start_page = int(saved_page) if isinstance(saved_page, int) and saved_page > 0 else 1
                for offset in range(min(request.max_pages, 50)):
                    page = start_page + offset
                    response = client.request("GET", last_url,
                                              params={"page": page, "per-page": 100},
                                              headers={"Accept": "application/json"})
                    if response.status_code == 304:
                        snapshot, not_modified = persist(response, None, [])
                        data = loads(snapshot.get("parsed_json"), {}) or {}
                    else:
                        data = response.json()
                        snapshot, not_modified = persist(
                            response, data, _orcid_claims(data, orcid, last_url))
                    link = response.headers.get("Link")
                    if not link:
                        link = loads(snapshot.get("headers_json"), {}).get("link", "")
                    if 'rel="next"' not in link or not data.get("group"):
                        cursor = None
                        break
                    cursor = page + 1
                    if offset + 1 >= min(request.max_pages, 50):
                        paused = True
                        notes.append("Достигнут лимит страниц запуска; курсор сохранён")
                        break
            elif source_id == "ror":
                if not request.query:
                    raise SourceError("Укажите поисковый запрос организации")
                last_url = base + "/organizations"
                cursor_key = "ror:" + _normalise_header(request.query)
                saved_page = _saved_cursor(source_id, cursor_key)
                start_page = int(saved_page) if isinstance(saved_page, int) and saved_page > 0 else 1
                for offset in range(min(request.max_pages, 50)):
                    page = start_page + offset
                    response = client.request("GET", last_url,
                                              params={"query": request.query, "page": page,
                                                      "page-size": 100})
                    if response.status_code == 304:
                        snapshot, not_modified = persist(response, None, [])
                        data = loads(snapshot.get("parsed_json"), {}) or {}
                    else:
                        data = response.json()
                        persist(response, data, _ror_claims(data, last_url))
                    items = data.get("items") or []
                    if not items or len(items) < 100:
                        cursor = None
                        break
                    cursor = page + 1
                    if offset + 1 >= min(request.max_pages, 50):
                        paused = True
                        notes.append("Достигнут лимит страниц запуска; курсор сохранён")
                        break
            elif source_id == "cbr":
                last_url = base
                wanted = {code.strip().upper() for code in (request.currency_codes or []) if code.strip()}
                response = client.request("GET", last_url, headers={"Accept": "application/xml"})
                root = ET.fromstring(response.text) if response.status_code != 304 else None
                drafts = _cbr_claims(root, last_url, wanted) if root is not None else []
                persist(response, None, drafts, complete=not wanted and bool(drafts))
        cursor_state = {"key": cursor_key, "cursor": cursor} if cursor_key and cursor is not None else None
        result = finish_run(
            run_id, source_id, status="paused" if paused else "success",
            request_count=client.request_count, snapshot_count=snapshots,
            claim_count=claims_count, diff_count=diffs,
            details={"pages": pages, "notes": notes, "paused": paused, "cursor_key": cursor_key},
            cursor=cursor_state, etag=etag, last_modified=last_modified,
            last_request_url=last_observed_url or last_url, http_status=last_status,
        )
        result["notes"] = notes
        result["details"] = loads(result.get("details_json"), {})
        result["not_modified"] = snapshots == 0 and claims_count == 0 and not paused
        return result
    except SourceError as exc:
        finish_run(run_id, source_id, status="error",
                   request_count=client.request_count if client else 0,
                   snapshot_count=snapshots, claim_count=claims_count, diff_count=diffs,
                   error=str(exc), details={"notes": notes}, http_status=last_status)
        raise
    except (ValueError, KeyError, ET.ParseError, json.JSONDecodeError) as exc:
        finish_run(run_id, source_id, status="error",
                   request_count=client.request_count if client else 0,
                   snapshot_count=snapshots, claim_count=claims_count, diff_count=diffs,
                   error=f"Некорректный ответ источника: {type(exc).__name__}",
                   details={"notes": notes}, http_status=last_status)
        raise SourceError("Источник вернул некорректные данные", 502) from None
    except Exception as exc:  # noqa: BLE001
        finish_run(run_id, source_id, status="error",
                   request_count=client.request_count if client else 0,
                   snapshot_count=snapshots, claim_count=claims_count, diff_count=diffs,
                   error=f"Внутренняя ошибка коннектора: {type(exc).__name__}",
                   details={"notes": notes}, http_status=last_status)
        raise SourceError("Не удалось завершить обновление источника", 502) from None


def _normalise_header(value: Any) -> str:
    text = str(value or "").lower().replace("ё", "е")
    return re.sub(r"[^a-zа-я0-9]+", " ", text).strip()


def _decode_csv(raw: bytes) -> str:
    for encoding in ("utf-8-sig", "utf-8", "cp1251", "windows-1251"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise SourceError("Не удалось определить кодировку CSV")


def read_table(filename: str, raw: bytes) -> list[dict]:
    suffix = Path(filename).suffix.lower()
    rows: list[tuple[int, list[Any]]] = []
    if suffix == ".csv":
        text = _decode_csv(raw)
        try:
            dialect = csv.Sniffer().sniff(text[:8192], delimiters=";,\t|")
        except csv.Error:
            dialect = csv.excel
        reader = csv.reader(io.StringIO(text), dialect)
        try:
            for index, row in enumerate(reader, 1):
                if any(str(value).strip() for value in row):
                    rows.append((index, list(row)))
                    if len(rows) > MAX_IMPORT_ROWS:
                        raise SourceError(f"Файл содержит более {MAX_IMPORT_ROWS} строк")
        except csv.Error as exc:
            raise SourceError("Некорректный CSV-файл") from exc
    elif suffix == ".xlsx":
        try:
            workbook = load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
            sheet = workbook.active
            try:
                for index, row in enumerate(sheet.iter_rows(values_only=True), 1):
                    if any(value not in (None, "") for value in row):
                        rows.append((index, list(row)))
                        if len(rows) > MAX_IMPORT_ROWS:
                            raise SourceError(f"Файл содержит более {MAX_IMPORT_ROWS} строк")
            finally:
                workbook.close()
        except SourceError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise SourceError("Некорректный XLSX-файл") from exc
    elif suffix == ".json":
        try:
            data = json.loads(raw.decode("utf-8-sig"),
                              parse_constant=lambda value: (_ for _ in ()).throw(
                                  ValueError(f"non-finite {value}")))
        except (UnicodeDecodeError, ValueError) as exc:
            raise SourceError("Некорректный JSON-файл") from exc
        if isinstance(data, dict):
            data = data.get("items") or data.get("results") or data.get("signals")
        if not isinstance(data, list) or not all(isinstance(item, dict) for item in data):
            raise SourceError("JSON должен содержать массив объектов")
        if len(data) > MAX_IMPORT_ROWS:
            raise SourceError(f"Файл содержит более {MAX_IMPORT_ROWS} строк")
        return [dict(item, __row__=index) for index, item in enumerate(data, 1)]
    else:
        raise SourceError("Поддерживаются CSV, XLSX и JSON")
    if not rows:
        raise SourceError("Файл не содержит строк")
    headers = [_normalise_header(value) for value in rows[0][1]]
    if not any(headers) or len([name for name in headers if name]) != len(set(name for name in headers if name)):
        raise SourceError("В первой строке нужны уникальные заголовки столбцов")
    result = []
    for row_number, values in rows[1:]:
        if not any(str(value).strip() for value in values):
            continue
        item = {name: ("" if index >= len(values) or values[index] is None else str(values[index]).strip())
                for index, name in enumerate(headers) if name}
        item["__row__"] = row_number
        result.append(item)
    if not result:
        raise SourceError("В файле нет строк данных")
    return result


def _pick(row: dict, *aliases: str) -> str:
    for alias in aliases:
        value = row.get(_normalise_header(alias), "")
        if value:
            return value.strip()
    return ""


def _title_entity(issn: str, title: str) -> str:
    if issn:
        return _entity_key("issn", issn)
    digest = hashlib.sha256(_normalise_header(title).encode()).hexdigest()[:24]
    return _entity_key("journal-title", digest)


def _split_codes(value: str) -> list[str]:
    return [part.strip() for part in re.split(r"[,;\n]+", value) if part.strip()]


def _vak_group(value: str) -> str:
    text = value.upper().replace(" ", "")
    for group in ("K1", "K2", "K3"):
        if group in text:
            return group
    match = re.search(r"(?:CATEGORY|GROUP|КАТЕГОРИЯ|ГРУППА)?\s*([123])", text)
    return "K" + match.group(1) if match else ""


def _file_claims(source_id: str, rows: list[dict], *, request_url: str,
                 release_date: str) -> tuple[list[ClaimDraft], list[dict]]:
    drafts: list[ClaimDraft] = []
    errors: list[dict] = []
    seen_entities: set[str] = set()
    for row in rows:
        row_number = row.get("__row__", "?")
        title = _pick(row, "title", "journal", "journal title", "source title", "название журнала",
                      "название", "журнал")
        raw_issn = _pick(row, "issn", "eissn", "pissn", "print issn", "online issn", "электронный issn")
        issn = _normalise_issn(raw_issn)
        reason = ""
        if not title:
            reason = "не указано название журнала"
        elif raw_issn and not valid_issn(raw_issn):
            reason = "некорректная контрольная сумма ISSN"
        if reason:
            errors.append({"row": row_number, "reason": reason})
            continue
        entity = _title_entity(issn, title)
        if entity in seen_entities:
            errors.append({"row": row_number, "reason": "дубликат журнала в файле"})
            continue
        seen_entities.add(entity)
        values: dict[str, Any] = {"title": title}
        if issn:
            values["issn"] = issn
        asjc_codes = _split_codes(_pick(row, "asjc", "asjc codes", "asjc code", "асjc"))
        lcc_codes = _split_codes(_pick(row, "lcc", "lcc codes", "lcc code"))
        if asjc_codes:
            values["asjc_codes"] = asjc_codes
        if lcc_codes:
            values["lcc_codes"] = lcc_codes
        if source_id == "vak-list":
            group = _vak_group(_pick(row, "vak group", "category", "группа", "категория", "к1 к2 к3"))
            codes = _split_codes(_pick(row, "specialties", "specialty codes", "шифры специальностей",
                                       "специальности"))
            if not group:
                errors.append({"row": row_number, "reason": "не определена группа К1/К2/К3"})
                continue
            values.update({"vak_group": group, "specialty_codes": codes, "vak_status": "included",
                           "vak_release_date": release_date,
                           "publisher": _pick(row, "publisher", "издатель")})
        elif source_id in {"scopus-sources", "wos-mjl"}:
            raw_status = _pick(row, "status", "coverage status", "статус", "active discontinued")
            normalized = _normalise_header(raw_status)
            discontinued = normalized in {"discontinued", "inactive", "прекращен", "прекращено",
                                           "не активен", "not active"}
            active = normalized in {"active", "активен", "активный", "current"}
            if raw_status:
                values["coverage_status"] = raw_status
            status_field = "scopus_status" if source_id == "scopus-sources" else "wos_status"
            if discontinued:
                values[status_field] = "discontinued"
            elif active:
                values[status_field] = "active"
            values.update({"coverage_years": _pick(row, "coverage years", "coverage", "годы покрытия"),
                           "publisher": _pick(row, "publisher", "издатель"),
                           "source_release_date": release_date})
            if source_id == "wos-mjl":
                values["wos_index"] = _pick(row, "index", "collection", "индекс", "scie sssi esci ahci")
        elif source_id == "sjr":
            raw_year = _pick(row, "year", "год")
            raw_sjr = _pick(row, "sjr", "sjr value")
            try:
                year = int(raw_year)
                sjr_value = float(raw_sjr.replace(",", "."))
                if not math.isfinite(sjr_value) or sjr_value < 0 or not 1000 <= year <= 2100:
                    raise ValueError
            except ValueError:
                errors.append({"row": row_number,
                               "reason": "год (1000–2100) и конечный неотрицательный SJR должны быть числами"})
                continue
            values.update({"sjr": sjr_value, "sjr_year": year,
                           "quartile": _pick(row, "quartile", "квартиль"),
                           "subject_area": _pick(row, "subject area", "area", "category", "категория"),
                           "h_index": _pick(row, "h index", "h-index"),
                           "publisher": _pick(row, "publisher", "издатель"),
                           "country": _pick(row, "country", "страна")})
        elif source_id == "white-list-rcsi":
            raw_level = _pick(row, "level", "white list level", "уровень", "уровень белого списка")
            match = re.search(r"[1-4]", raw_level)
            if not match:
                errors.append({"row": row_number, "reason": "уровень белого списка должен быть 1–4"})
                continue
            values.update({"white_list_level": int(match.group()),
                           "white_list_status": _pick(row, "status", "статус") or "included",
                           "white_list_release_date": release_date,
                           "rcsi": _pick(row, "rcsi", "rinc", "ринц")})
        elif source_id == "hijacked-signals":
            domain = _pick(row, "domain", "hijacked domain", "домен")
            legitimate_domain = _pick(row, "legitimate domain", "official domain", "подлинный домен")
            evidence = _pick(row, "evidence", "evidence url", "url", "источник", "ссылка")
            if not domain and not evidence:
                errors.append({"row": row_number, "reason": "нужен домен или ссылка на доказательство"})
                continue
            values["risk_signal"] = {
                "kind": "hijacked", "domain": domain, "legitimate_domain": legitimate_domain,
                "evidence_url": evidence, "observed_at": release_date,
                "note": "Сигнал риска; требуется ручная проверка, не бинарный ярлык",
            }
            values["risk_signal_verified"] = True
        values = {name: value for name, value in values.items() if value not in (None, "", [])}
        for field, value in values.items():
            drafts.append(ClaimDraft("journal", entity, field, value, request_url))
    return drafts, errors


def import_official_file(
    source_id: str,
    *,
    filename: str,
    raw: bytes,
    source_url: str,
    license_note: str,
    release_date: str,
    verified: bool,
    actor_id: str | None = None,
    actor_login: str | None = None,
    trigger_type: str = "manual",
) -> dict:
    source = _source(source_id)
    if source_id not in FILE_EXTENSIONS:
        raise SourceError("Для этого источника используется API-коннектор")
    if not source["enabled"]:
        raise SourceError("Источник отключён", 409)
    suffix = Path(filename).suffix.lower()
    if suffix not in FILE_EXTENSIONS[source_id]:
        allowed = ", ".join(sorted(FILE_EXTENSIONS[source_id]))
        raise SourceError(f"Для {source['title']} допустимы файлы: {allowed}")
    if not raw:
        raise SourceError("Файл пуст")
    if len(raw) > settings.upload_max_bytes:
        raise SourceError("Файл превышает допустимый размер", 413)
    if not verified:
        raise SourceError("Нужно подтвердить проверку официального файла и условий использования")
    if not source_url.startswith(("https://", "http://")):
        raise SourceError("Укажите официальный URL файла или страницы его опубликования")
    if not license_note.strip():
        raise SourceError("Укажите примечание о лицензии/условиях использования")
    try:
        datetime.strptime(release_date, "%Y-%m-%d")
    except ValueError:
        raise SourceError("Дата версии файла должна быть в формате YYYY-MM-DD") from None
    rows = read_table(filename, raw)
    safe_url = redact_url(source_url)
    drafts, errors = _file_claims(source_id, rows, request_url=safe_url,
                                  release_date=release_date)
    content_hash = hashlib.sha256(raw).hexdigest()
    run_id = begin_run(source_id, "file-import", trigger_type=trigger_type,
                       actor_id=actor_id, actor_login=actor_login)
    try:
        with transaction():
            existing = query_one(
                "SELECT * FROM publication_file_imports WHERE source_id=? AND request_url=?"
                " ORDER BY imported_at DESC,rowid DESC LIMIT 1", (source_id, safe_url))
            if existing is not None and existing["content_hash"] == content_hash:
                idempotent = True
                snapshot = None
                created = False
                diff_id = None
                claim_count = 0
                import_id = existing["id"]
            else:
                idempotent = False
                import_id = new_id()
                body = base64.b64encode(raw).decode("ascii")
                content_type = ("application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
                                if suffix == ".xlsx" else "text/plain; charset=utf-8")
                snapshot, created, diff_id = upsert_snapshot(
                    source_id=source_id, request_url=safe_url, body=body,
                    content_hash=content_hash, content_type=content_type, method="file",
                    license_note=license_note.strip() or source.get("license_note"),
                    headers={"original_filename": Path(filename).name,
                             "release_date": release_date},
                    parsed=[{"entity_id": draft.entity_id, "field": draft.field,
                             "value": draft.value} for draft in drafts],
                )
                claim_count = store_claims(
                    snapshot, drafts, actor_id=actor_id, actor_login=actor_login,
                    complete=not errors and bool(drafts))
                status = "success" if not errors else ("partial" if drafts else "error")
                now = now_iso()
                execute(
                    "INSERT INTO publication_file_imports"
                    " (id,source_id,original_filename,content_hash,request_url,release_date,status,"
                    " row_count,accepted_count,rejected_count,errors_json,snapshot_id,imported_at,"
                    " imported_by) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (import_id, source_id, Path(filename).name[:300], content_hash, safe_url,
                     release_date, status, len(rows), len(rows) - len(errors), len(errors),
                     dumps(errors[:200]), snapshot["id"], now, actor_id),
                )
        if idempotent:
            run = finish_run(run_id, source_id, status="success",
                             details={"idempotent": True}, last_request_url=safe_url,
                             http_status=200)
            result = dict(existing)
            result["errors"] = loads(result["errors_json"], [])
            result.update({"idempotent": True, "run": run})
            return result
        run_status = "success" if status in {"success", "partial"} else "error"
        run = finish_run(
            run_id, source_id, status=run_status, snapshot_count=int(created),
            claim_count=claim_count, diff_count=int(bool(diff_id)),
            error=None if run_status == "success" else "В файле нет корректных строк",
            details={"file": Path(filename).name, "rows": len(rows),
                     "accepted": len(rows) - len(errors), "claims": len(drafts),
                     "rejected": len(errors)}, last_request_url=safe_url, http_status=200,
        )
        result = dict(query_one("SELECT * FROM publication_file_imports WHERE id=?", (import_id,)))
        result.update({"errors": errors[:200], "run": run, "idempotent": False,
                       "snapshot_created": created})
        return result
    except Exception as exc:  # noqa: BLE001
        finish_run(run_id, source_id, status="error",
                   error=f"Ошибка файлового импорта: {type(exc).__name__}",
                   details={"file": Path(filename).name}, last_request_url=safe_url)
        if isinstance(exc, SourceError):
            raise
        raise SourceError("Не удалось атомарно сохранить файловый импорт", 502) from None


def record_skipped_file(source_id: str, message: str, *, actor_login: str | None = None) -> dict:
    source = _source(source_id)
    run_id = begin_run(source_id, "weekly-file-check", trigger_type="weekly",
                       actor_login=actor_login or "publication-sources-weekly")
    return finish_run(run_id, source_id, status="skipped", error=message,
                      details={"requires_manual_file": True})


def list_runs(source_id: str = "", limit: int = 50) -> list[dict]:
    limit = max(1, min(limit, 500))
    if source_id:
        rows = query("SELECT * FROM publication_source_runs WHERE source_id=?"
                     " ORDER BY started_at DESC LIMIT ?", (source_id, limit))
    else:
        rows = query("SELECT * FROM publication_source_runs ORDER BY started_at DESC LIMIT ?", (limit,))
    result = []
    for row in rows:
        item = dict(row)
        item["details"] = loads(item.get("details_json"), {})
        result.append(item)
    return result


def list_imports(source_id: str = "", limit: int = 50) -> list[dict]:
    limit = max(1, min(limit, 500))
    if source_id:
        rows = query("SELECT * FROM publication_file_imports WHERE source_id=?"
                     " ORDER BY imported_at DESC LIMIT ?", (source_id, limit))
    else:
        rows = query("SELECT * FROM publication_file_imports ORDER BY imported_at DESC LIMIT ?", (limit,))
    result = []
    for row in rows:
        item = dict(row)
        item["errors"] = loads(item.get("errors_json"), [])
        result.append(item)
    return result


def snapshot_diff_report(snapshot_id: str) -> dict:
    snapshot = query_one("SELECT * FROM publication_source_snapshots WHERE id=?", (snapshot_id,))
    if snapshot is None:
        raise SourceError("Снапшот не найден", 404)
    diff = query_one("SELECT * FROM publication_snapshot_diffs WHERE snapshot_id=?",
                     (snapshot_id,))
    if diff is None:
        return {"snapshot_id": snapshot_id, "previous_snapshot_id": snapshot["previous_snapshot_id"],
                "changed": False, "added": 0, "removed": 0, "modified": 0, "changes": []}
    item = dict(diff)
    item.update(loads(item.pop("summary_json"), {}))
    return item
