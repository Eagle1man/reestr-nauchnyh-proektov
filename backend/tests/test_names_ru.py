# -*- coding: utf-8 -*-
"""Русификация ФИО персон: транслитерация, справочник, переименование и слияние дублей."""
from __future__ import annotations

import importlib.util
import sqlite3
from pathlib import Path

from app.names_ru import (
    UNIVERSITY,
    has_latin,
    is_latin_only,
    localize_name,
    normalize_work_place,
    transliterate_name,
)

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "persons_ru_names.py"
_spec = importlib.util.spec_from_file_location("persons_ru_names", SCRIPT)
assert _spec and _spec.loader
migration = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(migration)


def test_transliteration_formats_initials() -> None:
    assert transliterate_name("Orlov A. S.") == "Орлов А.С."
    assert transliterate_name("Dobrosotskaya S.Yu.") == "Добросоцкая С.Ю."
    assert transliterate_name("Philippov D.A.") == "Филиппов Д.А."


def test_transliteration_keeps_full_given_names() -> None:
    assert transliterate_name("Piskova Anastasia Sergeevna") == "Пискова Анастасия Сергеевна"


def test_latin_only_detection() -> None:
    assert is_latin_only("Orlov A. S.")
    assert is_latin_only("Lee S.A.")
    assert not is_latin_only("Орлов А.С.")
    assert not is_latin_only("Иванов Ivan")
    assert not is_latin_only("")
    assert not is_latin_only(None)


def test_work_place_normalization() -> None:
    for value in (
        "PEI HE SU (IMBL)",
        "Southern University (IUBiP)",
        'Private educational institution of higher education "SOUTHERN UNIVERSITY (IMBL)"',
        "ЧОУ ВО ЮУ (ИУБиП)",
    ):
        assert normalize_work_place(value) == UNIVERSITY
    assert normalize_work_place("Rostov State University of Railway Transport") is None
    assert normalize_work_place("") is None
    assert normalize_work_place(None) is None


def test_name_key_matches_initials_and_full_names() -> None:
    assert migration.name_key("Орлов А.С.") == migration.name_key("Орлов А. С.")
    assert migration.name_key("Дынник Дмитрий Игоревич") == migration.name_key("Дынник Д.И.")
    assert migration.name_key("Орлов А.С.") != migration.name_key("Орлов Е.В.")


SCHEMA = """
CREATE TABLE persons (
    id TEXT PRIMARY KEY, user_id TEXT UNIQUE, full_name TEXT, work_place TEXT,
    position TEXT, academic_degree TEXT, service_contact TEXT, category TEXT,
    external_id TEXT, created_at TEXT, created_by TEXT, archived_at TEXT,
    employee_source TEXT
);
CREATE TABLE audit_events (
    id TEXT PRIMARY KEY, happened_at TEXT, user_id TEXT, user_login TEXT,
    group_name TEXT, object_type TEXT, object_id TEXT, action TEXT,
    old_value TEXT, new_value TEXT, basis TEXT, outcome TEXT, ip_address TEXT
);
CREATE TABLE science_publication_authors (
    id TEXT PRIMARY KEY, publication_id TEXT, person_id TEXT, raw_name TEXT,
    author_order INTEGER, affiliation TEXT, confirmation TEXT, confirmed_by TEXT,
    confirmed_at TEXT, UNIQUE (publication_id, author_order)
);
CREATE TABLE science_person_ids (
    id TEXT PRIMARY KEY, person_id TEXT, system TEXT, value TEXT, status TEXT,
    source TEXT, verified_by TEXT, verified_at TEXT, created_at TEXT,
    UNIQUE (system, value)
);
CREATE TABLE science_author_metrics (
    id TEXT PRIMARY KEY, person_id TEXT, author_id TEXT, source TEXT,
    collected_at TEXT, documents INTEGER, citations INTEGER, h_index INTEGER, raw TEXT
);
CREATE TABLE science_person_periods (
    id TEXT PRIMARY KEY, person_id TEXT, category TEXT, unit TEXT, valid_from TEXT,
    valid_to TEXT, source TEXT, created_at TEXT
);
CREATE TABLE publication_manuscript_authors (id TEXT PRIMARY KEY, person_id TEXT);
CREATE TABLE participations (id TEXT PRIMARY KEY, person_id TEXT);
CREATE TABLE program_curators (id TEXT PRIMARY KEY, person_id TEXT);
CREATE TABLE users (id TEXT PRIMARY KEY, person_id TEXT);
"""

MAPPING = {"Orlov A. S.": {"ru_name": "Орлов А.С.", "confidence": "high",
                           "source": "manual", "note": ""}}


def make_db(tmp_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(tmp_path / "test.db"))
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    return conn


def test_dry_run_does_not_change_data(tmp_path: Path) -> None:
    conn = make_db(tmp_path)
    conn.execute("INSERT INTO persons (id, full_name, work_place) VALUES (?,?,?)",
                 ("p1", "Orlov A. S.", "PEI HE SU (IMBL)"))
    plan = migration.plan_changes(conn, MAPPING)
    assert [item["action"] for item in plan] == ["rename"]
    assert conn.execute("SELECT full_name FROM persons").fetchone()[0] == "Orlov A. S."


def test_rename_without_twin(tmp_path: Path) -> None:
    conn = make_db(tmp_path)
    conn.execute("INSERT INTO persons (id, full_name, work_place) VALUES (?,?,?)",
                 ("p1", "Orlov A. S.", "PEI HE SU (IMBL)"))
    with conn:
        counts = migration.apply_changes(conn, migration.plan_changes(conn, MAPPING), "admin")
    assert counts == {"merge": 0, "rename": 1}
    row = conn.execute("SELECT full_name, work_place FROM persons").fetchone()
    assert row["full_name"] == "Орлов А.С."
    assert row["work_place"] == UNIVERSITY
    audit = conn.execute("SELECT action, group_name FROM audit_events").fetchone()
    assert audit["group_name"] == "admin"


def test_merge_twin_moves_publications_and_archives(tmp_path: Path) -> None:
    conn = make_db(tmp_path)
    conn.execute("INSERT INTO persons (id, full_name) VALUES (?,?)", ("lat", "Orlov A. S."))
    conn.execute("INSERT INTO persons (id, full_name) VALUES (?,?)", ("ru", "Орлов А.С."))
    conn.execute("INSERT INTO science_publication_authors (id, publication_id, person_id, author_order)"
                 " VALUES ('a1','pub1','lat',1)")
    conn.execute("INSERT INTO science_publication_authors (id, publication_id, person_id, author_order)"
                 " VALUES ('a2','pub2','lat',2)")
    conn.execute("INSERT INTO science_publication_authors (id, publication_id, person_id, author_order)"
                 " VALUES ('a3','pub2','ru',1)")
    conn.execute("INSERT INTO science_person_ids (id, person_id, system, value, status, source, created_at)"
                 " VALUES ('i1','lat','AuthorID (eLIBRARY)','777','confirmed','elibrary_api','2026')")

    plan = migration.plan_changes(conn, MAPPING)
    assert [item["action"] for item in plan] == ["merge"]
    assert plan[0]["overlap"] == 1

    with conn:
        counts = migration.apply_changes(conn, plan, "admin")
    assert counts == {"merge": 1, "rename": 0}
    # публикация pub1 перешла к русскому профилю
    assert conn.execute("SELECT person_id FROM science_publication_authors WHERE id='a1'").fetchone()[0] == "ru"
    # в pub2 русский профиль уже был автором — дубль удалён
    assert conn.execute("SELECT COUNT(*) FROM science_publication_authors WHERE publication_id='pub2'").fetchone()[0] == 1
    assert conn.execute("SELECT person_id FROM science_person_ids WHERE id='i1'").fetchone()[0] == "ru"
    assert conn.execute("SELECT archived_at FROM persons WHERE id='lat'").fetchone()[0] is not None


def test_no_merge_renames_instead(tmp_path: Path) -> None:
    conn = make_db(tmp_path)
    conn.execute("INSERT INTO persons (id, full_name) VALUES (?,?)", ("lat", "Orlov A. S."))
    conn.execute("INSERT INTO persons (id, full_name) VALUES (?,?)", ("ru", "Орлов А.С."))
    plan = migration.plan_changes(conn, MAPPING, merge_mode="off")
    assert [item["action"] for item in plan] == ["rename"]
    assert plan[0]["same_name_twin"] == "Орлов А.С."


def test_twin_without_shared_publications_is_not_merged_in_overlap_mode(tmp_path: Path) -> None:
    conn = make_db(tmp_path)
    conn.execute("INSERT INTO persons (id, full_name) VALUES (?,?)", ("lat", "Orlov A. S."))
    conn.execute("INSERT INTO persons (id, full_name) VALUES (?,?)", ("ru", "Орлов А.С."))
    conn.execute("INSERT INTO science_publication_authors (id, publication_id, person_id, author_order)"
                 " VALUES ('a1','pub9','lat',1)")
    conn.execute("INSERT INTO science_publication_authors (id, publication_id, person_id, author_order)"
                 " VALUES ('a2','pub8','ru',1)")
    plan = migration.plan_changes(conn, MAPPING, merge_mode="overlap")
    assert [item["action"] for item in plan] == ["rename"]
    assert plan[0]["same_name_twin"] == "Орлов А.С."

    aggressive = migration.plan_changes(conn, MAPPING, merge_mode="name")
    assert [item["action"] for item in aggressive] == ["merge"]


def test_exact_name_match_merges_without_publication_overlap(tmp_path: Path) -> None:
    conn = make_db(tmp_path)
    conn.execute("INSERT INTO persons (id, full_name) VALUES (?,?)", ("lat", "Orlov A. S."))
    conn.execute("INSERT INTO persons (id, full_name) VALUES (?,?)", ("ru", "Орлов А.С."))
    plan = migration.plan_changes(conn, MAPPING)
    assert [item["action"] for item in plan] == ["merge"]
    assert plan[0]["overlap"] == 0


def test_unknown_latin_name_is_reported(tmp_path: Path) -> None:
    conn = make_db(tmp_path)
    conn.execute("INSERT INTO persons (id, full_name) VALUES (?,?)", ("p1", "Unknown X.Y."))
    plan = migration.plan_changes(conn, {})
    assert plan[0]["action"] == "unknown"


def test_localize_name_uses_reference() -> None:
    assert localize_name("Orlov A. S.") == "Орлов А.С."
    assert localize_name("Piskova Anastasia Sergeevna") == "Пискова Анастасия Сергеевна"
    assert localize_name("Unknown X.Y.") is None
    assert localize_name("Орлов А.С.") is None


def test_manual_additions_are_idempotent(tmp_path: Path) -> None:
    conn = make_db(tmp_path)
    additions = [{"full_name": "Орлов Д.И.", "work_place": "Южный университет (ИУБиП)",
                  "position": "", "category": "staff", "note": "вручную"}]
    with conn:
        assert migration.add_missing_persons(conn, additions, "admin") == 1
    with conn:
        assert migration.add_missing_persons(conn, additions, "admin") == 0
    row = conn.execute("SELECT * FROM persons WHERE full_name='Орлов Д.И.'").fetchone()
    assert row["employee_source"] == "manual"
    assert conn.execute("SELECT COUNT(*) FROM audit_events").fetchone()[0] == 1


def test_manual_addition_skips_existing_person(tmp_path: Path) -> None:
    conn = make_db(tmp_path)
    conn.execute("INSERT INTO persons (id, full_name) VALUES (?,?)", ("p1", "Орлов Д.И."))
    additions = [{"full_name": "Орлов Д.И.", "category": "staff"}]
    assert migration.add_missing_persons(conn, additions, "admin") == 0
    assert conn.execute("SELECT COUNT(*) FROM persons").fetchone()[0] == 1


def test_shipped_mapping_is_consistent() -> None:
    mapping = migration.load_map(migration.DEFAULT_MAP)
    assert len(mapping) >= 130
    assert sum(1 for item in mapping.values() if item["confidence"] == "low") <= 40
    assert mapping["Orlov A. S."]["ru_name"] == "Орлов А.С."
    assert mapping["Попова Ю.C."]["ru_name"] == "Попова Ю.С."
    for latin, item in mapping.items():
        assert has_latin(latin), latin
        assert item["ru_name"], latin
        assert not any(ch in item["ru_name"] for ch in "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"), latin


def test_mixed_script_name_is_localized(tmp_path: Path) -> None:
    conn = make_db(tmp_path)
    conn.execute("INSERT INTO persons (id, full_name) VALUES (?,?)", ("p1", "Попова Ю.C."))
    mapping = {"Попова Ю.C.": {"ru_name": "Попова Ю.С.", "confidence": "high",
                                "source": "manual", "note": ""}}
    plan = migration.plan_changes(conn, mapping)
    assert [item["action"] for item in plan] == ["rename"]
    with conn:
        migration.apply_changes(conn, plan, "admin")
    assert conn.execute("SELECT full_name FROM persons").fetchone()[0] == "Попова Ю.С."
