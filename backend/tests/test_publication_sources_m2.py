# -*- coding: utf-8 -*-
"""M2: коннекторы, retry/ETag/курсоры, health, файловые импорты и диффы."""
from __future__ import annotations

import csv
import hashlib
import io
import json
import uuid
from datetime import datetime, timedelta, timezone

import httpx
import pytest
import respx
from openpyxl import Workbook

from app.db import execute, query, query_one, scalar
from app.services import publication_sources as etl
from app.utils import now_iso


def seed_source(source_id: str = "crossref", *, base_url: str = "https://api.crossref.org",
                auth_type: str = "none", rate: float = 1000, ttl: int = 86400) -> None:
    now = now_iso()
    execute(
        "INSERT INTO publication_sources"
        " (id,title,base_url,docs_url,priority,auth_type,rate_limit_per_sec,ttl_seconds,"
        " license_note,allowed_use,enabled,created_at,updated_at)"
        " VALUES(?,?,?,?,?,?,?,?,?,?,1,?,?)",
        (source_id, source_id, base_url, base_url + "/docs", 90, auth_type, rate, ttl,
         "test license", "test", now, now),
    )


@pytest.fixture(autouse=True)
def http_mock():
    etl.reset_rate_limits()
    with respx.mock(assert_all_called=False) as router:
        yield router
    etl.reset_rate_limits()


def crossref_payload(title: str = "Test article") -> dict:
    return {"status": "ok", "message": {
        "DOI": "10.1234/example", "title": [title], "publisher": "Test University",
        "type": "journal-article", "container-title": ["Test Journal"],
        "published": {"date-parts": [[2026, 11, 28]]},
        "is-referenced-by-count": 3, "license": [{"URL": "https://example.org/license"}],
    }}


def csv_bytes(headers: list[str], rows: list[list[Any]], *, delimiter: str = ";") -> bytes:
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, delimiter=delimiter)
    writer.writerow(headers)
    writer.writerows(rows)
    return buffer.getvalue().encode("utf-8-sig")


def test_crossref_idempotency_claims_and_etag_304(http_mock) -> None:
    seed_source()
    route = http_mock.get(host="api.crossref.org", path__regex=r"/works/.+").mock(
        side_effect=[
            httpx.Response(200, json=crossref_payload(), headers={"ETag": '"v1"'}),
            httpx.Response(304, headers={"ETag": '"v1"'}),
        ],
    )
    first = etl.run_connector("crossref", etl.ConnectorRequest(doi="10.1234/example"))
    second = etl.run_connector("crossref", etl.ConnectorRequest(doi="10.1234/example"))
    assert first["status"] == "success"
    assert first["snapshot_count"] == 1
    assert first["claim_count"] >= 8
    assert second["status"] == "success"
    assert second["snapshot_count"] == 0
    assert second["claim_count"] == 0
    assert second["not_modified"] is True
    assert route.call_count == 2
    assert scalar("SELECT COUNT(*) FROM publication_source_snapshots") == 1
    claims = scalar("SELECT COUNT(*) FROM publication_claims")
    assert claims == first["claim_count"]
    resolved = query_one(
        "SELECT value_json FROM publication_claims WHERE entity_type='publication'"
        " AND entity_id='doi:10.1234/example' AND field='title' AND status='active'")
    assert json.loads(resolved["value_json"]) == "Test article"
    assert query_one("SELECT * FROM publication_source_state WHERE source_id='crossref'")["etag"] == '"v1"'


def test_historical_value_a_b_a_reactivates_a(http_mock) -> None:
    seed_source()
    route = http_mock.get(host="api.crossref.org", path__regex=r"/works/.+").mock(side_effect=[
        httpx.Response(200, json=crossref_payload("A")),
        httpx.Response(200, json=crossref_payload("B")),
        httpx.Response(200, json=crossref_payload("A")),
    ])
    runs = [etl.run_connector("crossref", etl.ConnectorRequest(doi="10.1234/example"))
            for _ in range(3)]
    assert [run["snapshot_count"] for run in runs] == [1, 1, 1]
    assert runs[2]["not_modified"] is False
    assert route.call_count == 3
    assert scalar("SELECT COUNT(*) FROM publication_source_snapshots") == 3
    active = query_one("SELECT value_json FROM publication_claims WHERE field='title'"
                       " AND status='active'")
    assert json.loads(active["value_json"]) == "A"


def test_same_body_updates_etag_validator(http_mock) -> None:
    seed_source()
    route = http_mock.get(host="api.crossref.org", path__regex=r"/works/.+").mock(side_effect=[
        httpx.Response(200, json=crossref_payload(), headers={"ETag": '"v1"'}),
        httpx.Response(200, json=crossref_payload(), headers={"ETag": '"v3"'}),
        httpx.Response(304, headers={"ETag": '"v3"'}),
    ])
    etl.run_connector("crossref", etl.ConnectorRequest(doi="10.1234/example"))
    second = etl.run_connector("crossref", etl.ConnectorRequest(doi="10.1234/example"))
    assert second["snapshot_count"] == 0
    etl.run_connector("crossref", etl.ConnectorRequest(doi="10.1234/example"))
    assert route.calls[2].request.headers["If-None-Match"] == '"v3"'


def test_malformed_complete_response_does_not_retire_claims(http_mock) -> None:
    seed_source()
    http_mock.get(host="api.crossref.org", path__regex=r"/works/.+").mock(side_effect=[
        httpx.Response(200, json=crossref_payload()),
        httpx.Response(200, json={"status": "ok", "message": {"title": ["No DOI"]}}),
    ])
    etl.run_connector("crossref", etl.ConnectorRequest(doi="10.1234/example"))
    second = etl.run_connector("crossref", etl.ConnectorRequest(doi="10.1234/example"))
    assert second["status"] == "success"
    assert second["claim_count"] == 0
    assert query_one("SELECT 1 FROM publication_claims WHERE field='title'"
                     " AND status='active'") is not None


def test_complete_response_supersedes_omitted_fields(http_mock) -> None:
    seed_source()
    first = crossref_payload("With publisher")
    second = crossref_payload("Without publisher")
    second["message"].pop("publisher")
    http_mock.get(host="api.crossref.org", path__regex=r"/works/.+").mock(side_effect=[
        httpx.Response(200, json=first), httpx.Response(200, json=second),
    ])
    etl.run_connector("crossref", etl.ConnectorRequest(doi="10.1234/example"))
    etl.run_connector("crossref", etl.ConnectorRequest(doi="10.1234/example"))
    old = query_one("SELECT status FROM publication_claims WHERE field='publisher'")
    assert old["status"] == "superseded"
    assert query_one("SELECT 1 FROM publication_claims WHERE field='publisher'"
                     " AND status='active'") is None


def test_snapshot_diff_and_old_claim_superseded(http_mock) -> None:
    seed_source()
    route = http_mock.get(host="api.crossref.org", path__regex=r"/works/.+").mock(side_effect=[
        httpx.Response(200, json=crossref_payload("Old title"), headers={"ETag": '"v1"'}),
        httpx.Response(200, json=crossref_payload("New title"), headers={"ETag": '"v2"'}),
    ])
    etl.run_connector("crossref", etl.ConnectorRequest(doi="10.1234/example"))
    second = etl.run_connector("crossref", etl.ConnectorRequest(doi="10.1234/example"))
    assert second["snapshot_count"] == 1
    assert second["diff_count"] == 1
    assert route.call_count == 2
    rows = query("SELECT status,value_json FROM publication_claims WHERE field='title'"
                 " ORDER BY created_at")
    assert [row["status"] for row in rows] == ["superseded", "active"]
    assert [json.loads(row["value_json"]) for row in rows] == ["Old title", "New title"]
    snapshot = query_one("SELECT id FROM publication_source_snapshots ORDER BY retrieved_at DESC,rowid DESC LIMIT 1")
    diff = etl.snapshot_diff_report(snapshot["id"])
    assert diff["changed"] is True
    assert diff["modified"] == 1
    assert "message.title" in diff["changes"][0]["path"]


def test_retry_backoff_respects_retry_after(http_mock) -> None:
    seed_source()
    route = http_mock.get(host="api.crossref.org", path__regex=r"/works/.+").mock(side_effect=[
        httpx.Response(429, headers={"Retry-After": "2"}),
        httpx.Response(200, json=crossref_payload()),
    ])
    delays: list[float] = []
    source = dict(query_one("SELECT * FROM publication_sources WHERE id='crossref'"))
    with etl.SourceHttpClient(source, sleep=delays.append) as client:
        response = client.request("GET", "https://api.crossref.org/works/10.1234%2Fexample")
    assert response.status_code == 200
    assert route.call_count == 2
    assert client.request_count == 2
    assert delays[0] == 2.0  # Retry-After; последующий маленький интервал — rate limit


def test_openalex_cursor_pagination(monkeypatch, http_mock) -> None:
    seed_source("openalex", base_url="https://api.openalex.org")
    original_env = etl.env
    monkeypatch.setattr(etl, "env", lambda name, default="": "test-key" if name == "OPENALEX_API_KEY"
                        else original_env(name, default))
    route = http_mock.get(host="api.openalex.org", path="/works").mock(side_effect=[
        httpx.Response(200, json={"meta": {"next_cursor": "page-2"}, "results": [{
            "id": "W1", "doi": "https://doi.org/10.1234/one", "title": "One",
            "publication_year": 2026, "cited_by_count": 1,
        }]}),
        httpx.Response(200, json={"meta": {"next_cursor": None}, "results": [{
            "id": "W2", "doi": "https://doi.org/10.1234/two", "title": "Two",
            "publication_year": 2026, "cited_by_count": 2,
        }]}),
    ])
    result = etl.run_connector("openalex", etl.ConnectorRequest(doi="10.1234/one", max_pages=5))
    assert result["status"] == "success"
    assert result["details"]["pages"] == 2
    assert result["snapshot_count"] == 2
    assert result["claim_count"] >= 6
    assert route.call_count == 2
    requests = [call.request.url.params for call in route.calls]
    assert requests[0]["cursor"] == "*"
    assert requests[1]["cursor"] == "page-2"
    assert all(call.request.url.params["api_key"] == "test-key" for call in route.calls)
    # Ключ не сохраняется в provenance.
    stored = query("SELECT request_url FROM publication_source_snapshots")
    assert all("test-key" not in row["request_url"] for row in stored)


def test_openalex_unrelated_title_does_not_make_expected_record_complete(http_mock) -> None:
    seed_source("openalex", base_url="https://api.openalex.org")
    route = http_mock.get(host="api.openalex.org", path="/works").mock(side_effect=[
        httpx.Response(200, json={"meta": {"next_cursor": None}, "results": [{
            "doi": "https://doi.org/10.1234/expected", "title": "Expected title",
        }]}),
        httpx.Response(200, json={"meta": {"next_cursor": None}, "results": [
            {"doi": "https://doi.org/10.1234/expected", "publication_year": 2026},
            {"doi": "https://doi.org/10.1234/other", "title": "Unrelated title"},
        ]}),
    ])
    etl.run_connector("openalex", etl.ConnectorRequest(doi="10.1234/expected"))
    etl.run_connector("openalex", etl.ConnectorRequest(doi="10.1234/expected"))
    assert route.call_count == 2
    active = query_one("SELECT value_json FROM publication_claims WHERE source_id='openalex'"
                       " AND entity_id='doi:10.1234/expected' AND field='title' AND status='active'")
    assert json.loads(active["value_json"]) == "Expected title"


def test_openalex_paused_cursor_resumes_with_key(monkeypatch, http_mock) -> None:
    seed_source("openalex", base_url="https://api.openalex.org")
    original_env = etl.env
    key = {"value": ""}
    monkeypatch.setattr(etl, "env", lambda name, default="": key["value"]
                        if name == "OPENALEX_API_KEY" else original_env(name, default))
    route = http_mock.get(host="api.openalex.org", path="/works").mock(side_effect=[
        httpx.Response(200, json={"meta": {"next_cursor": "saved-page"}, "results": [{
            "doi": "https://doi.org/10.1234/one", "title": "One",
        }]}),
        httpx.Response(200, json={"meta": {"next_cursor": None}, "results": [{
            "doi": "https://doi.org/10.1234/two", "title": "Two",
        }]}),
    ])
    first = etl.run_connector("openalex", etl.ConnectorRequest(doi="10.1234/one"))
    assert first["status"] == "paused"
    assert first["details"]["paused"] is True
    assert query_one("SELECT last_success_at FROM publication_source_state"
                     " WHERE source_id='openalex'")["last_success_at"] is None
    second = etl.run_connector("openalex", etl.ConnectorRequest(doi="10.1234/one"))
    assert second["status"] == "paused"
    assert route.call_count == 1  # без ключа сохранённый курсор не запрашивается
    key["value"] = "free-key"
    third = etl.run_connector("openalex", etl.ConnectorRequest(doi="10.1234/one"))
    assert third["status"] == "success"
    assert route.call_count == 2
    assert route.calls[1].request.url.params["cursor"] == "saved-page"
    assert query_one("SELECT last_success_at FROM publication_source_state"
                     " WHERE source_id='openalex'")["last_success_at"] is not None


def test_etag_is_representation_specific(monkeypatch, http_mock) -> None:
    seed_source("openalex", base_url="https://api.openalex.org")
    original_env = etl.env
    monkeypatch.setattr(etl, "env", lambda name, default="": "free-key"
                        if name == "OPENALEX_API_KEY" else original_env(name, default))
    route = http_mock.get(host="api.openalex.org", path="/works").mock(side_effect=[
        httpx.Response(200, json={"meta": {"next_cursor": "p2"}, "results": [{
            "doi": "https://doi.org/10.1234/one", "title": "One",
        }]}, headers={"ETag": '"page-1"'}),
        httpx.Response(200, json={"meta": {"next_cursor": None}, "results": [{
            "doi": "https://doi.org/10.1234/two", "title": "Two",
        }]}, headers={"ETag": '"page-2"'}),
        httpx.Response(304, headers={"ETag": '"page-1"'}),
    ])
    etl.run_connector("openalex", etl.ConnectorRequest(doi="10.1234/query"))
    second = etl.run_connector("openalex", etl.ConnectorRequest(doi="10.1234/query", max_pages=1))
    assert second["status"] == "paused"
    assert route.call_count == 3
    assert route.calls[2].request.headers["If-None-Match"] == '"page-1"'


def test_doaj_unpaywall_orcid_and_cbr_connectors(monkeypatch, http_mock) -> None:
    seed_source("doaj", base_url="https://doaj.org/api/v3")
    http_mock.get(host="doaj.org", path__regex=r"/api/v3/search/journals/.+").respond(
        200, json={"total": 1, "results": [{"bibjson": {
            "title": "Open journal", "pissn": "2219-0279", "eissn": "2219-0279",
            "apc": {"charge": {"value": 500, "currency": "EUR"}},
            "license": [{"type": "CC BY", "url": "https://example.org/license"}],
            "editorial": {"review_process": "double anonymous"},
        }}]})
    doaj = etl.run_connector("doaj", etl.ConnectorRequest(issn="2219-0279"))
    assert doaj["claim_count"] >= 5
    assert query_one("SELECT value_json FROM publication_claims WHERE source_id='doaj'"
                     " AND field='apc'") is not None

    seed_source("unpaywall", base_url="https://api.unpaywall.org/v2", auth_type="email")
    original_env = etl.env
    monkeypatch.setattr(etl, "env", lambda name, default="": "registry@example.org"
                        if name == "UNPAYWALL_EMAIL" else original_env(name, default))
    http_mock.get(host="api.unpaywall.org", path__regex=r"/v2/.+").respond(
        200, json={"doi": "10.1234/example", "is_oa": True, "oa_status": "gold",
                   "best_oa_location": {"url": "https://example.org/full.pdf",
                                        "license": "cc-by", "version": "publishedVersion"}})
    unpaywall = etl.run_connector("unpaywall", etl.ConnectorRequest(doi="10.1234/example"))
    assert unpaywall["claim_count"] >= 4
    assert json.loads(query_one("SELECT value_json FROM publication_claims WHERE source_id='unpaywall'"
                                " AND field='oa_status'")["value_json"]) == "gold"
    assert all("registry@example.org" not in row["request_url"]
               for row in query("SELECT request_url FROM publication_source_snapshots"
                                " WHERE source_id='unpaywall'"))

    seed_source("orcid", base_url="https://pub.orcid.org/v3.0", auth_type="optional_key")
    http_mock.get(host="pub.orcid.org", path__regex=r"/v3.0/.+/works").respond(
        200, json={"group": [{"work-summary": [{
            "put-code": "123", "title": {"title": {"value": "ORCID work"}},
            "type": "journal-article", "external-ids": {"external-id": [{
                "external-id-type": "DOI", "external-id-value": "10.1234/orcid",
            }]},
        }]}]})
    orcid = etl.run_connector("orcid", etl.ConnectorRequest(orcid="0000-0002-1825-0097"))
    assert orcid["claim_count"] >= 3
    assert query_one("SELECT 1 FROM publication_claims WHERE source_id='orcid'"
                     " AND field='doi'") is not None

    seed_source("cbr", base_url="https://www.cbr.ru/scripts/XML_daily.asp")
    xml = ('<?xml version="1.0" encoding="windows-1251"?><ValCurs Date="28.11.2026">'
           '<Valute><CharCode>USD</CharCode><Nominal>1</Nominal><Name>US dollar</Name>'
           '<Value>91,2345</Value></Valute></ValCurs>')
    http_mock.get("https://www.cbr.ru/scripts/XML_daily.asp").respond(
        200, content=xml.encode("cp1251"), headers={"Content-Type": "text/xml; charset=windows-1251"})
    cbr = etl.run_connector("cbr", etl.ConnectorRequest(currency_codes=["USD"]))
    assert cbr["claim_count"] == 1
    value = json.loads(query_one("SELECT value_json FROM publication_claims WHERE source_id='cbr'"
                                 " AND field='rate_rub'")["value_json"])
    assert value["value"] == 91.2345
    assert value["date"] == "28.11.2026"


def test_cbr_malformed_currency_does_not_retire_valid_rate(http_mock) -> None:
    seed_source("cbr", base_url="https://www.cbr.ru/scripts/XML_daily.asp")
    valid = ('<ValCurs Date="28.11.2026"><Valute><CharCode>USD</CharCode><Nominal>1</Nominal>'
             '<Value>91,2</Value></Valute><Valute><CharCode>EUR</CharCode><Nominal>1</Nominal>'
             '<Value>99,3</Value></Valute></ValCurs>')
    broken = ('<ValCurs Date="28.11.2026"><Valute><CharCode>USD</CharCode><Nominal>1</Nominal>'
              '<Value>92,2</Value></Valute><Valute><CharCode>EUR</CharCode><Nominal>1</Nominal>'
              '<Value>bad</Value></Valute></ValCurs>')
    route = http_mock.get("https://www.cbr.ru/scripts/XML_daily.asp").mock(side_effect=[
        httpx.Response(200, content=valid.encode(), headers={"Content-Type": "text/xml; charset=utf-8"}),
        httpx.Response(200, content=broken.encode(), headers={"Content-Type": "text/xml; charset=utf-8"}),
    ])
    etl.run_connector("cbr", etl.ConnectorRequest(currency_codes=["USD", "EUR"]))
    with pytest.raises(etl.SourceError, match="EUR"):
        etl.run_connector("cbr", etl.ConnectorRequest(currency_codes=["USD", "EUR"]))
    assert route.call_count == 2
    old = query_one("SELECT value_json FROM publication_claims WHERE entity_id='currency:eur'"
                    " AND status='active'")
    assert json.loads(old["value_json"])["value"] == 99.3


def test_orcid_304_uses_saved_link_header(http_mock) -> None:
    seed_source("orcid", base_url="https://pub.orcid.org/v3.0")
    payload = {"group": [{"work-summary": [{
        "put-code": "1", "title": {"title": {"value": "Work"}}, "type": "journal-article",
    }]}]}
    route = http_mock.get(host="pub.orcid.org", path__regex=r"/v3.0/.+/works").mock(side_effect=[
        httpx.Response(200, json=payload, headers={"ETag": '"p1"',
                                                    "Link": '<https://pub.orcid.org/next>; rel="next"'}),
        httpx.Response(200, json=payload),
        httpx.Response(304, headers={"ETag": '"p1"'}),
        httpx.Response(200, json=payload),
    ])
    etl.run_connector("orcid", etl.ConnectorRequest(orcid="0000-0002-1825-0097", max_pages=2))
    paused = etl.run_connector("orcid", etl.ConnectorRequest(orcid="0000-0002-1825-0097", max_pages=1))
    assert paused["status"] == "paused"
    assert route.call_count == 3
    resumed = etl.run_connector("orcid", etl.ConnectorRequest(
        orcid="0000-0002-1825-0097", max_pages=1))
    assert resumed["status"] == "success"
    assert route.call_count == 4
    assert route.calls[3].request.url.params["page"] == "2"


def test_per_source_rate_limit(http_mock) -> None:
    seed_source(rate=2)
    http_mock.get(host="api.crossref.org", path__regex=r"/works/.+").respond(
        200, json=crossref_payload())
    source = dict(query_one("SELECT * FROM publication_sources WHERE id='crossref'"))
    delays: list[float] = []
    with etl.SourceHttpClient(source, sleep=delays.append) as client:
        client.request("GET", "https://api.crossref.org/works/one")
        client.request("GET", "https://api.crossref.org/works/two")
    assert len(delays) == 1
    assert 0.4 <= delays[0] <= 0.6


def test_failed_claim_write_rolls_back_snapshot(monkeypatch, http_mock) -> None:
    seed_source()
    http_mock.get(host="api.crossref.org", path__regex=r"/works/.+").respond(
        200, json=crossref_payload())

    def fail(*_args, **_kwargs):
        raise RuntimeError("simulated claim failure")

    monkeypatch.setattr(etl, "store_claims", fail)
    with pytest.raises(etl.SourceError):
        etl.run_connector("crossref", etl.ConnectorRequest(doi="10.1234/example"))
    assert scalar("SELECT COUNT(*) FROM publication_source_snapshots") == 0
    assert scalar("SELECT COUNT(*) FROM publication_claims") == 0
    assert etl.list_runs(limit=1)[0]["status"] == "error"


def test_redaction_and_composite_diff_keys() -> None:
    assert etl.redact_url("https://user:pass@example.org/path?mailto=a@example.org&api_key=secret&q=1"
                          "&X-API-Key=hidden&X-Amz-Signature=signed&x-amz-security-token=token"
                          "&api_token=generic&auth_token=auth&oauth_token=oauth&session_token=session"
                          "#access_token=fragment") == "https://example.org/path?q=1"
    assert etl.redact_url("javascript://example.com/%0Aalert(1)") == "invalid://redacted"
    before = [
        {"entity_id": "issn:22190279", "field": "title", "value": "Old"},
        {"entity_id": "issn:22190279", "field": "vak_group", "value": "K2"},
    ]
    after = [dict(before[0], value="New"), before[1]]
    diff = etl.snapshot_diff(before, after)
    assert diff["modified"] == 1
    assert "claim:issn:22190279:title" in diff["changes"][0]["path"]


def test_omitted_override_reopens_when_two_conflicts_remain() -> None:
    claim_ids = []
    for index, value in enumerate((100, 90, 80), 1):
        source_id = f"override-{index}"
        seed_source(source_id)
        snapshot, _created, _diff = etl.upsert_snapshot(
            source_id=source_id, request_url=f"https://{source_id}.example/data",
            body=str(value), content_hash=hashlib.sha256(str(value).encode()).hexdigest(),
            license_note="test", parsed={"value": value})
        etl.store_claims(snapshot, [etl.ClaimDraft("journal", "j-override", "apc", value)])
        claim_ids.append(query_one("SELECT id FROM publication_claims WHERE source_id=?",
                                   (source_id,))["id"])
    conflict_id = str(uuid.uuid5(uuid.NAMESPACE_URL, "conflict:journal:j-override:apc"))
    execute("UPDATE publication_conflicts SET status='manual_override',resolution_claim_id=?,"
            "reason='test',resolved_by='tester',resolved_at=? WHERE id=?",
            (claim_ids[0], now_iso(), conflict_id))
    execute("UPDATE publication_claims SET status='superseded' WHERE id=?", (claim_ids[0],))
    etl._settle_conflict("journal", "j-override", "apc")
    conflict = query_one("SELECT * FROM publication_conflicts WHERE id=?", (conflict_id,))
    assert conflict["status"] == "open"
    assert conflict["resolution_claim_id"] is None


def test_source_health_error_freshness_and_runs() -> None:
    seed_source(ttl=1)
    with pytest.raises(etl.SourceError, match="DOI"):
        etl.run_connector("crossref", etl.ConnectorRequest(doi="bad"))
    health = etl.health_report()["items"][0]
    assert health["health"] == "error"
    assert health["last_error"]
    assert health["consecutive_errors"] == 1
    assert etl.list_runs(limit=10)[0]["status"] == "error"

    execute("UPDATE publication_source_state SET last_success_at=?,last_error=NULL,"
            "consecutive_errors=0 WHERE source_id='crossref'",
            ((datetime.now(timezone.utc) - timedelta(days=2)).isoformat(),))
    health = etl.health_report()["items"][0]
    assert health["health"] == "stale"
    assert health["lag_seconds"] > 86400


def test_vak_xlsx_import_idempotency_and_provenance() -> None:
    seed_source("vak-list", base_url="https://vak.minobrnauki.gov.ru/", auth_type="file")
    workbook = Workbook()
    sheet = workbook.active
    sheet.append(["Название журнала", "ISSN", "Группа", "Шифры специальностей"])
    sheet.append(["Научный журнал", "2219-0279", "К2", "5.2.3; 5.2.6"])
    sheet.append(["Журнал без ISSN", "", "К1", "5.1.3"])
    sheet.append(["Плохой ISSN", "2219-0270", "К2", "5.2.3"])
    buffer = io.BytesIO()
    workbook.save(buffer)
    kwargs = dict(filename="vak.xlsx", raw=buffer.getvalue(),
                  source_url="https://vak.minobrnauki.gov.ru/official.xlsx",
                  license_note="Официальный файл, внутреннее использование", release_date="2026-11-28",
                  verified=True)
    first = etl.import_official_file("vak-list", **kwargs)
    second = etl.import_official_file("vak-list", **kwargs)
    assert first["status"] == "partial"
    assert first["row_count"] == 3
    assert first["accepted_count"] == 2
    assert first["rejected_count"] == 1
    assert first["errors"][0]["reason"] == "некорректная контрольная сумма ISSN"
    assert second["idempotent"] is True
    assert scalar("SELECT COUNT(*) FROM publication_file_imports") == 1
    assert scalar("SELECT COUNT(*) FROM publication_source_snapshots") == 1
    claims = query("SELECT * FROM publication_claims WHERE source_id='vak-list'")
    assert claims
    assert all(row["snapshot_id"] and row["license_note"] for row in claims)
    assert query_one("SELECT value_json FROM publication_claims WHERE field='vak_group'"
                     " AND entity_id='issn:22190279'")["value_json"] == '"K2"'


def test_complete_file_supersedes_removed_journal() -> None:
    seed_source("vak-list", auth_type="file")
    common = dict(source_url="https://example.org/vak.xlsx", license_note="Official",
                  release_date="2026-11-28", verified=True)

    def make(rows: list[list[str]]) -> bytes:
        workbook = Workbook()
        sheet = workbook.active
        sheet.append(["Название журнала", "ISSN", "Группа", "Шифры специальностей"])
        for row in rows:
            sheet.append(row)
        buffer = io.BytesIO()
        workbook.save(buffer)
        return buffer.getvalue()

    etl.import_official_file("vak-list", filename="vak.xlsx", raw=make([
        ["First", "2219-0279", "К2", "5.2.3"],
        ["Second", "2219-0287", "К3", "5.2.6"],
    ]), **common)
    etl.import_official_file("vak-list", filename="vak.xlsx", raw=make([
        ["First", "2219-0279", "К2", "5.2.3"],
    ]), **common)
    assert query_one("SELECT status FROM publication_claims WHERE entity_id='issn:22190287'"
                     " AND field='vak_status'")["status"] == "superseded"
    assert query_one("SELECT status FROM publication_claims WHERE entity_id='issn:22190279'"
                     " AND field='vak_status'")["status"] == "active"


def test_partial_file_does_not_supersede_valid_rows() -> None:
    seed_source("vak-list", auth_type="file")
    common = dict(source_url="https://example.org/vak.xlsx", license_note="Official",
                  release_date="2026-11-28", verified=True)

    def make(rows: list[list[str]]) -> bytes:
        workbook = Workbook()
        sheet = workbook.active
        sheet.append(["Название журнала", "ISSN", "Группа", "Шифры специальностей"])
        for row in rows:
            sheet.append(row)
        buffer = io.BytesIO()
        workbook.save(buffer)
        return buffer.getvalue()

    etl.import_official_file("vak-list", filename="vak.xlsx", raw=make([
        ["First", "2219-0279", "К2", "5.2.3"],
        ["Second", "2219-0287", "К3", "5.2.6"],
    ]), **common)
    partial = etl.import_official_file("vak-list", filename="vak.xlsx", raw=make([
        ["First", "2219-0279", "К2", "5.2.3"],
        ["Bad ISSN", "2219-0270", "К2", "5.2.3"],
    ]), **common)
    assert partial["status"] == "partial"
    assert query_one("SELECT status FROM publication_claims WHERE entity_id='issn:22190287'"
                     " AND field='vak_status'")["status"] == "active"


def test_scopus_sjr_white_list_and_hijacked_importers() -> None:
    seed_source("scopus-sources", auth_type="licensed_file")
    scopus = csv_bytes(["Source title", "ISSN", "Coverage status", "Coverage years"],
                       [["Old journal", "2219-0279", "Discontinued", "2010-2024"]])
    result = etl.import_official_file(
        "scopus-sources", filename="scopus.csv", raw=scopus,
        source_url="https://example.org/scopus.csv", license_note="Licensed official file",
        release_date="2026-11-28", verified=True)
    assert result["status"] == "success"
    assert query_one("SELECT value_json FROM publication_claims WHERE field='scopus_status'")[
        "value_json"] == '"discontinued"'

    seed_source("sjr", auth_type="file")
    sjr = csv_bytes(["Title", "ISSN", "Year", "SJR", "Quartile", "Subject area"],
                    [["Economics journal", "2219-0279", "2025", "0,75", "Q2", "Economics"]])
    etl.import_official_file("sjr", filename="sjr.csv", raw=sjr,
                             source_url="https://example.org/sjr.csv", license_note="Official export",
                             release_date="2025-12-31", verified=True)
    assert json.loads(query_one("SELECT value_json FROM publication_claims WHERE field='sjr'")[
        "value_json"]) == 0.75

    seed_source("white-list-rcsi", auth_type="file")
    white = csv_bytes(["Journal", "ISSN", "Level"], [["White journal", "2219-0279", "Уровень 2"]])
    etl.import_official_file("white-list-rcsi", filename="white.csv", raw=white,
                             source_url="https://example.org/white.csv", license_note="Official export",
                             release_date="2026-11-28", verified=True)
    assert json.loads(query_one("SELECT value_json FROM publication_claims"
                                " WHERE field='white_list_level'")["value_json"]) == 2

    seed_source("hijacked-signals", auth_type="manual")
    hijacked = json.dumps([{"title": "Fake site", "issn": "2219-0279",
                            "domain": "fake.example", "legitimate_domain": "journal.example",
                            "evidence_url": "https://example.org/evidence"}]).encode()
    etl.import_official_file("hijacked-signals", filename="hijacked.json", raw=hijacked,
                             source_url="https://example.org/hijacked.json",
                             license_note="Evidence snapshot, manual review", release_date="2026-11-28",
                             verified=True)
    risk = json.loads(query_one("SELECT value_json FROM publication_claims WHERE field='risk_signal'")[
        "value_json"])
    assert risk["kind"] == "hijacked"
    assert "не бинарный ярлык" in risk["note"]


def test_file_import_requires_verification_and_valid_headers() -> None:
    with pytest.raises(ValueError, match="max_pages"):
        etl.ConnectorRequest(max_pages=0)
    seed_source("vak-list", auth_type="file")
    with pytest.raises(etl.SourceError, match="подтвердить"):
        etl.import_official_file(
            "vak-list", filename="vak.xlsx", raw=b"dummy",
            source_url="https://example.org/vak.xlsx", license_note="test",
            release_date="2026-11-28", verified=False)
    with pytest.raises(etl.SourceError, match="допустимы"):
        etl.import_official_file(
            "vak-list", filename="vak.csv", raw=b"a;b\n1;2\n",
            source_url="https://example.org/vak.csv", license_note="test",
            release_date="2026-11-28", verified=True)
    with pytest.raises(etl.SourceError, match="заголовки"):
        etl.read_table("bad.csv", "Title;title\nA;B\n".encode())

    seed_source("sjr", auth_type="file")
    nan_file = csv_bytes(["Title", "ISSN", "Year", "SJR"],
                         [["Bad metric", "2219-0279", "2025", "NaN"]])
    result = etl.import_official_file(
        "sjr", filename="sjr.csv", raw=nan_file, source_url="https://example.org/sjr.csv",
        license_note="Official", release_date="2025-12-31", verified=True)
    assert result["status"] == "error"
    assert result["rejected_count"] == 1


def test_api_rights_run_health_and_file_upload(api, users, http_mock) -> None:
    seed_source()
    denied = api.post("/api/publication-cycle/connectors/crossref/run", login="leader1",
                      json={"doi": "10.1234/example"})
    assert denied.status_code == 403
    route = http_mock.get(host="api.crossref.org", path__regex=r"/works/.+").respond(
        200, json=crossref_payload())
    response = api.post("/api/publication-cycle/connectors/crossref/run", login="secretary",
                        json={"doi": "10.1234/example"})
    assert response.status_code == 200, response.text
    assert response.json()["claim_count"] > 0
    assert route.call_count == 1
    health = api.get("/api/publication-cycle/source-health", login="leader1")
    assert health.status_code == 200
    assert health.json()["items"][0]["health"] == "fresh"
    runs = api.get("/api/publication-cycle/runs", login="leader1").json()["items"]
    assert runs[0]["actor_login"] == "secretary"

    seed_source("vak-list", auth_type="file")
    denied = api.post(
        "/api/publication-cycle/imports/vak-list", login="leader1",
        files={"file": ("vak.csv", b"a;b\n1;2\n", "text/csv")},
        data={"verified": "true", "source_url": "https://example.org/vak.xlsx",
              "license_note": "test", "release_date": "2026-11-28"})
    assert denied.status_code == 403

    workbook = Workbook()
    sheet = workbook.active
    sheet.append(["Название журнала", "ISSN", "Группа", "Шифры специальностей"])
    sheet.append(["API journal", "2219-0279", "К3", "5.2.3"])
    buffer = io.BytesIO()
    workbook.save(buffer)
    uploaded = api.post(
        "/api/publication-cycle/imports/vak-list", login="secretary",
        files={"file": ("vak.xlsx", buffer.getvalue(),
                        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
        data={"verified": "true", "source_url": "https://example.org/vak.xlsx",
              "license_note": "Официальный файл для теста", "release_date": "2026-11-28"})
    assert uploaded.status_code == 200, uploaded.text
    assert uploaded.json()["accepted_count"] == 1
    assert uploaded.json()["run"]["claim_count"] >= 4
    imports = api.get("/api/publication-cycle/imports", login="leader1").json()["items"]
    assert imports[0]["source_id"] == "vak-list"
