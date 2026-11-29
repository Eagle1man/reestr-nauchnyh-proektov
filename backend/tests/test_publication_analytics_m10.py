# -*- coding: utf-8 -*-
"""M10: аналитика публикационного портфеля и provenance-aware выгрузка."""
from __future__ import annotations

import csv
import hashlib
import io
import json

from openpyxl import load_workbook

from app.db import execute, query, query_one, scalar
from app.services import publication_analytics
from app.utils import new_id, now_iso
from test_publication_intelligence_m6 import add_currency_claim
from test_publication_journals_m3 import add_claims

JOURNAL_A = "issn:22190279"
JOURNAL_B = "issn:22190287"


def create_manuscript(api, users, title: str, **extra):
    payload = {
        "title": title,
        "double_blind": False,
        "authors": [users["leader1"].person_id],
        **extra,
    }
    response = api.post("/api/publication-cycle/manuscripts", login="leader1", json=payload)
    assert response.status_code == 201, response.text
    return response.json()


def create_grant(api, funding_max: int = 200_000) -> str:
    response = api.post("/api/grants", login="secretary", json={
        "funder": "M10 Fund", "title": "Analytics grant", "deadline_at": "2027-12-31",
        "status": "open", "funding_max": funding_max, "currency": "RUB",
    })
    assert response.status_code == 201, response.text
    return response.json()["id"]


def seed_journals(api) -> None:
    add_claims(api, "m10-journal-source", JOURNAL_A, {
        "title": "Analytics Journal",
        "apc": {"charge": {"value": 1000, "currency": "EUR"}},
        "review_days": 30,
    })
    add_claims(api, "m10-journal-source-b", JOURNAL_B, {
        "title": "No Rate Journal",
        "apc": {"charge": {"value": 500, "currency": "USD"}},
        "review_days": 45,
    })


def seed_requirement_set(journal_id: str) -> str:
    now = now_iso()
    source_id = "m10-compliance-source"
    execute(
        "INSERT OR IGNORE INTO publication_sources"
        " (id,title,base_url,docs_url,priority,auth_type,rate_limit_per_sec,ttl_seconds,"
        " license_note,allowed_use,enabled,created_at,updated_at)"
        " VALUES(?,?,?,?,90,'none',1,2592000,'test','test',1,?,?)",
        (source_id, "M10 requirements", "https://example.org", "https://example.org/docs",
         now, now),
    )
    existing = query_one(
        "SELECT id FROM publication_requirement_sets WHERE journal_id=? AND version='1'",
        (journal_id,))
    if existing:
        return existing["id"]
    body = json.dumps({"journal": journal_id}, ensure_ascii=False, sort_keys=True)
    snapshot_id = new_id()
    execute(
        "INSERT INTO publication_source_snapshots"
        " (id,source_id,request_url,content_hash,body,retrieved_at,created_at,license_note)"
        " VALUES(?,?,?,?,?,?,?,'test')",
        (snapshot_id, source_id, f"https://example.org/{journal_id}",
         hashlib.sha256(body.encode()).hexdigest(), body, now, now),
    )
    claim_id = new_id()
    execute(
        "INSERT INTO publication_claims"
        " (id,entity_type,entity_id,field,value_json,source_id,snapshot_id,url,retrieved_at,"
        " method,license_note,status,created_at,updated_at)"
        " VALUES(?,'journal',?,'title',?,?,?,?,?,'api','test','active',?,?)",
        (claim_id, journal_id, json.dumps("Requirements", ensure_ascii=False), source_id,
         snapshot_id, f"https://example.org/{journal_id}", now, now, now),
    )
    set_id = new_id()
    execute(
        "INSERT INTO publication_requirement_sets"
        " (id,journal_id,version,title,status,source_claim_id,source_snapshot_id,"
        " source_url,rules_json,created_by,created_at,updated_at,published_at)"
        " VALUES(?,?,'1','M10 requirements','published',?,?,?,'[]','secretary',?,?,?)",
        (set_id, journal_id, claim_id, snapshot_id, f"https://example.org/{journal_id}",
         now, now, now),
    )
    return set_id


def seed_version(manuscript_id: str) -> str:
    now = now_iso()
    version_id = new_id()
    execute(
        "INSERT INTO publication_manuscript_versions"
        " (id,manuscript_id,version_no,label,file_uri,original_filename,sha256,mime_type,"
        " size_bytes,text_content,is_anonymized,anonymization_status,created_by,created_at)"
        " VALUES(?,?,1,'v1',?,?,?,'text/plain',10,'text',0,'not_checked','leader1',?)",
        (version_id, manuscript_id, f"manuscripts/{version_id}.txt",
         "manuscript.txt", hashlib.sha256(manuscript_id.encode()).hexdigest(), now),
    )
    execute("UPDATE publication_manuscripts SET current_version_id=? WHERE id=?",
            (version_id, manuscript_id))
    return version_id


def seed_report(manuscript_id: str, version_id: str, set_id: str, status: str, *,
                created_at: str, blockers: int = 0) -> str:
    report_id = new_id()
    execute(
        "INSERT INTO publication_compliance_reports"
        " (id,manuscript_id,version_id,requirement_set_id,status,passed,blocker_count,"
        " warning_count,info_count,summary_json,created_by,created_at)"
        " VALUES(?,?,?,?,?,?,?,0,0,'{}','secretary',?)",
        (report_id, manuscript_id, version_id, set_id, status,
         int(status == "passed"), blockers, created_at),
    )
    return report_id


def seed_publication_claim(doi: str) -> None:
    now = now_iso()
    source_id = "m10-publication-source"
    execute(
        "INSERT OR IGNORE INTO publication_sources"
        " (id,title,base_url,docs_url,priority,auth_type,rate_limit_per_sec,ttl_seconds,"
        " license_note,allowed_use,enabled,created_at,updated_at)"
        " VALUES(?,?,?,?,90,'none',1,2592000,'test','test',1,?,?)",
        (source_id, "M10 publication source", "https://example.org",
         "https://example.org/docs", now, now),
    )
    body = json.dumps({"doi": doi}, ensure_ascii=False, sort_keys=True)
    snapshot_id = new_id()
    execute(
        "INSERT INTO publication_source_snapshots"
        " (id,source_id,request_url,content_hash,body,retrieved_at,created_at,license_note)"
        " VALUES(?,?,?,?,?,?,?,'test')",
        (snapshot_id, source_id, f"https://example.org/works/{doi}",
         hashlib.sha256(body.encode()).hexdigest(), body, now, now),
    )
    execute(
        "INSERT INTO publication_claims"
        " (id,entity_type,entity_id,field,value_json,source_id,snapshot_id,url,retrieved_at,"
        " method,license_note,status,created_at,updated_at)"
        " VALUES(?,'publication',?,'doi',?,?,?,?,?,'api','test','active',?,?)",
        (new_id(), f"doi:{doi.lower()}", json.dumps(doi), source_id, snapshot_id,
         f"https://example.org/works/{doi}", now, now, now),
    )


def build_fixture(api, users, project) -> dict:
    """Известный набор: 4 рукописи, 2 журнала, 1 грант, 2 compliance-отчёта."""
    seed_journals(api)
    add_currency_claim(api, "cbr", "EUR", {"date": "29.11.2026", "nominal": 1, "value": 100.0})
    grant_id = create_grant(api)
    set_a = seed_requirement_set(JOURNAL_A)
    set_b = seed_requirement_set(JOURNAL_B)

    published = create_manuscript(api, users, "Published manuscript",
                                  journal_id=JOURNAL_A, grant_id=grant_id,
                                  project_id=project["id"])
    draft = create_manuscript(api, users, "Draft manuscript", journal_id=JOURNAL_B)
    idea = create_manuscript(api, users, "Idea without links")
    indexed = create_manuscript(api, users, "Indexed manuscript", journal_id=JOURNAL_A)

    execute(
        "UPDATE publication_manuscripts SET status='published',doi=?,published_at=?"
        " WHERE id=?",
        ("10.1234/m10a", "2025-05-01T00:00:00+00:00", published["id"]))
    execute(
        "UPDATE publication_manuscripts SET status='published',doi=?,published_at=?"
        " WHERE id=?",
        ("10.1234/m10d", "2024-03-01T00:00:00+00:00", indexed["id"]))
    execute(
        "UPDATE publication_manuscripts SET status='indexed',doi=?,indexing_evidence=?"
        " WHERE id=?",
        ("10.1234/m10d", "https://example.org/indexing/m10d", indexed["id"]))
    execute("UPDATE publication_manuscripts SET status='draft' WHERE id=?", (draft["id"],))
    execute("UPDATE publication_manuscripts SET status='idea' WHERE id=?", (idea["id"],))
    seed_publication_claim("10.1234/m10d")

    version_a = seed_version(published["id"])
    version_b = seed_version(draft["id"])
    seed_report(published["id"], version_a, set_a, "failed", created_at="2026-01-01T00:00:00+00:00",
                blockers=2)
    seed_report(published["id"], version_a, set_a, "passed", created_at="2026-02-01T00:00:00+00:00")
    seed_report(draft["id"], version_b, set_b, "failed", created_at="2026-01-15T00:00:00+00:00",
                blockers=1)

    return {
        "grant_id": grant_id,
        "published": published, "draft": draft, "idea": idea, "indexed": indexed,
        "version_a": version_a, "version_b": version_b,
        "set_a": set_a, "set_b": set_b,
    }


def test_analytics_role_denial_and_allowed_roles(api, users) -> None:
    for login in ("leader1", "curator", "outsider", "expert1"):
        report = api.get("/api/publication-cycle/reports/analytics", login=login)
        assert report.status_code == 403, (login, report.text)
        exported = api.get("/api/publication-cycle/reports/analytics/export?format=csv",
                           login=login)
        assert exported.status_code == 403, (login, exported.text)

    for login in ("secretary", "prorector", "rector", "council", "admin"):
        report = api.get("/api/publication-cycle/reports/analytics", login=login)
        assert report.status_code == 200, (login, report.text)
        exported = api.get("/api/publication-cycle/reports/analytics/export?format=csv",
                           login=login)
        assert exported.status_code == 200, (login, exported.text)

    invalid = api.get("/api/publication-cycle/reports/analytics/export?format=pdf",
                      login="secretary")
    assert invalid.status_code == 422, invalid.text


def test_analytics_empty_database_is_explicit(api, users) -> None:
    response = api.get("/api/publication-cycle/reports/analytics", login="secretary")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["as_of"]
    assert body["total_manuscripts"] == 0
    assert body["published"] == 0 and body["indexed"] == 0
    assert body["by_status"] == [] and body["by_journal"] == []
    assert body["compliance"]["no_report"] == 0
    assert body["compliance"]["ready_share_of_total"] is None
    assert body["apc"]["with_journal"] == 0 and body["apc"]["total_net_rub"] == 0.0
    assert body["provenance"]["with_doi"] == 0
    assert "portfolio" in body["denominators"]

    csv_export = api.get("/api/publication-cycle/reports/analytics/export?format=csv",
                         login="secretary")
    assert csv_export.status_code == 200
    assert csv_export.content.startswith(b"\xef\xbb\xbf")
    rows = list(csv.reader(io.StringIO(csv_export.content.decode("utf-8-sig")), delimiter=";"))
    assert len(rows) == 1 and rows[0][0] == "ID рукописи"

    xlsx_export = api.get("/api/publication-cycle/reports/analytics/export?format=xlsx",
                          login="secretary")
    assert xlsx_export.status_code == 200
    workbook = load_workbook(io.BytesIO(xlsx_export.content))
    assert "Provenance" in workbook.sheetnames
    assert "Портфель" in workbook.sheetnames


def test_analytics_known_fixture_counts_and_denominators(api, users, project) -> None:
    fixture = build_fixture(api, users, project)
    response = api.get("/api/publication-cycle/reports/analytics", login="secretary")
    assert response.status_code == 200, response.text
    body = response.json()

    assert body["total_manuscripts"] == 4
    assert body["published"] == 2
    assert body["indexed"] == 1
    assert {item["status"]: item["count"] for item in body["by_status"]} == {
        "published": 1, "indexed": 1, "draft": 1, "idea": 1,
    }
    assert {item["year"]: item["count"] for item in body["by_year"]} == {
        "2024": 1, "2025": 1, "unknown": 2,
    }
    journals = {item["journal_id"]: item for item in body["by_journal"]}
    assert journals[JOURNAL_A]["count"] == 2
    assert journals[JOURNAL_A]["journal_title"] == "Analytics Journal"
    assert journals[JOURNAL_B]["count"] == 1
    assert journals[None]["count"] == 1

    grants = {item["grant_id"]: item for item in body["by_grant"]}
    assert grants[fixture["grant_id"]]["count"] == 1
    assert grants[fixture["grant_id"]]["published"] == 1
    assert grants[None]["count"] == 3

    projects = {item["project_id"]: item for item in body["by_project"]}
    assert projects[project["id"]]["count"] == 1
    assert projects[None]["count"] == 3

    # Последний отчёт по рукописи: старый failed перекрыт новым passed.
    assert body["compliance"]["latest_reports"] == 2
    assert body["compliance"]["passed"] == 1
    assert body["compliance"]["failed"] == 1
    assert body["compliance"]["no_report"] == 2
    assert body["compliance"]["ready_share_of_total"] == 0.25
    assert body["compliance"]["ready_share_of_reported"] == 0.5

    # APC: EUR-ставка есть, USD-ставки нет — неизвестное исключено.
    assert body["apc"]["with_journal"] == 3
    assert body["apc"]["priced"] == 2
    assert body["apc"]["total_net_rub"] == 200000.0
    assert body["apc"]["unknown"] == 1
    assert body["apc"]["reasons"] == {"apc_conversion_unavailable": 1}
    assert body["apc"]["by_decision"]["within_budget"] == 1
    assert body["apc"]["by_decision"]["unknown_budget"] == 1
    assert body["apc"]["by_decision"]["unknown"] == 1

    assert body["provenance"] == {
        "total": 4, "with_doi": 2, "with_journal": 3, "with_version": 2,
        "indexed": 1, "indexed_with_evidence": 1, "claims_backed_indexing": 1,
    }
    assert body["data_quality"]["missing_journal"] == 1
    assert body["data_quality"]["missing_grant"] == 3
    assert body["data_quality"]["missing_project"] == 3
    assert body["data_quality"]["missing_doi"] == 2
    assert body["data_quality"]["missing_version"] == 2
    assert body["data_quality"]["no_compliance_report"] == 2
    assert body["data_quality"]["apc_unpriced"] == 1

    assert "compliance_latest" in body["denominators"]
    assert "apc_priced" in body["denominators"]
    assert body["as_of"].endswith("+00:00")


def test_compliance_uses_latest_report_and_counts_manual_review(api, users) -> None:
    seed_journals(api)
    set_a = seed_requirement_set(JOURNAL_A)
    manuscript = create_manuscript(api, users, "Manual review manuscript",
                                   journal_id=JOURNAL_A)
    version_id = seed_version(manuscript["id"])
    seed_report(manuscript["id"], version_id, set_a, "failed",
                created_at="2026-01-01T00:00:00+00:00", blockers=3)
    seed_report(manuscript["id"], version_id, set_a, "manual_review",
                created_at="2026-03-01T00:00:00+00:00")

    body = api.get("/api/publication-cycle/reports/analytics", login="council").json()
    assert body["compliance"]["latest_reports"] == 1
    assert body["compliance"]["manual_review"] == 1
    assert body["compliance"]["failed"] == 0
    assert body["compliance"]["passed"] == 0
    assert body["compliance"]["ready_share_of_total"] == 0.0
    assert body["compliance"]["ready_share_of_reported"] == 0.0


def test_apc_fails_closed_and_manual_discount_is_excluded(api, users) -> None:
    # Журнал с числовым APC, но без курса: сумма неизвестна, а не равна нулю.
    add_claims(api, "m10-fail-closed", "issn:22190280", {
        "title": "No Rate Journal Two",
        "apc": {"charge": {"value": 700, "currency": "GBP"}},
    })
    # Журнал с ручным условием waiver: скидка не выражается числом.
    add_claims(api, "m10-manual", "issn:22190281", {
        "title": "Manual Waiver Journal",
        "apc": {"charge": {"value": 100, "currency": "EUR"}},
        "waiver": "по согласованию",
    })
    add_currency_claim(api, "cbr", "EUR", {"date": "29.11.2026", "nominal": 1, "value": 100.0})
    create_manuscript(api, users, "Unknown APC manuscript", journal_id="issn:22190280")
    create_manuscript(api, users, "Manual APC manuscript", journal_id="issn:22190281")

    body = api.get("/api/publication-cycle/reports/analytics", login="secretary").json()
    assert body["apc"]["with_journal"] == 2
    assert body["apc"]["priced"] == 0
    assert body["apc"]["total_net_rub"] == 0.0
    assert body["apc"]["unknown"] == 2
    assert body["apc"]["reasons"]["apc_conversion_unavailable"] == 1
    assert body["apc"]["reasons"]["manual_discount_condition"] == 1
    assert body["apc"]["by_decision"]["unknown"] == 1
    assert body["apc"]["by_decision"]["manual_review"] == 1


def test_apc_known_sum_survives_unknown_grant_ceiling(api, users) -> None:
    add_claims(api, "m10-budget", "issn:22190282", {
        "title": "Known APC Journal",
        "apc": {"charge": {"value": 50, "currency": "EUR"}},
    })
    add_currency_claim(api, "cbr", "EUR", {"date": "29.11.2026", "nominal": 1, "value": 100.0})
    response = api.post("/api/grants", login="secretary", json={
        "funder": "M10 Fund", "title": "Grant without ceiling", "deadline_at": "2027-12-31",
        "status": "open", "currency": "RUB",
    })
    assert response.status_code == 201, response.text
    create_manuscript(api, users, "Known APC manuscript", journal_id="issn:22190282",
                      grant_id=response.json()["id"])

    body = api.get("/api/publication-cycle/reports/analytics", login="secretary").json()
    assert body["apc"]["with_journal"] == 1
    assert body["apc"]["priced"] == 1
    assert body["apc"]["total_net_rub"] == 5000.0
    assert body["apc"]["unknown"] == 0
    assert body["apc"]["by_decision"] == {"manual_review": 1}


def test_csv_export_content_type_bom_columns_and_formula_escaping(api, users, project) -> None:
    build_fixture(api, users, project)
    create_manuscript(api, users, "=SUM(1+1)")

    response = api.get("/api/publication-cycle/reports/analytics/export?format=csv",
                       login="secretary")
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/csv")
    assert response.content.startswith(b"\xef\xbb\xbf")
    assert response.headers["X-Analytics-Truncated"] == "false"
    assert response.headers["X-Analytics-Rows"] == "5"
    assert "attachment" in response.headers["content-disposition"]

    rows = list(csv.reader(io.StringIO(response.content.decode("utf-8-sig")), delimiter=";"))
    header = rows[0]
    assert header[:3] == ["ID рукописи", "Название", "Статус"]
    assert "APC, RUB" in header and "Claims-backed индексация" in header
    titles = [row[header.index("Название")] for row in rows[1:]]
    assert "'=SUM(1+1)" in titles
    assert len(rows) == 6


def test_xlsx_export_has_provenance_sheet_and_key_columns(api, users, project) -> None:
    build_fixture(api, users, project)
    response = api.get("/api/publication-cycle/reports/analytics/export?format=xlsx",
                       login="secretary")
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith(
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    assert response.content.startswith(b"PK")

    workbook = load_workbook(io.BytesIO(response.content))
    assert "Provenance" in workbook.sheetnames
    assert "Портфель" in workbook.sheetnames
    assert "APC" in workbook.sheetnames
    portfolio = workbook["Портфель"]
    headers = [cell.value for cell in portfolio[1]]
    assert "ID рукописи" in headers and "APC, RUB" in headers
    assert portfolio.max_row == 5  # заголовок + 4 рукописи

    provenance = workbook["Provenance"]
    sections = [provenance.cell(row=index, column=1).value
                for index in range(1, provenance.max_row + 1)]
    assert "as_of" in sections and "claims_backed_indexing" in sections
    summary = workbook["Сводка"]
    summary_keys = [summary.cell(row=index, column=1).value
                    for index in range(1, summary.max_row + 1)]
    assert "as_of" in summary_keys


def test_export_caps_rows_and_states_truncation(api, users, monkeypatch) -> None:
    for index in range(3):
        create_manuscript(api, users, f"Cap manuscript {index}")
    monkeypatch.setattr(publication_analytics, "MAX_EXPORT_ROWS", 2)

    response = api.get("/api/publication-cycle/reports/analytics/export?format=csv",
                       login="secretary")
    assert response.status_code == 200
    assert response.headers["X-Analytics-Truncated"] == "true"
    assert response.headers["X-Analytics-Rows"] == "2"
    assert response.headers["X-Analytics-Total"] == "3"
    rows = list(csv.reader(io.StringIO(response.content.decode("utf-8-sig")), delimiter=";"))
    assert len(rows) == 3  # заголовок + 2 строки

    events = query(
        "SELECT * FROM audit_events WHERE object_type='publication_analytics'"
        " ORDER BY rowid DESC LIMIT 1")
    assert events
    saved = json.loads(events[0]["new_value"])
    assert saved == {"format": "csv", "rows": 2, "total": 3, "truncated": True,
                     "as_of": response.headers["X-Analytics-As-Of"]}


def test_export_audit_action_and_no_writes_on_analytics_get(api, users, project) -> None:
    build_fixture(api, users, project)
    # Вход сам пишет audit-событие: токены прогреваются до снятия счётчиков.
    api.token("prorector")
    api.token("rector")
    before = {
        "manuscripts": scalar("SELECT COUNT(*) FROM publication_manuscripts"),
        "reports": scalar("SELECT COUNT(*) FROM publication_compliance_reports"),
        "versions": scalar("SELECT COUNT(*) FROM publication_manuscript_versions"),
        "claims": scalar("SELECT COUNT(*) FROM publication_claims"),
        "audit": scalar("SELECT COUNT(*) FROM audit_events"),
    }
    first = api.get("/api/publication-cycle/reports/analytics", login="prorector")
    second = api.get("/api/publication-cycle/reports/analytics", login="rector")
    assert first.status_code == 200 and second.status_code == 200
    after = {
        "manuscripts": scalar("SELECT COUNT(*) FROM publication_manuscripts"),
        "reports": scalar("SELECT COUNT(*) FROM publication_compliance_reports"),
        "versions": scalar("SELECT COUNT(*) FROM publication_manuscript_versions"),
        "claims": scalar("SELECT COUNT(*) FROM publication_claims"),
        "audit": scalar("SELECT COUNT(*) FROM audit_events"),
    }
    assert after == before

    exported = api.get("/api/publication-cycle/reports/analytics/export?format=xlsx",
                       login="secretary")
    assert exported.status_code == 200
    audit_events = query(
        "SELECT * FROM audit_events WHERE object_type='publication_analytics'"
        " AND action='Выгрузка аналитики публикаций'")
    assert len(audit_events) == 1
    saved = json.loads(audit_events[0]["new_value"])
    assert saved["format"] == "xlsx" and saved["rows"] == 4
    assert saved["truncated"] is False
