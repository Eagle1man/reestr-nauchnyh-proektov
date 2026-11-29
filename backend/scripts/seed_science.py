# -*- coding: utf-8 -*-
"""Заполнить раздел «Научная деятельность» набором для тестирования.

ИСТОЧНИК. Демонстрационный снимок раздела (science.json) и выгрузка
eLIBRARY/Scopus (elibrary.json), которые уже лежат во фронтенде. Скрипт
переносит их в боевые таблицы science_*: после этого страницы раздела
работают через API и базу, а не через демо-заглушку.

ПРИНЦИПЫ.
  * Идемпотентность: повторный запуск не плодит записи и НЕ затирает
    решения эксперта (они лежат в science_topic_decisions и проверяются
    перед вставкой).
  * Лица не склеиваются по фамилии: демо-участники сопоставляются с уже
    заведёнными людьми по полному имени, авторы выгрузки заводятся
    отдельно с пометкой elibrary-import. Без AuthorID склейка была бы
    догадкой (D-02).
  * Идентификаторы из демо-набора помечаются source='demo' и статусом
    unverified: это не подтверждённые AuthorID/ORCID, а демонстрация.

ЗАПУСК:
    python backend/scripts/seed_science.py \
        --science-json frontend/src/demo/science.json \
        --elibrary-json frontend/src/demo/elibrary.json \
        --fixtures-json frontend/src/demo/fixtures.json
    python backend/scripts/seed_science.py ... --dry-run
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from app.db import get_conn, run_migrations  # noqa: E402
from app.utils import new_id, now_iso  # noqa: E402

ELIBRARY_UNIT = "Южный университет (ИУБиП)"
EXPORTED_AT = "T00:00:00+03:00"


def load(path: str) -> dict:
    return json.load(io.open(path, encoding="utf-8"))


def insert_ignore(conn, table: str, data: dict) -> bool:
    """Вставить строку, если её ещё нет. Возвращает True, если вставили."""
    columns = list(data)
    sql = "INSERT OR IGNORE INTO {} ({}) VALUES ({})".format(
        table, ", ".join(columns), ", ".join("?" for _ in columns))
    cursor = conn.execute(sql, tuple(data[column] for column in columns))
    return cursor.rowcount > 0


def json_text(value) -> str:
    return json.dumps(value, ensure_ascii=False)


def checksum(title: str, abstract: str | None) -> str:
    return hashlib.sha256(((title or "") + (abstract or "")).encode("utf-8")).hexdigest()


def seed(science: dict, elibrary: dict, fixtures: dict) -> dict:
    conn = get_conn()
    applied = run_migrations()

    stats = {
        "migrations": applied,
        "persons_new": 0,
        "venues_new": 0,
        "publications_new": 0,
        "authors_new": 0,
        "decisions_new": 0,
        "exclusions_new": 0,
        "periods_new": 0,
        "ids_new": 0,
    }

    # --- люди из демонстрационного снимка -------------------------------
    demo_people = {
        item["id"]: item
        for item in fixtures.get("persons", {}).get("body", {}).get("items", [])
    }
    existing = {
        row["full_name"]: row["id"]
        for row in conn.execute("SELECT id, full_name FROM persons ORDER BY created_at")
    }
    demo_map: dict[str, str] = {}

    needed_ids = {item["person_id"] for item in science.get("participants", [])}
    for publication in science.get("publications", []):
        needed_ids.update(author["person_id"] for author in publication.get("authors", []))

    for demo_id in sorted(needed_ids):
        person = demo_people.get(demo_id)
        if person is None:
            demo_map[demo_id] = demo_id
            continue
        existing_id = existing.get(person["full_name"])
        if existing_id:
            demo_map[demo_id] = existing_id
            continue
        if conn.execute("SELECT 1 FROM persons WHERE id = ?", (demo_id,)).fetchone():
            demo_map[demo_id] = demo_id
            existing[person["full_name"]] = demo_id
            continue
        insert_ignore(conn, "persons", {
            "id": demo_id,
            "full_name": person["full_name"],
            "work_place": person.get("work_place"),
            "position": person.get("position"),
            "service_contact": person.get("service_contact"),
            "category": person.get("category") or "staff",
            "created_at": now_iso(),
            "created_by": "seed_science",
        })
        demo_map[demo_id] = demo_id
        existing[person["full_name"]] = demo_id
        stats["persons_new"] += 1

    # --- авторы выгрузки: отдельные лица, без склейки по фамилии --------
    imported = {
        row["full_name"]: row["id"]
        for row in conn.execute(
            "SELECT id, full_name FROM persons WHERE external_id = 'elibrary-import'"
        )
    }
    elibrary_ids: dict[str, str] = {}
    author_counter = 0
    works = [("elibrary", item) for item in elibrary.get("publications", [])]
    works += [("scopus", item) for item in elibrary.get("scopus", {}).get("publications", [])]
    for _kind, work in works:
        for author in work.get("authors", []):
            name = author["full_name"]
            if name in elibrary_ids:
                continue
            if name in imported:
                elibrary_ids[name] = imported[name]
                continue
            while True:
                author_counter += 1
                candidate = "el-a{}".format(author_counter)
                if not conn.execute("SELECT 1 FROM persons WHERE id = ?",
                                    (candidate,)).fetchone():
                    break
            insert_ignore(conn, "persons", {
                "id": candidate,
                "full_name": name,
                "work_place": ELIBRARY_UNIT,
                "category": "staff",
                "external_id": "elibrary-import",
                "created_at": now_iso(),
                "created_by": "seed_science",
            })
            imported[name] = candidate
            elibrary_ids[name] = candidate
            stats["persons_new"] += 1

    # --- интервалы и идентификаторы демо-участников ---------------------
    for participant in science.get("participants", []):
        person_id = demo_map.get(participant["person_id"], participant["person_id"])
        for period in participant.get("periods", []):
            exists = conn.execute(
                "SELECT 1 FROM science_person_periods WHERE person_id = ? "
                "AND valid_from = ? AND category = ? AND COALESCE(unit, '') = ?",
                (person_id, period["from"], period["category"], period.get("unit") or ""),
            ).fetchone()
            if exists:
                continue
            insert_ignore(conn, "science_person_periods", {
                "id": new_id(),
                "person_id": person_id,
                "category": period["category"],
                "unit": period.get("unit"),
                "valid_from": period["from"],
                "valid_to": period.get("to"),
                "source": "demo",
                "created_at": now_iso(),
            })
            stats["periods_new"] += 1
        for external in participant.get("external_ids", []):
            inserted = insert_ignore(conn, "science_person_ids", {
                "id": new_id(),
                "person_id": person_id,
                "system": external["system"],
                "value": external["value"],
                "status": "unverified",
                "source": "demo",
                "created_at": now_iso(),
            })
            if inserted:
                stats["ids_new"] += 1

    # --- интервалы авторов выгрузки -------------------------------------
    for name, person_id in elibrary_ids.items():
        exists = conn.execute(
            "SELECT 1 FROM science_person_periods WHERE person_id = ? "
            "AND source = 'выгрузка eLIBRARY'", (person_id,),
        ).fetchone()
        if exists:
            continue
        insert_ignore(conn, "science_person_periods", {
            "id": new_id(),
            "person_id": person_id,
            "category": "staff",
            "unit": ELIBRARY_UNIT,
            "valid_from": elibrary.get("exported_at"),
            "valid_to": None,
            "source": "выгрузка eLIBRARY",
            "created_at": now_iso(),
        })
        stats["periods_new"] += 1

    # --- издания ---------------------------------------------------------
    for venue in science.get("venues", []):
        inserted = insert_ignore(conn, "science_venues", {
            "id": venue["id"],
            "title": venue["title"],
            "publisher": venue.get("publisher"),
            "venue_type": venue.get("type") or "journal",
            "issn": venue.get("issn"),
            "eissn": venue.get("eissn"),
            "subjects": json_text(venue.get("subjects", [])),
            "created_at": now_iso(),
        })
        if inserted:
            stats["venues_new"] += 1
        for is_current, key in ((1, "statuses"), (0, "status_history")):
            for status in venue.get(key, []):
                insert_ignore(conn, "science_venue_statuses", {
                    "id": new_id(),
                    "venue_id": venue["id"],
                    "list_code": status["list"],
                    "valid_year": status.get("year"),
                    "level": status.get("level"),
                    "source": status.get("source") or "демо-данные",
                    "received_at": status.get("received_at") or now_iso(),
                    "availability": status.get("availability") or "confirmed",
                    "is_current": is_current,
                })

    for venue in elibrary.get("venues", []):
        inserted = insert_ignore(conn, "science_venues", {
            "id": venue["id"],
            "title": venue["title"],
            "publisher": venue.get("publisher"),
            "venue_type": venue.get("type") or "journal",
            "subjects": "[]",
            "created_at": now_iso(),
        })
        if inserted:
            stats["venues_new"] += 1

    # --- паспорт темы -----------------------------------------------------
    topic = science["topic"]
    insert_ignore(conn, "science_topic_passports", {
        "id": topic["id"],
        "title": topic["title"],
        "version": topic["version"],
        "status": topic["status"],
        "approved_at": topic.get("approved_at"),
        "directions": json_text(topic.get("directions", [])),
        "categories": json_text(topic.get("categories", [])),
        "examples": json_text(topic.get("examples", [])),
    })

    # --- публикации -------------------------------------------------------
    publications: list[tuple[dict, str, list[dict]]] = []
    for publication in science.get("publications", []):
        publications.append((publication, "demo", publication.get("authors", [])))
    for publication in elibrary.get("publications", []):
        publications.append((publication, "elibrary", publication.get("authors", [])))
    for publication in elibrary.get("scopus", {}).get("publications", []):
        publications.append((publication, "scopus", publication.get("authors", [])))

    for publication, kind, authors in publications:
        if kind == "demo":
            source_system = publication["source_system"]
            imported_at = publication["imported_at"]
            stage = publication["stage"]
            date_precision = publication["date_precision"]
            stage_dates = publication.get("stage_dates") or {}
            abstract_ru = publication.get("abstract_ru")
            keywords = publication.get("keywords_ru", [])
            university_owned = 1 if publication.get("university_owned") else 0
            ownership_basis = publication.get("ownership_basis")
            citations = None
            scopus_eid = None
            volume = None
            pages = None
            open_access = None
            url = None
            registration = publication.get("registration")
            notes = []
        elif kind == "elibrary":
            source_system = elibrary["source_system"]
            imported_at = elibrary["exported_at"] + EXPORTED_AT
            stage = "published"
            date_precision = "year"
            stage_dates = {}
            abstract_ru = None
            keywords = []
            university_owned = 1
            ownership_basis = "выгрузка eLIBRARY по запросу организации"
            citations = publication.get("citations_elibrary")
            scopus_eid = None
            volume = None
            pages = publication.get("pages")
            open_access = 1 if publication.get("open_access") else 0
            url = None
            registration = None
            notes = []
            if publication.get("_page_range_variants"):
                notes.append(
                    "В выгрузке у этой работы разные диапазоны страниц: {}. "
                    "Оставлен первый вариант (D-02).".format(
                        ", ".join(publication["_page_range_variants"])))
            if publication.get("_authors_missing"):
                notes.append(publication["_authors_missing"])
        else:
            source_system = elibrary["scopus"]["source_system"]
            imported_at = elibrary["scopus"]["exported_at"] + EXPORTED_AT
            stage = "published"
            date_precision = "year"
            stage_dates = {}
            abstract_ru = None
            keywords = []
            university_owned = 1
            ownership_basis = ("поиск по автору в Scopus; принадлежность "
                               "организации не подтверждена")
            citations = None
            scopus_eid = publication.get("scopus_eid")
            volume = publication.get("volume")
            pages = publication.get("pages")
            open_access = None
            url = publication.get("url")
            registration = None
            notes = []
            if publication.get("_authors_missing"):
                notes.append(publication["_authors_missing"])

        inserted = insert_ignore(conn, "science_publications", {
            "id": publication["id"],
            "title_ru": publication["title_ru"],
            "title_en": publication.get("title_en"),
            "pub_type": publication["type"],
            "year": publication["year"],
            "date_precision": date_precision,
            "stage": stage,
            "stage_submitted_at": stage_dates.get("submitted"),
            "stage_accepted_at": stage_dates.get("accepted"),
            "stage_published_at": stage_dates.get("published"),
            "doi": publication.get("doi"),
            "edn": publication.get("edn"),
            "source_record_id": publication.get("source_record_id") or publication["id"],
            "source_system": source_system,
            "imported_at": imported_at,
            "venue_id": publication.get("venue_id"),
            "university_owned": university_owned,
            "ownership_basis": ownership_basis,
            "abstract_ru": abstract_ru,
            "keywords_ru": json_text(keywords),
            "source_kind": kind,
            "registration": registration,
            "citations_elibrary": citations,
            "scopus_eid": scopus_eid,
            "volume": volume,
            "pages": pages,
            "open_access": open_access,
            "url": url,
            "needs_author": 1 if not authors else 0,
            "source_notes": json_text(notes) if notes else None,
            "created_at": imported_at,
        })
        if inserted:
            stats["publications_new"] += 1

        for order, author in enumerate(authors, start=1):
            if kind == "demo":
                person_id = demo_map.get(author["person_id"], author["person_id"])
                raw_name = demo_people.get(author["person_id"], {}).get("full_name")
                affiliation = author.get("affiliation")
                confirmation = author.get("confirmation", "source")
                confirmed_at = author.get("confirmed_at")
            else:
                raw_name = author["full_name"]
                person_id = elibrary_ids.get(raw_name)
                affiliation = ELIBRARY_UNIT
                confirmation = "source"
                confirmed_at = elibrary.get("exported_at")
            inserted = insert_ignore(conn, "science_publication_authors", {
                "id": new_id(),
                "publication_id": publication["id"],
                "person_id": person_id,
                "raw_name": raw_name,
                "author_order": order,
                "affiliation": affiliation,
                "confirmation": confirmation,
                "confirmed_at": confirmed_at,
            })
            if inserted:
                stats["authors_new"] += 1

    # --- тематические решения -------------------------------------------
    for publication, kind, _authors in publications:
        if conn.execute("SELECT 1 FROM science_topic_decisions WHERE publication_id = ?",
                        (publication["id"],)).fetchone():
            continue
        if kind == "demo":
            source_topic = publication["topic"]
            fragments = source_topic.get("fragments", [])
            machine = {
                "category": source_topic["category"],
                "directions": source_topic.get("directions", []),
                "explanation": source_topic.get("explanation", ""),
                "criteria_version": source_topic.get("criteria_version", 1),
                "model_version": source_topic.get("model_version"),
                "analyzed_at": source_topic.get("analyzed_at"),
            }
            state = source_topic.get("state", "pending")
            category = source_topic["category"]
            directions = source_topic.get("directions", [])
            explanation = source_topic.get("explanation", "")
            model_version = source_topic.get("model_version")
            analyzed_at = source_topic.get("analyzed_at")
            decided_at = source_topic.get("expert_at")
        else:
            fragments = []
            category = "INSUFFICIENT"
            directions = []
            explanation = ("В выгрузке нет аннотации и ключевых слов: тематическая "
                           "оценка не выполнялась до их получения (T-02).")
            model_version = None
            analyzed_at = None
            decided_at = None
            state = "pending"
            machine = {
                "category": category, "directions": directions,
                "explanation": explanation, "criteria_version": topic["version"],
                "model_version": None, "analyzed_at": None,
            }
        inserted = insert_ignore(conn, "science_topic_decisions", {
            "id": new_id(),
            "publication_id": publication["id"],
            "text_checksum": checksum(publication["title_ru"], publication.get("abstract_ru")),
            "text_version": 1,
            "passport_version": topic["version"],
            "category_code": category,
            "direction_codes": json_text(directions),
            "explanation": explanation,
            "fragments": json_text(fragments),
            "state": state,
            "kind": "machine",
            "model_version": model_version,
            "analyzed_at": analyzed_at,
            "decided_by": "seed" if decided_at else None,
            "decided_at": decided_at,
            "machine_json": json_text(machine),
        })
        if inserted:
            stats["decisions_new"] += 1

    # --- отсечённые повторы ---------------------------------------------
    for index, item in enumerate(elibrary.get("excluded_duplicates", []), start=1):
        inserted = insert_ignore(conn, "science_import_exclusions", {
            "id": "EX-{:03d}".format(index),
            "source_system": elibrary["source_system"],
            "reason": item["reason"],
            "source_title": item["source_title"],
            "kept_as": item["kept_as"],
            "created_at": now_iso(),
        })
        if inserted:
            stats["exclusions_new"] += 1

    conn.execute(
        "INSERT INTO science_import_runs (id, source, started_at, finished_at, "
        "status, received, saved, failed, note) VALUES (?,?,?,?,?,?,?,?,?)",
        (new_id(), "seed_science", now_iso(), now_iso(), "ok",
         len(publications), stats["publications_new"], 0,
         "демонстрационный набор + выгрузка eLIBRARY/Scopus"),
    )
    conn.commit()
    return stats


def main() -> int:
    parser = argparse.ArgumentParser(description="Заполнить раздел науки для тестов")
    parser.add_argument("--science-json", required=True)
    parser.add_argument("--elibrary-json", required=True)
    parser.add_argument("--fixtures-json", required=True)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    science = load(args.science_json)
    elibrary = load(args.elibrary_json)
    fixtures = load(args.fixtures_json)

    if args.dry_run:
        print("демо-публикаций:", len(science.get("publications", [])))
        print("выгрузка eLIBRARY:", len(elibrary.get("publications", [])))
        print("Scopus:", len(elibrary.get("scopus", {}).get("publications", [])))
        print("изданий:", len(science.get("venues", [])) + len(elibrary.get("venues", [])))
        print("участников демо:", len(science.get("participants", [])))
        print("исключённых повторов:", len(elibrary.get("excluded_duplicates", [])))
        return 0

    stats = seed(science, elibrary, fixtures)
    print("применённые миграции:", ", ".join(stats["migrations"]) or "нет новых")
    for key in ("persons_new", "venues_new", "publications_new", "authors_new",
                "decisions_new", "exclusions_new", "periods_new", "ids_new"):
        print("{}: {}".format(key, stats[key]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
