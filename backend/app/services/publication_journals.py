# -*- coding: utf-8 -*-
"""M3: каталог журналов, поиск ru/en, карточки и сравнение с provenance.

Каталог — проекция идентичности и поисковых субъектов. Все показатели
(индексация, SJR, APC, OA, сроки, риски) разрешаются из active claims M1/M2 и
не копируются в «поля журнала». Единого рейтинга нет.
"""
from __future__ import annotations

import json
import math
import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable

from ..db import execute, query, query_one, scalar, transaction
from ..utils import new_id, now_iso

INDEXING_FIELDS: dict[str, tuple[str, ...]] = {
    "vak": ("vak_group", "specialty_codes", "vak_status", "vak_release_date"),
    "scopus": ("scopus_status", "coverage_status", "coverage_years"),
    "wos": ("wos_index", "wos_status"),
    "rcsi": ("white_list_level", "white_list_status", "white_list_release_date", "rcsi"),
    "doaj": ("doaj_listed",),
}
INDEXING_TITLES = {
    "vak": "ВАК", "scopus": "Scopus", "wos": "Web of Science",
    "rcsi": "Белый список / РЦСИ", "doaj": "DOAJ",
}
SUBJECT_FIELDS: dict[str, tuple[str, ...]] = {
    "VAK": ("specialty_codes", "vak_code", "vak_codes"),
    "ASJC": ("asjc", "asjc_codes"),
    "LCC": ("lcc", "lcc_codes"),
    "KEYWORD": ("keywords",),
}


class JournalNotFound(ValueError):
    pass


def _canonical_openalex_id(value: str) -> str:
    prefix = "openalex-source:"
    if not value.startswith(prefix):
        return value
    raw = value[len(prefix):]
    if raw.startswith(("https://openalex.org/", "http://openalex.org/")):
        return prefix + raw.rsplit("/", 1)[-1].lower()
    return value


def _claim_entity_ids(journal_id: str) -> list[str]:
    raw_id = journal_id
    journal_id = _canonical_openalex_id(journal_id)
    alias = query_one("SELECT journal_id FROM publication_journal_aliases WHERE alias=?",
                      (journal_id,))
    if alias:
        journal_id = alias["journal_id"]
    ids = [journal_id]
    if raw_id not in ids:
        ids.append(raw_id)
    for row in query("SELECT alias FROM publication_journal_aliases WHERE journal_id=?",
                     (journal_id,)):
        if row["alias"] not in ids:
            ids.append(row["alias"])
    return ids


def _loads(value: str | None, default: Any = None) -> Any:
    try:
        return json.loads(value or "")
    except (TypeError, ValueError):
        return default


def _dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str, allow_nan=False)


def _parse_time(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _freshness(row: dict) -> str:
    retrieved = _parse_time(row.get("retrieved_at"))
    ttl = int(row.get("source_ttl") or 0)
    if retrieved is None or ttl <= 0:
        return "unknown"
    return "stale" if datetime.now(timezone.utc) - retrieved > timedelta(seconds=ttl) else "fresh"


def _normalise_issn(value: Any) -> str:
    text = re.sub(r"[^0-9Xx]", "", str(value or "")).upper()
    return text if len(text) == 8 else ""


def _valid_issn(value: Any) -> bool:
    issn = _normalise_issn(value)
    if len(issn) != 8 or not issn[:7].isdigit():
        return False
    total = sum((8 - index) * int(char) for index, char in enumerate(issn[:7]))
    remainder = (11 - total % 11) % 11
    return issn[-1] == ("X" if remainder == 10 else str(remainder))


def _flatten(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    if isinstance(value, dict):
        return [str(item).strip() for item in value.values() if str(item).strip()]
    text = str(value).strip()
    return [text] if text else []


def _join_values(value: Any) -> str:
    return "; ".join(dict.fromkeys(_flatten(value)))


def _code(value: Any) -> str:
    return re.sub(r"\s+", "", str(value or "")).upper()


def _active_claims(entity_id: str) -> list[dict]:
    entity_ids = _claim_entity_ids(entity_id)
    placeholders = ",".join("?" for _ in entity_ids)
    rows = query(
        "SELECT c.*,s.title AS source_title,s.priority AS source_priority,"
        "s.ttl_seconds AS source_ttl FROM publication_claims c"
        " JOIN publication_sources s ON s.id=c.source_id"
        f" WHERE c.entity_type='journal' AND c.entity_id IN ({placeholders})"
        " AND c.status='active'", tuple(entity_ids),
    )
    result = []
    for row in rows:
        item = dict(row)
        item["value"] = _loads(item.get("value_json"))
        item["freshness"] = _freshness(item)
        result.append(item)
    return result


def _resolutions(entity_id: str) -> dict[str, dict]:
    claims = _active_claims(entity_id)
    grouped: dict[str, list[dict]] = {}
    for claim in claims:
        grouped.setdefault(claim["field"], []).append(claim)
    entity_ids = _claim_entity_ids(entity_id)
    placeholders = ",".join("?" for _ in entity_ids)
    conflicts = {}
    for row in query(
            f"SELECT * FROM publication_conflicts WHERE entity_type='journal'"
            f" AND entity_id IN ({placeholders}) ORDER BY updated_at DESC", tuple(entity_ids)):
        conflicts.setdefault(row["field"], dict(row))
    result = {}
    for field, rows in grouped.items():
        conflict = conflicts.get(field)
        chosen = None
        override_valid = False
        if conflict and conflict["status"] == "manual_override" and conflict["resolution_claim_id"]:
            chosen = next((row for row in rows if row["id"] == conflict["resolution_claim_id"]), None)
            override_valid = chosen is not None
        if chosen is None:
            chosen = sorted(rows, key=lambda row: (
                int(row.get("source_priority") or 0),
                _parse_time(row.get("retrieved_at")) or datetime.min.replace(tzinfo=timezone.utc),
                bool(row.get("verified_by")),
            ), reverse=True)[0]
        distinct = {_dumps(row["value"]) for row in rows}
        has_conflict = bool(conflict and conflict["status"] == "open")
        if len(distinct) > 1 and not override_valid:
            has_conflict = True
        source_ids = sorted({row["source_id"] for row in rows})
        if has_conflict:
            status = "conflict"
        elif chosen["freshness"] == "stale":
            status = "stale"
        elif len(source_ids) >= 2:
            status = "confirmed"
        else:
            status = "single_source"
        result[field] = _resolution(entity_id, field, chosen, rows, source_ids, status,
                                    has_conflict, conflict)
    return result


def _resolution(entity_id: str, field: str, chosen: dict | None, rows: list[dict] | None = None,
                source_ids: list[str] | None = None, status: str | None = None,
                has_conflict: bool = False, conflict: dict | None = None) -> dict:
    rows = rows or ([] if chosen is None else [chosen])
    source_ids = source_ids or sorted({row["source_id"] for row in rows})
    if chosen is None:
        return {"entity_type": "journal", "entity_id": entity_id, "field": field,
                "value": None, "claim_id": None, "status": "missing", "freshness": "unknown",
                "conflict": False, "source_count": 0, "sources": [], "claims": []}
    return {
        "entity_type": "journal", "entity_id": entity_id, "field": field,
        "value": chosen["value"], "claim_id": chosen["id"],
        "source_id": chosen["source_id"], "source_title": chosen["source_title"],
        "url": chosen["url"], "retrieved_at": chosen["retrieved_at"],
        "method": chosen["method"], "license_note": chosen["license_note"],
        "status": status or ("stale" if chosen["freshness"] == "stale" else
                             "confirmed" if len(source_ids) >= 2 else "single_source"),
        "freshness": chosen["freshness"], "conflict": has_conflict,
        "conflict_status": conflict["status"] if conflict else None,
        "source_count": len(source_ids), "sources": source_ids,
        "claims": [{"id": row["id"], "value": row["value"], "source_id": row["source_id"],
                    "source_title": row["source_title"], "url": row["url"],
                    "retrieved_at": row["retrieved_at"], "freshness": row["freshness"],
                    "verified_by": row.get("verified_by")} for row in rows],
    }


def _delete_projection(entity_id: str) -> None:
    execute("DELETE FROM publication_journal_fts WHERE id=?", (entity_id,))
    execute("DELETE FROM publication_journal_aliases WHERE journal_id=?", (entity_id,))
    execute("DELETE FROM publication_journals WHERE id=?", (entity_id,))


def refresh_entity(entity_type: str, entity_id: str) -> None:
    """Пересобрать проекцию одного журнала из active claims."""
    if entity_type != "journal":
        return
    claim_entity_id = entity_id
    entity_id = _canonical_openalex_id(entity_id)
    with transaction():
        resolutions = _resolutions(claim_entity_id)
        title = resolutions.get("title")
        if title is None or not _flatten(title.get("value")):
            _delete_projection(entity_id)
            return
        issns: list[str] = []
        for field in ("issn", "pissn", "eissn"):
            for value in _flatten(resolutions.get(field, {}).get("value")):
                issn = _normalise_issn(value)
                if _valid_issn(issn) and issn not in issns:
                    issns.append(issn)
        primary = next((_normalise_issn(value) for value in _flatten(
            resolutions.get("pissn", {}).get("value")) if _valid_issn(value)), None)
        electronic = next((_normalise_issn(value) for value in _flatten(
            resolutions.get("eissn", {}).get("value")) if _valid_issn(value)), None)
        primary = primary or (issns[0] if issns else None)
        country_resolution = resolutions.get("country") or resolutions.get("country_code")
        country = _join_values(country_resolution.get("value")) if country_resolution else ""
        language = _join_values(resolutions.get("language", {}).get("value"))
        publisher = _join_values(resolutions.get("publisher", {}).get("value"))
        now = now_iso()
        execute(
            "INSERT INTO publication_journals"
            " (id,title,issn_primary,issn_electronic,publisher,country,language,country_key,"
            " language_key,title_claim_id,created_at,updated_at)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?)"
            " ON CONFLICT(id) DO UPDATE SET title=excluded.title,issn_primary=excluded.issn_primary,"
            " issn_electronic=excluded.issn_electronic,publisher=excluded.publisher,"
            " country=excluded.country,language=excluded.language,country_key=excluded.country_key,"
            " language_key=excluded.language_key,title_claim_id=excluded.title_claim_id,"
            " updated_at=excluded.updated_at",
            (entity_id, _join_values(title["value"]), primary, electronic, publisher or None,
             country or None, language or None, country.casefold() or None,
             language.casefold() or None, title["claim_id"], now, now),
        )
        if claim_entity_id != entity_id:
            execute(
                "INSERT INTO publication_journal_aliases(alias,journal_id) VALUES(?,?)"
                " ON CONFLICT(alias) DO UPDATE SET journal_id=excluded.journal_id",
                (claim_entity_id, entity_id),
            )
        execute("DELETE FROM publication_journal_identifiers WHERE journal_id=?", (entity_id,))
        execute("DELETE FROM publication_journal_subjects WHERE journal_id=?", (entity_id,))
        execute("DELETE FROM publication_journal_fts WHERE id=?", (entity_id,))

        identifiers: dict[tuple[str, str], str | None] = {}
        # Детерминированный приоритет полей: pISSN → eISSN → общий ISSN.
        for field in ("pissn", "eissn", "issn"):
            resolution = resolutions.get(field)
            if not resolution:
                continue
            for value in _flatten(resolution.get("value")):
                issn = _normalise_issn(value)
                if _valid_issn(issn):
                    identifiers.setdefault(("ISSN", issn), resolution.get("claim_id"))
        if entity_id.startswith("issn:") and _valid_issn(entity_id.split(":", 1)[1]):
            identifiers.setdefault(("ISSN", entity_id.split(":", 1)[1]), None)
        openalex_resolution = resolutions.get("openalex_id")
        openalex_values = _flatten(openalex_resolution.get("value")) if openalex_resolution else []
        if entity_id.startswith("openalex-source:"):
            openalex_values.append(entity_id.split(":", 1)[1])
        for value in openalex_values:
            canonical = _canonical_openalex_id("openalex-source:" + value)
            if canonical.startswith("openalex-source:"):
                identifiers.setdefault(("OPENALEX", canonical.split(":", 1)[1]),
                                       openalex_resolution.get("claim_id") if openalex_resolution else None)
        for (scheme, value), claim_id in sorted(identifiers.items()):
            identifier_id = str(uuid.uuid5(uuid.NAMESPACE_URL,
                                           f"journal-identifier:{entity_id}:{scheme}:{value}"))
            execute(
                "INSERT OR IGNORE INTO publication_journal_identifiers"
                " (id,journal_id,scheme,value,claim_id) VALUES(?,?,?,?,?)",
                (identifier_id, entity_id, scheme, value, claim_id),
            )

        subjects: set[tuple[str, str, str, str | None]] = set()
        for scheme, fields in SUBJECT_FIELDS.items():
            for field in fields:
                resolution = resolutions.get(field)
                if not resolution:
                    continue
                for value in _flatten(resolution.get("value")):
                    code = value if scheme == "KEYWORD" else _code(value)
                    if code:
                        subjects.add((scheme, code, value, resolution.get("claim_id")))
        area = resolutions.get("subject_area")
        if area:
            scheme = "SJR_AREA" if area.get("source_id") == "sjr" else "SUBJECT_AREA"
            for value in _flatten(area.get("value")):
                subjects.add((scheme, _code(value), value, area.get("claim_id")))
        topics = resolutions.get("topics")
        if topics:
            for topic in topics.get("value") or []:
                if isinstance(topic, dict):
                    label = str(topic.get("display_name") or topic.get("name") or "")
                    code = str(topic.get("id") or label)
                    if label:
                        subjects.add(("OPENALEX_TOPIC", _code(code), label, topics.get("claim_id")))
        for scheme, code, label, claim_id in sorted(subjects):
            subject_id = str(uuid.uuid5(uuid.NAMESPACE_URL,
                                        f"journal-subject:{entity_id}:{scheme}:{code}:{label}"))
            execute(
                "INSERT OR IGNORE INTO publication_journal_subjects"
                " (id,journal_id,scheme,code,label,claim_id) VALUES(?,?,?,?,?,?)",
                (subject_id, entity_id, scheme, code, label, claim_id),
            )
        keyword_text = " ".join(label for scheme, _code, label, _claim in subjects
                                if scheme == "KEYWORD")
        subject_text = " ".join(f"{code} {label}" for _scheme, code, label, _claim in subjects)
        execute(
            "INSERT INTO publication_journal_fts(id,title,keywords,subjects,publisher)"
            " VALUES(?,?,?,?,?)",
            (entity_id, _join_values(title["value"]), keyword_text, subject_text, publisher),
        )


def rebuild_all() -> int:
    with transaction():
        entity_ids = [row["entity_id"] for row in query(
            "SELECT DISTINCT entity_id FROM publication_claims WHERE entity_type='journal'"
            " AND status='active'")]
        execute("DELETE FROM publication_journal_fts")
        execute("DELETE FROM publication_journal_aliases")
        execute("DELETE FROM publication_journals")
        for entity_id in entity_ids:
            refresh_entity("journal", entity_id)
        execute("INSERT INTO publication_catalog_meta(key,value) VALUES('projection_version','2')"
                " ON CONFLICT(key) DO UPDATE SET value='2'")
    return len(entity_ids)


def ensure_catalog() -> int:
    """Версионированный backfill: обновляет проекцию после смены семантики M3."""
    if scalar("SELECT value FROM publication_catalog_meta WHERE key='projection_version'") == "2":
        return 0
    if query_one("SELECT 1 FROM publication_claims WHERE entity_type='journal' AND status='active' LIMIT 1"):
        return rebuild_all()
    execute("INSERT INTO publication_catalog_meta(key,value) VALUES('projection_version','2')"
            " ON CONFLICT(key) DO UPDATE SET value='2'")
    return 0


def _doaj_resolution(resolutions: dict[str, dict], entity_id: str) -> dict:
    explicit = resolutions.get("doaj_listed")
    if explicit:
        return explicit
    claims = [claim for claim in _active_claims(entity_id) if claim["source_id"] == "doaj"]
    if not claims:
        return _resolution(entity_id, "doaj_listed", None)
    chosen = sorted(claims, key=lambda row: (
        int(row.get("source_priority") or 0),
        _parse_time(row.get("retrieved_at")) or datetime.min.replace(tzinfo=timezone.utc),
    ), reverse=True)[0]
    derived = dict(chosen)
    derived["value"] = True
    status = "stale" if chosen["freshness"] == "stale" else "single_source"
    return _resolution(entity_id, "doaj_listed", derived, claims,
                       sorted({row["source_id"] for row in claims}), status)


def _combined_cell(resolutions: dict[str, dict], fields: Iterable[str], entity_id: str) -> dict:
    selected = [resolutions[field] for field in fields if field in resolutions]
    if not selected:
        return {"value": None, "status": "missing", "freshness": "unknown", "conflict": False,
                "source_count": 0, "sources": [], "claim_id": None}
    value = {item["field"]: item["value"] for item in selected}
    sources = sorted({source for item in selected for source in item["sources"]})
    if any(item["conflict"] for item in selected):
        status = "conflict"
    elif any(item["freshness"] == "stale" for item in selected):
        status = "stale"
    elif len(sources) >= 2:
        status = "confirmed"
    else:
        status = "single_source"
    provenance = []
    for item in selected:
        provenance.extend(item["claims"])
    return {"value": value, "status": status,
            "freshness": "stale" if status == "stale" else selected[0]["freshness"],
            "conflict": status == "conflict", "source_count": len(sources), "sources": sources,
            "claim_id": selected[0]["claim_id"], "claims": provenance}


def _indexing_matrix(resolutions: dict[str, dict], entity_id: str) -> list[dict]:
    matrix = []
    for key, fields in INDEXING_FIELDS.items():
        cell = (_doaj_resolution(resolutions, entity_id) if key == "doaj"
                else _combined_cell(resolutions, fields, entity_id))
        matrix.append({"key": key, "title": INDEXING_TITLES[key], **cell})
    return matrix


def _extract_apc(value: Any) -> dict | None:
    if value is None or value == "":
        return None
    if isinstance(value, list):
        for item in value:
            parsed = _extract_apc(item)
            if parsed:
                return parsed
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        number = float(value)
        return {"value": number, "currency": None} if math.isfinite(number) and number >= 0 else None
    if isinstance(value, dict):
        charge = value.get("charge") if isinstance(value.get("charge"), dict) else value
        raw = charge.get("value", charge.get("amount", charge.get("price", value.get("value"))))
        currency = charge.get("currency", value.get("currency"))
        try:
            number = float(raw)
        except (TypeError, ValueError):
            return None
        if not math.isfinite(number) or number < 0:
            return None
        return {"value": number, "currency": str(currency).upper() if currency else None}
    return None


def _extract_apc_options(value: Any) -> list[dict]:
    if isinstance(value, list):
        result = []
        for item in value:
            result.extend(_extract_apc_options(item))
        return result
    parsed = _extract_apc(value)
    return [parsed] if parsed else []


def _apc_options(resolutions: dict[str, dict]) -> list[dict]:
    options = []
    for field in ("apc", "apc_prices"):
        resolution = resolutions.get(field)
        if not resolution:
            continue
        for parsed in _extract_apc_options(resolution.get("value")):
            options.append({"field": field, "resolution": resolution, **parsed})
    return options


def _select_apc(options: list[dict], currency: str) -> dict | None:
    if not options:
        return None
    if currency:
        return next((option for option in options
                     if (option.get("currency") or "").upper() == currency.upper()), None)
    return options[0]


def _apc_resolution(resolutions: dict[str, dict]) -> dict | None:
    options = _apc_options(resolutions)
    return options[0]["resolution"] if options else None


def _converted_apc(options: list[dict]) -> dict:
    from ..services import publication_currency
    converted = []
    for option in options:
        result = publication_currency.convert(option.get("value"), option.get("currency"), "RUB")
        converted.append({"field": option["field"], "original": option,
                          "result": result})
    return {"to": "RUB", "options": converted,
            "usable": any(item["result"].get("usable") for item in converted)}


def _oa_evidence(resolutions: dict[str, dict], entity_id: str | None = None) -> list[dict]:
    evidence = []
    for field in ("is_oa", "is_in_doaj", "doaj_listed", "license"):
        resolution = resolutions.get(field)
        if resolution and (resolution.get("value") is True or field == "license"):
            evidence.append(resolution)
    if entity_id and "doaj_listed" not in resolutions:
        derived = _doaj_resolution(resolutions, entity_id)
        if derived.get("value") is True:
            evidence.append(derived)
    return evidence


def _review_days(value: Any) -> float | None:
    if value is None:
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value) if math.isfinite(float(value)) and value >= 0 else None
    if isinstance(value, dict):
        for key, multiplier in (("days", 1), ("weeks", 7), ("months", 30.4375)):
            if key in value:
                try:
                    number = float(value[key]) * multiplier
                    return number if math.isfinite(number) and number >= 0 else None
                except (TypeError, ValueError):
                    return None
        return None
    text = str(value).lower().replace(",", ".")
    match = re.search(r"(\d+(?:\.\d+)?)\s*(day|days|дн|день|week|weeks|нед|month|months|мес)", text)
    if not match:
        return None
    number = float(match.group(1))
    unit = match.group(2)
    if unit.startswith("week") or unit == "нед":
        number *= 7
    elif unit.startswith("month") or unit == "мес":
        number *= 30.4375
    return number


def _oa_value(resolutions: dict[str, dict], entity_id: str | None = None) -> bool:
    for field in ("is_oa", "is_in_doaj", "doaj_listed"):
        if resolutions.get(field, {}).get("value") is True:
            return True
    if entity_id and _doaj_resolution(resolutions, entity_id).get("value") is True:
        return True
    return bool(resolutions.get("license", {}).get("value"))


def _risk_signals(resolutions: dict[str, dict]) -> list[dict]:
    signals = []
    risk = resolutions.get("risk_signal", {}).get("value")
    for item in risk if isinstance(risk, list) else ([risk] if risk else []):
        if isinstance(item, dict):
            signals.append({"kind": item.get("kind", "risk"), "evidence": item,
                            "status": "requires_manual_review"})
        else:
            signals.append({"kind": "risk", "evidence": item, "status": "requires_manual_review"})
    for field, source in (("scopus_status", "Scopus"), ("wos_status", "Web of Science")):
        if str(resolutions.get(field, {}).get("value") or "").lower() == "discontinued":
            signals.append({"kind": "discontinued", "source": source,
                            "evidence": resolutions[field], "status": "hard_block_for_kpi"})
    return signals


def _badges(resolutions: dict[str, dict], indexing: list[dict], risks: list[dict]) -> list[str]:
    badges = []
    if any(item["conflict"] for item in resolutions.values()):
        badges.append("conflict")
    if any(item["freshness"] == "stale" for item in resolutions.values()):
        badges.append("stale")
    if any(item["status"] == "confirmed" for item in indexing):
        badges.append("indexing_confirmed_2_sources")
    elif any(item["status"] == "single_source" for item in indexing):
        badges.append("indexing_single_source")
    if risks:
        badges.append("risk_signals")
    return badges


def _summary(row, resolutions: dict[str, dict]) -> dict:
    entity_id = row["id"]
    indexing = _indexing_matrix(resolutions, entity_id)
    apc_options = _apc_options(resolutions)
    apc = apc_options[0]["resolution"] if apc_options else None
    review = resolutions.get("review_days") or resolutions.get("review_time_days")
    timeline = resolutions.get("publication_time")
    risks = _risk_signals(resolutions)
    return {
        "id": entity_id, "title": row["title"], "issn_primary": row["issn_primary"],
        "issn_electronic": row["issn_electronic"], "publisher": row["publisher"],
        "country": row["country"], "language": row["language"], "updated_at": row["updated_at"],
        "indexing": indexing,
        "metrics": {field: resolutions[field] for field in
                    ("sjr", "sjr_year", "quartile", "subject_area", "h_index", "summary_stats")
                    if field in resolutions},
        "apc": {"resolution": apc,
                "parsed": {"value": apc_options[0]["value"],
                           "currency": apc_options[0]["currency"]} if apc_options else None,
                "options": [{"field": option["field"], "value": option["value"],
                             "currency": option["currency"],
                             "claim_id": option["resolution"].get("claim_id"),
                             "source_id": option["resolution"].get("source_id")}
                            for option in apc_options],
                "converted": _converted_apc(apc_options)},
        "oa": {"is_oa": _oa_value(resolutions, entity_id),
               "evidence": _oa_evidence(resolutions, entity_id),
               "license": resolutions.get("license"), "waiver": resolutions.get("waiver"),
               "is_in_doaj": resolutions.get("is_in_doaj")},
        "review": {"resolution": review, "days": _review_days(review["value"]) if review else None,
                   "process": resolutions.get("review_process")},
        "timeline": {"publication_time": timeline},
        "risk_signals": risks, "badges": _badges(resolutions, indexing, risks),
    }


def get_journal(journal_id: str) -> dict:
    journal_id = _canonical_openalex_id(journal_id)
    row = query_one("SELECT * FROM publication_journals WHERE id=?", (journal_id,))
    if row is None:
        raise JournalNotFound(journal_id)
    resolutions = _resolutions(journal_id)
    summary = _summary(dict(row), resolutions)
    identifiers = [dict(item) for item in query(
        "SELECT * FROM publication_journal_identifiers WHERE journal_id=? ORDER BY scheme,value",
        (journal_id,))]
    subjects = [dict(item) for item in query(
        "SELECT * FROM publication_journal_subjects WHERE journal_id=? ORDER BY scheme,code,label",
        (journal_id,))]
    summary.update({
        "identifiers": identifiers, "subjects": subjects,
        "transparency": {field: resolutions[field] for field in
                         ("review_process", "preservation", "editorial_board_url",
                          "peer_review_policy_url", "ethics_url", "data_availability_url")
                         if field in resolutions},
        "fields": resolutions,
    })
    return summary


def _fts_query(value: str, expand_terms: bool = False) -> str:
    if expand_terms:
        from ..services import publication_terms
        return publication_terms.fts_query(value)
    tokens = re.findall(r"[^\W_]+", value or "", flags=re.UNICODE)
    return " AND ".join(f'"{token}"*' for token in tokens[:20])


def search_journals(*, q: str = "", vak_code: str = "", asjc: str = "", quartile: str = "",
                    oa: bool | None = None, max_apc: float | None = None,
                    apc_currency: str = "EUR", max_review_days: float | None = None,
                    country: str = "", language: str = "",
                    sort: str = "title", expand_terms: bool = False,
                    limit: int = 50, offset: int = 0) -> dict:
    clauses = ["1=1"]
    params: list[Any] = []
    fts = _fts_query(q, expand_terms)
    if fts:
        clauses.append("j.id IN (SELECT id FROM publication_journal_fts"
                       " WHERE publication_journal_fts MATCH ?)")
        params.append(fts)
    if vak_code:
        clauses.append("EXISTS(SELECT 1 FROM publication_journal_subjects s"
                       " WHERE s.journal_id=j.id AND s.scheme='VAK' AND s.code=?)")
        params.append(_code(vak_code))
    if asjc:
        clauses.append("EXISTS(SELECT 1 FROM publication_journal_subjects s"
                       " WHERE s.journal_id=j.id AND s.scheme='ASJC' AND s.code=?)")
        params.append(_code(asjc))
    rows = [dict(row) for row in query(
        "SELECT j.* FROM publication_journals j WHERE " + " AND ".join(clauses)
        + " ORDER BY j.title", tuple(params))]
    items = []
    for row in rows:
        if country and country.strip().casefold() not in {
                value.strip().casefold() for value in (row.get("country") or "").split(";") if value.strip()}:
            continue
        if language and language.strip().casefold() not in {
                value.strip().casefold() for value in (row.get("language") or "").split(";") if value.strip()}:
            continue
        resolutions = _resolutions(row["id"])
        if quartile and str(resolutions.get("quartile", {}).get("value") or "").casefold() \
                != quartile.strip().casefold():
            continue
        if oa is True and not _oa_value(resolutions, row["id"]):
            continue
        apc_options = _apc_options(resolutions)
        apc = _select_apc(apc_options, apc_currency)
        if max_apc is not None and (apc is None or apc["value"] > max_apc):
            continue
        review = resolutions.get("review_days") or resolutions.get("review_time_days")
        days = _review_days(review["value"]) if review else None
        if max_review_days is not None and (days is None or days > max_review_days):
            continue
        summary = _summary(row, resolutions)
        if apc:
            summary["apc"]["parsed"] = {"value": apc["value"], "currency": apc["currency"]}
            summary["apc"]["selected_field"] = apc["field"]
        summary["_newest"] = max((_parse_time(claim["retrieved_at"]) or datetime.min.replace(
            tzinfo=timezone.utc) for claim in _active_claims(row["id"])), default=datetime.min.replace(
                tzinfo=timezone.utc))
        summary["_apc"] = apc["value"] if apc else math.inf
        summary["_apc_match"] = apc is not None
        summary["_review"] = days if days is not None else math.inf
        items.append(summary)
    if sort == "newest":
        items.sort(key=lambda item: item["_newest"], reverse=True)
    elif sort == "apc":
        items.sort(key=lambda item: (0 if item["_apc_match"] else 1,
                                     item["_apc"] if item["_apc_match"] else math.inf,
                                     item["title"].casefold()))
    elif sort == "review":
        items.sort(key=lambda item: (item["_review"], item["title"].casefold()))
    else:
        items.sort(key=lambda item: item["title"].casefold())
    total = len(items)
    for item in items:
        for key in ("_newest", "_apc", "_apc_match", "_review"):
            item.pop(key, None)
    return {"items": items[offset:offset + limit], "total": total,
            "limit": limit, "offset": offset, "sort": sort,
            "note": "Сортировка не является рейтингом. APC сравнивается только в одной валюте; "
                    "конвертация по курсу ЦБ доступна в карточке через M6."}


def filters() -> dict:
    subjects = [dict(row) for row in query(
        "SELECT scheme,code,label FROM publication_journal_subjects"
        " WHERE scheme IN ('VAK','ASJC') ORDER BY scheme,code")]
    quartiles: set[str] = set()
    currencies: set[str] = set()
    countries: set[str] = set()
    languages: set[str] = set()
    for row in query("SELECT id,country,language FROM publication_journals"):
        resolutions = _resolutions(row["id"])
        quartiles.update(_flatten(resolutions.get("quartile", {}).get("value")))
        for option in _apc_options(resolutions):
            if option["currency"]:
                currencies.add(option["currency"])
        countries.update(value.strip() for value in (row["country"] or "").split(";") if value.strip())
        languages.update(value.strip() for value in (row["language"] or "").split(";") if value.strip())
    return {
        "vak_codes": [{"code": row["code"], "label": row["label"]} for row in subjects
                      if row["scheme"] == "VAK"],
        "asjc_codes": [{"code": row["code"], "label": row["label"]} for row in subjects
                       if row["scheme"] == "ASJC"],
        "quartiles": sorted(quartiles),
        "currencies": sorted(currencies),
        "countries": sorted(countries),
        "languages": sorted(languages),
    }


def _comparison_oa_cell(journal: dict) -> dict:
    combined = _combined_cell(journal["fields"],
                              ("license", "waiver", "is_oa", "is_in_doaj", "doaj_listed"),
                              journal["id"])
    evidence = journal.get("oa", {}).get("evidence", [])
    if combined["status"] == "missing" and not evidence:
        return combined
    claims = {claim["id"]: claim for claim in combined.get("claims", [])}
    for resolution in evidence:
        for claim in resolution.get("claims", []):
            claims[claim["id"]] = claim
    sources = sorted({claim["source_id"] for claim in claims.values()})
    stale = any(claim["freshness"] == "stale" for claim in claims.values())
    conflict = any(resolution.get("conflict") for resolution in evidence) or combined["conflict"]
    status = "conflict" if conflict else "stale" if stale else "confirmed" if len(sources) >= 2 else "single_source"
    value = dict(combined.get("value") or {})
    value["is_oa"] = journal.get("oa", {}).get("is_oa", False)
    return {"value": value, "status": status, "freshness": "stale" if stale else "fresh",
            "conflict": conflict, "source_count": len(sources), "sources": sources,
            "claim_id": next(iter(claims), None), "claims": list(claims.values())}


def _comparison_risk_cell(journal: dict) -> dict:
    claims = {}
    conflict = False
    for field in ("risk_signal", "scopus_status", "wos_status"):
        resolution = journal["fields"].get(field)
        if not resolution:
            continue
        conflict = conflict or resolution["conflict"]
        for claim in resolution.get("claims", []):
            claims[claim["id"]] = claim
    sources = sorted({claim["source_id"] for claim in claims.values()})
    stale = any(claim["freshness"] == "stale" for claim in claims.values())
    status = "conflict" if conflict else "stale" if stale else "signals" if journal["risk_signals"] else "missing"
    return {"value": journal["risk_signals"], "status": status,
            "freshness": "stale" if stale else "fresh" if claims else "unknown",
            "conflict": conflict, "source_count": len(sources), "sources": sources,
            "claim_id": next(iter(claims), None), "claims": list(claims.values())}


def compare_journals(journal_ids: list[str]) -> dict:
    if len(set(journal_ids)) != len(journal_ids):
        raise ValueError("Журналы в сравнении не должны повторяться")
    ids = list(journal_ids)
    if not 2 <= len(ids) <= 4:
        raise ValueError("Для сравнения нужно от 2 до 4 уникальных журналов")
    journals = [get_journal(journal_id) for journal_id in ids]
    criteria = [
        ("vak", "ВАК", INDEXING_FIELDS["vak"]),
        ("scopus", "Scopus", INDEXING_FIELDS["scopus"]),
        ("wos", "Web of Science", INDEXING_FIELDS["wos"]),
        ("rcsi", "Белый список / РЦСИ", INDEXING_FIELDS["rcsi"]),
        ("doaj", "DOAJ", INDEXING_FIELDS["doaj"]),
        ("sjr", "SJR", ("sjr", "sjr_year")),
        ("quartile", "Квартиль", ("quartile", "subject_area")),
        ("apc", "APC", ("apc", "apc_prices")),
        ("oa", "Открытый доступ", ("license", "waiver", "is_oa", "is_in_doaj", "doaj_listed")),
        ("review", "Сроки рецензирования", ("review_days", "review_time_days", "review_process")),
        ("timeline", "Публикационный цикл", ("publication_time",)),
        ("publisher", "Издатель", ("publisher",)),
        ("country", "Страна", ("country", "country_code")),
        ("language", "Язык", ("language",)),
        ("risks", "Риск-сигналы", ("risk_signal", "scopus_status", "wos_status")),
    ]
    rows = []
    for key, title, fields in criteria:
        cells = {}
        for journal in journals:
            if key == "doaj":
                cell = _doaj_resolution(journal["fields"], journal["id"])
            elif key == "oa":
                cell = _comparison_oa_cell(journal)
            elif key == "risks":
                cell = _comparison_risk_cell(journal)
            else:
                cell = _combined_cell(journal["fields"], fields, journal["id"])
            cells[journal["id"]] = cell
        rows.append({"key": key, "title": title, "cells": cells})
    return {"journals": [{"id": item["id"], "title": item["title"]} for item in journals],
            "criteria": rows,
            "note": "Сравнение не сводится к одному индексу и не содержит общего балла. "
                    "Каждое значение показывает источник, дату, свежесть и конфликт."}
