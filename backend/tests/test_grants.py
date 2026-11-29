# -*- coding: utf-8 -*-
"""Грантовый навигатор: права, сроки, закладки и подбор под проект."""
from __future__ import annotations


def _payload(**over):
    data = {
        "funder": "Российский научный фонд",
        "title": "Исследования искусственного интеллекта в медицине",
        "short_description": "Конкурс фундаментальных и прикладных исследований",
        "url": "https://example.org/grant",
        "status": "open",
        "deadline_at": "2099-12-31",
        "funding_min": 1000000,
        "funding_max": 5000000,
        "currency": "RUB",
        "eligibility": "Научные организации и университеты",
        "required_documents": "Заявка, план работ, бюджет",
        "requirements": "Наличие научной команды и результатов",
        "keywords": ["искусственный интеллект", "медицина"],
        "source_verified_at": "2026-11-28",
    }
    data.update(over)
    return data


def test_manage_rights_and_crud(api, users) -> None:
    denied = api.post("/api/grants", login="leader1", json=_payload())
    assert denied.status_code == 403

    created = api.post("/api/grants", login="secretary", json=_payload())
    assert created.status_code == 201, created.text
    grant_id = created.json()["id"]
    assert created.json()["days_left"] > 0

    listed = api.get("/api/grants", login="leader1", params={"q": "медицина"}).json()
    assert listed["total"] == 1
    assert listed["items"][0]["id"] == grant_id

    bookmark = api.post(f"/api/grants/{grant_id}/bookmark", login="leader1")
    assert bookmark.json()["bookmarked"] is True
    mine = api.get("/api/grants", login="leader1", params={"mine": "true"}).json()
    assert mine["total"] == 1
    assert api.post(f"/api/grants/{grant_id}/bookmark", login="leader1").json()["bookmarked"] is False

    archived = api.post(f"/api/grants/{grant_id}/archive", login="secretary")
    assert archived.status_code == 200
    assert api.get(f"/api/grants/{grant_id}", login="leader1").status_code == 404


def test_match_project_and_upcoming(api, make_project, users) -> None:
    project = make_project(title="Искусственный интеллект для медицины")
    created = api.post("/api/grants", login="secretary", json=_payload())
    grant_id = created.json()["id"]

    matched = api.get(f"/api/grants/match/{project['id']}", login="leader1")
    assert matched.status_code == 200, matched.text
    body = matched.json()
    assert body["total"] == 1
    assert body["items"][0]["id"] == grant_id
    assert body["items"][0]["match_score"] > 0
    assert body["items"][0]["matched_terms"]

    upcoming = api.get("/api/grants/upcoming", login="leader1").json()
    assert upcoming["items"][0]["id"] == grant_id


def test_invalid_dates_and_budget(api, users) -> None:
    bad_dates = api.post("/api/grants", login="secretary",
                         json=_payload(starts_at="2027-01-01", deadline_at="2026-01-01"))
    assert bad_dates.status_code == 400
    bad_budget = api.post("/api/grants", login="secretary",
                          json=_payload(funding_min=5000, funding_max=1000))
    assert bad_budget.status_code == 400
