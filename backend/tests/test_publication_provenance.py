# -*- coding: utf-8 -*-
"""M1: provenance, конфликт источников, resolver и ручной override."""
from __future__ import annotations

import hashlib
from datetime import datetime, timedelta, timezone

from app.db import execute, query_one, scalar
from app.utils import now_iso


def _source(source_id: str, title: str, priority: int, ttl: int = 2592000) -> None:
    now = now_iso()
    execute(
        "INSERT INTO publication_sources"
        " (id,title,base_url,docs_url,priority,auth_type,rate_limit_per_sec,ttl_seconds,"
        " license_note,allowed_use,enabled,created_at,updated_at)"
        " VALUES(?,?,?,?,?,?,?,?,?,?,1,?,?)",
        (source_id, title, f"https://{source_id}.example", f"https://{source_id}.example/docs",
         priority, "none", 1, ttl, "test", "test", now, now),
    )


def _snapshot(api, source_id: str, suffix: str = "1") -> str:
    body = "{\"value\": 1}"
    response = api.post("/api/publication-cycle/snapshots", login="secretary", json={
        "source_id": source_id,
        "request_url": f"https://{source_id}.example/{suffix}",
        "content_hash": hashlib.sha256(body.encode()).hexdigest(),
        "content_type": "application/json",
        "body": body,
        "status_code": 200,
        "method": "api",
    })
    assert response.status_code == 201, response.text
    return response.json()["id"]


def _claim(api, source_id: str, snapshot_id: str, value: int) -> str:
    response = api.post("/api/publication-cycle/claims", login="secretary", json={
        "entity_type": "journal", "entity_id": "j1", "field": "apc",
        "value": value, "source_id": source_id, "snapshot_id": snapshot_id,
        "url": f"https://{source_id}.example/apc", "method": "api",
    })
    assert response.status_code == 201, response.text
    return response.json()["claim"]["id"]


def test_conflict_resolution_and_manual_override(api, users) -> None:
    _source("publisher", "Publisher", 100)
    _source("doaj", "DOAJ", 90)
    publisher_snapshot = _snapshot(api, "publisher")
    doaj_snapshot = _snapshot(api, "doaj")
    publisher_claim = _claim(api, "publisher", publisher_snapshot, 700)
    doaj_claim = _claim(api, "doaj", doaj_snapshot, 500)

    resolved = api.get("/api/publication-cycle/claims", login="leader1",
                       params={"entity_type": "journal", "entity_id": "j1", "field": "apc"}).json()
    assert resolved["value"] == 700  # приоритет источника выше свежести
    assert resolved["conflict"] is True
    assert resolved["conflict_status"] == "open"
    assert {publisher_claim, doaj_claim} <= {claim["id"] for claim in resolved["claims"]}

    conflicts = api.get("/api/publication-cycle/conflicts", login="leader1",
                        params={"status": "open"}).json()
    assert conflicts["total"] == 1
    conflict_id = conflicts["items"][0]["id"]

    override = api.post(f"/api/publication-cycle/conflicts/{conflict_id}/resolve",
                        login="secretary", json={"claim_id": doaj_claim,
                                                  "reason": "Проверено по странице издателя"})
    assert override.status_code == 200, override.text
    assert override.json()["value"] == 500
    assert override.json()["conflict_status"] == "manual_override"
    event = query_one("SELECT * FROM audit_events WHERE object_id=?", (conflict_id,))
    assert event is not None
    assert "Ручное разрешение" in event["action"]

    # Новая версия claim DOAJ снимает старый override: конфликт должен снова
    # стать открытым, а не остаться скрытым статусом manual_override.
    doaj_snapshot_2 = _snapshot(api, "doaj", "2")
    _claim(api, "doaj", doaj_snapshot_2, 500)
    reopened = api.get("/api/publication-cycle/claims", login="leader1",
                       params={"entity_type": "journal", "entity_id": "j1", "field": "apc"}).json()
    assert reopened["conflict"] is True
    assert reopened["conflict_status"] == "open"


def test_snapshot_idempotency_and_freshness(api, users) -> None:
    _source("old-source", "Old source", 50, ttl=1)
    first = _snapshot(api, "old-source", "same")
    body = "{\"value\": 1}"
    second_response = api.post("/api/publication-cycle/snapshots", login="secretary", json={
        "source_id": "old-source", "request_url": "https://old-source.example/same",
        "content_hash": hashlib.sha256(body.encode()).hexdigest(), "content_type": "application/json",
        "body": body, "status_code": 200, "method": "api",
    })
    assert second_response.status_code == 201
    assert second_response.json()["id"] == first

    old_time = (datetime.now(timezone.utc) - timedelta(days=2)).isoformat(timespec="seconds")
    response = api.post("/api/publication-cycle/claims", login="secretary", json={
        "entity_type": "journal", "entity_id": "j2", "field": "apc", "value": 100,
        "source_id": "old-source", "snapshot_id": first, "retrieved_at": old_time,
    })
    assert response.status_code == 201, response.text
    resolved = api.get("/api/publication-cycle/claims", login="leader1",
                       params={"entity_type": "journal", "entity_id": "j2", "field": "apc"}).json()
    assert resolved["freshness"] == "stale"


def test_claim_retry_is_idempotent_and_snapshot_hash_is_verified(api, users) -> None:
    _source("idempotent", "Idempotent", 50)
    snapshot = _snapshot(api, "idempotent")
    payload = {
        "entity_type": "journal", "entity_id": "j-idempotent", "field": "apc",
        "value": 100, "source_id": "idempotent", "snapshot_id": snapshot,
    }
    first = api.post("/api/publication-cycle/claims", login="secretary", json=payload)
    second = api.post("/api/publication-cycle/claims", login="secretary", json=payload)
    assert first.status_code == 201 and second.status_code == 201
    assert first.json()["claim"]["id"] == second.json()["claim"]["id"]
    assert scalar("SELECT COUNT(*) FROM publication_claims") == 1

    body = "{\"value\": 2}"
    bad = api.post("/api/publication-cycle/snapshots", login="secretary", json={
        "source_id": "idempotent", "request_url": "https://idempotent.example/bad",
        "content_hash": "0" * 64, "body": body,
    })
    assert bad.status_code == 400
    rejected = api.post("/api/publication-cycle/claims", login="secretary", json={
        "entity_type": "journal", "entity_id": "j-idempotent", "field": "apc",
        "value": 999, "source_id": "idempotent", "snapshot_id": snapshot,
        "status": "rejected",
    })
    assert rejected.status_code == 400
    assert scalar("SELECT COUNT(*) FROM publication_claims WHERE status='active'") == 1


def test_snapshot_timestamps_are_normalized_and_ordered_by_instant(api, users) -> None:
    _source("time-source", "Time source", 50)
    url = "https://time-source.example/data"
    first_body = "{\"value\": 1}"
    second_body = "{\"value\": 2}"
    first = api.post("/api/publication-cycle/snapshots", login="secretary", json={
        "source_id": "time-source", "request_url": url,
        "content_hash": hashlib.sha256(first_body.encode()).hexdigest(), "body": first_body,
        "retrieved_at": "2020-01-01T08:00:00+00:00",
    })
    second = api.post("/api/publication-cycle/snapshots", login="secretary", json={
        "source_id": "time-source", "request_url": url,
        "content_hash": hashlib.sha256(second_body.encode()).hexdigest(), "body": second_body,
        "retrieved_at": "2020-01-01T12:00:00+05:00",
    })
    assert first.status_code == 201 and second.status_code == 201
    latest = query_one("SELECT id,retrieved_at FROM publication_source_snapshots"
                       " WHERE source_id='time-source' ORDER BY julianday(retrieved_at) DESC,rowid DESC")
    assert latest["id"] == first.json()["id"]
    assert latest["retrieved_at"] == "2020-01-01T08:00:00+00:00"
    assert second.json()["retrieved_at"] == "2020-01-01T07:00:00+00:00"
    sources = api.get("/api/publication-cycle/sources", login="leader1").json()["items"]
    assert sources[0]["last_snapshot_at"] == "2020-01-01T08:00:00+00:00"
    future = api.post("/api/publication-cycle/snapshots", login="secretary", json={
        "source_id": "time-source", "request_url": url,
        "content_hash": hashlib.sha256(b"future").hexdigest(), "body": "future",
        "retrieved_at": "2099-01-01T00:00:00+00:00",
    })
    assert future.status_code == 400


def test_claim_requires_source_and_snapshot(api, users) -> None:
    _source("publisher", "Publisher", 100)
    snapshot = _snapshot(api, "publisher")
    bad = api.post("/api/publication-cycle/claims", login="secretary", json={
        "entity_type": "journal", "entity_id": "j3", "field": "apc", "value": 100,
        "source_id": "missing", "snapshot_id": snapshot,
    })
    assert bad.status_code == 404
    bad = api.post("/api/publication-cycle/claims", login="secretary", json={
        "entity_type": "journal", "entity_id": "j3", "field": "apc", "value": 100,
        "source_id": "publisher", "snapshot_id": "missing",
    })
    assert bad.status_code == 400
