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
        # Сосед применил миграцию своим соединением и записал её.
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


def test_schema_migrations_table_survives(client) -> None:
    rows = [row[0] for row in db.get_conn().execute(
        "SELECT name FROM schema_migrations ORDER BY name")]

    assert "001_initial.sql" in rows
