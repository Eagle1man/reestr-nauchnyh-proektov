# -*- coding: utf-8 -*-
"""M6: конвертация APC по официальным курсам ЦБ РФ.

Источник — только active claims `currency:<CODE>/rate_rub`, записанные
коннектором ЦБ. Отсутствующий, конфликтующий или устаревший курс не
подставляется молча: в таком случае возвращается `usable=False` и причина.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from ..db import query

SUPPORTED = {"RUB", "EUR", "USD"}


class CurrencyError(ValueError):
    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.status_code = status_code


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


def _rate_claim(code: str) -> tuple[dict | None, dict]:
    rows = [dict(row) for row in query(
        "SELECT c.*,s.title AS source_title,s.priority AS source_priority,"
        "s.ttl_seconds AS source_ttl FROM publication_claims c"
        " JOIN publication_sources s ON s.id=c.source_id"
        " WHERE c.entity_type='currency' AND c.entity_id=? AND c.field='rate_rub'"
        " AND c.status='active'", (f"currency:{code}",))]
    if not rows:
        return None, {"usable": False, "reason": "missing_rate", "code": code}
    try:
        values = []
        for row in rows:
            value = json.loads(row.get("value_json") or "{}")
            nominal = float(value.get("nominal") or 0)
            rate = float(value.get("value") or 0)
            if nominal <= 0 or rate <= 0:
                raise ValueError
            values.append((row, value, rate / nominal))
    except (TypeError, ValueError, AttributeError):
        return None, {"usable": False, "reason": "invalid_rate", "code": code}
    distinct = {round(item[2], 10) for item in values}
    if len(distinct) > 1:
        return None, {"usable": False, "reason": "conflict_rate", "code": code,
                      "claim_ids": [row["id"] for row, _, _ in values]}
    row, value, rate = sorted(values, key=lambda item: (
        int(item[0].get("source_priority") or 0),
        _parse_time(item[0].get("retrieved_at")) or datetime.min.replace(tzinfo=timezone.utc),
    ), reverse=True)[0]
    ttl = int(row.get("source_ttl") or 0)
    retrieved = _parse_time(row.get("retrieved_at"))
    if ttl <= 0 or retrieved is None:
        return None, {"usable": False, "reason": "unknown_freshness", "code": code,
                      "claim_id": row["id"]}
    if (datetime.now(timezone.utc) - retrieved).total_seconds() > ttl:
        return None, {"usable": False, "reason": "stale_rate", "code": code,
                      "claim_id": row["id"], "retrieved_at": row["retrieved_at"]}
    return ({"rate": rate, "code": code, "claim_id": row["id"],
             "source_id": row["source_id"], "source_title": row["source_title"],
             "url": row["url"], "retrieved_at": row["retrieved_at"],
             "date": value.get("date"), "name": value.get("name"),
             "method": row["method"], "license_note": row["license_note"]},
            {"usable": True, "code": code})


def rate(code: str) -> dict:
    code = str(code or "").upper()
    if code not in SUPPORTED:
        return {"usable": False, "reason": "unsupported_currency", "code": code}
    if code == "RUB":
        return {"usable": True, "code": "RUB", "rate": 1.0, "identity": True,
                "reason": "RUB is the base currency by definition"}
    found, status = _rate_claim(code)
    if found is None:
        return status
    return {**found, **status}


def convert(amount: float, currency: str, to: str = "RUB") -> dict:
    """Возвращает сумму в `to` или fail-closed результат без числа."""
    try:
        value = float(amount)
    except (TypeError, ValueError):
        return {"usable": False, "reason": "invalid_amount"}
    source = str(currency or "").upper()
    target = str(to or "RUB").upper()
    if source not in SUPPORTED or target not in SUPPORTED:
        return {"usable": False, "reason": "unsupported_currency",
                "code": source if source not in SUPPORTED else target}
    if source == target:
        return {"usable": True, "value": value, "currency": target,
                "rate": 1.0, "identity": True}
    source_rate = rate(source)
    if not source_rate.get("usable"):
        return source_rate
    target_rate = rate(target)
    if not target_rate.get("usable"):
        return target_rate
    rub = value * source_rate["rate"]
    return {"usable": True, "value": rub / target_rate["rate"], "currency": target,
            "source_currency": source, "source_rate": source_rate["rate"],
            "target_rate": target_rate["rate"],
            "claims": [source_rate.get("claim_id"), target_rate.get("claim_id")],
            "sources": [source_rate.get("source_id"), target_rate.get("source_id")],
            "retrieved_at": [source_rate.get("retrieved_at"), target_rate.get("retrieved_at")]}
