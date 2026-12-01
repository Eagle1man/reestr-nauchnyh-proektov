# -*- coding: utf-8 -*-
"""Импорт официального списка преподавателей с iubip.ru.

Источник: раздел «Сведения об образовательной организации» →
«Педагогический (научно-педагогический) состав»
(https://iubip.ru/sveden/employees/), PDF-справки НПР по программам.
Из них собран ``backend/reference/iubip_staff.csv`` (187 ФИО, должности там,
где они однозначно читаются).

Что делает скрипт:

* сопоставляет человека из списка с профилем реестра по фамилии и инициалам;
* найденному проставляет ``employee_source='iubip_site'``, дозаполняет
  должность и место работы, если они пустые;
* отсутствующего создаёт отдельным профилем (у него ещё нет публикаций);
* пишет событие аудита на каждое изменение, отчёт — CSV;
* по умолчанию только показывает план (нужен ``--apply``).

Запуск::

    python scripts/persons_from_site.py --db /path/registry.db
    python scripts/persons_from_site.py --db /path/registry.db --apply
"""
from __future__ import annotations

import argparse
import csv
import json
import sqlite3
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from app.names_ru import UNIVERSITY, name_key  # noqa: E402

DEFAULT_CSV = BACKEND / "reference" / "iubip_staff.csv"
SOURCE = "iubip_site"


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def load_staff(path: Path) -> list[dict]:
    with path.open(encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle, delimiter=";"))
    result = []
    for row in rows:
        full_name = (row.get("full_name") or "").strip()
        if not full_name:
            continue
        result.append({
            "full_name": full_name,
            "position": (row.get("position") or "").strip(),
            "source_file": (row.get("source_file") or "").strip(),
        })
    return result


def plan_changes(conn: sqlite3.Connection, staff: list[dict]) -> list[dict]:
    persons = conn.execute(
        "SELECT id, full_name, position, work_place, employee_source FROM persons"
        " WHERE archived_at IS NULL").fetchall()
    by_key: dict[tuple[str, str], sqlite3.Row] = {}
    for person in persons:
        by_key.setdefault(name_key(person["full_name"]), person)

    # В официальных справках один человек встречается в разных написаниях
    # («Булгакова О.Т.» и «Булгакова Ольга Тимофеевна»). Оставляем самое
    # полное, иначе импорт создаст два профиля.
    unique: dict[tuple[str, str], dict] = {}
    for item in staff:
        key = name_key(item["full_name"])
        previous = unique.get(key)
        if previous is None or len(item["full_name"]) > len(previous["full_name"]):
            unique[key] = item

    plan: list[dict] = []
    for key, item in unique.items():
        match = by_key.get(key)
        if match is None:
            plan.append({**item, "action": "create", "person_id": "", "current_name": "",
                         "current_position": "", "current_work_place": ""})
            continue
        plan.append({
            **item,
            "action": "update" if match["employee_source"] != SOURCE or not match["position"] else "skip",
            "person_id": match["id"],
            "current_name": match["full_name"],
            "current_position": match["position"] or "",
            "current_work_place": match["work_place"] or "",
        })
    return plan


def apply_changes(conn: sqlite3.Connection, plan: list[dict], actor: str) -> dict[str, int]:
    counts = {"create": 0, "update": 0, "skip": 0}
    for item in plan:
        action = item["action"]
        counts[action] = counts.get(action, 0) + 1
        if action == "skip":
            continue
        if action == "create":
            person_id = str(uuid.uuid4())
            conn.execute(
                "INSERT INTO persons (id, full_name, work_place, position, category,"
                " created_at, created_by, employee_source) VALUES (?,?,?,?,?,?,?,?)",
                (person_id, item["full_name"], UNIVERSITY, item["position"] or None,
                 "staff", now_iso(), actor, SOURCE),
            )
            before = None
        else:
            person_id = item["person_id"]
            conn.execute(
                "UPDATE persons SET employee_source=?,"
                " position=COALESCE(NULLIF(position,''), ?),"
                " work_place=COALESCE(NULLIF(work_place,''), ?) WHERE id=?",
                (SOURCE, item["position"] or None, UNIVERSITY, person_id),
            )
            before = {"full_name": item["current_name"], "position": item["current_position"],
                      "work_place": item["current_work_place"]}
        conn.execute(
            "INSERT INTO audit_events (id, happened_at, user_id, user_login, group_name,"
            " object_type, object_id, action, old_value, new_value, basis, outcome, ip_address)"
            " VALUES (?, ?, NULL, ?, 'admin', 'person', ?, 'Изменение справочников',"
            " ?, ?, ?, 'ok', NULL)",
            (str(uuid.uuid4()), now_iso(), actor, person_id,
             json.dumps(before, ensure_ascii=False) if before else None,
             json.dumps({"full_name": item["full_name"], "position": item["position"],
                         "employee_source": SOURCE}, ensure_ascii=False),
             "Импорт официального списка НПР iubip.ru/sveden/employees"),
        )
    return counts


def write_report(path: Path, plan: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, delimiter=";", lineterminator="\n")
        writer.writerow(["full_name", "position", "action", "person_id", "current_name",
                         "source_file"])
        for item in plan:
            writer.writerow([item["full_name"], item["position"], item["action"],
                             item["person_id"], item["current_name"], item["source_file"]])


def main() -> int:
    parser = argparse.ArgumentParser(description="Импорт списка преподавателей с iubip.ru")
    parser.add_argument("--db", required=True, help="путь к базе (registry.db)")
    parser.add_argument("--csv", default=str(DEFAULT_CSV), help="справочник сотрудников")
    parser.add_argument("--apply", action="store_true", help="применить изменения")
    parser.add_argument("--actor", default="admin", help="логин для журнала аудита")
    parser.add_argument("--report", default="", help="куда сохранить отчёт CSV")
    args = parser.parse_args()

    db_path = Path(args.db).expanduser().resolve()
    if not db_path.exists():
        print(f"база не найдена: {db_path}")
        return 2

    staff = load_staff(Path(args.csv))
    conn = sqlite3.connect(str(db_path), timeout=30)
    conn.row_factory = sqlite3.Row
    try:
        plan = plan_changes(conn, staff)
        counts: dict[str, int] = {}
        for item in plan:
            counts[item["action"]] = counts.get(item["action"], 0) + 1
        print(f"в официальном списке: {len(plan)}")
        for action, count in sorted(counts.items()):
            print(f"  {action}: {count}")
        if not args.apply:
            for item in plan[:5]:
                print(f"  пример: {item['full_name']} — {item['action']}")
            print("режим проверки: изменения не записаны (нужен --apply)")
            if args.report:
                write_report(Path(args.report), plan)
            return 0

        with conn:
            applied = apply_changes(conn, plan, args.actor)
        print(f"создано: {applied['create']}, обновлено: {applied['update']}, без изменений: {applied['skip']}")
        if args.report:
            write_report(Path(args.report), plan)
            print(f"отчёт: {args.report}")
        marked = conn.execute(
            "SELECT COUNT(*) FROM persons WHERE archived_at IS NULL AND employee_source=?",
            (SOURCE,)).fetchone()[0]
        print(f"сотрудников с признаком: {marked}")
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
