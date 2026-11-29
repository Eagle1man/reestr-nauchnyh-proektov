# -*- coding: utf-8 -*-
"""M5 API: требования журналов и compliance-отчёты рукописей."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from ..services import publication_compliance as compliance
from ..services import publication_lifecycle as lifecycle
from .deps import CurrentActor

router = APIRouter(prefix="/api/publication-cycle/compliance", tags=["Compliance публикаций"])


class RequirementCreate(BaseModel):
    version: str = Field(min_length=1, max_length=50)
    title: str | None = Field(default=None, max_length=300)
    source_claim_id: str = Field(min_length=1, max_length=100)
    rules: list[dict[str, Any]] | None = Field(default=None, max_length=100)
    rules_yaml: str | None = Field(default=None, max_length=100_000)


class ComplianceRun(BaseModel):
    version_id: str = Field(min_length=1, max_length=100)
    requirement_set_id: str = Field(min_length=1, max_length=100)


def _error(exc: compliance.ComplianceError) -> HTTPException:
    return HTTPException(status_code=exc.status_code, detail=str(exc))


@router.get("/rule-types")
def rule_types(actor: CurrentActor):
    return compliance.rule_catalog()


@router.post("/journals/{journal_id}/requirements", status_code=201)
def create_requirements(journal_id: str, body: RequirementCreate, actor: CurrentActor):
    try:
        return compliance.create_requirement_set(
            actor, journal_id, {**body.model_dump(), "rules_yaml": body.rules_yaml})
    except compliance.ComplianceError as exc:
        raise _error(exc) from None


@router.get("/journals/{journal_id}/requirements")
def list_requirements(journal_id: str, actor: CurrentActor):
    return {"items": compliance.list_requirement_sets(journal_id)}


@router.get("/requirements/{set_id}")
def get_requirements(set_id: str, actor: CurrentActor):
    try:
        return compliance.get_requirement_set(set_id)
    except compliance.ComplianceError as exc:
        raise _error(exc) from None


@router.post("/requirements/{set_id}/publish")
def publish_requirements(set_id: str, actor: CurrentActor):
    try:
        return compliance.publish_requirement_set(actor, set_id)
    except compliance.ComplianceError as exc:
        raise _error(exc) from None


@router.post("/manuscripts/{manuscript_id}/compliance", status_code=201)
def run_compliance(manuscript_id: str, body: ComplianceRun, actor: CurrentActor):
    try:
        return compliance.run_compliance(
            actor, manuscript_id, body.version_id, body.requirement_set_id)
    except compliance.ComplianceError as exc:
        raise _error(exc) from None
    except lifecycle.LifecycleError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from None


@router.get("/manuscripts/{manuscript_id}/compliance")
def list_compliance(manuscript_id: str, actor: CurrentActor):
    try:
        manuscript = lifecycle._manuscript(manuscript_id)
    except lifecycle.LifecycleError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from None
    lifecycle._require_view(actor, manuscript)
    return {"items": compliance.list_compliance_reports(manuscript_id)}


@router.get("/reports/{report_id}")
def get_compliance(report_id: str, actor: CurrentActor):
    try:
        report = compliance.get_compliance_report(report_id)
    except compliance.ComplianceError as exc:
        raise _error(exc) from None
    manuscript = lifecycle._manuscript(report["manuscript_id"])
    lifecycle._require_view(actor, manuscript)
    return report
