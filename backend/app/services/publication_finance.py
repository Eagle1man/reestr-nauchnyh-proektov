# -*- coding: utf-8 -*-
"""M7: финансирование APC — waivers, transformative agreements, grant ceiling.

Расчёт объяснимый и fail-closed: отсутствующая ставка, неизвестный waiver или
неизвестная валюта не заменяются нулём. `funding_max` гранта — потолок
конкурса, а не подтверждённый остаток бюджета.
"""
from __future__ import annotations

import re
from typing import Any

from ..db import query_one
from ..services import publication_currency, publication_journals


class FinanceError(ValueError):
    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.status_code = status_code


def _discount(resolution: dict | None, label: str) -> dict:
    if not resolution or resolution.get("value") in (None, "", [], {}):
        return {"kind": "none", "percent": 0.0, "status": "none", "label": label,
                "claim_id": None, "source": None}
    value = resolution.get("value")
    kind = "manual"
    percent = None
    if isinstance(value, bool):
        kind, percent = ("full" if value else "none"), (100.0 if value else 0.0)
    elif isinstance(value, (int, float)) and not isinstance(value, bool):
        kind, percent = "percent", max(0.0, min(100.0, float(value)))
    elif isinstance(value, str):
        text = value.strip().casefold()
        if text in {"full", "100%", "100", "полный", "полная", "полное"}:
            kind, percent = "full", 100.0
        elif text in {"none", "no", "нет", "отсутствует"}:
            kind, percent = "none", 0.0
        else:
            match = re.search(r"(\d{1,3}(?:[.,]\d+)?)\s*%", text)
            if match:
                kind, percent = "percent", max(0.0, min(100.0, float(
                    match.group(1).replace(",", "."))))
    elif isinstance(value, dict):
        raw = value.get("percent", value.get("discount_percent"))
        if value.get("full") is True or str(value.get("type") or "").casefold() in {"full", "waiver"}:
            kind, percent = "full", 100.0
        elif raw is not None:
            try:
                kind, percent = "percent", max(0.0, min(100.0, float(raw)))
            except (TypeError, ValueError):
                kind, percent = "manual", None
        elif str(value.get("type") or "").casefold() in {"none", "no"}:
            kind, percent = "none", 0.0
    status = "available" if percent is not None else "manual"
    return {"kind": kind, "percent": percent, "status": status, "label": label,
            "claim_id": resolution.get("claim_id"), "source": resolution.get("source_id"),
            "retrieved_at": resolution.get("retrieved_at"), "url": resolution.get("url"),
            "reason": None if percent is not None else "Условие waiver/agreement не удалось выразить в процентах"}


def _agreement(journal: dict) -> dict:
    fields = journal.get("fields", {})
    resolution = fields.get("transformative_agreement") or fields.get("transformative_agreements")
    if not resolution:
        return _discount(None, "transformative_agreement")
    result = _discount(resolution, "transformative_agreement")
    value = resolution.get("value")
    if isinstance(value, dict):
        result["agreement_id"] = value.get("agreement_id") or value.get("id")
        result["funder"] = value.get("funder")
        result["valid_until"] = value.get("valid_until")
    return result


def _grant_ceiling(grant_id: str) -> dict:
    grant = query_one("SELECT * FROM grants WHERE id=? AND status!='archived'", (grant_id,))
    if grant is None:
        raise FinanceError("Грант не найден", 404)
    amount = grant["funding_max"]
    if amount is None:
        return {"grant_id": grant["id"], "funder": grant["funder"], "title": grant["title"],
                "ceiling": None, "usable": False, "reason": "funding_max_not_set"}
    converted = publication_currency.convert(amount, grant["currency"], "RUB")
    return {"grant_id": grant["id"], "funder": grant["funder"], "title": grant["title"],
            "source_currency": grant["currency"], "amount": amount,
            "ceiling": converted.get("value") if converted.get("usable") else None,
            "usable": bool(converted.get("usable")),
            "reason": converted.get("reason"),
            "conversion": converted}


def quote(journal_id: str, grant_id: str | None = None) -> dict:
    journal = publication_journals.get_journal(journal_id)
    converted = journal.get("apc", {}).get("converted", {}).get("options", [])
    usable = [item["result"] for item in converted if item["result"].get("usable")]
    gross = usable[0].get("value") if usable else None
    waiver = _discount(journal.get("oa", {}).get("waiver"), "waiver")
    agreement = _agreement(journal)
    grant = _grant_ceiling(grant_id) if grant_id else None

    discounts = [item for item in (waiver, agreement) if item["status"] == "available"]
    manual_discounts = [item for item in (waiver, agreement) if item["status"] == "manual"]
    percent = min(100.0, sum(item["percent"] or 0.0 for item in discounts))
    net = None if gross is None else round(gross * (1 - percent / 100.0), 2)
    waiver_amount = None if gross is None else round(gross * (waiver["percent"] or 0.0) / 100.0, 2)
    agreement_amount = None if gross is None else round(gross * (agreement["percent"] or 0.0) / 100.0, 2)
    remaining = None
    if net is not None and grant and grant.get("usable") and grant.get("ceiling") is not None:
        remaining = round(grant["ceiling"] - net, 2)

    if gross is None:
        decision, reason = "unknown", usable[0].get("reason") if usable else "apc_conversion_unavailable"
    elif manual_discounts:
        decision, reason = "manual_review", "Есть waiver/agreement с нечисловыми условиями"
    elif net <= 0:
        decision, reason = "covered", "APC полностью покрыт waiver/agreement"
    elif grant is None:
        decision, reason = "unknown_budget", "Грант не выбран; остаток бюджета неизвестен"
    elif not grant.get("usable") or grant.get("ceiling") is None:
        decision, reason = "manual_review", grant.get("reason") or "Потолок гранта неизвестен"
    elif remaining >= 0:
        decision, reason = "within_budget", "APC укладывается в потолок конкурса"
    else:
        decision, reason = "over_budget", "APC превышает потолок конкурса"

    return {"journal_id": journal["id"], "title": journal["title"],
            "currency": "RUB", "gross_rub": gross,
            "waiver": waiver, "agreement": agreement,
            "waiver_amount_rub": waiver_amount,
            "agreement_amount_rub": agreement_amount,
            "discount_percent": percent,
            "net_rub": net, "grant": grant, "grant_remaining_rub": remaining,
            "decision": decision, "reason": reason,
            "apc_claims": [item.get("claims") or [] for item in usable],
            "note": "funding_max — потолок конкурса, а не подтверждённый остаток бюджета; "
                    "суммы в RUB, курсы и условия имеют provenance."}
