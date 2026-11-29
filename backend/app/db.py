"""Доступ к базе данных.

ВАЖНО (урок отдела, memories/2026/10/2026-10-02-fastapi-sqlite-threadpool):
соединение sqlite3 НЕЛЬЗЯ держать одно на процесс. FastAPI исполняет синхронные
обработчики в пуле потоков, и соединение, созданное в одном потоке, упадёт в
другом с ошибкой «SQLite objects created in a thread can only be used in that
same thread». Поэтому соединение хранится в threading.local() — по одному на
поток. Плюс WAL и busy_timeout, чтобы параллельные читатели не мешали писателю.

Тот же урок вторая половина: проверять соединение нужно НЕ только через
TestClient, а конкурентной нагрузкой (tests/test_concurrency.py).
"""

from __future__ import annotations

import os
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from .config import settings

_local = threading.local()

SCHEMA_VERSION = 1


def _connect() -> sqlite3.Connection:
    """Создать соединение для текущего потока.

    Путь берётся из settings.db_file: относительный DATABASE_PATH
    привязывается к каталогу проекта, а не к текущему каталогу процесса.
    Иначе запуск uvicorn из backend/ создавал пустую базу в другом месте,
    и приложение выглядело рабочим, но без данных.
    """
    db_path = settings.db_file
    if not db_path.is_absolute():  # pragma: no cover — защита от будущих правок
        raise RuntimeError(
            f"Путь к базе должен быть абсолютным: {db_path}. "
            "Проверьте DATABASE_PATH и settings.db_file.")
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(
        str(db_path),
        timeout=settings.sqlite_timeout_seconds,
        # Соединение используется только в своём потоке — проверку снимаем,
        # но по одному соединению на поток гарантирует безопасность.
        check_same_thread=False,
    )
    conn.row_factory = sqlite3.Row
    # busy_timeout выставляется ДО переключения журнала: иначе ожидание
    # блокировки на этом шаге не действует, и переключение падает сразу.
    conn.execute(f"PRAGMA busy_timeout = {int(settings.sqlite_timeout_seconds * 1000)}")

    # Переключение в WAL — операция над файлом базы, а не над соединением.
    # Когда uvicorn поднимает два воркера, они делают это одновременно, и
    # второй получает «locking protocol» — приложение не стартует вовсе.
    # Поэтому пробуем несколько раз: первый воркер режим уже выставил, и
    # повторное переключение проходит без ожидания.
    for attempt in range(10):
        try:
            conn.execute("PRAGMA journal_mode = WAL")
            break
        except sqlite3.OperationalError as exc:
            if "locking protocol" not in str(exc) or attempt == 9:
                raise
            time.sleep(0.2 * (attempt + 1))

    conn.execute("PRAGMA synchronous = NORMAL")
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def get_conn() -> sqlite3.Connection:
    """Соединение текущего потока; создаётся при первом обращении."""
    conn = getattr(_local, "conn", None)
    if conn is None:
        conn = _connect()
        _local.conn = conn
    return conn


def close_thread_conn() -> None:
    """Закрыть соединение текущего потока (вызывается в завершении потока)."""
    conn = getattr(_local, "conn", None)
    if conn is not None:
        try:
            conn.close()
        finally:
            _local.conn = None


@contextmanager
def transaction() -> Iterator[sqlite3.Connection]:
    """Атомарный блок: ошибка одной операции не должна повреждать другие данные (п.10.1 п.1).

    Вложенные вызовы допускаются: внутренний открывает SAVEPOINT и откатывает
    только свою часть, не затрагивая изменения внешнего блока. Это нужно,
    потому что одна логическая операция состоит из нескольких сервисных
    вызовов: например, подтверждение импорта создаёт карточку (собственная
    транзакция) внутри общей транзакции пакета. Без вложенности внутренний
    BEGIN упал бы с «cannot start a transaction within a transaction».
    """
    conn = get_conn()
    depth = getattr(_local, "tx_depth", 0)
    savepoint = f"sp_{depth}"
    if depth == 0:
        conn.execute("BEGIN IMMEDIATE")
    else:
        conn.execute(f"SAVEPOINT {savepoint}")
    _local.tx_depth = depth + 1
    try:
        yield conn
    except Exception:
        try:
            if depth == 0:
                conn.rollback()
            else:
                conn.execute(f"ROLLBACK TO {savepoint}")
                conn.execute(f"RELEASE {savepoint}")
        finally:
            _local.tx_depth = depth
        raise
    else:
        try:
            if depth == 0:
                conn.commit()
            else:
                conn.execute(f"RELEASE {savepoint}")
        finally:
            _local.tx_depth = depth


def query(sql: str, params: tuple | dict = ()) -> list[sqlite3.Row]:
    return list(get_conn().execute(sql, params))


def query_one(sql: str, params: tuple | dict = ()) -> sqlite3.Row | None:
    return get_conn().execute(sql, params).fetchone()


def scalar(sql: str, params: tuple | dict = (), default: Any = None) -> Any:
    row = get_conn().execute(sql, params).fetchone()
    if row is None or row[0] is None:
        return default
    return row[0]


def execute(sql: str, params: tuple | dict = ()) -> sqlite3.Cursor:
    conn = get_conn()
    cur = conn.execute(sql, params)
    # Внутри transaction() фиксацию делает владелец транзакции. Раньше этот
    # commit делал ETL-пакет неатомарным: снапшот мог сохраниться, а claims —
    # нет. Вне транзакции сохраняется прежний autocommit-подобный контракт.
    if getattr(_local, "tx_depth", 0) == 0:
        conn.commit()
    return cur


def execute_many(sql: str, seq: list[tuple | dict]) -> None:
    conn = get_conn()
    conn.executemany(sql, seq)
    if getattr(_local, "tx_depth", 0) == 0:
        conn.commit()


# ---------------------------------------------------------------------------
#  Миграции
# ---------------------------------------------------------------------------

MIGRATIONS_DIR = Path(__file__).resolve().parent.parent / "migrations"


def applied_migrations(conn: sqlite3.Connection) -> set[str]:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS schema_migrations ("
        "  name TEXT PRIMARY KEY, applied_at TEXT NOT NULL)"
    )
    conn.commit()
    return {r["name"] for r in conn.execute("SELECT name FROM schema_migrations")}


def _exec_script(conn: sqlite3.Connection, script: str) -> None:
    """Выполнить операторы миграции без неявного commit.

    ``sqlite3.Connection.executescript`` сам фиксирует открытую транзакцию,
    поэтому DDL и запись в schema_migrations нельзя было откатить вместе.
    Разбивка через complete_statement понимает триггеры и многострочные SQL.
    Транзакцию и marker записывает run_migrations().
    """
    buffer = ""
    for char in script:
        buffer += char
        if sqlite3.complete_statement(buffer):
            conn.execute(buffer)
            buffer = ""
    if buffer.strip():
        conn.execute(buffer)


def run_migrations() -> list[str]:
    """Применить ещё не применённые миграции в порядке имени файла.

    Устойчиво к одновременному запуску. uvicorn поднимает два воркера, и оба
    вызывают эту функцию при старте: раньше второй падал с «database is
    locked» либо на уже созданной таблице, приложение не стартовало вовсе,
    и сайт отдавал 502. Теперь при блокировке попытка повторяется, а перед
    повтором список применённых перечитывается — если соседний процесс
    миграцию уже применил, повторять её не нужно.
    """
    conn = get_conn()
    done = applied_migrations(conn)
    from datetime import datetime, timezone
    import time as _time

    applied: list[str] = []
    for path in sorted(MIGRATIONS_DIR.glob("*.sql")):
        if path.name in done:
            continue
        script = path.read_text(encoding="utf-8")
        for attempt in range(20):
            # Перестройка таблиц в 011 временно отключает проверку FK. Сами
            # ограничения остаются в схеме и включаются сразу после commit.
            conn.execute("PRAGMA foreign_keys = OFF")
            try:
                conn.execute("BEGIN IMMEDIATE")
                # Пока ждали блокировку, соседний воркер мог записать marker.
                if conn.execute("SELECT 1 FROM schema_migrations WHERE name=?",
                                (path.name,)).fetchone():
                    conn.rollback()
                    done.add(path.name)
                    break
                _exec_script(conn, script)
                conn.execute(
                    "INSERT INTO schema_migrations (name, applied_at) VALUES (?, ?)",
                    (path.name, datetime.now(timezone.utc).isoformat(timespec="seconds")),
                )
                conn.commit()
                applied.append(path.name)
                done.add(path.name)
                break
            except sqlite3.OperationalError as exc:
                conn.rollback()
                # Соседний воркер мог применить эту же миграцию, пока мы ждали.
                if path.name in applied_migrations(conn):
                    done.add(path.name)
                    break
                if attempt == 19:
                    raise RuntimeError(f"Миграция {path.name} не применена") from exc
                _time.sleep(0.2 * (attempt + 1))
            except Exception:
                conn.rollback()
                raise RuntimeError(f"Миграция {path.name} не применена") from None
            finally:
                conn.execute("PRAGMA foreign_keys = ON")
    return applied


def reset_database() -> None:
    """Полностью пересоздать базу. Только для тестов и демонстрации."""
    conn = getattr(_local, "conn", None)
    if conn is not None:
        conn.close()
        _local.conn = None
    db_path = settings.db_file
    for suffix in ("", "-wal", "-shm"):
        p = Path(str(db_path) + suffix)
        if p.exists():
            p.unlink()
    run_migrations()