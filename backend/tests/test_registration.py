# -*- coding: utf-8 -*-
"""Самостоятельная регистрация (мероприятие 18.12.2026)."""

from __future__ import annotations

import pytest

from app import db
from app.config import settings
from app.utils import new_id, now_iso


def _payload(**overrides):
    base = {
        "full_name": "Иванов Иван Иванович",
        "position": "Старший преподаватель",
        "department": "Академия управления и цифрового развития",
        "person_role": "teacher",
        "academic_degree": "candidate",
        "academic_title": "docent",
        "email": "ivanov.test@iubip.ru",
        "phone": "+7 (900) 123-45-67",
        "login": "ivanov.ii",
        "password": "StrongPass!234",
    }
    base.update(overrides)
    return base


def _register(client, **overrides):
    return client.post("/api/auth/register", json=_payload(**overrides))


def _get_user_by_login(login: str):
    return db.query_one("SELECT * FROM users WHERE login = ?", (login,))


def _get_person(person_id: str):
    return db.query_one("SELECT * FROM persons WHERE id = ?", (person_id,))


def test_register_success_creates_user_person_role_and_allows_login(api, client):
    response = _register(client)
    assert response.status_code == 200, response.text
    body = response.json()

    assert body["token"]
    assert body["password_min_length"] == settings.password_min_length
    assert body["session_idle_minutes"] == settings.session_idle_minutes
    user = body["user"]
    assert user["login"] == "ivanov.ii"
    assert user["email"] == "ivanov.test@iubip.ru"
    assert user["full_name"] == "Иванов Иван Иванович"
    assert user["is_active"] is True
    assert user["must_reset"] is False
    assert "teacher" in user["roles"]
    assert user["person_id"]

    db_user = _get_user_by_login("ivanov.ii")
    assert db_user is not None
    assert db_user["role"] == "employee"
    assert db_user["created_by"] == "self_registration"
    assert db_user["is_active"] == 1
    assert db_user["must_reset"] == 0

    person = _get_person(user["person_id"])
    assert person is not None
    assert person["full_name"] == "Иванов Иван Иванович"
    assert person["department"] == "Академия управления и цифрового развития"
    assert person["phone"] == "+7 (900) 123-45-67"
    assert person["academic_title"] == "docent"
    assert person["academic_degree"] == "candidate"
    assert person["position"] == "Старший преподаватель"
    assert person["service_contact"] == "ivanov.test@iubip.ru"
    assert person["work_place"] == "Южный университет (ИУБиП)"
    assert person["employee_source"] == "self_registered"
    assert person["user_id"] == user["id"]

    # can login with the same credentials
    login = client.post("/api/auth/login", json={"login": "ivanov.ii", "password": "StrongPass!234"})
    assert login.status_code == 200, login.text
    token = login.json()["token"]

    me = client.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert me.status_code == 200, me.text
    me_body = me.json()
    assert me_body["user"]["login"] == "ivanov.ii"
    assert me_body["person"]["department"] == "Академия управления и цифрового развития"
    assert "teacher" in me_body["user"]["roles"]


def test_register_researcher_role(client):
    response = _register(client, login="researcher.ii", email="researcher@iubip.ru", person_role="researcher")
    assert response.status_code == 200, response.text
    assert "researcher" in response.json()["user"]["roles"]


def test_register_binds_existing_person_by_name_key(client):
    person_id = new_id()
    now = now_iso()
    db.execute(
        """INSERT INTO persons (id, full_name, category, work_place, service_contact, created_at)
           VALUES (?, ?, 'staff', NULL, NULL, ?)""",
        (person_id, "Иванов И.И.", now),
    )

    response = _register(client, full_name="Иванов Иван Иванович", login="bind.ivanov", email="bind@iubip.ru")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["user"]["person_id"] == person_id

    person = _get_person(person_id)
    assert person["user_id"] == body["user"]["id"]
    assert person["department"] == "Академия управления и цифрового развития"
    assert person["phone"] == "+7 (900) 123-45-67"
    assert person["service_contact"] == "bind@iubip.ru"
    assert person["work_place"] == "Южный университет (ИУБиП)"

    # no duplicate person created
    count = db.scalar("SELECT COUNT(*) FROM persons WHERE full_name IN ('Иванов И.И.', 'Иванов Иван Иванович')", (), 0)
    assert count == 1


def test_register_duplicate_login_conflict(client):
    first = _register(client, login="dup.login", email="dup1@iubip.ru")
    assert first.status_code == 200, first.text

    second = _register(client, login="dup.login", email="dup2@iubip.ru", full_name="Петров Петр Петрович")
    assert second.status_code == 409, second.text
    assert "логин" in second.json()["detail"].lower()


def test_register_duplicate_email_conflict(client):
    first = _register(client, login="mail.one", email="same@iubip.ru")
    assert first.status_code == 200, first.text

    second = _register(client, login="mail.two", email="same@iubip.ru", full_name="Сидоров Сидор Сидорович")
    assert second.status_code == 409, second.text
    assert "e-mail" in second.json()["detail"].lower() or "email" in second.json()["detail"].lower()


def test_register_weak_password_rejected(client):
    response = _register(client, login="weak.pass", email="weak@iubip.ru", password="short")
    assert response.status_code in (400, 422), response.text
    detail = response.json()["detail"]
    # either structured problems or plain message
    if isinstance(detail, dict):
        assert detail.get("problems")
    else:
        assert "парол" in str(detail).lower()


def test_register_invalid_role_rejected(client):
    payload = _payload(login="bad.role", email="badrole@iubip.ru")
    payload["person_role"] = "admin"
    response = client.post("/api/auth/register", json=payload)
    assert response.status_code == 422, response.text


def test_register_closed_returns_403(client):
    original = settings.registration_enabled
    object.__setattr__(settings, "registration_enabled", False)
    try:
        response = _register(client, login="closed.user", email="closed@iubip.ru")
    finally:
        object.__setattr__(settings, "registration_enabled", original)
    assert response.status_code == 403, response.text
    assert "закрыта" in response.json()["detail"].lower()


def test_register_same_person_twice_conflict(client):
    person_id = new_id()
    now = now_iso()
    db.execute(
        """INSERT INTO persons (id, full_name, category, created_at)
           VALUES (?, ?, 'staff', ?)""",
        (person_id, "Смирнова Анна Петровна", now),
    )

    first = _register(
        client,
        full_name="Смирнова Анна Петровна",
        login="smirnova.ap",
        email="smirnova@iubip.ru",
        person_role="researcher",
    )
    assert first.status_code == 200, first.text

    second = _register(
        client,
        full_name="Смирнова А.П.",
        login="smirnova.ap2",
        email="smirnova2@iubip.ru",
        person_role="researcher",
    )
    assert second.status_code == 409, second.text
    assert "учётная запись" in second.json()["detail"].lower() or "уже есть" in second.json()["detail"].lower()
