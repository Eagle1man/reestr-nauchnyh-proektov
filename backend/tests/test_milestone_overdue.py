# -*- coding: utf-8 -*-
"""Просрочка — вычисляемый признак, а не сохраняемый статус точки."""
from __future__ import annotations

from app.db import query_one
from app.services.projects import recompute_risk


def test_future_milestone_never_becomes_status_overdue(api, project, make_milestone, ahead):
    milestone = make_milestone(
        project["id"], planned_date=ahead(20), status="planned")
    recompute_risk(project["id"])
    stored = query_one("SELECT status FROM milestones WHERE id = ?", (milestone["id"],))
    assert stored["status"] == "planned"

    response = api.get(f"/api/projects/{project['id']}/milestones", login="leader1")
    assert response.status_code == 200
    item = response.json()["items"][0]
    assert item["status"] == "planned"
    assert item["is_overdue"] is False


def test_past_milestone_is_overdue_but_status_stays_planned(api, project, make_milestone, ago):
    milestone = make_milestone(
        project["id"], planned_date=ago(10), status="planned")
    recompute_risk(project["id"])
    stored = query_one("SELECT status FROM milestones WHERE id = ?", (milestone["id"],))
    assert stored["status"] == "planned"

    response = api.get(f"/api/projects/{project['id']}/milestones", login="leader1")
    item = response.json()["items"][0]
    assert item["is_overdue"] is True
    assert item["delay_working_days"] > 0


def test_legacy_overdue_status_is_normalized(api, project, make_milestone, ahead):
    milestone = make_milestone(
        project["id"], planned_date=ahead(20), status="overdue")
    response = api.get(f"/api/projects/{project['id']}/milestones", login="leader1")
    item = response.json()["items"][0]
    assert item["status"] == "planned"
    assert item["is_overdue"] is False
