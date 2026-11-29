# -*- coding: utf-8 -*-
"""Миграции при одновременном старте нескольких процессов.

Воспроизводит случай, который стоил простоя на стенде: uvicorn поднимает два
воркера, оба применяют миграции, второй падает с блокировкой, приложение не
стартует и сайт отдаёт 502. Проверяем повтор и перечитывание списка
применённых миграций.

Подменяется db._exec_script, а не метод sqlite3.Connection: Connection —
C-тип, его атрибуты неизменяемы.
"""
import sqlite3
from pathlib import Path

import pytest

from app import db


def _drop_migration_002() -> None:
    conn = db.get_conn()
    conn.execute("DELETE FROM schema_migrations WHERE name LIKE '002%'")
    conn.execute("DROP TABLE IF EXISTS error_events")
    conn.commit()


def test_migrations_are_idempotent(client) -> None:
    """Повторный вызов не применяет ничего и не падает."""
    db.run_migrations()
    second = db.run_migrations()

    assert second == [], "повторный запуск не должен применять миграции"


def test_locked_migration_is_retried(monkeypatch, client) -> None:
    """Блокировка при применении — не приговор: попытка повторяется."""
    _drop_migration_002()
    real = db._exec_script
    calls = {"count": 0}

    def flaky(conn, script):
        if calls["count"] == 0:
            calls["count"] += 1
            raise sqlite3.OperationalError("database is locked")
        return real(conn, script)

    monkeypatch.setattr(db, "_exec_script", flaky)
    applied = db.run_migrations()

    assert calls["count"] == 1, "первая попытка должна была упасть по блокировке"
    assert "002_error_events.sql" in applied, "после повтора миграция применяется"


def test_migration_applied_by_neighbour_is_skipped(monkeypatch, client) -> None:
    """Если соседний процесс успел применить миграцию, повтор не нужен."""
    _drop_migration_002()

    def neighbour(conn, script):
        # Имитируем ожидание соседа: отпускаем нашу write-транзакцию, затем
        # сосед применяет миграцию и пишет marker. run_migrations после
        # искусственной lock-ошибки должен перечитать marker и не повторять DDL.
        conn.rollback()
        other = sqlite3.connect(db.settings.database_path)
        other.executescript(script)
        other.execute(
            "INSERT OR IGNORE INTO schema_migrations (name, applied_at) VALUES (?, ?)",
            ("002_error_events.sql", "2026-11-05T00:00:00+00:00"),
        )
        other.commit()
        other.close()
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(db, "_exec_script", neighbour)
    applied = db.run_migrations()

    assert applied == [], "миграция уже применена соседом — повторять нечего"


def test_failed_migration_rolls_back_ddl_and_marker(monkeypatch, tmp_path) -> None:
    migration = tmp_path / "999_atomic_probe.sql"
    migration.write_text(
        "CREATE TABLE migration_atomic_probe(id INTEGER);\n"
        "INSERT INTO migration_atomic_probe(id) VALUES(1);\n", encoding="utf-8")
    monkeypatch.setattr(db, "MIGRATIONS_DIR", tmp_path)
    real = db._exec_script

    def fail_after_ddl(conn, script):
        real(conn, script)
        raise RuntimeError("simulated crash")

    monkeypatch.setattr(db, "_exec_script", fail_after_ddl)
    with pytest.raises(RuntimeError):
        db.run_migrations()
    conn = db.get_conn()
    assert conn.execute("SELECT 1 FROM sqlite_master WHERE name='migration_atomic_probe'").fetchone() is None
    assert conn.execute("SELECT 1 FROM schema_migrations WHERE name='999_atomic_probe.sql'").fetchone() is None

    monkeypatch.setattr(db, "_exec_script", real)
    assert db.run_migrations() == ["999_atomic_probe.sql"]
    assert conn.execute("SELECT id FROM migration_atomic_probe").fetchone()[0] == 1


def test_migration_011_normalizes_legacy_timestamps() -> None:
    migrations = Path(__file__).resolve().parents[1] / "migrations"
    conn = sqlite3.connect(":memory:")
    for path in sorted(migrations.glob("*.sql")):
        if path.name.startswith("011_"):
            continue
        conn.executescript(path.read_text(encoding="utf-8"))
    now = "2020-01-01T00:00:00+00:00"
    conn.execute(
        "INSERT INTO publication_sources"
        " (id,title,priority,auth_type,rate_limit_per_sec,ttl_seconds,enabled,created_at,updated_at)"
        " VALUES('legacy','Legacy',50,'none',1,86400,1,?,?)", (now, now))
    conn.execute(
        "INSERT INTO publication_source_snapshots"
        " (id,source_id,request_url,content_hash,body,retrieved_at,created_at)"
        " VALUES('s1','legacy','https://example.org/data','hash12345678','{}',?,?)",
        ("2020-01-01T12:00:00+05:00", now))
    conn.execute(
        "INSERT INTO publication_claims"
        " (id,entity_type,entity_id,field,value_json,source_id,snapshot_id,retrieved_at,"
        " created_at,updated_at) VALUES('c1','journal','j1','apc','100','legacy','s1',?,?,?)",
        ("2020-01-01T09:00:00+01:00", now, now))
    conn.commit()
    conn.execute("PRAGMA foreign_keys=OFF")
    conn.executescript((migrations / "011_publication_source_etl.sql").read_text(encoding="utf-8"))
    assert conn.execute("SELECT retrieved_at FROM publication_source_snapshots").fetchone()[0] == \
        "2020-01-01T07:00:00Z"
    assert conn.execute("SELECT retrieved_at FROM publication_claims").fetchone()[0] == \
        "2020-01-01T08:00:00Z"
    conn.close()


def test_migration_013_repairs_databases_with_old_012_marker(client) -> None:
    conn = db.get_conn()
    conn.execute("DROP TABLE publication_journal_aliases")
    conn.execute("DROP TABLE publication_catalog_meta")
    conn.execute("DELETE FROM schema_migrations WHERE name='013_publication_catalog_upgrade.sql'")
    conn.commit()
    assert "013_publication_catalog_upgrade.sql" in db.run_migrations()
    assert conn.execute("SELECT 1 FROM sqlite_master WHERE name='publication_journal_aliases'").fetchone()
    assert conn.execute("SELECT 1 FROM sqlite_master WHERE name='publication_catalog_meta'").fetchone()


def test_schema_migrations_table_survives(client) -> None:
    rows = [row[0] for row in db.get_conn().execute(
        "SELECT name FROM schema_migrations ORDER BY name")]

    assert "001_initial.sql" in rows
