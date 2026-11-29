# -*- coding: utf-8 -*-
"""M10: аналитика публикационного портфеля и выгрузка с provenance.

Отчёт только читает данные закрытой зоны. Он собирает:

* портфель рукописей по статусу, журналу, году публикации, гранту и проекту;
* готовность к compliance по последнему отчёту каждой рукописи;
* APC-экспозицию по цитате M7 (``publication_finance.quote``), fail-closed:
  неизвестная ставка/валюта не заменяется нулём, а исключается с причиной;
* покрытие provenance: DOI, журнал, версия, индексация с evidence и
  индексация, подкреплённая активным publication-claim;
* знаменатели и ``as_of``, чтобы доли не трактовались произвольно.

Выгрузка CSV/XLSX ограничена ``MAX_EXPORT_ROWS`` строками рукописей; факт
усечения возвращается в ответе и пишется в журнал аудита.
"""
from __future__ import annotations

import csv
import io
from datetime import datetime, timezone
from typing import Any

from openpyxl import Workbook
from openpyxl.utils import get_column_letter

from .. import audit
from ..access import AccessDenied, Actor
from ..db import query
from ..domain.taxonomy import (
    ROLE_COUNCIL, ROLE_PRORECTOR, ROLE_RECTOR, ROLE_SECRETARY, ROLE_SYSADMIN,
)
from ..services import publication_finance, publication_journals
from ..services.publication_lifecycle import STATUS_TITLES
from ..utils import csv_safe

VIEW_ROLES = {ROLE_SECRETARY, ROLE_PRORECTOR, ROLE_RECTOR, ROLE_COUNCIL, ROLE_SYSADMIN}

#: Потолок строк рукописей в одной выгрузке. Агрегаты при этом считаются по
#: полному набору, а факт усечения явно указывается в ответе.
MAX_EXPORT_ROWS = 5000

COMPLIANCE_TITLES = {
    "passed": "Пройден",
    "failed": "Провален",
    "manual_review": "Ручная проверка",
    "no_report": "Нет отчёта",
}

PROVENANCE_SHEET = "Provenance"

CSV_HEADERS = [
    "ID рукописи",
    "Название",
    "Статус",
    "Журнал",
    "Название журнала",
    "Год",
    "Грант",
    "Проект",
    "DOI",
    "Версия",
    "Compliance",
    "Compliance от",
    "APC, RUB",
    "APC статус",
    "APC причина",
    "Индексация подтверждена",
    "Claims-backed индексация",
]

CSV_KEYS = [
    "manuscript_id",
    "title",
    "status_title",
    "journal_id",
    "journal_title",
    "year",
    "grant_id",
    "project_id",
    "doi",
    "version_id",
    "compliance_status_title",
    "compliance_at",
    "apc_net_rub",
    "apc_state",
    "apc_reason",
    "indexing_evidence",
    "claims_backed_indexing",
]


def _require_view(actor: Actor) -> None:
    if not actor.global_roles & VIEW_ROLES:
        raise AccessDenied("Аналитика публикаций доступна руководящим ролям и секретарю",
                           required=sorted(VIEW_ROLES))


require_view = _require_view


def _iso_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _year(value: str | None) -> str:
    text = str(value or "").strip()
    return text[:4] if len(text) >= 4 and text[:4].isdigit() else "unknown"


def _empty_to_none(value: Any) -> Any:
    return None if value in (None, "") else value


def _doi_entity(doi: str | None) -> str | None:
    """Нормализовать DOI к ключу publication-claim: ``doi:<lower>``."""
    text = str(doi or "").strip().lower()
    for prefix in ("https://doi.org/", "http://doi.org/",
                   "https://dx.doi.org/", "http://dx.doi.org/", "doi:"):
        if text.startswith(prefix):
            text = text[len(prefix):]
            break
    return f"doi:{text}" if text else None


def _latest_compliance_reports() -> dict[str, dict]:
    """Последний отчёт по каждой рукописи: created_at, затем rowid."""
    rows = query(
        "SELECT r.* FROM publication_compliance_reports r"
        " WHERE r.rowid = (SELECT r2.rowid FROM publication_compliance_reports r2"
        "   WHERE r2.manuscript_id=r.manuscript_id"
        "   ORDER BY r2.created_at DESC, r2.rowid DESC LIMIT 1)"
    )
    return {row["manuscript_id"]: dict(row) for row in rows}


def _manuscript_versions() -> dict[str, str]:
    """Последняя версия каждой рукописи: manuscript_id -> version_id."""
    versions: dict[str, str] = {}
    for row in query(
            "SELECT manuscript_id,id FROM publication_manuscript_versions"
            " ORDER BY manuscript_id, version_no DESC"):
        versions.setdefault(row["manuscript_id"], row["id"])
    return versions


def _publication_claim_entities() -> set[str]:
    """entity_id активных claims о публикациях (ключ вида ``doi:<doi>``)."""
    return {row["entity_id"] for row in query(
        "SELECT DISTINCT entity_id FROM publication_claims"
        " WHERE entity_type='publication' AND status='active'")}


def _journal_titles() -> dict[str, str]:
    return {row["id"]: row["title"] for row in query(
        "SELECT id,title FROM publication_journals")}


def _grant_titles() -> dict[str, dict]:
    return {row["id"]: dict(row) for row in query(
        "SELECT id,title,funder FROM grants")}


def _project_titles() -> dict[str, dict]:
    return {row["id"]: dict(row) for row in query(
        "SELECT id,code,title FROM projects")}


def _apc_quote(journal_id: str, grant_id: str | None,
               cache: dict[tuple[str, str | None], dict]) -> dict:
    """Цитата M7 с кэшированием по паре (журнал, грант)."""
    key = (journal_id, grant_id)
    if key in cache:
        return cache[key]
    try:
        result = {"ok": True, "quote": publication_finance.quote(journal_id, grant_id)}
    except publication_finance.FinanceError as exc:
        result = {"ok": False, "reason": "grant_not_found", "detail": str(exc)}
    except publication_journals.JournalNotFound:
        result = {"ok": False, "reason": "journal_not_found"}
    cache[key] = result
    return result


def _apc_state(quote: dict) -> tuple[str, float | None, str | None]:
    """Состояние APC для экспозиции: priced | unknown + причина.

    Сумма исключается, только если неизвестна ставка/курс или условие
    waiver/agreement не выражается числом. Неизвестный потолок гранта не делает
    сам APC неизвестным: ``net_rub`` от бюджета не зависит.
    """
    net = quote.get("net_rub")
    if net is None:
        return "unknown", None, quote.get("reason") or "apc_conversion_unavailable"
    waiver_manual = (quote.get("waiver") or {}).get("status") == "manual"
    agreement_manual = (quote.get("agreement") or {}).get("status") == "manual"
    if waiver_manual or agreement_manual:
        return "unknown", None, "manual_discount_condition"
    return "priced", float(net), None


def _aggregate(items: list[dict], key: str) -> list[dict]:
    buckets: dict[Any, dict] = {}
    for item in items:
        value = item.get(key)
        bucket = buckets.get(value)
        if bucket is None:
            bucket = {key: value, "count": 0, "published": 0}
            buckets[value] = bucket
        bucket["count"] += 1
        bucket["published"] += int(item.get("status") in {"published", "indexed"})
    return sorted(buckets.values(), key=lambda bucket: (-bucket["count"], str(bucket[key])))


def _collect() -> tuple[dict, list[dict]]:
    as_of = _iso_now()
    manuscripts = [dict(row) for row in query(
        "SELECT id,title,status,journal_id,project_id,grant_id,doi,published_at,"
        "created_at,current_version_id,indexing_evidence,article_type,language"
        " FROM publication_manuscripts ORDER BY created_at, id")]
    journals = _journal_titles()
    grants = _grant_titles()
    projects = _project_titles()
    latest_reports = _latest_compliance_reports()
    versions = _manuscript_versions()
    with_versions = set(versions)
    claim_entities = _publication_claim_entities()

    # --- портфель -----------------------------------------------------------
    by_status = _aggregate(manuscripts, "status")
    for item in by_status:
        item["title"] = STATUS_TITLES.get(item["status"], item["status"])

    by_journal = _aggregate(manuscripts, "journal_id")
    for item in by_journal:
        item["title"] = journals.get(item["journal_id"])
        item["journal_title"] = item["title"]

    by_year = _aggregate(
        [dict(item, year=_year(item.get("published_at"))) for item in manuscripts], "year")

    by_grant = _aggregate(manuscripts, "grant_id")
    for item in by_grant:
        grant = grants.get(item["grant_id"]) if item["grant_id"] else None
        item["title"] = grant["title"] if grant else None
        item["funder"] = grant["funder"] if grant else None

    by_project = _aggregate(manuscripts, "project_id")
    for item in by_project:
        project = projects.get(item["project_id"]) if item["project_id"] else None
        item["code"] = project["code"] if project else None
        item["title"] = project["title"] if project else None

    # --- compliance ---------------------------------------------------------
    compliance_counts = {key: 0 for key in COMPLIANCE_TITLES}
    blockers = warnings = infos = 0
    for manuscript in manuscripts:
        report = latest_reports.get(manuscript["id"])
        if report is None:
            manuscript["compliance_status"] = "no_report"
            manuscript["compliance_at"] = None
            compliance_counts["no_report"] += 1
            continue
        manuscript["compliance_status"] = report["status"]
        manuscript["compliance_at"] = report["created_at"]
        compliance_counts[report["status"]] += 1
        blockers += int(report.get("blocker_count") or 0)
        warnings += int(report.get("warning_count") or 0)
        infos += int(report.get("info_count") or 0)

    total = len(manuscripts)
    reported = total - compliance_counts["no_report"]
    compliance = {
        "latest_reports": reported,
        "no_report": compliance_counts["no_report"],
        "passed": compliance_counts["passed"],
        "failed": compliance_counts["failed"],
        "manual_review": compliance_counts["manual_review"],
        "blockers": blockers,
        "warnings": warnings,
        "infos": infos,
        "ready_share_of_total": round(compliance_counts["passed"] / total, 4) if total else None,
        "ready_share_of_reported": (
            round(compliance_counts["passed"] / reported, 4) if reported else None),
        "by_status": [
            {"status": key, "title": title, "count": compliance_counts[key]}
            for key, title in COMPLIANCE_TITLES.items()
        ],
    }

    # --- APC ----------------------------------------------------------------
    apc_total = 0
    apc_priced = 0
    apc_net_total = 0.0
    apc_reasons: dict[str, int] = {}
    decision_counts: dict[str, int] = {}
    quote_cache: dict[tuple[str, str | None], dict] = {}
    for manuscript in manuscripts:
        journal_id = manuscript["journal_id"]
        if not journal_id:
            continue
        apc_total += 1
        result = _apc_quote(journal_id, manuscript["grant_id"], quote_cache)
        if not result["ok"]:
            state, net, reason = "unknown", None, result["reason"]
            decision = "unknown"
            detail = None
            decision_counts[decision] = decision_counts.get(decision, 0) + 1
        else:
            quote = result["quote"]
            decision = quote.get("decision") or "unknown"
            decision_counts[decision] = decision_counts.get(decision, 0) + 1
            state, net, reason = _apc_state(quote)
            detail = quote
        if state == "priced" and net is not None:
            apc_priced += 1
            apc_net_total += net
        else:
            key = reason or "unknown"
            apc_reasons[key] = apc_reasons.get(key, 0) + 1
        manuscript["apc_state"] = state
        manuscript["apc_net_rub"] = net
        manuscript["apc_reason"] = reason
        manuscript["apc_decision"] = decision
        manuscript["apc_decision_reason"] = detail.get("reason") if detail else None

    apc = {
        "currency": "RUB",
        "with_journal": apc_total,
        "priced": apc_priced,
        "unknown": apc_total - apc_priced,
        "total_net_rub": round(apc_net_total, 2),
        "reasons": dict(sorted(apc_reasons.items())),
        "by_decision": dict(sorted(decision_counts.items())),
        "note": "Суммы — оценка APC по цитате M7 в RUB, не бухгалтерская задолженность. "
                "Неизвестная ставка/валюта и ручные условия waiver исключены с причиной.",
    }

    # --- provenance ---------------------------------------------------------
    indexed = [item for item in manuscripts if item["status"] == "indexed"]
    indexed_with_evidence = [item for item in indexed if str(item.get("indexing_evidence") or "").strip()]
    claims_backed: list[str] = []
    for item in indexed_with_evidence:
        entity = _doi_entity(item.get("doi"))
        if entity and entity in claim_entities:
            claims_backed.append(item["id"])
    provenance = {
        "total": total,
        "with_doi": sum(1 for item in manuscripts if str(item.get("doi") or "").strip()),
        "with_journal": sum(1 for item in manuscripts if item.get("journal_id")),
        "with_version": sum(1 for item in manuscripts
                            if item.get("current_version_id") or item["id"] in with_versions),
        "indexed": len(indexed),
        "indexed_with_evidence": len(indexed_with_evidence),
        "claims_backed_indexing": len(claims_backed),
    }

    # --- качество данных ----------------------------------------------------
    data_quality = {
        "manuscripts": total,
        "missing_journal": sum(1 for item in manuscripts if not item.get("journal_id")),
        "missing_grant": sum(1 for item in manuscripts if not item.get("grant_id")),
        "missing_project": sum(1 for item in manuscripts if not item.get("project_id")),
        "missing_doi": total - provenance["with_doi"],
        "missing_version": total - provenance["with_version"],
        "no_compliance_report": compliance_counts["no_report"],
        "apc_unpriced": apc_total - apc_priced,
    }

    denominators = {
        "portfolio": "все строки publication_manuscripts",
        "compliance_latest": "последний publication_compliance_reports по created_at, rowid на рукопись; "
                             "отсутствие отчёта не считается готовностью",
        "compliance_ready": "passed / все рукописи (ready_share_of_total) и passed / рукописи с отчётом "
                            "(ready_share_of_reported)",
        "year": "год из published_at; при отсутствии — unknown",
        "apc_total": "рукописи с journal_id",
        "apc_priced": "цитата M7 даёт net_rub, а waiver/agreement выражены числом; "
                      "неизвестные ставки/курсы и ручные условия исключены",
        "provenance_doi": "непустой doi",
        "provenance_journal": "непустой journal_id",
        "provenance_version": "current_version_id или хотя бы одна версия рукописи",
        "claims_backed_indexing": "status=indexed, есть indexing_evidence, DOI и активный claim "
                                  "entity_type='publication' с entity_id='doi:<нормализованный doi>'",
    }

    report = {
        "as_of": as_of,
        "total_manuscripts": total,
        "published": sum(1 for item in manuscripts if item["status"] in {"published", "indexed"}),
        "indexed": len(indexed),
        "by_status": by_status,
        "by_journal": by_journal,
        "by_year": by_year,
        "by_grant": by_grant,
        "by_project": by_project,
        "compliance": compliance,
        "apc": apc,
        "provenance": provenance,
        "data_quality": data_quality,
        "denominators": denominators,
        "note": "Аналитика по данным реестра. APC — оценка по M7, а не потраченная сумма; "
                "отсутствие отчёта compliance не означает готовность; "
                "связи с грантом/проектом не восстанавливаются догадками.",
    }

    rows: list[dict] = []
    for manuscript in manuscripts:
        grant = grants.get(manuscript["grant_id"]) if manuscript["grant_id"] else None
        project = projects.get(manuscript["project_id"]) if manuscript["project_id"] else None
        doi = str(manuscript.get("doi") or "").strip()
        rows.append({
            "manuscript_id": manuscript["id"],
            "title": manuscript["title"],
            "status_title": STATUS_TITLES.get(manuscript["status"], manuscript["status"]),
            "journal_id": manuscript.get("journal_id"),
            "journal_title": journals.get(manuscript.get("journal_id")),
            "year": _year(manuscript.get("published_at")),
            "grant_id": manuscript.get("grant_id"),
            "grant_title": grant["title"] if grant else None,
            "project_id": manuscript.get("project_id"),
            "project_title": project["title"] if project else None,
            "doi": doi or None,
            "version_id": manuscript.get("current_version_id")
                          or versions.get(manuscript["id"]),
            "compliance_status": manuscript.get("compliance_status", "no_report"),
            "compliance_status_title": COMPLIANCE_TITLES.get(
                manuscript.get("compliance_status", "no_report"), "Нет отчёта"),
            "compliance_at": manuscript.get("compliance_at"),
            "apc_net_rub": manuscript.get("apc_net_rub"),
            "apc_state": manuscript.get("apc_state", "not_applicable"),
            "apc_reason": manuscript.get("apc_reason"),
            "apc_decision": manuscript.get("apc_decision"),
            "apc_decision_reason": manuscript.get("apc_decision_reason"),
            "indexing_evidence": _empty_to_none(manuscript.get("indexing_evidence")),
            "claims_backed_indexing": "да" if manuscript["id"] in claims_backed else "нет",
        })
    return report, rows


def build_report() -> dict:
    """Собрать отчёт без записи в БД."""
    report, _rows = _collect()
    return report


def _csv_value(value: Any) -> Any:
    if value is None:
        return ""
    return csv_safe(value)


def render_csv(rows: list[dict]) -> bytes:
    """CSV с UTF-8 BOM, разделителем «;» и защитой от формул."""
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, delimiter=";", quoting=csv.QUOTE_MINIMAL)
    writer.writerow(CSV_HEADERS)
    for row in rows:
        writer.writerow([_csv_value(row.get(key)) for key in CSV_KEYS])
    return b"\xef\xbb\xbf" + buffer.getvalue().encode("utf-8")


def _xlsx_value(value: Any) -> Any:
    """openpyxl трактует строку с «=» как формулу: экранируем как в CSV."""
    return csv_safe(value) if value is not None else None


def _append_sheet(sheet, headers: list[str], rows: list[list[Any]]) -> None:
    sheet.append(headers)
    for row in rows:
        sheet.append([_xlsx_value(value) for value in row])
    for index, header in enumerate(headers, start=1):
        width = max(len(str(header)), 12)
        for row in rows[:200]:
            width = max(width, min(60, len(str(row[index - 1] or ""))))
        sheet.column_dimensions[get_column_letter(index)].width = min(width + 2, 60)
    sheet.freeze_panes = "A2"


def render_xlsx(report: dict, rows: list[dict], *, truncated: bool) -> bytes:
    workbook = Workbook()
    summary = workbook.active
    summary.title = "Сводка"

    summary_rows: list[list[Any]] = [
        ["as_of", report["as_of"], "момент формирования отчёта (UTC)"],
        ["Всего рукописей", report["total_manuscripts"], report["denominators"]["portfolio"]],
        ["Опубликовано / индексировано", report["published"], "status in published,indexed"],
        ["Индексировано", report["indexed"], "status = indexed"],
        ["Compliance: пройдено", report["compliance"]["passed"],
         report["denominators"]["compliance_ready"]],
        ["Compliance: провалено", report["compliance"]["failed"], "последний отчёт на рукопись"],
        ["Compliance: ручная проверка", report["compliance"]["manual_review"],
         "последний отчёт на рукопись"],
        ["Compliance: нет отчёта", report["compliance"]["no_report"],
         report["denominators"]["compliance_latest"]],
        ["APC: рукописей с журналом", report["apc"]["with_journal"],
         report["denominators"]["apc_total"]],
        ["APC: оценено, RUB", report["apc"]["total_net_rub"],
         report["denominators"]["apc_priced"]],
        ["APC: неизвестно", report["apc"]["unknown"],
         "исключено из суммы; причины — на листе APC"],
        ["Provenance: с DOI", report["provenance"]["with_doi"],
         report["denominators"]["provenance_doi"]],
        ["Provenance: с журналом", report["provenance"]["with_journal"],
         report["denominators"]["provenance_journal"]],
        ["Provenance: с версией", report["provenance"]["with_version"],
         report["denominators"]["provenance_version"]],
        ["Provenance: claims-backed индексация", report["provenance"]["claims_backed_indexing"],
         report["denominators"]["claims_backed_indexing"]],
        ["Строк выгружено", len(rows), f"потолок {MAX_EXPORT_ROWS}"],
        ["Усечено", "да" if truncated else "нет",
         "агрегаты посчитаны по полному набору"],
    ]
    _append_sheet(summary, ["Показатель", "Значение", "Правило / знаменатель"], summary_rows)

    portfolio = workbook.create_sheet("Портфель")
    _append_sheet(portfolio, CSV_HEADERS,
                  [[row.get(key) for key in CSV_KEYS] for row in rows])

    sections = workbook.create_sheet("Разрезы")
    section_rows: list[list[Any]] = []
    for key, title, label_key in (
        ("by_status", "Статус", "title"),
        ("by_journal", "Журнал", "journal_title"),
        ("by_year", "Год", "year"),
        ("by_grant", "Грант", "title"),
        ("by_project", "Проект", "title"),
    ):
        for item in report[key]:
            key_value = item.get("journal_id" if key == "by_journal"
                                 else "grant_id" if key == "by_grant"
                                 else "project_id" if key == "by_project"
                                 else "year" if key == "by_year" else "status")
            section_rows.append([title, key_value, item.get(label_key), item["count"],
                                 item["published"]])
    _append_sheet(sections, ["Разрез", "Ключ", "Название", "Всего", "Опубликовано"],
                  section_rows)

    apc_sheet = workbook.create_sheet("APC")
    apc_rows = [[row["manuscript_id"], row["title"], row["journal_id"],
                 row["journal_title"], row["apc_net_rub"], row["apc_state"],
                 row["apc_reason"], row["apc_decision"], row["apc_decision_reason"]]
                for row in rows if row.get("journal_id")]
    _append_sheet(apc_sheet, ["ID рукописи", "Название", "Журнал", "Название журнала",
                              "APC, RUB", "Статус", "Причина исключения",
                              "Решение M7", "Пояснение M7"], apc_rows)

    provenance = workbook.create_sheet(PROVENANCE_SHEET)
    provenance_rows = [
        ["as_of", "—", "время формирования отчёта", report["as_of"]],
        ["manuscripts", "publication_manuscripts", report["denominators"]["portfolio"],
         report["total_manuscripts"]],
        ["compliance", "publication_compliance_reports",
         report["denominators"]["compliance_latest"], report["compliance"]["latest_reports"]],
        ["apc", "M7 publication_finance.quote", report["denominators"]["apc_priced"],
         report["apc"]["priced"]],
        ["apc_unknown", "M7 publication_finance.quote", "исключено с причиной",
         report["apc"]["unknown"]],
        ["doi", "publication_manuscripts.doi", report["denominators"]["provenance_doi"],
         report["provenance"]["with_doi"]],
        ["journal", "publication_manuscripts.journal_id",
         report["denominators"]["provenance_journal"], report["provenance"]["with_journal"]],
        ["version", "publication_manuscript_versions",
         report["denominators"]["provenance_version"], report["provenance"]["with_version"]],
        ["claims_backed_indexing", "publication_claims (entity_type='publication')",
         report["denominators"]["claims_backed_indexing"],
         report["provenance"]["claims_backed_indexing"]],
        ["export_truncated", "—", f"потолок {MAX_EXPORT_ROWS} строк",
         "да" if truncated else "нет"],
        ["export_rows", "—", "выгружено строк", len(rows)],
        ["note", "—", report["note"], ""],
    ]
    _append_sheet(provenance, ["Раздел", "Источник", "Правило / знаменатель", "Значение"],
                  provenance_rows)

    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def build_export(actor: Actor, fmt: str) -> dict:
    """Собрать выгрузку и записать аудит. Возвращает содержимое и метаданные."""
    _require_view(actor)

    report, all_rows = _collect()
    truncated = len(all_rows) > MAX_EXPORT_ROWS
    rows = all_rows[:MAX_EXPORT_ROWS]
    if fmt == "csv":
        content = render_csv(rows)
        media_type = "text/csv; charset=utf-8"
    elif fmt == "xlsx":
        content = render_xlsx(report, rows, truncated=truncated)
        media_type = ("application/vnd.openxmlformats-officedocument"
                      ".spreadsheetml.sheet")
    else:
        raise ValueError("Поддерживаются только форматы csv и xlsx")

    audit.record(
        group_name=audit.GROUP_ADMIN,
        object_type="publication_analytics",
        object_id=None,
        action="Выгрузка аналитики публикаций",
        user_id=actor.id,
        user_login=actor.login,
        new_value={
            "format": fmt,
            "rows": len(rows),
            "total": len(all_rows),
            "truncated": truncated,
            "as_of": report["as_of"],
        },
    )
    return {
        "content": content,
        "media_type": media_type,
        "rows": len(rows),
        "total": len(all_rows),
        "truncated": truncated,
        "as_of": report["as_of"],
    }
