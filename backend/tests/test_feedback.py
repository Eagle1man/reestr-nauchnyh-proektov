# -*- coding: utf-8 -*-
"""Обратная связь: обращение сохраняется в базе, а не только в буфере.

Проверяем главное: пользователь может отправить отчёт, администратор видит
очередь, статус разбора сохраняется, чужой доступ закрыт.
"""

from __future__ import annotations

from app.db import query_one


def _payload(**over):
    data = {
        "kind": "idea",
        "note": "Хочу фильтр по руководителю в списке проектов",
        "report_text": "ПРЕДЛОЖЕНИЕ ПО РЕЕСТРУ\n---\nтекст отчёта",
        "page_url": "http://10.19.20.20:8080/projects",
        "user_agent": "pytest-agent",
        "client_errors": [{"kind": "network", "message": "Failed to fetch"}],
        "server_errors": "500 на /api/projects (ref 1234)",
    }
    data.update(over)
    return data


def test_user_can_submit_feedback_and_it_is_stored(api, users):
    response = api.post("/api/feedback", login="outsider", json=_payload())
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["ok"] is True
    assert body["status"] == "new"

    row = query_one("SELECT * FROM feedback_reports WHERE id = ?", (body["id"],))
    assert row is not None
    assert row["login"] == "outsider"
    assert row["kind"] == "idea"
    assert "фильтр по руководителю" in row["note"]
    assert "текст отчёта" in row["report_text"]
    assert row["page_url"].endswith("/projects")
    assert "Failed to fetch" in row["client_errors"]
    assert "500" in row["server_errors"]

    event = query_one("SELECT * FROM audit_events WHERE object_id = ?",
                      (body["id"],))
    assert event is not None


def test_feedback_requires_description(api, users):
    response = api.post("/api/feedback", login="outsider",
                        json=_payload(note="   "))
    assert response.status_code == 422


def test_feedback_is_admin_only(api, users):
    created = api.post("/api/feedback", login="outsider", json=_payload()).json()
    denied = api.get("/api/feedback", login="outsider")
    assert denied.status_code == 403

    listing = api.get("/api/feedback", login="admin")
    assert listing.status_code == 200, listing.text
    body = listing.json()
    assert body["total"] >= 1
    assert any(item["id"] == created["id"] for item in body["items"])
    assert body["counts"].get("new", 0) >= 1


def test_admin_marks_feedback_fixed_with_resolution(api, users):
    created = api.post("/api/feedback", login="outsider", json=_payload()).json()

    no_comment = api.patch(f"/api/feedback/{created['id']}", login="admin",
                           json={"status": "fixed", "resolution": ""})
    assert no_comment.status_code == 422

    updated = api.patch(f"/api/feedback/{created['id']}", login="admin",
                        json={"status": "fixed",
                              "resolution": "Добавлен фильтр по руководителю"})
    assert updated.status_code == 200, updated.text
    assert updated.json()["status"] == "fixed"
    assert updated.json()["resolution"] == "Добавлен фильтр по руководителю"

    row = query_one("SELECT * FROM feedback_reports WHERE id = ?",
                    (created["id"],))
    assert row["status"] == "fixed"


def test_feedback_export_contains_all_items(api, users):
    created = api.post("/api/feedback", login="outsider", json=_payload()).json()
    response = api.get("/api/feedback/export", login="admin")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["count"] >= 1
    assert any(item["id"] == created["id"] for item in body["items"])
    assert "exported_at" in body
