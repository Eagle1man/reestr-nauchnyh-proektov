# -*- coding: utf-8 -*-
"""Русификация ФИО персон: переименование и слияние дублей «латиница + кириллица».

Откуда проблема. Импорт eLIBRARY/SIO создаёт профиль автора ровно по источнику:
в части публикаций автор записан латиницей («Orlov A. S.»), в части — по-русски
(«Орлов А.С.»). В реестре появляются два профиля одного человека, и в выборе
руководителя проекта видно английское написание.

Что делает скрипт:

1. Берёт справочник ``backend/reference/persons_ru_names.csv`` (сверен вручную;
   для 24 человек приоритет — написание из уже загруженных публикаций).
2. Если в базе уже есть активный человек с тем же ФИО по-русски — это дубль:
   все ссылки (авторство публикаций, AuthorID, показатели, участие в проектах)
   переносятся на русский профиль, латинский архивируется. Публикации,
   где оба профиля уже указаны авторами, не дублируются.
3. Если русского двойника нет — профиль переименовывается.
4. Англоязычное место работы переводится в «Южный университет (ИУБиП)»;
   чужие вузы не трогаются.
5. Каждое изменение пишется в журнал аудита, отчёт — в CSV.
6. По умолчанию ничего не меняет: нужен ``--apply``.

Запуск (проверка)::

    python scripts/persons_ru_names.py --db /path/registry.db

Запуск (применение)::

    python scripts/persons_ru_names.py --db /path/registry.db --apply \
        --backup-dir /path/backups --report /path/persons_ru_report.csv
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

from app.names_ru import has_latin, is_latin_only, load_name_map, normalize_work_place  # noqa: E402

DEFAULT_MAP = BACKEND / "reference" / "persons_ru_names.csv"
DEFAULT_ADDITIONS = BACKEND / "reference" / "persons_manual_additions.csv"

# Таблицы, где person_id — ссылка на профиль. Порядок важен: сначала
# «дочерние» связи, потом сам профиль.
LINK_TABLES = (
    ("science_publication_authors", "person_id"),
    ("science_person_ids", "person_id"),
    ("science_author_metrics", "person_id"),
    ("science_person_periods", "person_id"),
    ("publication_manuscript_authors", "person_id"),
    ("participations", "person_id"),
    ("program_curators", "person_id"),
    ("users", "person_id"),
)


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def load_map(path: Path) -> dict[str, dict]:
    return load_name_map(path)


def name_key(full_name: str) -> tuple[str, str]:
    """(фамилия, инициалы) — «Орлов А.С.» → («Орлов», «АС»).

    Сравнивать ФИО целиком нельзя: один профиль хранит «Дынник Д. И.»,
    другой — «Дынник Дмитрий Игоревич». Фамилия + инициалы устойчивы.
    """
    parts = [part for part in (full_name or "").replace(".", ". ").split() if part]
    if not parts:
        return "", ""
    initials = "".join(part[0] for part in parts[1:] if part[0].isalpha())
    return parts[0].lower(), initials.upper()


def plan_changes(conn: sqlite3.Connection, mapping: dict[str, dict],
                 merge_mode: str = "exact") -> list[dict]:
    """merge_mode:
    "exact" — сливать при точном совпадении русского ФИО или общих публикациях (по умолчанию);
    "overlap" — только при общих публикациях;
    "name" — всех однофамильцев с теми же инициалами;
    "off" — не сливать.
    """
    persons = conn.execute(
        "SELECT id, full_name, work_place, created_at FROM persons"
        " WHERE archived_at IS NULL ORDER BY full_name").fetchall()

    by_key: dict[tuple[str, str], list[sqlite3.Row]] = {}
    by_name: dict[str, list[sqlite3.Row]] = {}
    for person in persons:
        if has_latin(person["full_name"]):
            continue
        by_key.setdefault(name_key(person["full_name"]), []).append(person)
        by_name.setdefault(" ".join((person["full_name"] or "").split()).lower(), []).append(person)

    plan: list[dict] = []
    for person in persons:
        current = (person["full_name"] or "").strip()
        if not has_latin(current):
            continue
        item = mapping.get(current)
        if item is None:
            plan.append({"id": person["id"], "latin": current, "ru_name": "",
                         "confidence": "", "source": "", "note": "",
                         "work_place": None, "old_work_place": person["work_place"],
                         "action": "unknown", "target_id": "", "target_name": "",
                         "same_name_twin": "", "overlap": 0})
            continue

        russian = item["ru_name"]
        twins = [cand for cand in by_key.get(name_key(russian), []) if cand["id"] != person["id"]]
        exact = [cand for cand in by_name.get(" ".join(russian.split()).lower(), [])
                 if cand["id"] != person["id"]]
        overlap = 0
        target = None
        if merge_mode != "off":
            mine = {row[0] for row in conn.execute(
                "SELECT publication_id FROM science_publication_authors WHERE person_id=?",
                (person["id"],))}
            best_overlap, best = 0, None
            for cand in twins:
                theirs = {row[0] for row in conn.execute(
                    "SELECT publication_id FROM science_publication_authors WHERE person_id=?",
                    (cand["id"],))}
                shared = len(mine & theirs)
                if shared > best_overlap:
                    best_overlap, best = shared, cand
            if merge_mode == "exact":
                target = exact[0] if exact else best
                overlap = len(mine & {row[0] for row in conn.execute(
                    "SELECT publication_id FROM science_publication_authors WHERE person_id=?",
                    (target["id"],))}) if target is not None else 0
            elif merge_mode == "overlap":
                target, overlap = best, best_overlap
            else:  # name
                target = twins[0] if twins else None
                overlap = best_overlap if best is not None and best["id"] == target["id"] else 0

        plan.append({
            "id": person["id"], "latin": current, "ru_name": russian,
            "confidence": item["confidence"], "source": item["source"],
            "note": item["note"],
            "work_place": normalize_work_place(person["work_place"]),
            "old_work_place": person["work_place"],
            "action": "merge" if target is not None else "rename",
            "target_id": target["id"] if target else "",
            "target_name": target["full_name"] if target else "",
            "same_name_twin": twins[0]["full_name"] if twins else "",
            "overlap": overlap,
        })
    return plan


def merge_person(conn: sqlite3.Connection, source_id: str, target_id: str) -> None:
    """Перенести все ссылки с латинского профиля на русский и архивировать первый."""
    for table, column in LINK_TABLES:
        exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()
        if not exists:
            continue
        if table == "science_publication_authors":
            # Если русский профиль уже автор этой публикации — латинскую
            # строку удаляем, иначе получим двух «одних и тех же» авторов.
            conn.execute(
                "DELETE FROM science_publication_authors WHERE person_id=? AND publication_id IN"
                " (SELECT publication_id FROM science_publication_authors WHERE person_id=?)",
                (source_id, target_id))
        if table == "science_person_ids":
            conn.execute(
                "DELETE FROM science_person_ids WHERE person_id=? AND (system, value) IN"
                " (SELECT system, value FROM science_person_ids WHERE person_id=?)",
                (source_id, target_id))
        conn.execute(f"UPDATE {table} SET {column}=? WHERE {column}=?", (target_id, source_id))

    conn.execute(
        "UPDATE persons SET archived_at=?, work_place=COALESCE(NULLIF(work_place,''), "
        "(SELECT work_place FROM persons WHERE id=?)) WHERE id=?",
        (now_iso(), target_id, source_id),
    )


def write_report(path: Path, plan: list[dict], applied: bool) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, delimiter=";", lineterminator="\n")
        writer.writerow(["latin_name", "ru_name", "confidence", "source", "note",
                         "work_place", "action", "target_name", "same_name_twin",
                         "publication_overlap", "applied"])
        for item in plan:
            writer.writerow([item["latin"], item["ru_name"], item["confidence"],
                             item["source"], item["note"], item["work_place"] or "",
                             item["action"], item["target_name"], item["same_name_twin"],
                             item["overlap"],
                             "да" if applied and item["action"] in ("merge", "rename") else "нет"])


def apply_changes(conn: sqlite3.Connection, plan: list[dict], actor: str) -> dict[str, int]:
    counts = {"merge": 0, "rename": 0}
    for item in plan:
        if item["action"] not in ("merge", "rename"):
            continue
        before = {"full_name": item["latin"], "work_place": item["old_work_place"]}
        if item["action"] == "merge":
            merge_person(conn, item["id"], item["target_id"])
        else:
            conn.execute(
                "UPDATE persons SET full_name=?, work_place=COALESCE(?, work_place) WHERE id=?",
                (item["ru_name"], item["work_place"], item["id"]),
            )
        conn.execute(
            "INSERT INTO audit_events (id, happened_at, user_id, user_login, group_name,"
            " object_type, object_id, action, old_value, new_value, basis, outcome, ip_address)"
            " VALUES (?, ?, NULL, ?, 'admin', 'person', ?, 'Изменение справочников',"
            " ?, ?, ?, 'ok', NULL)",
            (str(uuid.uuid4()), now_iso(), actor, item["id"],
             json.dumps(before, ensure_ascii=False),
             json.dumps({"full_name": item["ru_name"], "work_place": item["work_place"],
                         "action": item["action"], "merged_into": item["target_name"] or None,
                         "publication_overlap": item["overlap"],
                         "source": item["source"], "confidence": item["confidence"]},
                        ensure_ascii=False),
             "Русификация ФИО персон: справочник backend/reference/persons_ru_names.csv"),
        )
        counts[item["action"]] += 1
    return counts


def load_additions(path: Path) -> list[dict]:
    """Люди, которых нужно завести вручную (нет ни в eLIBRARY, ни на сайте вуза)."""
    if not path.exists():
        return []
    with path.open(encoding="utf-8", newline="") as handle:
        return [row for row in csv.DictReader(handle, delimiter=";")
                if (row.get("full_name") or "").strip()]


def add_missing_persons(conn: sqlite3.Connection, additions: list[dict], actor: str) -> int:
    active = {(row["full_name"] or "").strip().lower()
              for row in conn.execute("SELECT full_name FROM persons WHERE archived_at IS NULL")}
    keys = {name_key(row["full_name"]) for row in conn.execute(
        "SELECT full_name FROM persons WHERE archived_at IS NULL")}
    added = 0
    for item in additions:
        full_name = item["full_name"].strip()
        if full_name.lower() in active or name_key(full_name) in keys:
            continue
        person_id = str(uuid.uuid4())
        conn.execute(
            "INSERT INTO persons (id, full_name, work_place, position, category,"
            " created_at, created_by) VALUES (?,?,?,?,?,?,?)",
            (person_id, full_name, item.get("work_place") or None,
             item.get("position") or None, item.get("category") or "staff",
             now_iso(), actor),
        )
        conn.execute(
            "INSERT INTO audit_events (id, happened_at, user_id, user_login, group_name,"
            " object_type, object_id, action, old_value, new_value, basis, outcome, ip_address)"
            " VALUES (?, ?, NULL, ?, 'admin', 'person', ?, 'Изменение справочников',"
            " NULL, ?, ?, 'ok', NULL)",
            (str(uuid.uuid4()), now_iso(), actor, person_id,
             json.dumps({"full_name": full_name, "work_place": item.get("work_place"),
                         "added_by": actor}, ensure_ascii=False),
             item.get("note") or "Добавление персоны вручную"),
        )
        added += 1
    return added


def backup_database(db_path: Path, backup_dir: Path) -> Path:
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    target = backup_dir / f"persons-ru-{stamp}.db"
    source = sqlite3.connect(str(db_path))
    try:
        destination = sqlite3.connect(str(target))
        try:
            source.backup(destination)
        finally:
            destination.close()
    finally:
        source.close()
    return target


def main() -> int:
    parser = argparse.ArgumentParser(description="Русификация ФИО персон")
    parser.add_argument("--db", required=True, help="путь к базе (registry.db)")
    parser.add_argument("--map", default=str(DEFAULT_MAP), help="справочник латиница→русский")
    parser.add_argument("--apply", action="store_true", help="применить изменения")
    parser.add_argument("--merge-mode", choices=("exact", "overlap", "name", "off"), default="exact",
                        help="слияние дублей: exact — точное ФИО или общие публикации (по умолчанию),"
                             " overlap — только общие публикации, name — все однофамильцы, off — не сливать")
    parser.add_argument("--actor", default="admin", help="логин для журнала аудита")
    parser.add_argument("--backup-dir", default="", help="куда сделать копию базы перед записью")
    parser.add_argument("--report", default="", help="куда сохранить отчёт CSV")
    parser.add_argument("--additions", default=str(DEFAULT_ADDITIONS),
                        help="CSV с персонами для ручного добавления")
    parser.add_argument("--skip-additions", action="store_true",
                        help="не добавлять персон из CSV")
    args = parser.parse_args()

    db_path = Path(args.db).expanduser().resolve()
    if not db_path.exists():
        print(f"база не найдена: {db_path}")
        return 2

    mapping = load_map(Path(args.map))
    conn = sqlite3.connect(str(db_path), timeout=30)
    conn.row_factory = sqlite3.Row
    try:
        plan = plan_changes(conn, mapping, merge_mode=args.merge_mode)
        counts: dict[str, int] = {}
        for item in plan:
            counts[item["action"]] = counts.get(item["action"], 0) + 1

        print(f"персон с латиницей: {len(plan)}")
        for action, count in sorted(counts.items()):
            print(f"  {action}: {count}")
        merged_with_overlap = sum(1 for i in plan if i["action"] == "merge" and i["overlap"])
        print(f"  дублей с общими публикациями: {merged_with_overlap}")
        print(f"  однофамильцев без общих публикаций: {sum(1 for i in plan if i['same_name_twin'] and i['action'] != 'merge')}")
        print(f"  требуют сверки (confidence=low): {sum(1 for i in plan if i['confidence'] == 'low')}")
        if not args.skip_additions:
            print(f"  добавить вручную: {len(load_additions(Path(args.additions)))}")

        if not args.apply:
            for item in plan[:5]:
                tail = f" → {item['target_name']}" if item["action"] == "merge" else ""
                print(f"  пример: {item['latin']} → {item['ru_name'] or '—'}{tail}")
            print("режим проверки: изменения не записаны (нужен --apply)")
            if args.report:
                write_report(Path(args.report), plan, applied=False)
                print(f"отчёт: {args.report}")
            return 0

        if args.backup_dir:
            backup = backup_database(db_path, Path(args.backup_dir))
            print(f"копия базы: {backup}")

        with conn:
            applied = apply_changes(conn, plan, args.actor)
            added = 0 if args.skip_additions else add_missing_persons(
                conn, load_additions(Path(args.additions)), args.actor)
        print(f"слито дублей: {applied['merge']}, переименовано: {applied['rename']}, добавлено: {added}")
        if args.report:
            write_report(Path(args.report), plan, applied=True)
            print(f"отчёт: {args.report}")

        leftover = conn.execute(
            "SELECT COUNT(*) FROM persons WHERE archived_at IS NULL"
            " AND (full_name GLOB '*[A-Za-z]*')"
        ).fetchone()[0]
        print(f"осталось с латиницей: {leftover}")
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
