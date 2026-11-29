# -*- coding: utf-8 -*-
"""M3: каталог журналов, поиск ru/en, фильтры, provenance и сравнение."""
from __future__ import annotations

import hashlib
import json

import httpx
import respx

from app.db import execute, query_one, scalar
from app.utils import now_iso


def seed_source(source_id: str, priority: int = 90, ttl: int = 2_592_000) -> None:
    now = now_iso()
    # В каждом тесте база свежая; IF NOT EXISTS делает helper удобным для повторных вызовов.
    from app.db import execute
    execute(
        "INSERT OR IGNORE INTO publication_sources"
        " (id,title,base_url,docs_url,priority,auth_type,rate_limit_per_sec,ttl_seconds,"
        " license_note,allowed_use,enabled,created_at,updated_at)"
        " VALUES(?,?,?,?,?,?,?,?,?,?,1,?,?)",
        (source_id, source_id, f"https://{source_id}.example", f"https://{source_id}.example/docs",
         priority, "none", 1, ttl, "test license", "test", now, now),
    )


def add_claims(api, source_id: str, entity_id: str, values: dict, *,
               suffix: str = "", retrieved_at: str | None = None) -> None:
    seed_source(source_id)
    body = json.dumps({"source": source_id, "entity": entity_id, "values": values},
                      ensure_ascii=False, sort_keys=True)
    snapshot = api.post("/api/publication-cycle/snapshots", login="secretary", json={
        "source_id": source_id,
        "request_url": f"https://{source_id}.example/{entity_id}/{suffix or 'data'}",
        "content_hash": hashlib.sha256(body.encode()).hexdigest(),
        "content_type": "application/json", "body": body,
        "license_note": "test license",
    })
    assert snapshot.status_code == 201, snapshot.text
    for field, value in values.items():
        payload = {
            "entity_type": "journal", "entity_id": entity_id, "field": field,
            "value": value, "source_id": source_id, "snapshot_id": snapshot.json()["id"],
            "url": f"https://{source_id}.example/evidence/{field}",
        }
        if retrieved_at:
            payload["retrieved_at"] = retrieved_at
        response = api.post("/api/publication-cycle/claims", login="secretary", json=payload)
        assert response.status_code == 201, response.text


def catalog_fixture(api) -> None:
    add_claims(api, "vak-list", "issn:22190279", {
        "title": "Экономика и управление", "vak_group": "K2", "vak_status": "included",
        "specialty_codes": ["5.2.3", "5.2.6"], "pissn": "2219-0279",
    })
    add_claims(api, "verified-manual", "issn:22190279", {
        "title": "Экономика и управление", "vak_group": "K2", "vak_status": "included",
        "specialty_codes": ["5.2.3", "5.2.6"], "asjc_codes": ["2000", "2002"],
    })
    add_claims(api, "scopus-sources", "issn:22190279", {
        "title": "Экономика и управление", "scopus_status": "active",
        "coverage_years": "2010-2026", "publisher": "Test University", "eissn": "2219-0287",
    })
    add_claims(api, "sjr", "issn:22190279", {
        "title": "Экономика и управление", "sjr": 0.75, "sjr_year": 2025,
        "quartile": "Q2", "subject_area": "Economics", "h_index": 20,
    })
    add_claims(api, "doaj", "issn:22190279", {
        "title": "Экономика и управление", "doaj_listed": True,
        "apc": {"charge": {"value": 500, "currency": "EUR"}},
        "license": [{"type": "CC BY", "url": "https://example.org/license"}],
        "publication_time": {"weeks": 8}, "review_days": 56, "review_process": "double anonymous",
        "country": "Russia", "language": ["ru", "en"],
        "keywords": ["экономика", "management"], "waiver": "по согласованию",
    })
    add_claims(api, "doaj", "issn:22190287", {
        "title": "Право и цифровая среда", "doaj_listed": True,
        "apc": {"charge": {"value": 0, "currency": "EUR"}},
        "publication_time": {"weeks": 12}, "review_days": 84,
        "country": "Russia", "language": ["ru"],
        "keywords": ["право"], "eissn": "2219-0287",
    })
    add_claims(api, "vak-list", "issn:22190287", {
        "title": "Право и цифровая среда", "vak_group": "K3", "vak_status": "included",
        "specialty_codes": ["5.1.3"],
    })
    add_claims(api, "scopus-sources", "issn:22190287", {
        "title": "Право и цифровая среда", "scopus_status": "discontinued",
        "coverage_years": "2015-2024",
    })


def test_catalog_projection_idempotent_and_search_ru_en(api, users) -> None:
    catalog_fixture(api)
    assert scalar("SELECT COUNT(*) FROM publication_journals") == 2
    assert scalar("SELECT COUNT(*) FROM publication_journal_fts") == 2
    before = scalar("SELECT COUNT(*) FROM publication_journal_subjects")
    # Повтор claim не создаёт новый журнал/предмет/FTF-строку.
    add_claims(api, "verified-manual", "issn:22190279", {
        "title": "Экономика и управление", "vak_group": "K2", "vak_status": "included",
        "specialty_codes": ["5.2.3", "5.2.6"], "asjc_codes": ["2000", "2002"],
    }, suffix="data")
    assert scalar("SELECT COUNT(*) FROM publication_journals") == 2
    assert scalar("SELECT COUNT(*) FROM publication_journal_subjects") == before
    assert scalar("SELECT COUNT(*) FROM publication_journal_fts") == 2

    found = api.get("/api/publication-cycle/journals", login="leader1",
                    params={"q": "экономика"}).json()
    assert found["total"] == 1
    assert found["items"][0]["id"] == "issn:22190279"
    found = api.get("/api/publication-cycle/journals", login="leader1",
                    params={"q": "management"}).json()
    assert found["total"] == 1
    found = api.get("/api/publication-cycle/journals", login="leader1",
                    params={"q": "право"}).json()
    assert found["total"] == 1
    assert found["items"][0]["id"] == "issn:22190287"


def test_catalog_filters_and_sort_without_global_score(api, users) -> None:
    catalog_fixture(api)
    cases = [
        ({"vak_code": "5.2.3"}, "issn:22190279"),
        ({"asjc": "2000"}, "issn:22190279"),
        ({"quartile": "Q2"}, "issn:22190279"),
        ({"max_apc": 0, "apc_currency": "EUR"}, "issn:22190287"),
        ({"max_review_days": 70}, "issn:22190279"),
        ({"language": "en"}, "issn:22190279"),
        ({"country": "Russia"}, None),
        ({"oa": True}, None),
    ]
    for params, expected in cases:
        response = api.get("/api/publication-cycle/journals", login="leader1", params=params)
        assert response.status_code == 200, response.text
        data = response.json()
        if expected:
            assert [item["id"] for item in data["items"]] == [expected], (params, data)
        else:
            assert data["total"] == 2, (params, data)
        assert all("score" not in item and "rank" not in item for item in data["items"])
    facets = api.get("/api/publication-cycle/journals/filters", login="leader1").json()
    assert "5.2.3" in {item["code"] for item in facets["vak_codes"]}
    assert "2000" in {item["code"] for item in facets["asjc_codes"]}
    assert facets["quartiles"] == ["Q2"]
    assert facets["currencies"] == ["EUR"]


def test_journal_card_indexing_metrics_and_provenance(api, users) -> None:
    catalog_fixture(api)
    response = api.get("/api/publication-cycle/journals/issn:22190279", login="leader1")
    assert response.status_code == 200, response.text
    card = response.json()
    assert card["title"] == "Экономика и управление"
    matrix = {item["key"]: item for item in card["indexing"]}
    assert matrix["vak"]["status"] == "confirmed"
    assert matrix["vak"]["source_count"] == 2
    assert matrix["scopus"]["status"] == "single_source"
    assert matrix["doaj"]["value"] is True
    assert card["metrics"]["sjr"]["value"] == 0.75
    assert card["apc"]["parsed"] == {"value": 500.0, "currency": "EUR"}
    assert card["review"]["days"] == 56
    assert card["oa"]["is_oa"] is True
    assert card["oa"]["evidence"]
    eissn_identifier = next(item for item in card["identifiers"] if item["value"] == "22190287")
    assert eissn_identifier["claim_id"] == card["fields"]["eissn"]["claim_id"]
    assert "indexing_confirmed_2_sources" in card["badges"]
    for field in ("title", "vak_group", "scopus_status", "sjr", "apc", "license"):
        resolution = card["fields"][field]
        assert resolution["claim_id"]
        assert resolution["source_id"]
        assert resolution["retrieved_at"]
        assert resolution["url"]
    assert all(matrix[key]["status"] != "missing" for key in ("vak", "scopus", "doaj"))
    assert matrix["wos"]["status"] == "missing"
    assert matrix["rcsi"]["status"] == "missing"


def test_missing_indexing_is_not_fabricated(api, users) -> None:
    add_claims(api, "manual", "issn:22190279", {"title": "Только название"})
    card = api.get("/api/publication-cycle/journals/issn:22190279", login="leader1").json()
    assert all(item["status"] == "missing" and item["value"] is None
               for item in card["indexing"])
    assert "indexing_confirmed_2_sources" not in card["badges"]
    assert card["fields"]["title"]["source_id"] == "manual"


def test_stale_and_conflict_are_visible_with_both_sources(api, users) -> None:
    add_claims(api, "publisher", "issn:22190279", {
        "title": "Конфликтный журнал", "apc": 700, "scopus_status": "active",
    }, retrieved_at="2020-01-01T00:00:00+00:00")
    add_claims(api, "doaj", "issn:22190279", {
        "title": "Конфликтный журнал", "apc": 500,
    })
    card = api.get("/api/publication-cycle/journals/issn:22190279", login="leader1").json()
    apc = card["fields"]["apc"]
    assert apc["conflict"] is True
    assert apc["status"] == "conflict"
    assert {claim["source_id"] for claim in apc["claims"]} == {"publisher", "doaj"}
    assert all(claim["url"] and claim["retrieved_at"] for claim in apc["claims"])
    scopus = card["fields"]["scopus_status"]
    assert scopus["freshness"] == "stale"
    assert "conflict" in card["badges"] and "stale" in card["badges"]


def test_compare_two_to_four_journals_has_no_single_index(api, users) -> None:
    catalog_fixture(api)
    response = api.post("/api/publication-cycle/journals/compare", login="leader1",
                        json={"ids": ["issn:22190279", "issn:22190287"]})
    assert response.status_code == 200, response.text
    data = response.json()
    assert "score" not in data and "ranking" not in data
    assert len(data["journals"]) == 2
    criteria = {item["key"]: item for item in data["criteria"]}
    assert {"vak", "scopus", "wos", "rcsi", "doaj", "sjr", "apc", "oa", "review", "risks"} \
        <= set(criteria)
    for criterion in data["criteria"]:
        assert set(criterion["cells"]) == {"issn:22190279", "issn:22190287"}
        for cell in criterion["cells"].values():
            assert "status" in cell and "freshness" in cell and "conflict" in cell
    vak = criteria["vak"]["cells"]["issn:22190279"]
    assert vak["source_count"] == 2
    assert vak["claim_id"]
    assert criteria["oa"]["cells"]["issn:22190287"]["value"]["is_oa"] is True
    assert criteria["oa"]["cells"]["issn:22190287"]["source_count"] >= 1
    assert criteria["risks"]["cells"]["issn:22190287"]["source_count"] >= 1
    assert criteria["risks"]["cells"]["issn:22190287"]["claim_id"]
    assert api.post("/api/publication-cycle/journals/compare", login="leader1",
                    json={"ids": ["issn:22190279"]}).status_code == 422
    assert api.post("/api/publication-cycle/journals/compare", login="leader1",
                    json={"ids": ["issn:22190279", "issn:22190287", "issn:22190279"]}).status_code == 400


def test_manual_override_refreshes_title_fts_and_subjects(api, users) -> None:
    add_claims(api, "override-a", "issn:22190279", {
        "title": "Старое название", "specialty_codes": ["5.2.3"],
    })
    add_claims(api, "override-b", "issn:22190279", {
        "title": "Новое название", "specialty_codes": ["5.2.6"],
    })
    conflicts = api.get("/api/publication-cycle/conflicts", login="secretary",
                        params={"status": "open"}).json()["items"]
    for field in ("title", "specialty_codes"):
        conflict = next(item for item in conflicts if item["field"] == field)
        claim_id = query_one("SELECT id FROM publication_claims WHERE source_id='override-b'"
                             " AND field=?", (field,))["id"]
        response = api.post(f"/api/publication-cycle/conflicts/{conflict['id']}/resolve",
                            login="secretary", json={"claim_id": claim_id,
                                                      "reason": "Проверено вручную"})
        assert response.status_code == 200, response.text
    card = api.get("/api/publication-cycle/journals/issn:22190279", login="leader1").json()
    assert card["title"] == "Новое название"
    assert api.get("/api/publication-cycle/journals", login="leader1",
                   params={"q": "Старое"}).json()["total"] == 0
    assert api.get("/api/publication-cycle/journals", login="leader1",
                   params={"q": "Новое"}).json()["total"] == 1
    assert api.get("/api/publication-cycle/journals", login="leader1",
                   params={"vak_code": "5.2.6"}).json()["total"] == 1
    assert api.get("/api/publication-cycle/journals", login="leader1",
                   params={"vak_code": "5.2.3"}).json()["total"] == 0


def test_openalex_source_id_country_and_apc_are_projected(api, users) -> None:
    from app.services.publication_sources import _openalex_source_claims
    drafts = _openalex_source_claims({
        "id": "https://openalex.org/S123", "display_name": "OpenAlex journal",
        "country_code": "US", "apc_prices": [{"price": 1200, "currency": "USD"}],
        "is_oa": True,
    }, "https://api.openalex.org/sources/S123")
    values = {draft.field: draft.value for draft in drafts}
    assert {draft.entity_id for draft in drafts} == {"openalex-source:s123"}
    add_claims(api, "openalex", "openalex-source:s123", values)
    response = api.get("/api/publication-cycle/journals/openalex-source:s123", login="leader1")
    assert response.status_code == 200, response.text
    card = response.json()
    assert card["country"] == "US"
    assert card["apc"]["parsed"] == {"value": 1200.0, "currency": "USD"}
    assert card["oa"]["is_oa"] is True


def test_doaj_inferred_status_is_boolean_and_exact_empty_delists(api, users) -> None:
    add_claims(api, "doaj", "issn:22190279", {"title": "DOAJ title only"})
    card = api.get("/api/publication-cycle/journals/issn:22190279", login="leader1").json()
    doaj = next(item for item in card["indexing"] if item["key"] == "doaj")
    assert doaj["value"] is True

    from app.services import publication_sources as etl
    seed_source("doaj")
    execute("UPDATE publication_sources SET base_url='https://doaj.example/api/v3',"
            "rate_limit_per_sec=1000 WHERE id='doaj'")
    payload = {"total": 1, "results": [{"bibjson": {
        "title": "Listed journal", "pissn": "2219-0287",
    }}]}
    with respx.mock(assert_all_called=False) as router:
        route = router.get(host="doaj.example", path__regex=r"/api/v3/search/journals/.+").mock(
            side_effect=[httpx.Response(200, json=payload),
                         httpx.Response(200, json={"total": 0, "results": []})])
        etl.run_connector("doaj", etl.ConnectorRequest(issn="2219-0287"))
        etl.run_connector("doaj", etl.ConnectorRequest(issn="2219-0287"))
    assert route.call_count == 2
    assert query_one("SELECT 1 FROM publication_claims WHERE source_id='doaj'"
                     " AND entity_id='issn:22190287' AND status='active'") is None


def test_apc_sort_is_currency_scoped_and_negative_values_are_rejected(api, users) -> None:
    add_claims(api, "manual", "issn:22190279", {"title": "USD journal", "apc": 1})
    add_claims(api, "manual", "issn:22190287", {"title": "EUR journal", "apc": 1000})
    add_claims(api, "manual", "issn:22190295", {"title": "Negative journal", "apc": -5})
    data = api.get("/api/publication-cycle/journals", login="leader1",
                   params={"sort": "apc", "apc_currency": "EUR"}).json()
    assert data["items"][0]["id"] == "issn:22190287"
    zero = api.get("/api/publication-cycle/journals", login="leader1",
                   params={"max_apc": 0, "apc_currency": "EUR"}).json()
    assert zero["total"] == 0


def test_review_days_do_not_use_publication_time(api, users) -> None:
    add_claims(api, "manual", "issn:22190279", {
        "title": "Review semantics", "review_days": 1,
        "publication_time": {"weeks": 4},
    })
    card = api.get("/api/publication-cycle/journals/issn:22190279", login="leader1").json()
    assert card["review"]["days"] == 1
    assert card["timeline"]["publication_time"]["value"] == {"weeks": 4}
    assert api.get("/api/publication-cycle/journals", login="leader1",
                   params={"max_review_days": 2}).json()["total"] == 1


def test_facets_use_effective_values_and_split_countries(api, users) -> None:
    add_claims(api, "facet-low", "issn:22190279", {
        "title": "Facet journal", "quartile": "Q1", "country": "Russia; China",
    })
    add_claims(api, "facet-high", "issn:22190279", {"quartile": "Q2"})
    execute("UPDATE publication_sources SET priority=100 WHERE id='facet-high'")
    facets = api.get("/api/publication-cycle/journals/filters", login="leader1").json()
    assert facets["quartiles"] == ["Q2"]
    assert facets["countries"] == ["China", "Russia"]
    assert api.get("/api/publication-cycle/journals", login="leader1",
                   params={"country": "China"}).json()["total"] == 1


def test_apc_filter_selects_requested_currency_across_fields(api, users) -> None:
    add_claims(api, "manual", "issn:22190279", {
        "title": "Multi currency", "apc": 1500,
        "apc_prices": [{"price": 1200, "currency": "USD"},
                       {"price": 900, "currency": "EUR"}],
    })
    data = api.get("/api/publication-cycle/journals", login="leader1",
                   params={"max_apc": 1000, "apc_currency": "EUR"}).json()
    assert data["total"] == 1
    assert data["items"][0]["apc"]["parsed"] == {"value": 900.0, "currency": "EUR"}
    assert data["items"][0]["apc"]["selected_field"] == "apc_prices"
    facets = api.get("/api/publication-cycle/journals/filters", login="leader1").json()
    assert facets["currencies"] == ["EUR", "USD"]


def test_legacy_openalex_id_gets_canonical_alias_and_rebuild(api, users) -> None:
    from app.services import publication_journals
    legacy = "openalex-source:https://openalex.org/S999"
    canonical = "openalex-source:s999"
    add_claims(api, "openalex", legacy, {
        "title": "Legacy OpenAlex", "country_code": "US",
        "openalex_id": "https://openalex.org/S999",
    })
    assert query_one("SELECT journal_id FROM publication_journal_aliases WHERE alias=?",
                     (legacy,))["journal_id"] == canonical
    assert api.get(f"/api/publication-cycle/journals/{legacy}", login="leader1").status_code == 200
    card = api.get("/api/publication-cycle/journals/openalex-source:s999", login="leader1").json()
    assert card["country"] == "US"
    assert api.get("/api/publication-cycle/journals", login="leader1",
                   params={"q": "Legacy OpenAlex"}).json()["items"][0]["id"] == canonical
    add_claims(api, "openalex", canonical, {"publisher": "Canonical Publisher"})
    add_claims(api, "openalex", legacy, {"title": "Legacy OpenAlex updated"})
    card = api.get("/api/publication-cycle/journals/openalex-source:s999", login="leader1").json()
    assert card["title"] == "Legacy OpenAlex updated"
    assert card["publisher"] == "Canonical Publisher"
    execute("DELETE FROM publication_journal_fts")
    execute("DELETE FROM publication_journal_aliases")
    execute("DELETE FROM publication_journals")
    execute("DELETE FROM publication_catalog_meta")
    assert publication_journals.ensure_catalog() == 2
    assert query_one("SELECT journal_id FROM publication_journal_aliases WHERE alias=?",
                     (legacy,))["journal_id"] == canonical


def test_openalex_identifier_is_independent_of_issn_identity(api, users) -> None:
    add_claims(api, "openalex", "issn:22190279", {
        "title": "OpenAlex with ISSN", "openalex_id": "https://openalex.org/S888",
        "country_code": "GB",
    })
    card = api.get("/api/publication-cycle/journals/issn:22190279", login="leader1").json()
    assert any(item["scheme"] == "OPENALEX" and item["value"] == "s888"
               for item in card["identifiers"])
    add_claims(api, "manual", "issn:22190287", {"title": "Other journal"})
    comparison = api.post("/api/publication-cycle/journals/compare", login="leader1",
                          json={"ids": ["issn:22190279", "issn:22190287"]}).json()
    country = next(item for item in comparison["criteria"] if item["key"] == "country")
    assert country["cells"]["issn:22190279"]["value"]["country_code"] == "GB"


def test_derived_doaj_status_is_stale_and_counts_as_oa(api, users) -> None:
    add_claims(api, "doaj", "issn:22190279", {"title": "Stale DOAJ"},
               retrieved_at="2020-01-01T00:00:00+00:00")
    card = api.get("/api/publication-cycle/journals/issn:22190279", login="leader1").json()
    doaj = next(item for item in card["indexing"] if item["key"] == "doaj")
    assert doaj["value"] is True and doaj["status"] == "stale"
    assert card["oa"]["is_oa"] is True
    assert any(item["field"] == "doaj_listed" for item in card["oa"]["evidence"])


def test_risk_comparison_prioritizes_conflict_and_stale(api, users) -> None:
    add_claims(api, "risk-a", "issn:22190279", {
        "title": "Risk journal", "scopus_status": "discontinued",
    }, retrieved_at="2020-01-01T00:00:00+00:00")
    add_claims(api, "risk-b", "issn:22190279", {"scopus_status": "active"})
    add_claims(api, "manual", "issn:22190287", {"title": "Other journal"})
    comparison = api.post("/api/publication-cycle/journals/compare", login="leader1",
                          json={"ids": ["issn:22190279", "issn:22190287"]}).json()
    risk = next(item for item in comparison["criteria"] if item["key"] == "risks")
    assert risk["cells"]["issn:22190279"]["status"] == "conflict"


def test_catalog_backfill_from_existing_claims(api, users) -> None:
    from app.services import publication_journals
    add_claims(api, "manual", "issn:22190279", {"title": "Backfill journal"})
    execute("DELETE FROM publication_journal_fts")
    execute("DELETE FROM publication_journals")
    execute("DELETE FROM publication_catalog_meta")
    assert publication_journals.ensure_catalog() == 1
    assert query_one("SELECT title FROM publication_journals WHERE id='issn:22190279'")["title"] == \
        "Backfill journal"
