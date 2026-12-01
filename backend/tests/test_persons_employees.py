# -*- coding: utf-8 -*-
"""Сотрудники из официального списка НПР: признак, фильтр API, импорт."""
from __future__ import annotations

import importlib.util
import sqlite3
from pathlib import Path

from app.db import execute, query_one

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "persons_from_site.py"
_spec = importlib.util.spec_from_file_location("persons_from_site", SCRIPT)
assert _spec and _spec.loader
site = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(site)


def test_personnel_migration_applied() -> None:
    row = query_one("SELECT name FROM schema_migrations WHERE name='018_personnel.sql'")
    assert row is not None
    columns = [r[1] for r in __import__("app.db", fromlist=["query"]).query(
        "PRAGMA table_info(persons)")]
    assert "employee_source" in columns


def test_employees_filter_returns_only_staff(api, users) -> None:
    execute(
        "INSERT INTO persons (id, full_name, work_place, position, category, created_at,"
        " employee_source) VALUES ('emp-1', 'Орлов Д.И.', 'Южный университет (ИУБиП)',"
        " 'доцент', 'staff', '2026-12-01', 'iubip_site')")
    execute(
        "INSERT INTO persons (id, full_name, work_place, position, category, created_at)"
        " VALUES ('ext-1', 'Внешний Соавтор А.А.', 'Другой вуз', 'профессор', 'staff',"
        " '2026-12-01')")

    everyone = api.get("/api/persons?limit=100", "rector").json()["items"]
    only_staff = api.get("/api/persons?limit=100&employees=1", "rector").json()["items"]

    names_all = {item["full_name"] for item in everyone}
    names_staff = {item["full_name"] for item in only_staff}
    assert "Внешний Соавтор А.А." in names_all
    assert "Орлов Д.И." in names_all
    assert "Орлов Д.И." in names_staff
    assert "Внешний Соавтор А.А." not in names_staff


def test_import_matches_existing_person_and_adds_new(tmp_path: Path) -> None:
    conn = sqlite3.connect(str(tmp_path / "registry.db"))
    conn.row_factory = sqlite3.Row
    conn.executescript("""
        CREATE TABLE persons (
            id TEXT PRIMARY KEY, full_name TEXT, work_place TEXT, position TEXT,
            category TEXT DEFAULT 'staff', created_at TEXT, created_by TEXT,
            archived_at TEXT, employee_source TEXT);
        CREATE TABLE audit_events (
            id TEXT PRIMARY KEY, happened_at TEXT, user_id TEXT, user_login TEXT,
            group_name TEXT, object_type TEXT, object_id TEXT, action TEXT,
            old_value TEXT, new_value TEXT, basis TEXT, outcome TEXT, ip_address TEXT);
    """)
    conn.execute("INSERT INTO persons (id, full_name, category) VALUES ('p1','Дынник Д.И.','staff')")
    staff = [
        {"full_name": "Дынник Дмитрий Игоревич", "position": "Доцент", "source_file": "x.pdf"},
        {"full_name": "Новый Преподаватель Пётр Петрович", "position": "", "source_file": "x.pdf"},
    ]
    plan = site.plan_changes(conn, staff)
    assert [item["action"] for item in plan] == ["update", "create"]

    with conn:
        counts = site.apply_changes(conn, plan, "admin")
    assert counts == {"create": 1, "update": 1, "skip": 0}
    matched = conn.execute("SELECT * FROM persons WHERE id='p1'").fetchone()
    assert matched["employee_source"] == "iubip_site"
    assert matched["position"] == "Доцент"
    created = conn.execute(
        "SELECT * FROM persons WHERE full_name='Новый Преподаватель Пётр Петрович'").fetchone()
    assert created["employee_source"] == "iubip_site"
    assert conn.execute("SELECT COUNT(*) FROM audit_events").fetchone()[0] == 2

    again = site.plan_changes(conn, staff)
    assert [item["action"] for item in again] == ["skip", "update"]


def test_staff_duplicates_are_deduplicated(tmp_path: Path) -> None:
    conn = sqlite3.connect(str(tmp_path / "registry.db"))
    conn.row_factory = sqlite3.Row
    conn.executescript("""
        CREATE TABLE persons (
            id TEXT PRIMARY KEY, full_name TEXT, work_place TEXT, position TEXT,
            category TEXT DEFAULT 'staff', created_at TEXT, created_by TEXT,
            archived_at TEXT, employee_source TEXT);
        CREATE TABLE audit_events (
            id TEXT PRIMARY KEY, happened_at TEXT, user_id TEXT, user_login TEXT,
            group_name TEXT, object_type TEXT, object_id TEXT, action TEXT,
            old_value TEXT, new_value TEXT, basis TEXT, outcome TEXT, ip_address TEXT);
    """)
    staff = [
        {"full_name": "Булгакова О.Т.", "position": "", "source_file": "x.pdf"},
        {"full_name": "Булгакова Ольга Тимофеевна", "position": "Доцент", "source_file": "y.pdf"},
    ]
    plan = site.plan_changes(conn, staff)
    assert [item["action"] for item in plan] == ["create"]
    assert plan[0]["full_name"] == "Булгакова Ольга Тимофеевна"


def test_shipped_staff_list_is_sane() -> None:
    rows = site.load_staff(site.DEFAULT_CSV)
    assert len(rows) >= 150
    for row in rows:
        assert row["full_name"]
        assert len(row["full_name"].split()) >= 2
