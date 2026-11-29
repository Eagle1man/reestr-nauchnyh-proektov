# -*- coding: utf-8 -*-
"""Права на назначение эксперта: карточка и список кандидатов.

Проверяем два дефекта, найденных на стенде:
  * форма назначения показывалась роли без права (ректор получал 403);
  * в списке были люди без учётной записи и участники самого проекта,
    поэтому назначение падало после выбора.
"""
from __future__ import annotations


def test_assign_review_rights_and_candidates(api, make_project, users):
    project = make_project(leader_person_id=users["leader1"].person_id)
    url = f"/api/projects/{project['id']}"

    leader_card = api.get(url, login="leader1")
    assert leader_card.status_code == 200
    assert leader_card.json()["can_assign_review"] is False

    denied = api.get(f"{url}/review-candidates", login="leader1")
    assert denied.status_code == 403

    secretary_card = api.get(url, login="secretary")
    assert secretary_card.status_code == 200
    assert secretary_card.json()["can_assign_review"] is True

    candidates = api.get(f"{url}/review-candidates", login="secretary")
    assert candidates.status_code == 200, candidates.text
    ids = {item["id"] for item in candidates.json()["items"]}

    # Руководитель проекта — участник, значит экспертом быть не может.
    assert users["leader1"].person_id not in ids
    # Активная учётная запись без конфликта интересов доступна для назначения.
    assert users["expert1"].person_id in ids

    assigned = api.post(f"{url}/reviews", login="secretary", json={
        "expert_person_id": users["expert1"].person_id,
        "stage": "preliminary",
        "object_type": "project",
    })
    assert assigned.status_code == 201, assigned.text
