# -*- coding: utf-8 -*-
"""Импорт XML-экспорта SIO/eLIBRARY в раздел «Научная деятельность».

Источник: «Экспорт списка публикаций организации» из SIO (OrgID 3516).
Формат: <items><item id="ItemID">…<titles>…<abstracts>…<keywords>…

Импортёр:
  * создаёт/обновляет публикации, издания и авторов;
  * сохраняет русские и английские аннотации/ключевые слова;
  * связывает авторов по AuthorID и ФИО, создаёт профили только авторов
    организации (аффилиация OrgID 3516 или присутствие в списке 013);
  * не удаляет существующие записи и не меняет экспертные решения;
  * ведёт журнал запуска и список исключений.

Запуск:
    python backend/scripts/elibrary_xml_import.py --file <export.xml> --dry-run
    python backend/scripts/elibrary_xml_import.py --file <export.xml> --limit 20
    python backend/scripts/elibrary_xml_import.py --file <export.xml>
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import sys
import uuid
import xml.etree.ElementTree as ET
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from app.config import settings  # noqa: E402
from app.names_ru import localize_name, normalize_work_place  # noqa: E402

DEFAULT_ORG = "3516"
ORG_MARKERS = ("южный университет", "иубип", "iubip")

TYPE_MAP = {
    "статья в журнале": "article",
    "научная статья": "article",
    "обзорная статья": "article",
    "статья в сборнике трудов конференции": "conference_article",
    "материалы конференции": "conference_article",
    "тезисы доклада на конференции": "conference_article",
    "статья в сборнике статей": "collection_article",
    "статья в сборнике или глава в книге": "chapter",
    "глава в книге": "chapter",
    "книга или сборник статей": "book",
    "монография": "monograph",
    "коллективная монография": "monograph",
    "учебное пособие": "textbook",
    "разное": "other",
}


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def clean(value: str | None) -> str:
    return re.sub(r"\s+", " ", (value or "").replace("\ufeff", "")).strip()


def norm(value: str | None) -> str:
    return re.sub(r"[^a-zа-яё0-9]+", " ", (value or "").lower()).strip()


def stable_id(prefix: str, value: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, prefix + ":" + value))


def node_text(node: ET.Element | None, path: str) -> str:
    if node is None:
        return ""
    return clean(node.findtext(path))


def title_pair(item: ET.Element) -> tuple[str, str]:
    ru = en = ""
    for node in item.findall("titles/title"):
        lang = (node.get("lang") or "").upper()
        text = clean(node.text)
        if lang in ("RU", "RUS") and text:
            ru = text
        elif lang in ("EN", "ENG") and text:
            en = text
    return ru, en


def abstract_pair(item: ET.Element) -> tuple[str, str]:
    ru = en = ""
    for node in item.findall("abstracts/abstract"):
        lang = (node.get("lang") or "").upper()
        text = clean(node.text)
        if lang in ("RU", "RUS") and text:
            ru = text
        elif lang in ("EN", "ENG") and text:
            en = text
    return ru, en


def keyword_pair(item: ET.Element) -> tuple[list[str], list[str]]:
    ru: list[str] = []
    en: list[str] = []
    for node in item.findall("keywords/keyword"):
        lang = (node.get("lang") or "").upper()
        text = clean(node.text)
        if not text:
            continue
        if lang in ("RU", "RUS"):
            ru.append(text)
        elif lang in ("EN", "ENG"):
            en.append(text)
    return list(dict.fromkeys(ru)), list(dict.fromkeys(en))


def publication_year(item: ET.Element) -> int | None:
    for path in ("source/issue/year", "source/yearpubl", "yearpubl"):
        value = node_text(item, path)
        if value.isdigit() and 1000 <= int(value) <= 2100:
            return int(value)
    indexed = node_text(item, "dateindexed")
    match = re.search(r"(\d{4})$", indexed)
    if match and 1000 <= int(match.group(1)) <= 2100:
        return int(match.group(1))
    return None


def publication_type(item: ET.Element) -> str:
    value = norm(node_text(item, "type") or node_text(item, "genre"))
    return TYPE_MAP.get(value, "other")


def venue_data(item: ET.Element) -> dict | None:
    journal = item.find("source/journal")
    source = item.find("source")
    if journal is not None:
        title = node_text(journal, "title")
        return {
            "title": title,
            "type": "journal",
            "issn": node_text(journal, "issn"),
            "eissn": node_text(journal, "eissn"),
            "isbn": "",
            "publisher": node_text(journal, "publisher"),
        } if title else None
    if source is not None:
        title = node_text(source, "titles/title") or node_text(source, "confname")
        if not title:
            return None
        return {
            "title": title,
            "type": "conference" if node_text(source, "confname") else "book",
            "issn": node_text(source, "issn"),
            "eissn": node_text(source, "eissn"),
            "isbn": node_text(source, "isbn"),
            "publisher": node_text(source, "publisher"),
        }
    return None


def author_data(author: ET.Element, order: int, org_id: str,
                org_author_ids: set[str]) -> dict:
    last = node_text(author, "lastname")
    initials = node_text(author, "initials")
    full_name = clean(f"{last} {initials}")
    author_id = node_text(author, "authorid")
    affiliations = []
    is_org = author_id in org_author_ids
    for affiliation in author.findall("affiliations/affiliation"):
        org_name = node_text(affiliation, "orgname")
        org_value = node_text(affiliation, "orgid")
        affiliations.append(org_name)
        if org_value == org_id or any(marker in norm(org_name) for marker in ORG_MARKERS):
            is_org = True
    about = node_text(author, "aboutauthor")
    category = "aspirant" if "аспирант" in about.lower() else (
        "student" if "студент" in about.lower() else "staff")
    return {
        "order": order,
        "last": last,
        "initials": initials,
        "full_name": full_name or f"Автор {order}",
        "author_id": author_id,
        "is_org": is_org,
        "affiliation": "; ".join(dict.fromkeys(a for a in affiliations if a)),
        "about": about,
        "category": category,
    }


def find_person(conn: sqlite3.Connection, author: dict) -> str | None:
    if author["author_id"]:
        row = conn.execute(
            "SELECT person_id FROM science_person_ids "
            "WHERE system IN ('AuthorID (eLIBRARY)','AuthorID') AND value=?",
            (author["author_id"],),
        ).fetchone()
        if row:
            return row["person_id"]
    full = norm(author["full_name"])
    row = conn.execute(
        "SELECT id FROM persons WHERE archived_at IS NULL AND lower(full_name)=?",
        (author["full_name"].lower(),),
    ).fetchone()
    if row:
        return row["id"]
    alias = localize_name(author["full_name"])
    if alias:
        row = conn.execute(
            "SELECT id FROM persons WHERE archived_at IS NULL AND lower(full_name)=?",
            (alias.lower(),),
        ).fetchone()
        if row:
            return row["id"]
    last = norm(author["last"])
    if not last:
        return None
    candidates = conn.execute(
        "SELECT id, full_name FROM persons WHERE archived_at IS NULL AND lower(full_name) LIKE ?",
        (last + "%",),
    ).fetchall()
    first = author["initials"].split()[0] if author["initials"] else ""
    if len(first) <= 2:
        first_key = first[:1].lower()
        matches = [r for r in candidates if len(norm(r["full_name"]).split()) > 1
                   and norm(r["full_name"]).split()[1].startswith(first_key)]
    else:
        first_key = norm(first)
        matches = [r for r in candidates if len(norm(r["full_name"]).split()) > 1
                   and norm(r["full_name"]).split()[1] == first_key]
    return matches[0]["id"] if len(matches) == 1 else None


def upsert_venue(conn: sqlite3.Connection, data: dict | None) -> str | None:
    if not data:
        return None
    key = norm(data["title"]) + "|" + (data["issn"] or data["isbn"] or "")
    venue_id = stable_id("venue", key)
    conn.execute(
        "INSERT INTO science_venues"
        " (id, title, publisher, venue_type, issn, eissn, isbn, created_at)"
        " VALUES (?,?,?,?,?,?,?,?)"
        " ON CONFLICT(id) DO UPDATE SET title=excluded.title, publisher=excluded.publisher,"
        " venue_type=excluded.venue_type, issn=excluded.issn, eissn=excluded.eissn,"
        " isbn=excluded.isbn",
        (venue_id, data["title"], data["publisher"] or None, data["type"],
         data["issn"] or None, data["eissn"] or None, data["isbn"] or None, now()),
    )
    return venue_id


def ensure_person(conn: sqlite3.Connection, author: dict) -> str | None:
    if not author["is_org"]:
        return None
    person_id = find_person(conn, author)
    if person_id is None:
        key = author["author_id"] or norm(author["full_name"])
        person_id = stable_id("person", "elibrary:" + key)
        full_name = localize_name(author["full_name"]) or author["full_name"]
        work_place = normalize_work_place(author["affiliation"]) or author["affiliation"] or None
        conn.execute(
            "INSERT OR IGNORE INTO persons"
            " (id, full_name, work_place, position, category, created_at, created_by)"
            " VALUES (?,?,?,?,?,?,?)",
            (person_id, full_name, work_place,
             author["about"] or None, author["category"], now(), "elibrary_sio"),
        )
    else:
        conn.execute(
            "UPDATE persons SET work_place=COALESCE(work_place,?),"
            " position=COALESCE(position,?), category=COALESCE(category,?) WHERE id=?",
            (author["affiliation"] or None, author["about"] or None,
             author["category"], person_id),
        )
    if author["author_id"]:
        conn.execute(
            "INSERT OR IGNORE INTO science_person_ids"
            " (id, person_id, system, value, status, source, verified_at, created_at)"
            " VALUES (?,?,?,?,?,?,?,?)",
            (stable_id("person-id", author["author_id"]), person_id,
             "AuthorID (eLIBRARY)", author["author_id"], "confirmed",
             "elibrary_api", now(), now()),
        )
    return person_id


def upsert_publication(conn: sqlite3.Connection, item: ET.Element,
                       org_id: str, org_author_ids: set[str]) -> tuple[str, dict]:
    item_id = item.get("id") or ""
    if not item_id.isdigit():
        raise ValueError("нет ItemID")
    title_ru, title_en = title_pair(item)
    has_ru_title = bool(title_ru)
    abstract_ru, abstract_en = abstract_pair(item)
    keywords_ru, keywords_en = keyword_pair(item)
    year = publication_year(item)
    if year is None:
        raise ValueError("не определён год публикации")
    if not title_ru:
        title_ru = title_en or node_text(item, "citation") or f"Публикация eLIBRARY {item_id}"
    venue = upsert_venue(conn, venue_data(item))
    authors = [author_data(author, index, org_id, org_author_ids)
               for index, author in enumerate(item.findall("authors/author"), 1)]
    university_owned = any(author["is_org"] for author in authors)
    notes = ["XML-экспорт SIO организации " + org_id]
    if not has_ru_title:
        notes.append("нет русского заголовка; использован английский или библиографическое описание")
    if not abstract_ru and abstract_en:
        notes.append("аннотация только на английском")
    if not keywords_ru and keywords_en:
        notes.append("ключевые слова только на английском")
    if not authors:
        notes.append("авторы не указаны")

    existing = conn.execute(
        "SELECT id FROM science_publications WHERE source_system='elibrary_sio' AND source_record_id=?",
        (item_id,),
    ).fetchone()
    publication_id = existing["id"] if existing else stable_id("sio", item_id)
    cited = node_text(item, "cited")
    citations = int(cited) if cited.isdigit() else None
    volume = node_text(item, "source/volumenumber") or node_text(item, "source/issue/number")
    doi = node_text(item, "doi") or node_text(item, "source/doi")
    conn.execute(
        "INSERT INTO science_publications"
        " (id, title_ru, title_en, pub_type, year, date_precision, stage, stage_published_at,"
        " doi, edn, source_record_id, source_system, imported_at, venue_id, university_owned,"
        " ownership_basis, abstract_ru, abstract_en, keywords_ru, keywords_en, source_kind,"
        " citations_elibrary, volume, pages, url, needs_author, source_notes, created_at)"
        " VALUES (?,?,?,?,?,'year','published',?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)"
        " ON CONFLICT(id) DO UPDATE SET title_ru=excluded.title_ru, title_en=excluded.title_en,"
        " pub_type=excluded.pub_type, year=excluded.year, stage_published_at=excluded.stage_published_at,"
        " doi=excluded.doi, edn=excluded.edn, imported_at=excluded.imported_at, venue_id=excluded.venue_id,"
        " university_owned=excluded.university_owned, ownership_basis=excluded.ownership_basis,"
        " abstract_ru=excluded.abstract_ru, abstract_en=excluded.abstract_en,"
        " keywords_ru=excluded.keywords_ru, keywords_en=excluded.keywords_en,"
        " source_kind=excluded.source_kind, citations_elibrary=excluded.citations_elibrary,"
        " volume=excluded.volume, pages=excluded.pages, url=excluded.url,"
        " needs_author=excluded.needs_author, source_notes=excluded.source_notes",
        (publication_id, title_ru, title_en or None, publication_type(item), year,
         f"{year}-01-01", doi or None, node_text(item, "edn") or None, item_id,
         "elibrary_sio", now(), venue, int(university_owned),
         "публикация автора организации в выгрузке SIO" if university_owned else None,
         abstract_ru or None, abstract_en or None,
         json.dumps(keywords_ru, ensure_ascii=False) if keywords_ru else None,
         json.dumps(keywords_en, ensure_ascii=False) if keywords_en else None,
         "elibrary", citations, volume or None, node_text(item, "pages") or None,
         node_text(item, "linkurl") or None, int(not authors), json.dumps(notes, ensure_ascii=False), now()),
    )
    conn.execute("DELETE FROM science_publication_authors WHERE publication_id=?", (publication_id,))
    for author in authors:
        person_id = ensure_person(conn, author)
        conn.execute(
            "INSERT INTO science_publication_authors"
            " (id, publication_id, person_id, raw_name, author_order, affiliation, confirmation, confirmed_at)"
            " VALUES (?,?,?,?,?,?,?,?)",
            (stable_id("pub-author", publication_id + ":" + str(author["order"])),
             publication_id, person_id, author["full_name"], author["order"],
             author["affiliation"] or None, "source", now()),
        )
    return publication_id, {
        "authors": len(authors), "org_authors": sum(1 for a in authors if a["is_org"]),
        "abstract_ru": bool(abstract_ru), "abstract_en": bool(abstract_en),
        "keywords_ru": len(keywords_ru), "keywords_en": len(keywords_en),
        "year": year, "venue": bool(venue),
    }


def record_exclusion(conn: sqlite3.Connection, item_id: str, title: str, reason: str) -> None:
    conn.execute(
        "INSERT INTO science_import_exclusions"
        " (id, source_system, reason, source_title, kept_as, created_at) VALUES (?,?,?,?,?,?)",
        (stable_id("exclusion", item_id + reason), "elibrary_sio", reason,
         f"{item_id}: {title}"[:1000], "skipped", now()),
    )


def run_record(conn: sqlite3.Connection, status: str, received: int, saved: int,
               failed: int, note: str) -> str:
    run_id = str(uuid.uuid4())
    conn.execute(
        "INSERT INTO science_import_runs"
        " (id, source, started_at, finished_at, status, received, saved, failed, note)"
        " VALUES (?,?,?,?,?,?,?,?,?)",
        (run_id, "elibrary_sio_xml", now(), now(), status, received, saved, failed, note),
    )
    conn.commit()
    return run_id


def import_file(path: Path, org_id: str, limit: int | None, batch: int,
                dry_run: bool) -> int:
    if not path.exists():
        print("Файл не найден:", path)
        return 2
    if dry_run:
        counts = defaultdict(int)
        with path.open("rb") as handle:
            for _event, elem in ET.iterparse(handle, events=("end",)):
                if elem.tag != "item":
                    continue
                counts["items"] += 1
                counts["authors"] += len(elem.findall("authors/author"))
                counts["abstract_ru"] += bool(abstract_pair(elem)[0])
                counts["abstract_en"] += bool(abstract_pair(elem)[1])
                counts["keywords_ru"] += bool(keyword_pair(elem)[0])
                counts["keywords_en"] += bool(keyword_pair(elem)[1])
                counts["venue"] += bool(venue_data(elem))
                elem.clear()
                if limit and counts["items"] >= limit:
                    break
        print("DRY-RUN:", dict(counts))
        return 0

    conn = sqlite3.connect(str(settings.db_file), timeout=60)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    columns = {row["name"] for row in conn.execute("PRAGMA table_info(science_publications)")}
    if "keywords_en" not in columns:
        print("Нужна миграция 008_sio_keywords_en.sql")
        conn.close()
        return 2
    org_author_ids = {row["author_id"] for row in conn.execute(
        "SELECT author_id FROM science_elibrary_authors WHERE org_id=?", (org_id,))}
    run_record(conn, "running", 0, 0, 0, "начало импорта " + path.name)
    counts = defaultdict(int)
    person_years: dict[tuple[str, str, str], int] = {}
    try:
        with path.open("rb") as handle:
            for _event, elem in ET.iterparse(handle, events=("end",)):
                if elem.tag != "item":
                    continue
                counts["received"] += 1
                item_id = elem.get("id") or ""
                title = node_text(elem, "titles/title") or node_text(elem, "citation")
                try:
                    publication_id, stats = upsert_publication(conn, elem, org_id, org_author_ids)
                    counts["saved"] += 1
                    for key in ("authors", "org_authors", "abstract_ru", "abstract_en",
                                "keywords_ru", "keywords_en", "venue"):
                        counts[key] += stats[key]
                    year = stats["year"]
                    for author in elem.findall("authors/author"):
                        data = author_data(author, 1, org_id, org_author_ids)
                        if data["is_org"]:
                            person_id = ensure_person(conn, data)
                            if person_id:
                                key = (person_id, data["category"], data["affiliation"])
                                person_years[key] = min(person_years.get(key, year), year)
                except Exception as exc:  # noqa: BLE001
                    counts["failed"] += 1
                    record_exclusion(conn, item_id or str(counts["received"]), title,
                                     type(exc).__name__ + ": " + str(exc)[:300])
                elem.clear()
                if counts["received"] % batch == 0:
                    conn.commit()
                    print("обработано:", counts["received"], "сохранено:", counts["saved"],
                          "ошибок:", counts["failed"], flush=True)
                if limit and counts["received"] >= limit:
                    break
        for (person_id, category, unit), year in person_years.items():
            conn.execute(
                "INSERT OR IGNORE INTO science_person_periods"
                " (id, person_id, category, unit, valid_from, valid_to, source, created_at)"
                " VALUES (?,?,?,?,?,?,?,?)",
                (stable_id("period", person_id + category + unit), person_id, category,
                 unit or None, f"{year}-01-01", None, "elibrary_sio", now()),
            )
        conn.execute(
            "UPDATE science_author_metrics SET person_id=("
            " SELECT person_id FROM science_person_ids"
            " WHERE system IN ('AuthorID (eLIBRARY)','AuthorID')"
            " AND science_person_ids.value=science_author_metrics.author_id LIMIT 1)"
            " WHERE person_id IS NULL")
        conn.commit()
        status = "ok" if counts["failed"] == 0 else ("partial" if counts["saved"] else "failed")
        run_record(conn, status, counts["received"], counts["saved"], counts["failed"],
                   json.dumps(dict(counts), ensure_ascii=False, default=int))
        print("ИТОГ:", dict(counts))
        return 0 if status == "ok" else 1
    except Exception as exc:  # noqa: BLE001
        conn.rollback()
        run_record(conn, "failed", counts["received"], counts["saved"], counts["failed"],
                   type(exc).__name__ + ": " + str(exc)[:500])
        print("ОШИБКА ИМПОРТА:", type(exc).__name__, exc)
        return 1
    finally:
        conn.close()


def main() -> int:
    parser = argparse.ArgumentParser(description="Импорт XML-экспорта SIO/eLIBRARY")
    parser.add_argument("--file", required=True, type=Path)
    parser.add_argument("--org-id", default=DEFAULT_ORG)
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--batch", type=int, default=100)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    return import_file(args.file, args.org_id, args.limit, args.batch, args.dry_run)


if __name__ == "__main__":
    raise SystemExit(main())
