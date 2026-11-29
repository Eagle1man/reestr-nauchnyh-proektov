# -*- coding: utf-8 -*-
"""Права на решение: карточка показывает форму только тому, кто вправе.

Дефект со стенда: форма «Решения» показывалась всем. Студент заполнял её,
получал 422 на коротком тексте, а с корректным текстом — 403, потому что
уровень решения выбирался вручную и не совпадал с ролью (п.4.2).
"""
from __future__ import annotations


def test_project_card_exposes_decision_rights(api, make_project, users):
    project = make_project(leader_person_id=users["leader1"].person_id)
    url = f"/api/projects/{project['id']}"

    leader = api.get(url, login="leader1")
    assert leader.status_code == 200
    assert leader.json()["can_decide"] is False
    assert leader.json()["decision_level"] is None

    rector = api.get(url, login="rector").json()
    assert rector["can_decide"] is True
    assert rector["decision_level"] == "rector"
    assert rector["decision_authority_note"]

    prorector = api.get(url, login="prorector").json()
    assert prorector["can_decide"] is True
    assert prorector["decision_level"] == "prorector"

    council = api.get(url, login="council").json()
    assert council["can_decide"] is True
    assert council["decision_level"] == "council"

    # Секретарь карточку правит, но решение не принимает (п.4.2).
    secretary = api.get(url, login="secretary").json()
    assert secretary["can_decide"] is False


def test_council_registers_decision_though_card_is_read_only(api, project):
    """Научный совет принимает решение, хотя карточку не редактирует."""
    body = {"object_type": "project", "level": "council", "kind": "launch",
            "wording": "Запустить проект в работу", "basis": "решение совета"}
    response = api.post(f"/api/projects/{project['id']}/decisions",
                        login="council", json=body)
    assert response.status_code == 201, response.text
    assert response.json()["level"] == "council"


def test_short_decision_text_names_the_field(api, project):
    """422 объясняет, какое поле и насколько короткое, а не «ошибка»."""
    response = api.post(f"/api/projects/{project['id']}/decisions",
                        login="prorector", json={
                            "object_type": "project", "level": "prorector",
                            "kind": "launch", "wording": "тест",
                            "basis": "основание",
                        })
    assert response.status_code == 422, response.text
    problems = {item["field"]: item["reason"] for item in response.json()["problems"]}
    assert "5 символов" in problems["wording"]
