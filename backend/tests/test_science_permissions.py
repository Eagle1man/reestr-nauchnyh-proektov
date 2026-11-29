# -*- coding: utf-8 -*-
"""Видимость формы тематической оценки: куратор видит решение, но не меняет.

Дефект со стенда: куратор открывал публикацию, заполнял форму решения и
получал 403 при сохранении. Сервер должен сообщить право заранее (п.4.1).
"""
from __future__ import annotations

from app.db import execute


def _seed_passport() -> None:
    execute(
        "INSERT INTO science_topic_passports"
        " (id, title, version, status, directions, categories)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        ("pass-test", "Тема теста", 1, "active", "[]", "[]"),
    )


def test_topic_form_visible_only_to_decision_roles(api, users):
    _seed_passport()

    curator = api.get("/api/science/topic", login="curator")
    assert curator.status_code == 200, curator.text
    assert curator.json()["can_decide_topic"] is False

    leader = api.get("/api/science/topic", login="leader1")
    assert leader.status_code == 200
    assert leader.json()["can_decide_topic"] is False

    secretary = api.get("/api/science/topic", login="secretary")
    assert secretary.status_code == 200
    assert secretary.json()["can_decide_topic"] is True

    prorector = api.get("/api/science/topic", login="prorector")
    assert prorector.status_code == 200
    assert prorector.json()["can_decide_topic"] is True


def test_curator_gets_explained_403_on_save(api, users):
    _seed_passport()
    response = api.post(
        "/api/science/publications/EL-0001/topic",
        login="curator",
        json={"category": "CONFIRMED", "directions": [],
              "explanation": "Проверка прав"},
    )
    assert response.status_code == 403, response.text
    detail = response.json()["detail"]
    assert "Куратор" in detail
