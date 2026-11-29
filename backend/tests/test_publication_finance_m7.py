# -*- coding: utf-8 -*-
"""M7: waivers, transformative agreements и потолок грантового бюджета."""
from __future__ import annotations

from test_publication_intelligence_m6 import add_currency_claim
from test_publication_journals_m3 import add_claims


def finance_journal(api, entity_id: str = "issn:1234567X", waiver=None) -> None:
    values = {
        "title": "Finance Journal",
        "apc": {"charge": {"value": 1000, "currency": "EUR"}},
        "review_days": 30,
        "transformative_agreement": {
            "discount_percent": 30, "agreement_id": "TA-1", "funder": "Consortium",
            "valid_until": "2027-12-31",
        },
    }
    if waiver is not None:
        values["waiver"] = waiver
    add_claims(api, "finance-source", entity_id, values)


def make_grant(api, funding_max: int = 60_000) -> str:
    response = api.post("/api/grants", login="secretary", json={
        "funder": "Test Fund", "title": "Publication support", "deadline_at": "2027-12-31",
        "status": "open", "funding_max": funding_max, "currency": "RUB",
    })
    assert response.status_code == 201, response.text
    return response.json()["id"]


def test_finance_quote_combines_waiver_agreement_and_grant(api, users) -> None:
    finance_journal(api, waiver={"type": "percent", "percent": 20})
    add_currency_claim(api, "cbr", "EUR", {"date": "29.11.2026", "nominal": 1, "value": 100.0})
    grant_id = make_grant(api, 60_000)

    response = api.get(
        f"/api/publication-cycle/journals/issn%3A1234567X/finance/quote?grant_id={grant_id}",
        login="leader1")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["gross_rub"] == 100_000.0
    assert body["waiver_amount_rub"] == 20_000.0
    assert body["agreement_amount_rub"] == 30_000.0
    assert body["net_rub"] == 50_000.0
    assert body["grant"]["ceiling"] == 60_000.0
    assert body["grant_remaining_rub"] == 10_000.0
    assert body["decision"] == "within_budget"
    assert body["waiver"]["claim_id"] and body["agreement"]["claim_id"]
    assert body["agreement"]["agreement_id"] == "TA-1"

    without_grant = api.get(
        "/api/publication-cycle/journals/issn%3A1234567X/finance/quote", login="leader1").json()
    assert without_grant["decision"] == "unknown_budget"
    assert without_grant["net_rub"] == 50_000.0


def test_finance_quote_is_manual_for_unstructured_waiver(api, users) -> None:
    finance_journal(api, "issn:12345670", waiver="по согласованию")
    add_currency_claim(api, "cbr", "EUR", {"date": "29.11.2026", "nominal": 1, "value": 100.0})
    body = api.get(
        "/api/publication-cycle/journals/issn%3A12345670/finance/quote", login="leader1").json()
    assert body["waiver"]["status"] == "manual"
    assert body["decision"] == "manual_review"


def test_finance_import_parser_previews_csv_without_writes(api, users) -> None:
    csv_data = (
        "issn,field,full,percent,discount_percent,agreement_id,funder,valid_until\n"
        "12345679,waiver,false,20,,,,\n"
        "12345679,transformative_agreement,,,30,TA-1,Consortium,2027-12-31\n"
        "bad-issn,waiver,true,,, ,,\n"
    )
    response = api.post(
        "/api/publication-cycle/finance/import/preview", login="secretary",
        files={"file": ("finance.csv", csv_data.encode("utf-8"), "text/csv")})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["accepted_count"] == 2
    assert body["rejected_count"] == 1
    assert body["items"][0]["entity_id"] == "issn:12345679"
    assert body["items"][0]["value"] == {"type": "percent", "percent": 20.0}
    assert body["items"][1]["value"]["agreement_id"] == "TA-1"
    assert body["errors"][0]["row"] == 4


def test_finance_quote_fails_closed_without_rate_and_archived_grant(api, users) -> None:
    finance_journal(api, "issn:12345670", waiver={"type": "full"})
    no_rate = api.get(
        "/api/publication-cycle/journals/issn%3A12345670/finance/quote", login="leader1").json()
    assert no_rate["decision"] == "unknown"
    assert no_rate["net_rub"] is None

    add_currency_claim(api, "cbr", "USD", {"date": "29.11.2026", "nominal": 1, "value": 90.0})
    grant_id = make_grant(api, 10_000)
    archived = api.post(f"/api/grants/{grant_id}/archive", login="secretary")
    assert archived.status_code == 200, archived.text
    missing = api.get(
        f"/api/publication-cycle/journals/issn%3A12345670/finance/quote?grant_id={grant_id}",
        login="leader1")
    assert missing.status_code == 404, missing.text
