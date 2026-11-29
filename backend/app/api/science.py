"""Раздел «Научная деятельность»: публикации, издания, участники, оценка.

КОНТРАКТ. Форма ответов повторяет демонстрационный mock
(frontend/src/demo/mock.ts): страницы раздела уже написаны и не должны
меняться при переходе с демо-данных на базу. Поэтому здесь те же поля,
те же названия состояний и та же логика показателей.

ЧТО ВАЖНО ПО СМЫСЛУ:
  * работа считается один раз, соавторы её не размножают (D-06);
  * у записи видно происхождение: demo | elibrary | scopus (AC-01);
  * у выгрузки eLIBRARY нет аннотаций, поэтому её тематическая оценка
    остаётся «Недостаточно данных», а не выдумывается (T-02);
  * решение эксперта не затирает машинный ответ: он лежит в machine_json
    и показывается рядом (T-07);
  * удалённых записей нет: архив исключается фильтром archived_at.
"""

from __future__ import annotations

import hashlib
import json
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field

from .. import audit
from ..db import execute, query, query_one
from ..domain.taxonomy import (
    ROLE_COUNCIL,
    ROLE_EXPERT,
    ROLE_PRORECTOR,
    ROLE_RECTOR,
    ROLE_SECRETARY,
    ROLE_SYSADMIN,
    ROLE_TECH_ADMIN,
)
from ..utils import new_id, now_iso
from .deps import CurrentActor

router = APIRouter(prefix="/api/science", tags=["Научная деятельность"])

STAGE_TITLES: dict[str, str] = {
    "manuscript": "рукопись",
    "submitted": "направлена",
    "accepted": "принята",
    "published": "опубликована",
}

TOPIC_STATE_TITLES: dict[str, str] = {
    "pending": "ожидает анализа",
    "auto": "обработана автоматически",
    "awaiting_expert": "ожидает эксперта",
    "confirmed": "подтверждена",
    "expert_changed": "изменена экспертом",
    "recheck": "требует повторной проверки",
    "error": "ошибка",
}

SOURCE_KIND_TITLES: dict[str, str] = {
    "demo": "демо-данные (не eLIBRARY/РИНЦ)",
    "elibrary": "выгрузка eLIBRARY/РИНЦ",
    "scopus": "Scopus (данные заказчика, вручную)",
}

IN_PROGRESS_STATES = frozenset({"pending", "auto", "awaiting_expert", "recheck"})
SETTLED_STATES = frozenset({"confirmed", "expert_changed"})
AC01_REQUIRED = 30
ELIBRARY_UNIT = "Южный университет (ИУБиП)"

#: Кто вправе менять тематическую оценку. Студент и руководитель проекта —
#: нет: это независимая экспертиза, а не редактирование карточки.
DECISION_ROLES = frozenset({
    ROLE_EXPERT, ROLE_SECRETARY, ROLE_COUNCIL, ROLE_PRORECTOR, ROLE_RECTOR,
    ROLE_SYSADMIN, ROLE_TECH_ADMIN,
})

DEFAULT_EXPLANATION = (
    "В выгрузке нет аннотации и ключевых слов: тематическая оценка "
    "не выполнялась до их получения (T-02)."
)


class TopicDecisionBody(BaseModel):
    category: str = Field(min_length=1, max_length=40)
    directions: list[str] = Field(default_factory=list)
    explanation: str = ""


# ---------------------------------------------------------------------------
#  Вспомогательные функции
# ---------------------------------------------------------------------------

def _loads(value: object, default):
    """JSON из текстовой колонки; битое значение не роняет весь раздел."""
    if not value:
        return default
    try:
        parsed = json.loads(str(value))
    except (TypeError, ValueError):
        return default
    return parsed if isinstance(parsed, type(default)) else default


def _passport_row():
    row = query_one(
        "SELECT * FROM science_topic_passports ORDER BY version DESC LIMIT 1"
    )
    if row is None:
        raise HTTPException(
            status_code=503,
            detail="Паспорт темы не настроен: раздел «Научная деятельность» "
                   "не заполнен (нужна миграция 004 и импорт набора).",
        )
    return row


def _passport_dict(row) -> dict:
    return {
        "id": row["id"],
        "title": row["title"],
        "version": row["version"],
        "status": row["status"],
        "approved_at": row["approved_at"],
        "directions": _loads(row["directions"], []),
        "categories": _loads(row["categories"], []),
    }


def _default_topic(passport_version: int) -> dict:
    return {
        "category": "INSUFFICIENT",
        "directions": [],
        "explanation": DEFAULT_EXPLANATION,
        "fragments": [],
        "criteria_version": passport_version,
        "model_version": None,
        "state": "pending",
        "analyzed_at": None,
        "expert_at": None,
        "expert_note": None,
        "machine": None,
    }


def _decision(row, passport_version: int) -> dict:
    if row["category_code"] is None:
        return _default_topic(passport_version)
    machine = _loads(row["machine_json"], {}) or None
    return {
        "category": row["category_code"],
        "directions": _loads(row["direction_codes"], []),
        "explanation": row["topic_explanation"] or "",
        "fragments": _loads(row["topic_fragments"], []),
        "criteria_version": row["passport_version"] or passport_version,
        "model_version": row["model_version"],
        "state": row["topic_state"] or "pending",
        "analyzed_at": row["analyzed_at"],
        "expert_at": row["decided_at"],
        "expert_note": row["expert_note"],
        "expert_name": (row["expert_name"]
                        if "expert_name" in row.keys() else None),
        "machine": machine,
    }


def _author_map() -> dict[str, list[dict]]:
    rows = query(
        "SELECT a.*, p.full_name FROM science_publication_authors a "
        "LEFT JOIN persons p ON p.id = a.person_id "
        "ORDER BY a.publication_id, a.author_order"
    )
    result: dict[str, list[dict]] = {}
    for row in rows:
        result.setdefault(row["publication_id"], []).append({
            "person_id": row["person_id"],
            "name": row["full_name"] or row["raw_name"] or row["person_id"] or "—",
            "order": row["author_order"],
            "affiliation": row["affiliation"] or "",
            "confirmation": row["confirmation"],
            "confirmed_at": row["confirmed_at"],
        })
    return result


def _publication_rows():
    return query(
        "SELECT p.*, v.title AS venue_title, v.issn AS venue_issn, "
        "       d.category_code, d.direction_codes, d.explanation AS topic_explanation, "
        "       d.fragments AS topic_fragments, d.state AS topic_state, "
        "       d.model_version, d.analyzed_at, d.decided_at, d.machine_json, "
        "       d.expert_note, d.passport_version, u.full_name AS expert_name "
        "FROM science_publications p "
        "LEFT JOIN science_venues v ON v.id = p.venue_id "
        "LEFT JOIN science_topic_decisions d ON d.publication_id = p.id "
        "LEFT JOIN users u ON u.id = d.decided_by "
        "WHERE p.archived_at IS NULL "
        "ORDER BY p.year DESC, p.id"
    )


def _publication_dict(row, authors: list[dict], passport: dict) -> dict:
    categories = {item["code"]: item for item in passport["categories"]}
    directions = {item["code"]: item for item in passport["directions"]}
    topic = _decision(row, passport["version"])
    if row["category_code"] is None:
        # Нет сохранённого решения — объяснение должно соответствовать данным
        # этой работы, а не старому общему тексту про отсутствие XML.
        topic["explanation"] = (
            "Тематическая оценка ещё не выполнена; аннотация доступна для анализа."
            if (row["abstract_ru"] or row["abstract_en"])
            else "Аннотация отсутствует, поэтому тематическая оценка остаётся "
                 "«Недостаточно данных» (T-02)."
        )
    source_kind = row["source_kind"] or "demo"
    result = {
        "id": row["id"],
        "type": row["pub_type"],
        "title_ru": row["title_ru"],
        "title_en": row["title_en"],
        "year": row["year"],
        "date_precision": row["date_precision"],
        "published_at": row["stage_published_at"],
        "doi": row["doi"],
        "edn": row["edn"],
        "venue_id": row["venue_id"],
        "venue_title": row["venue_title"],
        "venue_issn": row["venue_issn"],
        "stage": row["stage"],
        "stage_title": STAGE_TITLES.get(row["stage"], row["stage"]),
        "stage_dates": {
            "submitted": row["stage_submitted_at"],
            "accepted": row["stage_accepted_at"],
            "published": row["stage_published_at"],
        },
        "university_owned": bool(row["university_owned"]),
        "ownership_basis": row["ownership_basis"] or "",
        "source_system": row["source_system"],
        "source_record_id": row["source_record_id"],
        "imported_at": row["imported_at"],
        "abstract_ru": row["abstract_ru"],
        "abstract_en": row["abstract_en"],
        "keywords_ru": _loads(row["keywords_ru"], []),
        "keywords_en": (_loads(row["keywords_en"], [])
                        if "keywords_en" in row.keys() else []),
        "authors": authors,
        "topic": topic,
        "category_title": categories.get(
            topic["category"], {}).get("title", topic["category"]),
        "topic_state_title": TOPIC_STATE_TITLES.get(
            topic["state"], topic["state"]),
        "direction_titles": [
            directions.get(code, {}).get("title", code)
            for code in topic["directions"]
        ],
        "source_kind": source_kind,
        "source_kind_title": SOURCE_KIND_TITLES.get(source_kind, source_kind),
        "needs_author": bool(row["needs_author"]),
    }
    for key, source in (
        ("registration", "registration"),
        ("citations_elibrary", "citations_elibrary"),
        ("scopus_eid", "scopus_eid"),
        ("volume", "volume"),
        ("url", "url"),
    ):
        value = row[source]
        if value is not None and value != "":
            result[key] = int(value) if key == "citations_elibrary" else value
    notes = _loads(row["source_notes"], [])
    if notes:
        result["source_notes"] = notes
    return result


def _all_publications(passport: dict) -> list[dict]:
    authors = _author_map()
    return [
        _publication_dict(row, authors.get(row["id"], []), passport)
        for row in _publication_rows()
    ]


def _stats(items: list[dict], passport: dict) -> dict:
    categories: dict[str, int] = {}
    published = accepted = submitted = 0
    without_abstract = direct_confirmed = with_enough_data = 0
    real_without_abstract = 0
    without_decision = demo_with_decisions = 0
    authors: set[str] = set()
    demo_total = elibrary_total = scopus_total = 0

    for publication in items:
        decision = publication["topic"]
        categories[decision["category"]] = categories.get(decision["category"], 0) + 1
        if publication["stage"] == "published":
            published += 1
        elif publication["stage"] == "accepted":
            accepted += 1
        elif publication["stage"] == "submitted":
            submitted += 1
        if not (publication["abstract_ru"] or publication["abstract_en"]):
            without_abstract += 1
        settled = decision["state"] in SETTLED_STATES
        kind = publication["source_kind"]
        if kind != "demo" and not (publication["abstract_ru"] or publication["abstract_en"]):
            real_without_abstract += 1
        if kind == "demo":
            demo_total += 1
            if settled or decision["state"] in IN_PROGRESS_STATES:
                demo_with_decisions += 1
        elif kind == "elibrary":
            elibrary_total += 1
        elif kind == "scopus":
            scopus_total += 1
        if decision["category"] != "INSUFFICIENT" and settled:
            with_enough_data += 1
        if decision["category"] == "DIRECT" and settled:
            direct_confirmed += 1
        if not settled:
            without_decision += 1
        for author in publication["authors"]:
            if author["person_id"]:
                authors.add(author["person_id"])

    return {
        "published": published,
        "accepted": accepted,
        "submitted": submitted,
        "unique_works_total": len(items),
        "without_abstract": without_abstract,
        "real_without_abstract": real_without_abstract,
        "authors_total": len(authors),
        "direct_confirmed": direct_confirmed,
        "with_enough_data": with_enough_data,
        "without_decision": without_decision,
        "categories": categories,
        "passport_version": passport["version"],
        "demo_total": demo_total,
        "elibrary_total": elibrary_total,
        "scopus_total": scopus_total,
        "real_total": elibrary_total + scopus_total,
        "demo_with_decisions": demo_with_decisions,
    }


def _publication_summary(publication: dict) -> dict:
    """Лёгкая запись для списка: без аннотаций, ключевых слов и истории.

    Полный текст 2486 работ занимает мегабайты и замедлял открытие раздела.
    Карточка работы по-прежнему отдаёт полные данные через /publications/{id}.
    """
    return {
        "id": publication["id"],
        "type": publication["type"],
        "title_ru": publication["title_ru"],
        "title_en": publication["title_en"],
        "year": publication["year"],
        "doi": publication["doi"],
        "edn": publication["edn"],
        "scopus_eid": publication.get("scopus_eid"),
        "venue_title": publication["venue_title"],
        "stage": publication["stage"],
        "stage_title": publication["stage_title"],
        "source_kind": publication["source_kind"],
        "source_kind_title": publication["source_kind_title"],
        "needs_author": publication["needs_author"],
        "category_title": publication["category_title"],
        "topic_state_title": publication["topic_state_title"],
        "authors": [{"name": author["name"]} for author in publication["authors"]],
    }


def _notice(stats: dict) -> str:
    missing = max(0, AC01_REQUIRED - stats["real_total"])
    source = (
        "Загружен официальный XML-экспорт SIO организации 3516: "
        f"{stats['elibrary_total']} реальных работ eLIBRARY/РИНЦ; "
        f"Scopus — {stats['scopus_total']}; демонстрационных — {stats['demo_total']}. "
    )
    with_abstract = max(0, stats["real_total"] - stats["real_without_abstract"])
    if missing == 0:
        return source + (
            f"Критерий приёмки AC-01 ({AC01_REQUIRED} реальных записей) по количеству "
            f"закрыт. Аннотации доступны у {with_abstract} работ; "
            f"{stats['real_without_abstract']} остаются без аннотации. "
            "Тематическую оценку по реальным работам выполняют эксперты."
        )
    return source + (
        f"Критерий приёмки AC-01 требует минимум {AC01_REQUIRED} реальных записей — "
        f"сейчас {stats['real_total']}, не хватает {missing}."
    )


def _venue_statuses() -> dict[str, dict[str, list[dict]]]:
    rows = query(
        "SELECT * FROM science_venue_statuses ORDER BY venue_id, is_current DESC, valid_year DESC"
    )
    grouped: dict[str, dict[str, list[dict]]] = {}
    for row in rows:
        bucket = grouped.setdefault(row["venue_id"], {"current": [], "history": []})
        bucket["current" if row["is_current"] else "history"].append({
            "list": row["list_code"],
            "level": row["level"],
            "year": row["valid_year"],
            "source": row["source"],
            "received_at": row["received_at"],
            "availability": row["availability"],
        })
    return grouped


def _venue_dict(row, works: list[dict], statuses: dict[str, list[dict]]) -> dict:
    kinds = {work["source_kind"] for work in works}
    kind = "scopus" if "scopus" in kinds else ("elibrary" if "elibrary" in kinds else "demo")
    return {
        "id": row["id"],
        "title": row["title"],
        "publisher": row["publisher"] or "не указан в выгрузке",
        "type": row["venue_type"],
        "issn": row["issn"],
        "eissn": row["eissn"],
        "subjects": _loads(row["subjects"], []),
        "statuses": statuses.get("current", []),
        "status_history": statuses.get("history", []),
        "works_total": len(works),
        "works_published": sum(1 for work in works if work["stage"] == "published"),
        "source_kind": kind,
        "source_kind_title": SOURCE_KIND_TITLES[kind],
    }


def _venues_with_counts(items: list[dict]) -> tuple[list[dict], dict[str, list[dict]]]:
    statuses = _venue_statuses()
    by_venue: dict[str, list[dict]] = {}
    for publication in items:
        if publication["venue_id"]:
            by_venue.setdefault(publication["venue_id"], []).append(publication)
    rows = query("SELECT * FROM science_venues WHERE archived_at IS NULL ORDER BY title")
    venues = [_venue_dict(row, by_venue.get(row["id"], []), statuses.get(row["id"], {}))
              for row in rows]
    return venues, by_venue


def _participant_dicts(items: list[dict]) -> list[dict]:
    person_rows = query(
        "SELECT DISTINCT p.* FROM persons p "
        "WHERE EXISTS (SELECT 1 FROM science_person_periods sp WHERE sp.person_id = p.id) "
        "   OR EXISTS (SELECT 1 FROM science_publication_authors a WHERE a.person_id = p.id) "
        "ORDER BY p.full_name"
    )
    periods_rows = query(
        "SELECT * FROM science_person_periods ORDER BY valid_from"
    )
    ids_rows = query(
        "SELECT * FROM science_person_ids ORDER BY system, value"
    )
    periods: dict[str, list[dict]] = {}
    for row in periods_rows:
        periods.setdefault(row["person_id"], []).append({
            "from": row["valid_from"],
            "to": row["valid_to"],
            "category": row["category"],
            "unit": row["unit"] or "",
        })
    external: dict[str, list[dict]] = {}
    for row in ids_rows:
        external.setdefault(row["person_id"], []).append({
            "system": row["system"],
            "value": row["value"],
            "status": row["status"],
        })
    works_by_person: dict[str, list[dict]] = {}
    for publication in items:
        for author in publication["authors"]:
            if author["person_id"]:
                works_by_person.setdefault(author["person_id"], []).append(publication)

    result = []
    for person in person_rows:
        person_id = person["id"]
        person_periods = periods.get(person_id, [])
        current = next((item for item in person_periods if item["to"] is None),
                       person_periods[0] if person_periods else None)
        works = works_by_person.get(person_id, [])
        external_ids = external.get(person_id, [])
        result.append({
            "person_id": person_id,
            "name": person["full_name"],
            "position": person["position"],
            "category": person["category"],
            "unit": current["unit"] if current else None,
            "periods": person_periods,
            "external_ids": external_ids,
            "ids_unverified": not external_ids,
            "works_total": len(works),
            "works_published": sum(1 for work in works if work["stage"] == "published"),
            "confirmed_topics": sum(
                1 for work in works if work["topic"]["state"] in SETTLED_STATES
            ),
        })
    return result


def _duplicate_surnames() -> dict[str, list[str]]:
    """Одна фамилия записана по-разному: не склеиваем без AuthorID (D-02)."""
    rows = query(
        "SELECT full_name FROM persons WHERE external_id = 'elibrary-import' "
        "AND archived_at IS NULL ORDER BY full_name"
    )
    by_surname: dict[str, set[str]] = {}
    for row in rows:
        name = (row["full_name"] or "").strip()
        if not name:
            continue
        surname = name.split()[0]
        by_surname.setdefault(surname, set()).add(name)
    return {
        surname: sorted(names)
        for surname, names in by_surname.items()
        if len(names) > 1
    }


def _publication_or_404(publication_id: str, passport: dict) -> tuple[dict, object]:
    row = query_one(
        "SELECT p.*, v.title AS venue_title, v.issn AS venue_issn, "
        "       d.category_code, d.direction_codes, d.explanation AS topic_explanation, "
        "       d.fragments AS topic_fragments, d.state AS topic_state, "
        "       d.model_version, d.analyzed_at, d.decided_at, d.machine_json, "
        "       d.expert_note, d.passport_version, u.full_name AS expert_name "
        "FROM science_publications p "
        "LEFT JOIN science_venues v ON v.id = p.venue_id "
        "LEFT JOIN science_topic_decisions d ON d.publication_id = p.id "
        "LEFT JOIN users u ON u.id = d.decided_by "
        "WHERE p.id = ? AND p.archived_at IS NULL",
        (publication_id,),
    )
    if row is None:
        raise HTTPException(status_code=404, detail="Публикация не найдена")
    authors = _author_map().get(publication_id, [])
    return _publication_dict(row, authors, passport), row


# ---------------------------------------------------------------------------
#  Чтение
# ---------------------------------------------------------------------------

@router.get("/topic")
def get_topic(actor: CurrentActor):
    """Паспорт темы и показатели раздела."""
    passport = _passport_dict(_passport_row())
    items = _all_publications(passport)
    stats = _stats(items, passport)
    notice = _notice(stats)
    return {"passport": passport, "stats": stats,
            "demo_notice": notice, "source_notice": notice,
            # Форму решения эксперт показывает только тем, кто вправе её
            # сохранить: иначе куратор видел форму и получал 403 при отправке.
            "can_decide_topic": bool(actor.global_roles & DECISION_ROLES)}


@router.get("/elibrary-authors")
def elibrary_authors(
    actor: CurrentActor,
    q: str = "",
    sort: str = Query(default="name", pattern="^(name|documents|citations|h_index|collected_at)$"),
    order: str = Query(default="asc", pattern="^(asc|desc)$"),
    limit: int = Query(default=200, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
):
    """Показатели авторов eLIBRARY: последний снимок по каждому AuthorID.

    В интерфейсе отдельная страница с поиском и сортировкой. История снимков
    остаётся в science_author_metrics, здесь показывается только последняя.
    """
    rows = query(
        "SELECT a.author_id, a.org_id, m.person_id, m.documents, m.citations,"
        " m.h_index, m.collected_at, m.raw, p.full_name"
        " FROM science_elibrary_authors a"
        " JOIN science_author_metrics m ON m.author_id = a.author_id"
        " LEFT JOIN persons p ON p.id = m.person_id"
        " ORDER BY a.author_id, m.collected_at DESC"
    )
    latest: dict[str, dict] = {}
    for row in rows:
        latest.setdefault(row["author_id"], dict(row))

    items = []
    for author_id, row in latest.items():
        try:
            raw = json.loads(row.get("raw") or "{}")
        except (TypeError, ValueError):
            raw = {}
        name_data = raw.get("name") if isinstance(raw, dict) else {}
        if not isinstance(name_data, dict):
            name_data = {}
        full_name = " ".join(str(name_data.get(key) or "").strip()
                             for key in ("last", "first", "middle")).strip()
        name = row.get("full_name") or full_name or f"Автор {author_id}"
        spin = str(name_data.get("spin") or raw.get("spin") or "").strip() \
            if isinstance(raw, dict) else ""
        items.append({
            "author_id": author_id,
            "org_id": row["org_id"],
            "person_id": row.get("person_id"),
            "name": name,
            "spin": spin or None,
            "documents": int(row.get("documents") or 0),
            "citations": int(row.get("citations") or 0),
            "h_index": int(row.get("h_index") or 0),
            "collected_at": row["collected_at"],
            "profile_url": f"https://elibrary.ru/author_profile.asp?id={author_id}",
        })

    needle = q.strip().lower()
    if needle:
        items = [item for item in items if needle in " ".join([
            item["name"], item["author_id"], item["spin"] or "",
        ]).lower()]
    reverse = order == "desc"
    items.sort(key=lambda item: (
        item[sort].lower() if isinstance(item[sort], str) else item[sort]
    ), reverse=reverse)

    summary = {
        "authors": len(latest),
        "documents": sum(int(row.get("documents") or 0) for row in latest.values()),
        "citations": sum(int(row.get("citations") or 0) for row in latest.values()),
        "h_index_max": max((int(row.get("h_index") or 0) for row in latest.values()), default=0),
        "updated_at": max((row.get("collected_at") or "" for row in latest.values()), default=None),
    }
    return {
        "items": items[offset:offset + limit],
        "total": len(items),
        "summary": summary,
        "limit": limit,
        "offset": offset,
    }


@router.get("/publications")
def list_publications(
    actor: CurrentActor,
    stage: str = "",
    category: str = "",
    year: str = "",
    source: str = "",
    q: str = "",
    full: bool = False,
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
):
    """Страница работ с фильтрами. Показатели считаются по всем работам.

    Отдаётся одна страница — не больше 100 записей. Полный список из 2486
    работ весит около 2 МБ и на слабом канале выглядел как зависшая страница:
    «Загрузка публикаций…» висела минутами. `total` — число работ после
    фильтров, а не размер страницы, поэтому счётчики и показатели не меняются
    при переходе между страницами.

    По умолчанию запись компактная, без аннотаций и ключевых слов: полный
    текст нужен только карточке работы. `full=true` оставлен для выгрузок —
    они идут теми же страницами limit/offset.
    """
    passport = _passport_dict(_passport_row())
    all_items = _all_publications(passport)
    stats = _stats(all_items, passport)
    notice = _notice(stats)

    needle = q.strip().lower()
    items = []
    for publication in all_items:
        if stage and publication["stage"] != stage:
            continue
        if category and publication["topic"]["category"] != category:
            continue
        if year and str(publication["year"]) != year:
            continue
        if source and publication["source_kind"] != source:
            continue
        if needle:
            haystack = " ".join([
                publication["title_ru"] or "",
                publication["venue_title"] or "",
                " ".join(author["name"] for author in publication["authors"]),
            ]).lower()
            if needle not in haystack:
                continue
        items.append(publication)

    page_items = items[offset:offset + limit]

    exclusions = [
        dict(row) for row in query(
            "SELECT reason, source_title, kept_as FROM science_import_exclusions ORDER BY id"
        )
    ]
    return {
        "items": page_items if full else [
            _publication_summary(item) for item in page_items
        ],
        "total": len(items),
        "limit": limit,
        "offset": offset,
        "stats": stats,
        "filters": {
            "stages": [{"code": code, "title": title}
                       for code, title in STAGE_TITLES.items()],
            "categories": passport["categories"],
            "years": sorted({item["year"] for item in all_items}, reverse=True),
            "sources": [{"code": code, "title": title}
                        for code, title in SOURCE_KIND_TITLES.items()],
        },
        "demo_notice": notice,
        "excluded_duplicates": exclusions,
    }


@router.get("/publications/{publication_id}")
def get_publication(publication_id: str, actor: CurrentActor):
    passport = _passport_dict(_passport_row())
    publication, row = _publication_or_404(publication_id, passport)
    venue = None
    if row["venue_id"]:
        venue_row = query_one(
            "SELECT * FROM science_venues WHERE id = ?", (row["venue_id"],)
        )
        if venue_row is not None:
            works = [item for item in _all_publications(passport)
                     if item["venue_id"] == venue_row["id"]]
            venue = _venue_dict(venue_row, works,
                                _venue_statuses().get(venue_row["id"], {}))
    stats = _stats(_all_publications(passport), passport)
    return {"publication": publication, "venue": venue,
            "demo_notice": _notice(stats)}


@router.get("/venues")
def list_venues(actor: CurrentActor):
    passport = _passport_dict(_passport_row())
    items = _all_publications(passport)
    venues, _ = _venues_with_counts(items)
    stats = _stats(items, passport)
    return {"items": venues, "total": len(venues),
            "demo_notice": _notice(stats)}


@router.get("/venues/{venue_id}")
def get_venue(venue_id: str, actor: CurrentActor):
    passport = _passport_dict(_passport_row())
    row = query_one(
        "SELECT * FROM science_venues WHERE id = ? AND archived_at IS NULL",
        (venue_id,),
    )
    if row is None:
        raise HTTPException(status_code=404, detail="Издание не найдено")
    all_items = _all_publications(passport)
    works = [item for item in all_items if item["venue_id"] == venue_id]
    venue = _venue_dict(row, works, _venue_statuses().get(venue_id, {}))
    stats = _stats(all_items, passport)
    return {"venue": venue, "publications": works,
            "demo_notice": _notice(stats)}


@router.get("/participants")
def list_participants(actor: CurrentActor):
    passport = _passport_dict(_passport_row())
    items = _all_publications(passport)
    participants = _participant_dicts(items)
    stats = _stats(items, passport)
    return {
        "items": participants,
        "total": len(participants),
        "stats": stats,
        "duplicates": _duplicate_surnames(),
        "demo_notice": _notice(stats),
    }


@router.get("/participants/{person_id}")
def get_participant(person_id: str, actor: CurrentActor):
    passport = _passport_dict(_passport_row())
    items = _all_publications(passport)
    participant = next(
        (item for item in _participant_dicts(items) if item["person_id"] == person_id),
        None,
    )
    if participant is None:
        raise HTTPException(status_code=404, detail="Участник не найден")
    works = [item for item in items
             if any(author["person_id"] == person_id for author in item["authors"])]
    stats = _stats(items, passport)
    return {"participant": participant, "publications": works,
            "demo_notice": _notice(stats)}


# ---------------------------------------------------------------------------
#  Экспертное решение
# ---------------------------------------------------------------------------

@router.post("/publications/{publication_id}/topic")
def set_topic_decision(
    publication_id: str,
    body: TopicDecisionBody,
    request: Request,
    actor: CurrentActor,
):
    """Решение эксперта. Основание обязательно, значения — только из паспорта."""
    if not actor.global_roles & DECISION_ROLES:
        raise HTTPException(
            status_code=403,
            detail="Тематическую оценку меняет эксперт, секретарь, научный совет, "
                   "проректор или ректор. Куратор программы, руководитель проекта "
                   "и студент этого права не имеют.",
        )

    passport = _passport_dict(_passport_row())
    publication, row = _publication_or_404(publication_id, passport)
    explanation = body.explanation.strip()
    if not explanation:
        raise HTTPException(status_code=422,
                            detail="Основание решения обязательно (п.6.2 ТЗ)")

    allowed_categories = {item["code"] for item in passport["categories"]}
    if body.category not in allowed_categories:
        raise HTTPException(status_code=422,
                            detail="Категория тематической оценки недопустима")
    allowed_directions = {item["code"] for item in passport["directions"]}
    unknown = [code for code in body.directions if code not in allowed_directions]
    if unknown:
        raise HTTPException(status_code=422,
                            detail="Неизвестные направления: " + ", ".join(unknown))

    current = publication["topic"]
    changed = (current["category"] != body.category
               or current["directions"] != body.directions)
    state = "expert_changed" if changed else "confirmed"
    note = (
        "Эксперт изменил машинную оценку; исходный ответ модели сохранён рядом."
        if changed else "Эксперт подтвердил машинную оценку."
    )
    now = now_iso()
    machine = current.get("machine")
    if not machine:
        machine = {
            "category": current["category"],
            "directions": current["directions"],
            "explanation": current["explanation"],
            "criteria_version": current["criteria_version"],
            "model_version": current["model_version"],
            "analyzed_at": current["analyzed_at"],
        }

    existing = query_one(
        "SELECT id FROM science_topic_decisions WHERE publication_id = ? "
        "ORDER BY rowid DESC LIMIT 1",
        (publication_id,),
    )
    if existing is None:
        execute(
            "INSERT INTO science_topic_decisions "
            "(id, publication_id, text_checksum, text_version, passport_version, "
            " category_code, direction_codes, explanation, fragments, state, kind, "
            " model_version, analyzed_at, decided_by, decided_at, machine_json, expert_note) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                new_id(), publication_id,
                hashlib.sha256((row["title_ru"] + (row["abstract_ru"] or ""))
                               .encode("utf-8")).hexdigest(),
                1, passport["version"], body.category,
                json.dumps(body.directions, ensure_ascii=False),
                explanation,
                json.dumps(current["fragments"], ensure_ascii=False),
                state, "expert", current["model_version"], current["analyzed_at"],
                actor.id, now,
                json.dumps(machine, ensure_ascii=False), note,
            ),
        )
    else:
        execute(
            "UPDATE science_topic_decisions SET category_code = ?, direction_codes = ?, "
            " explanation = ?, state = ?, kind = 'expert', decided_by = ?, "
            " decided_at = ?, machine_json = ?, expert_note = ? "
            "WHERE id = ?",
            (
                body.category,
                json.dumps(body.directions, ensure_ascii=False),
                explanation, state, actor.id, now,
                json.dumps(machine, ensure_ascii=False), note, existing["id"],
            ),
        )

    audit.record(
        group_name="science", object_type="publication", object_id=publication_id,
        action="Тематическая оценка", user_id=actor.id, user_login=actor.login,
        old_value={"category": current["category"],
                   "directions": current["directions"]},
        new_value={"category": body.category, "directions": body.directions},
        basis=explanation,
        ip_address=request.client.host if request.client else None,
    )

    updated, _ = _publication_or_404(publication_id, passport)
    return {"publication_id": publication_id, "topic": updated["topic"]}
