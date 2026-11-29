# -*- coding: utf-8 -*-
"""M6: объяснимое профильное ранжирование журналов.

Это не рейтинг журналов: результат существует только внутри явно выбранного
профиля, каждый фактор показывает вес, исходные данные и claim. Веса берутся
из claims M0, а не из кода как «истина».
"""
from __future__ import annotations

import hashlib
import json
from typing import Any

from ..db import execute, query, query_one, transaction
from ..services import publication_currency, publication_journals, publication_sources
from ..services.publication_compliance import _indexing_value_state
from ..utils import new_id, now_iso

SOURCE_ID = "mcda-weights"
SOURCE_URL = "local://m0-attachments/mcda-criteria.csv"
WEIGHT_FIELDS = ("thematic_match", "indexing", "timing", "apc", "reputation", "risk")
PROFILES = {
    "dissertation": {"title": "Диссертация / ВАК", "entity_id": "profile:dissertation"},
    "grant_q1q2": {"title": "Грант Q1/Q2", "entity_id": "profile:grant_q1q2"},
    "fast_no_apc": {"title": "Быстро и без APC", "entity_id": "profile:fast_no_apc"},
}
# Веса из вложения M0; используются только при seed как содержимое snapshot.
APPROVED_WEIGHTS = {
    "dissertation": {"thematic_match": 0.25, "indexing": 0.30, "timing": 0.15,
                     "apc": 0.10, "reputation": 0.10, "risk": 0.10},
    "grant_q1q2": {"thematic_match": 0.25, "indexing": 0.35, "timing": 0.20,
                   "apc": 0.10, "reputation": 0.05, "risk": 0.05},
    "fast_no_apc": {"thematic_match": 0.25, "indexing": 0.05, "timing": 0.35,
                    "apc": 0.25, "reputation": 0.05, "risk": 0.05},
}


class RankingError(ValueError):
    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.status_code = status_code


def seed_weights() -> dict:
    """Завести утверждённые веса M0 как claims с source/snapshot."""
    body = json.dumps(APPROVED_WEIGHTS, ensure_ascii=False, sort_keys=True)
    with transaction():
        if query_one("SELECT 1 FROM publication_sources WHERE id=?", (SOURCE_ID,)) is None:
            now = now_iso()
            execute(
                "INSERT INTO publication_sources"
                " (id,title,base_url,docs_url,priority,auth_type,rate_limit_per_sec,ttl_seconds,"
                " license_note,allowed_use,enabled,created_at,updated_at)"
                " VALUES(?,?,'local://','local://',90,'none',1,2592000,?,?,1,?,?)",
                (SOURCE_ID, "MCDA weights (M0 attachment)",
                 "Утверждённый внутренний план M0", "internal", now, now),
            )
    snapshot, _created, _diff = publication_sources.upsert_snapshot(
        source_id=SOURCE_ID, request_url=SOURCE_URL, body=body,
        content_hash=hashlib.sha256(body.encode("utf-8")).hexdigest(),
        content_type="application/json", status_code=200, method="file",
        license_note="Утверждённый внутренний план M0", parsed=APPROVED_WEIGHTS,
    )
    drafts = []
    for profile_id, weights in APPROVED_WEIGHTS.items():
        for field, value in weights.items():
            drafts.append(publication_sources.ClaimDraft(
                "profile", PROFILES[profile_id]["entity_id"], f"weight:{field}",
                {"value": value, "profile": profile_id}, SOURCE_URL))
    publication_sources.store_claims(snapshot, drafts, actor_id="system", actor_login="system")
    return {"profile_count": len(PROFILES), "claim_count": len(drafts),
            "snapshot_id": snapshot["id"]}


def load_weights(profile_id: str) -> dict:
    profile = PROFILES.get(profile_id)
    if profile is None:
        raise RankingError("Неизвестный профиль", 404)
    rows = query(
        "SELECT c.*,s.title AS source_title FROM publication_claims c"
        " JOIN publication_sources s ON s.id=c.source_id"
        " WHERE c.entity_type='profile' AND c.entity_id=? AND c.status='active'"
        " AND c.field LIKE 'weight:%'", (profile["entity_id"],))
    weights = {}
    claim_ids = []
    for row in rows:
        value = json.loads(row["value_json"] or "{}")
        key = row["field"].split(":", 1)[1]
        if key in WEIGHT_FIELDS and isinstance(value.get("value"), (int, float)):
            weights[key] = float(value["value"])
            claim_ids.append(row["id"])
    if set(weights) != set(WEIGHT_FIELDS):
        raise RankingError("Веса профиля не загружены; выполните seed_weights", 409)
    if abs(sum(weights.values()) - 1.0) > 1e-6:
        raise RankingError("Сумма весов профиля не равна 1", 409)
    return {"profile_id": profile_id, "title": profile["title"], "weights": weights,
            "source_claim_ids": claim_ids}


def _factor(key: str, weight: float, claim_id: str, raw: Any, normalized: float | None,
            status: str, explanation: str, claim_ids: list[str] | None = None) -> dict:
    contribution = None if normalized is None else round(
        (-1 if key == "risk" else 1) * weight * normalized, 4)
    return {"key": key, "weight": weight, "weight_claim_id": claim_id, "raw": raw,
            "normalized": None if normalized is None else round(normalized, 4),
            "contribution": contribution, "status": status, "explanation": explanation,
            "claim_ids": claim_ids or []}


def rank(profile_id: str, journal_ids: list[str], terms: str = "",
         budget_rub: float | None = None) -> dict:
    weights_info = load_weights(profile_id)
    weights = weights_info["weights"]
    claim_id = dict(zip(WEIGHT_FIELDS, weights_info["source_claim_ids"]))
    tokens = []
    if terms.strip():
        from ..services import publication_terms
        tokens = publication_terms.tokenize(terms)
    items = []
    for journal_id in journal_ids:
        journal = publication_journals.get_journal(journal_id)
        factors = []
        # Тематика: только если заданы термины; иначе фактор неизвестен.
        if tokens:
            labels = " ".join(str(s.get("label") or "") for s in journal.get("subjects", [])).casefold()
            matches = [token for token in tokens if token.casefold() in labels]
            factors.append(_factor(
                "thematic_match", weights["thematic_match"], claim_id["thematic_match"],
                {"terms": tokens, "matches": matches}, min(1.0, len(matches) / len(tokens)),
                "available", "Доля заданных терминов, найденных в таксономии журнала.",
                [s.get("claim_id") for s in journal.get("subjects", []) if s.get("claim_id")]))
        else:
            factors.append(_factor("thematic_match", weights["thematic_match"],
                                   claim_id["thematic_match"], {"terms": []}, None,
                                   "unknown", "Термины профиля не заданы."))
        matrix = {item["key"]: item for item in journal.get("indexing", [])}
        systems = list(publication_journals.INDEXING_FIELDS)
        positive = [key for key in systems if _indexing_value_state(matrix.get(key, {}).get("value")) is True]
        uncertain = [key for key in systems if matrix.get(key, {}).get("status") in {"stale", "conflict"}]
        factors.append(_factor(
            "indexing", weights["indexing"], claim_id["indexing"],
            {"confirmed": positive, "uncertain": uncertain},
            None if uncertain else len(positive) / len(systems),
            "unknown" if uncertain else "available",
            "Доля систем индексации с положительным подтверждением.",
            [matrix[key].get("claim_id") for key in positive if matrix.get(key)]))
        days = journal.get("review", {}).get("days")
        factors.append(_factor(
            "timing", weights["timing"], claim_id["timing"], {"days": days},
            None if days is None else max(0.0, min(1.0, (60 - days) / 60)),
            "available" if days is not None else "unknown",
            "Нормализация: 0 дней → 1, 60+ дней → 0. Не подменяется publication_time.",
            [journal.get("review", {}).get("resolution", {}).get("claim_id")]))
        options = [item["result"] for item in journal.get("apc", {}).get("converted", {}).get("options", [])
                   if item["result"].get("usable")]
        cost = options[0].get("value") if options else None
        if budget_rub is None or cost is None:
            factors.append(_factor("apc", weights["apc"], claim_id["apc"],
                                   {"cost_rub": cost, "budget_rub": budget_rub}, None,
                                   "unknown", "Нет бюджета или применимого курса ЦБ.", []))
        else:
            factors.append(_factor("apc", weights["apc"], claim_id["apc"],
                                   {"cost_rub": cost, "budget_rub": budget_rub},
                                   max(0.0, min(1.0, (budget_rub - cost) / budget_rub)),
                                   "available", "Экономия относительно бюджета в RUB.",
                                   options[0].get("claims") or []))
        transparency = journal.get("transparency", {})
        present = [key for key, value in transparency.items() if value and value.get("value")]
        factors.append(_factor("reputation", weights["reputation"], claim_id["reputation"],
                               {"fields": present},
                               len(present) / max(1, 6), "available",
                               "Доля опубликованных политик прозрачности.",
                               [transparency[key].get("claim_id") for key in present]))
        risks = journal.get("risk_signals", [])
        factors.append(_factor("risk", weights["risk"], claim_id["risk"],
                               {"signals": [item.get("key") or item.get("field") for item in risks]},
                               min(1.0, len(risks) / 3), "available",
                               "Штраф за число evidence-сигналов, а не риск-ярлык.", []))
        known = [factor for factor in factors if factor["contribution"] is not None]
        score = round(sum(factor["contribution"] for factor in known), 4) if known else None
        coverage = round(sum(weights[factor["key"]] for factor in known), 4) if known else 0.0
        items.append({"journal_id": journal["id"], "title": journal["title"], "score": score,
                      "coverage": coverage, "factors": factors,
                      "missing_factors": [f["key"] for f in factors if f["contribution"] is None]})
    items.sort(key=lambda item: (-1 if item["score"] is None else item["score"],
                                 item["title"].casefold()))
    return {"profile": weights_info, "items": items,
            "note": "Профильный расчёт, не рейтинг журналов. Неизвестные факторы не заменяются нулём."}
