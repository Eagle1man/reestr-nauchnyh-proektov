# -*- coding: utf-8 -*-
"""M8: KPI публикаций по грантам/проектам и affiliation-check."""
from __future__ import annotations

from app.db import execute


def create_manuscript(api, users, title: str) -> dict:
    response = api.post("/api/publication-cycle/manuscripts", login="leader1", json={
        "title": title, "double_blind": False,
        "authors": [users["leader1"].person_id, users["leader2"].person_id],
    })
    assert response.status_code == 201, response.text
    return response.json()


def create_grant(api, title: str) -> str:
    response = api.post("/api/grants", login="secretary", json={
        "funder": "Test Fund", "title": title, "deadline_at": "2027-12-31",
        "status": "open", "funding_max": 100_000, "currency": "RUB",
    })
    assert response.status_code == 201, response.text
    return response.json()["id"]


def link(api, manuscript_id: str, *, grant_id: str | None = None,
         project_id: str | None = None) -> None:
    payload: dict[str, str] = {}
    if grant_id:
        payload["grant_id"] = grant_id
    if project_id:
        payload["project_id"] = project_id
    response = api.patch(f"/api/publication-cycle/manuscripts/{manuscript_id}",
                         login="leader1", json=payload)
    assert response.status_code == 200, response.text


def test_grants_kpi_report_and_affiliation(api, users, project) -> None:
    grant_id = create_grant(api, "KPI grant")

    linked = create_manuscript(api, users, "Linked publication")
    other = create_manuscript(api, users, "Unlinked publication")
    link(api, linked["id"], grant_id=grant_id, project_id=project["id"])
    # PATCH рукописи намеренно не расширяет API полем doi: DOI ставит переход
    # в published/indexed. Для подготовки KPI пишем его напрямую в тестовую БД.
    execute("UPDATE publication_manuscripts SET status='published', doi=? WHERE id=?",
            ("10.1234/m8", linked["id"]))

    report = api.get("/api/publication-cycle/reports/grants-kpi", login="prorector")
    assert report.status_code == 200, report.text
    body = report.json()
    assert body["total_manuscripts"] == 2
    assert body["published"] == 1
    assert body["by_grant"][0]["grant_id"] == grant_id
    assert body["by_grant"][0]["count"] == 1
    assert body["by_grant"][0]["published"] == 1
    assert body["by_project"][0]["project_id"] == project["id"]
    assert body["missing"]["grant"] == 1
    assert body["missing"]["project"] == 1
    assert body["missing"]["doi"] == 1
    assert body["authors"]["total"] == 4
    assert body["authors"]["affiliated"] == 4
    assert body["authors"]["missing_work_place"] == 0
    assert body["missing"]["manuscripts_without_affiliated_author"] == 0
    assert body["as_of"] and "denominators" in body
    assert other["id"] != linked["id"]

    denied = api.get("/api/publication-cycle/reports/grants-kpi", login="leader1")
    assert denied.status_code == 403, denied.text


def test_grants_kpi_role_denial_and_allowed_roles(api, users) -> None:
    for login in ("leader1", "curator", "outsider", "expert1"):
        response = api.get("/api/publication-cycle/reports/grants-kpi", login=login)
        assert response.status_code == 403, (login, response.text)

    for login in ("secretary", "prorector", "rector", "council", "admin"):
        response = api.get("/api/publication-cycle/reports/grants-kpi", login=login)
        assert response.status_code == 200, (login, response.text)


def test_grants_kpi_aggregates_grant_and_project(api, users, project, make_project) -> None:
    grant_a = create_grant(api, "Grant A")
    grant_b = create_grant(api, "Grant B")
    project_b = make_project(title="Второй проект для KPI")

    first = create_manuscript(api, users, "Grant A published")
    second = create_manuscript(api, users, "Grant A draft")
    third = create_manuscript(api, users, "Grant B indexed")
    fourth = create_manuscript(api, users, "No grant or project")

    link(api, first["id"], grant_id=grant_a, project_id=project["id"])
    link(api, second["id"], grant_id=grant_a, project_id=project["id"])
    link(api, third["id"], grant_id=grant_b, project_id=project_b["id"])
    execute("UPDATE publication_manuscripts SET status='published', doi=? WHERE id=?",
            ("10.1234/a", first["id"]))
    execute("UPDATE publication_manuscripts SET status='draft' WHERE id=?", (second["id"],))
    execute("UPDATE publication_manuscripts SET status='indexed', doi=? WHERE id=?",
            ("10.1234/b", third["id"]))
    execute("UPDATE publication_manuscripts SET status='idea' WHERE id=?", (fourth["id"],))

    response = api.get("/api/publication-cycle/reports/grants-kpi", login="secretary")
    assert response.status_code == 200, response.text
    body = response.json()

    assert body["total_manuscripts"] == 4
    assert body["published"] == 2
    assert body["indexed"] == 1
    assert sum(item["count"] for item in body["by_status"]) == 4
    assert {item["status"]: item["count"] for item in body["by_status"]} == {
        "draft": 1, "idea": 1, "indexed": 1, "published": 1,
    }

    grants = {item["grant_id"]: item for item in body["by_grant"]}
    assert grants[grant_a]["count"] == 2
    assert grants[grant_a]["published"] == 1
    assert grants[grant_b]["count"] == 1
    assert grants[grant_b]["published"] == 1

    projects = {item["project_id"]: item for item in body["by_project"]}
    assert projects[project["id"]]["count"] == 2
    assert projects[project["id"]]["published"] == 1
    assert projects[project_b["id"]]["count"] == 1
    assert projects[project_b["id"]]["published"] == 1

    assert body["missing"] == {
        "grant": 1, "project": 1, "doi": 2,
        "manuscripts_without_affiliated_author": 0,
    }
    assert body["authors"]["total"] == 8
    assert body["authors"]["affiliated"] == 8
