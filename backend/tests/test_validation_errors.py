# -*- coding: utf-8 -*-
"""Ошибка проверки полей объясняет, ЧТО исправить, а не только «422».

Дефект со стенда: при названии короче трёх символов пользователь видел
«Проверка входных данных не пройдена» без указания поля. Здесь закрепляем
контракт: поле, причина и причина по-русски.
"""
from __future__ import annotations


def test_short_title_names_field_and_reason(api, program):
    response = api.post("/api/projects", login="leader1",
                        json={"program_id": program["id"], "title": "z"})
    assert response.status_code == 422, response.text
    body = response.json()
    assert body["error"] == "Проверка входных данных не пройдена"

    problems = {item["field"]: item for item in body["problems"]}
    assert "title" in problems
    assert "3 символов" in problems["title"]["reason"]
    # Клиент читает reason, но старые сборки — message: оба должны совпадать.
    assert problems["title"]["message"] == problems["title"]["reason"]


def test_missing_required_field_is_explained(api, users):
    response = api.post("/api/projects", login="leader1", json={})
    assert response.status_code == 422, response.text
    problems = {item["field"]: item["reason"] for item in response.json()["problems"]}
    assert problems.get("program_id") == "обязательное поле"
    assert problems.get("title") == "обязательное поле"
