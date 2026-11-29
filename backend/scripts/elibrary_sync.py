# -*- coding: utf-8 -*-
"""Загрузка показателей авторов из API eLIBRARY (Science Index, org 3516).

Реальный протокол отличается от «REST с заголовком»: это XML-сервис
API_NEB.aspx, где ключ ``ucode`` и номер сервиса ``sid`` передаются в адресе.

    013 GetAuthorId  — список AuthorID организации (лимит 200)
    024 GetAuthor2   — аффилиация и показатели одного автора

Сначала ``--authors`` один раз забирает список авторов организации, затем
``--sync`` опрашивает только их, ``--missing`` дозагружает авторов без снимка.
Так случайные/.demo-идентификаторы никогда не уходят в eLIBRARY: ошибочные
запросы идут в общий зачёт лицензии.

Ключ в журнал не печатается: только наличие и первые символы OrgID.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

DEFAULT_BASE = "http://elibrary.ru/projects/API-NEB"
DEFAULT_ENDPOINT = "API_NEB.aspx"
DEFAULT_ORG = "3516"

AUTHOR_SYSTEMS = ("AuthorID (eLIBRARY)", "AuthorID", "SPIN")


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def config_status() -> dict:
    """Настройки без печати ключа — только факт наличия."""
    return {
        "base_set": bool(os.environ.get("ELIBRARY_API_BASE", "").strip()),
        "base": os.environ.get("ELIBRARY_API_BASE", DEFAULT_BASE).strip() or DEFAULT_BASE,
        "key": bool(os.environ.get("ELIBRARY_API_KEY", "").strip()),
        "org": os.environ.get("ELIBRARY_API_ORG_ID", DEFAULT_ORG).strip() or DEFAULT_ORG,
        "endpoint": os.environ.get("ELIBRARY_API_ENDPOINT", DEFAULT_ENDPOINT).strip()
                    or DEFAULT_ENDPOINT,
    }


def db():
    from app.db import get_conn

    return get_conn()


def api_url(sid: str, **params: object) -> str:
    """Адрес запроса. Ключ уходит только как параметр ucode, не в заголовке."""
    cfg = config_status()
    query = {"ucode": os.environ.get("ELIBRARY_API_KEY", "").strip(), "sid": sid}
    query.update({key: str(value) for key, value in params.items() if value is not None})
    return "{}/{}?{}".format(
        cfg["base"].rstrip("/"), cfg["endpoint"].lstrip("/"),
        urllib.parse.urlencode(query),
    )


def fetch_xml(url: str, timeout: int = 40) -> ET.Element:
    request = urllib.request.Request(
        url, headers={"Accept": "application/xml", "User-Agent": "reestr-science/1.0"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        raw = response.read()
        charset = response.headers.get_content_charset() or "utf-8"
    return ET.fromstring(raw.decode(charset, "replace"))


def parse_org_authors(root: ET.Element) -> list[str]:
    """013: <authors numOfItems='180'><author id='13692'>…"""
    result: list[str] = []
    node = root.find("authors")
    if node is None:
        return result
    for item in node.findall("author"):
        value = (item.get("id") or (item.text or "").strip())
        if value.isdigit():
            result.append(value)
    return list(dict.fromkeys(result))


def parse_author(root: ET.Element) -> tuple[dict, dict]:
    """024: атрибуты <author> — показатели, вложенные теги — ФИО и SPIN."""
    node = root.find("author")
    if node is None:
        return {}, {}

    def number(*names: str) -> int | None:
        for name in names:
            value = node.get(name)
            if value is None:
                continue
            value = value.strip().replace(" ", "")
            if value.isdigit():
                return int(value)
        return None

    metrics = {
        "documents": number("numOfItemsFull", "numOfLibraryItems", "documents"),
        "citations": number("citedFull", "libraryCited", "cited"),
        "h_index": number("hirsch", "hirschFull", "hindex"),
    }
    name = {
        "last": (node.findtext("lastName") or "").strip(),
        "first": (node.findtext("firstName") or "").strip(),
        "middle": (node.findtext("secondName") or "").strip(),
        "spin": (node.get("spin") or "").strip(),
    }
    return metrics, name


def fetch_author_with_retry(author_id: str, attempts: int = 3) -> tuple[dict, dict]:
    """024: временные 5xx и таймауты повторяем — повтор того же автора бесплатен."""
    url = api_url("024", authorid=author_id)
    for attempt in range(attempts):
        try:
            return parse_author(fetch_xml(url))
        except urllib.error.HTTPError as exc:
            if exc.code in (429, 500, 502, 503, 504) and attempt < attempts - 1:
                time.sleep(2 * (attempt + 1))
                continue
            raise
        except (urllib.error.URLError, TimeoutError):
            if attempt < attempts - 1:
                time.sleep(2 * (attempt + 1))
                continue
            raise


def person_for_author(conn, author_id: str, name: dict) -> str | None:
    """Связать AuthorID с профилем: сначала по ID, затем по ФИО (осторожно)."""
    row = conn.execute(
        "SELECT person_id FROM science_person_ids "
        "WHERE system IN ('AuthorID (eLIBRARY)','AuthorID','SPIN') AND value=? LIMIT 1",
        (author_id,),
    ).fetchone()
    if row:
        return row["person_id"]
    if not (name.get("last") and name.get("first")):
        return None
    fio = "{} {} {}".format(name["last"], name["first"], name.get("middle", "")).strip()
    candidates = conn.execute(
        "SELECT id, full_name FROM persons WHERE archived_at IS NULL AND "
        "full_name LIKE ?", (name["last"] + "%",),
    ).fetchall()
    exact = [row for row in candidates if (row["full_name"] or "").strip() == fio]
    if len(exact) != 1:
        return None
    person_id = exact[0]["id"]
    conn.execute(
        "INSERT OR IGNORE INTO science_person_ids"
        " (id, person_id, system, value, status, source, verified_at, created_at)"
        " VALUES (?,?,?,?,?,?,?,?)",
        (str(uuid.uuid4()), person_id, "AuthorID (eLIBRARY)", author_id,
         "unverified", "elibrary_api", now(), now()),
    )
    conn.commit()
    return person_id


def run_record(conn, status: str, received: int, saved: int, failed: int,
               note: str) -> str:
    run_id = str(uuid.uuid4())
    conn.execute(
        "INSERT INTO science_import_runs (id, source, started_at, finished_at, "
        "status, received, saved, failed, note) VALUES (?,?,?,?,?,?,?,?,?)",
        (run_id, "elibrary_api", now(), now(), status, received, saved, failed, note))
    conn.commit()
    return run_id


def do_authors(limit: int | None) -> int:
    if not config_status()["key"]:
        print("НЕ НАСТРОЕНО: нужен ELIBRARY_API_KEY")
        return 2
    conn = db()
    url = api_url("013", orgid=config_status()["org"])
    try:
        ids = parse_org_authors(fetch_xml(url))
    except Exception as exc:  # noqa: BLE001
        print("Ошибка запроса 013: {}".format(type(exc).__name__))
        return 1
    if limit:
        ids = ids[:limit]
    for author_id in ids:
        conn.execute(
            "INSERT OR REPLACE INTO science_elibrary_authors"
            " (author_id, org_id, collected_at, raw) VALUES (?,?,?,?)",
            (author_id, config_status()["org"], now(), json.dumps({"source": "013"})))
    conn.commit()
    print("Авторов организации (013): {}, сохранено: {}".format(len(ids), len(ids)))
    return 0


def do_sync(limit: int | None, missing_only: bool = False) -> int:
    if not config_status()["key"]:
        print("НЕ НАСТРОЕНО: нужен ELIBRARY_API_KEY")
        return 2
    conn = db()
    if missing_only:
        rows = conn.execute(
            "SELECT a.author_id FROM science_elibrary_authors a "
            "WHERE NOT EXISTS (SELECT 1 FROM science_author_metrics m "
            "WHERE m.author_id = a.author_id) ORDER BY a.author_id").fetchall()
    else:
        rows = conn.execute(
            "SELECT author_id FROM science_elibrary_authors ORDER BY author_id").fetchall()
    ids = [row["author_id"] for row in rows]
    if limit:
        ids = ids[:limit]
    if not ids:
        print("Нет списка авторов: сначала выполните --authors (сервис 013).")
        return 2

    received = saved = failed = 0
    for author_id in ids:
        received += 1
        try:
            metrics, name = fetch_author_with_retry(author_id)
            if not metrics or metrics.get("documents") is None:
                raise ValueError("пустой ответ 024")
            person_id = person_for_author(conn, author_id, name)
            conn.execute(
                "INSERT INTO science_author_metrics"
                " (id, person_id, author_id, source, collected_at, documents, citations,"
                " h_index, raw) VALUES (?,?,?,?,?,?,?,?,?)",
                (str(uuid.uuid4()), person_id, author_id, "elibrary_api", now(),
                 metrics["documents"], metrics["citations"], metrics["h_index"],
                 json.dumps({"metrics": metrics, "name": name}, ensure_ascii=False)))
            conn.commit()
            saved += 1
        except urllib.error.HTTPError as exc:
            failed += 1
            print("HTTP {} для authorid={}".format(exc.code, author_id))
            if exc.code in (401, 403):
                print("Проверьте IP-разрешение и код доступа eLIBRARY")
                break
        except Exception as exc:  # noqa: BLE001
            failed += 1
            print("Ошибка authorid={}: {}".format(author_id, type(exc).__name__))
        time.sleep(0.5)

    status = "ok" if failed == 0 else ("partial" if saved else "failed")
    run_record(conn, status, received, saved, failed,
               "авторов: {}, сохранено: {}".format(received, saved))
    print("Получено: {}, сохранено: {}, ошибок: {}".format(received, saved, failed))
    return 0 if failed == 0 else 1


def main() -> int:
    parser = argparse.ArgumentParser(description="Загрузка показателей из eLIBRARY API")
    parser.add_argument("--check", action="store_true", help="проверить настройки")
    parser.add_argument("--authors", action="store_true", help="список авторов организации (013)")
    parser.add_argument("--dry-run", action="store_true", help="показать адреса запросов")
    parser.add_argument("--sync", action="store_true", help="загрузить показатели (024)")
    parser.add_argument("--missing", action="store_true",
                        help="только авторы без снимка показателей (дозагрузка)")
    parser.add_argument("--limit", type=int, default=None, help="не больше N авторов")
    args = parser.parse_args()

    cfg = config_status()
    if args.check or not (args.sync or args.authors or args.dry_run or args.missing):
        print("адрес API:", cfg["base"] if cfg["base_set"] else "не задан (по умолчанию " +
              DEFAULT_BASE + ")")
        print("код доступа:", "задан" if cfg["key"] else "НЕ ЗАДАН")
        print("OrgID:", cfg["org"])
        try:
            conn = db()
            tables = {row[0] for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")}
            print("таблица авторов организации:",
                  "на месте" if "science_elibrary_authors" in tables else "НЕТ (миграция 006)")
            if "science_elibrary_authors" in tables:
                print("авторов в списке:", conn.execute(
                    "SELECT COUNT(*) FROM science_elibrary_authors").fetchone()[0])
        except Exception as exc:  # noqa: BLE001
            print("база недоступна:", type(exc).__name__)
        if not cfg["key"]:
            print("\nИТОГ: нужен ключ eLIBRARY (ELIBRARY_API_KEY).")
            return 2
        print("\nИТОГ: настройки заполнены.")
        return 0

    if args.dry_run:
        secret = os.environ.get("ELIBRARY_API_KEY", "").strip()
        if args.authors:
            print("013:", api_url("013", orgid=cfg["org"]).replace(secret, "<ключ>"))
        for author_id in ["13692", "107294"][: (args.limit or 2)]:
            print("024:", api_url("024", authorid=author_id).replace(secret, "<ключ>"))
        return 0

    if args.authors:
        return do_authors(args.limit)
    return do_sync(args.limit, missing_only=args.missing)


if __name__ == "__main__":
    raise SystemExit(main())
