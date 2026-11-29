# -*- coding: utf-8 -*-
"""M6: конвертация APC по ЦБ, ru/en термины и профильное ранжирование."""
from __future__ import annotations

import hashlib
import json

from app.db import query_one
from app.services.publication_ranking import seed_weights
from app.utils import now_iso
from test_publication_journals_m3 import add_claims, catalog_fixture, seed_source


def add_currency_claim(api, source_id: str, code: str, value: dict, *,
                       retrieved_at: str | None = None) -> None:
    seed_source(source_id, priority=100, ttl=86_400)
    body = json.dumps({"currency": code, "value": value}, ensure_ascii=False, sort_keys=True)
    snapshot = api.post("/api/publication-cycle/snapshots", login="secretary", json={
        "source_id": source_id,
        "request_url": f"https://{source_id}.example/rates/{code}",
        "content_hash": hashlib.sha256(body.encode()).hexdigest(),
        "content_type": "application/json", "body": body, "license_note": "official XML",
    })
    assert snapshot.status_code == 201, snapshot.text
    payload = {
        "entity_type": "currency", "entity_id": f"currency:{code}", "field": "rate_rub",
        "value": value, "source_id": source_id, "snapshot_id": snapshot.json()["id"],
        "url": f"https://{source_id}.example/rates/{code}",
    }
    if retrieved_at:
        payload["retrieved_at"] = retrieved_at
    response = api.post("/api/publication-cycle/claims", login="secretary", json=payload)
    assert response.status_code == 201, response.text


def test_currency_rate_and_apc_conversion_are_provenanced(api, users) -> None:
    catalog_fixture(api)
    add_currency_claim(api, "cbr", "EUR", {"date": "29.11.2026", "nominal": 1, "value": 100.0})
    rate = api.get("/api/publication-cycle/currencies/rates?code=EUR", login="leader1")
    assert rate.status_code == 200, rate.text
    body = rate.json()
    assert body["usable"] is True and body["rate"] == 100.0 and body["claim_id"]

    converted = api.get(
        "/api/publication-cycle/journals/issn%3A22190279/apc/conversion?to=RUB",
        login="leader1")
    assert converted.status_code == 200, converted.text
    options = converted.json()["options"]
    assert options and any(item["result"].get("usable") for item in options)
    assert any(item["result"].get("value") == 50_000.0 for item in options)
    assert all(item["result"].get("claims") for item in options if item["result"].get("usable"))

    rub = api.get("/api/publication-cycle/currencies/rates?code=RUB", login="leader1").json()
    assert rub["usable"] is True and rub["identity"] is True


def test_currency_fail_closed_on_stale_conflict_and_unsupported(api, users) -> None:
    add_currency_claim(api, "cbr", "USD", {"date": "29.11.2026", "nominal": 1, "value": 90.0},
                       retrieved_at="2020-01-01T00:00:00+00:00")
    stale = api.get("/api/publication-cycle/currencies/rates?code=USD", login="leader1").json()
    assert stale["usable"] is False and stale["reason"] == "stale_rate"

    add_currency_claim(api, "cbr", "EUR", {"date": "29.11.2026", "nominal": 1, "value": 100.0})
    add_currency_claim(api, "cbr-alt", "EUR", {"date": "29.11.2026", "nominal": 1, "value": 120.0})
    conflict = api.get("/api/publication-cycle/currencies/rates?code=EUR", login="leader1").json()
    assert conflict["usable"] is False and conflict["reason"] == "conflict_rate"

    unsupported = api.get("/api/publication-cycle/currencies/rates?code=GBP", login="leader1").json()
    assert unsupported["usable"] is False and unsupported["reason"] == "unsupported_currency"


def test_term_expansion_and_translated_search(api, users) -> None:
    catalog_fixture(api)
    terms = api.get("/api/publication-cycle/journals/terms?q=%D1%8D%D0%BA%D0%BE%D0%BD%D0%BE%D0%BC%D0%B8%D0%BA%D0%B0",
                    login="leader1")
    assert terms.status_code == 200, terms.text
    assert "economics" in terms.json()["groups"][0]["variants"]
    assert terms.json()["dictionary_version"] == "m6-1"

    plain = api.get("/api/publication-cycle/journals?q=law", login="leader1").json()
    expanded = api.get("/api/publication-cycle/journals?q=law&expand_terms=true",
                       login="leader1").json()
    assert plain["total"] == 0
    assert any(item["id"] == "issn:22190287" for item in expanded["items"])


def test_profile_ranking_is_explainable_and_not_a_global_rating(api, users) -> None:
    catalog_fixture(api)
    add_currency_claim(api, "cbr", "EUR", {"date": "29.11.2026", "nominal": 1, "value": 100.0})

    denied = api.post("/api/publication-cycle/journals/rank", login="leader1", json={
        "profile_id": "dissertation", "ids": ["issn:22190279"], "terms": "экономика"})
    assert denied.status_code == 409, denied.text

    seed = seed_weights()
    assert seed["profile_count"] == 3 and seed["claim_count"] == 18
    response = api.post("/api/publication-cycle/journals/rank", login="leader1", json={
        "profile_id": "dissertation",
        "ids": ["issn:22190279", "issn:22190287"],
        "terms": "экономика", "budget_rub": 100_000,
    })
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["note"].startswith("Профильный расчёт")
    assert len(body["items"]) == 2
    first = body["items"][0]
    assert first["score"] is not None and 0 < first["coverage"] <= 1
    assert {factor["key"] for factor in first["factors"]} == {
        "thematic_match", "indexing", "timing", "apc", "reputation", "risk"}
    assert all(factor["weight_claim_id"] for factor in first["factors"])
    assert sum(factor["weight"] for factor in first["factors"]) == 1.0

    search = api.get("/api/publication-cycle/journals?q=", login="leader1").json()
    assert all("score" not in item and "rank" not in item for item in search["items"])
    assert query_one("SELECT 1 FROM publication_claims WHERE entity_type='profile' LIMIT 1")
