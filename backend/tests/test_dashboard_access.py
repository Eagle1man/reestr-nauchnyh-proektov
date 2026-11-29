# -*- coding: utf-8 -*-
"""Главная страница не должна падать у сотрудника без ролей (ПС-02).

До исправления AccessDenied из require_portfolio_access попадал в общий
перехватчик Exception: пользователь без роли получал 500 «Внутренняя ошибка
сервера» на первом же экране после входа. Теперь:
  * панель для роли портфеля — весь портфель (scope=portfolio);
  * для остальных — только свои проекты (scope=personal), нули допустимы;
  * необработанный AccessDenied — 403, не 500.
"""

from __future__ import annotations


def test_dashboard_without_roles_is_personal_zero(api, users):
    response = api.get("/api/dashboard", login="outsider")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["scope"] == "personal"
    assert body["totals"]["projects"] == 0


def test_dashboard_for_portfolio_role_is_portfolio(api, users):
    response = api.get("/api/dashboard", login="prorector")
    assert response.status_code == 200, response.text
    assert response.json()["scope"] == "portfolio"


def test_dashboard_personal_scope_sees_only_own_project(api, users, make_project, program):
    own = make_project(title="Свой проект сотрудника",
                       leader_person_id=users["outsider"].person_id)
    make_project(title="Чужой проект", leader_person_id=users["leader1"].person_id)

    personal = api.get("/api/dashboard", login="outsider").json()
    assert personal["scope"] == "personal"
    assert personal["totals"]["projects"] == 1
    assert personal["totals"]["projects"] < api.get(
        "/api/dashboard", login="prorector").json()["totals"]["projects"]

    own_card = api.get(f"/api/projects/{own['id']}", login="outsider")
    assert own_card.status_code == 200, own_card.text


def test_access_denied_returns_403_not_500(api, users):
    response = api.get("/api/reports/risks", login="outsider")
    assert response.status_code == 403, response.text
    body = response.json()
    assert "error" in body
    assert body.get("required_roles")
