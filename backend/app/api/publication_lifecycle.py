# -*- coding: utf-8 -*-
"""M4 API: рукописи, версии, анонимизация, переходы и каскад отказа."""
from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, File, Form, HTTPException, Query, Request, Response, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from urllib.parse import quote

from ..access import AccessDenied
from ..config import settings
from ..services import publication_lifecycle as lifecycle
from .deps import CurrentActor

router = APIRouter(prefix="/api/publication-cycle/manuscripts", tags=["Публикационный цикл: рукописи"])


class ManuscriptCreate(BaseModel):
    title: str = Field(min_length=3, max_length=500)
    abstract: str | None = Field(default=None, max_length=10000)
    article_type: str = Field(default="article", max_length=50)
    language: str = Field(default="ru", max_length=20)
    journal_id: str | None = Field(default=None, max_length=500)
    project_id: str | None = Field(default=None, max_length=100)
    grant_id: str | None = Field(default=None, max_length=100)
    double_blind: bool = True
    authors: list[str] = Field(min_length=1, max_length=50)


class ManuscriptUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=3, max_length=500)
    abstract: str | None = Field(default=None, max_length=10000)
    article_type: str | None = Field(default=None, max_length=50)
    language: str | None = Field(default=None, max_length=20)
    journal_id: str | None = Field(default=None, max_length=500)
    project_id: str | None = Field(default=None, max_length=100)
    grant_id: str | None = Field(default=None, max_length=100)
    double_blind: bool | None = None


class AuthorAdd(BaseModel):
    person_id: str = Field(min_length=1, max_length=100)
    orcid: str | None = Field(default=None, max_length=30)
    is_corresponding: bool = False
    sort_order: int = Field(default=0, ge=0, le=1000)


class TransitionBody(BaseModel):
    action: str = Field(min_length=1, max_length=50)
    comment: str = Field(default="", max_length=5000)
    due_date: str | None = Field(default=None, max_length=50)
    external_id: str | None = Field(default=None, max_length=200)
    doi: str | None = Field(default=None, max_length=500)
    evidence: str | None = Field(default=None, max_length=2000)


def _error(exc: lifecycle.LifecycleError) -> HTTPException:
    return HTTPException(status_code=exc.status_code, detail=str(exc))


@router.get("/definition")
def definition(actor: CurrentActor):
    return lifecycle.lifecycle_definition()


@router.post("", status_code=201)
def create_manuscript(body: ManuscriptCreate, actor: CurrentActor):
    try:
        return lifecycle.create_manuscript(actor, body.model_dump())
    except lifecycle.LifecycleError as exc:
        raise _error(exc) from None


@router.get("")
def list_manuscripts(
    actor: CurrentActor,
    status: str = Query(default="", max_length=30),
    project_id: str = Query(default="", max_length=100),
    mine: bool = False,
    q: str = Query(default="", max_length=500),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
):
    return lifecycle.list_manuscripts(actor, status=status, project_id=project_id,
                                      mine=mine, q=q, limit=limit, offset=offset)


@router.get("/{manuscript_id}")
def get_manuscript(manuscript_id: str, actor: CurrentActor):
    try:
        return lifecycle.get_manuscript(actor, manuscript_id)
    except lifecycle.LifecycleError as exc:
        raise _error(exc) from None


@router.patch("/{manuscript_id}")
def update_manuscript(manuscript_id: str, body: ManuscriptUpdate, actor: CurrentActor):
    try:
        return lifecycle.update_manuscript(actor, manuscript_id,
                                           body.model_dump(exclude_unset=True))
    except lifecycle.LifecycleError as exc:
        raise _error(exc) from None


@router.post("/{manuscript_id}/authors")
def add_author(manuscript_id: str, body: AuthorAdd, actor: CurrentActor):
    try:
        return lifecycle.add_author(actor, manuscript_id, body.model_dump())
    except lifecycle.LifecycleError as exc:
        raise _error(exc) from None


@router.post("/{manuscript_id}/authors/{author_id}/approve")
def approve_author(manuscript_id: str, author_id: str, actor: CurrentActor,
                   approved: bool = Query(default=True)):
    try:
        return lifecycle.approve_author(actor, manuscript_id, author_id, approved)
    except lifecycle.LifecycleError as exc:
        raise _error(exc) from None


@router.post("/{manuscript_id}/versions", status_code=201)
def upload_version(
    manuscript_id: str,
    actor: CurrentActor,
    request: Request,
    file: UploadFile = File(...),
    label: str = Form(default=""),
    is_anonymized: bool = Form(default=False),
):
    raw = file.file.read(settings.upload_max_bytes + 1)
    if len(raw) > settings.upload_max_bytes:
        raise HTTPException(status_code=413, detail="Файл превышает допустимый размер")
    try:
        result = lifecycle.upload_version(
            actor, manuscript_id, filename=file.filename or "manuscript", raw=raw,
            label=label.strip(), is_anonymized=is_anonymized,
        )
        return result
    except lifecycle.LifecycleError as exc:
        raise _error(exc) from None


@router.get("/{manuscript_id}/versions/{version_id}/download")
def download_version(manuscript_id: str, version_id: str, actor: CurrentActor,
                     anonymized: bool = False):
    try:
        path, filename, text = lifecycle.version_download(
            actor, manuscript_id, version_id, anonymized=anonymized)
    except lifecycle.LifecycleError as exc:
        raise _error(exc) from None
    if text is not None:
        return Response(content=text.encode("utf-8"), media_type="text/plain; charset=utf-8",
                        headers={"Content-Disposition":
                                 f"attachment; filename*=UTF-8''{quote(filename)}"})
    return FileResponse(path, filename=filename,
                        headers={"Cache-Control": "private, no-store"})


@router.post("/{manuscript_id}/versions/{version_id}/anonymize")
def anonymize_version(manuscript_id: str, version_id: str, actor: CurrentActor):
    try:
        return lifecycle.anonymize_version(actor, manuscript_id, version_id)
    except lifecycle.LifecycleError as exc:
        raise _error(exc) from None


@router.get("/{manuscript_id}/versions/{version_id}/diff")
def diff_versions(manuscript_id: str, version_id: str, actor: CurrentActor,
                  other_version_id: str | None = Query(default=None)):
    try:
        return lifecycle.diff_versions(actor, manuscript_id, version_id, other_version_id)
    except lifecycle.LifecycleError as exc:
        raise _error(exc) from None


@router.post("/{manuscript_id}/transitions")
def transition(manuscript_id: str, body: TransitionBody, actor: CurrentActor):
    try:
        return lifecycle.transition(
            actor, manuscript_id, body.action, comment=body.comment,
            due_date=body.due_date, external_id=body.external_id,
            doi=body.doi, evidence=body.evidence,
        )
    except lifecycle.LifecycleError as exc:
        raise _error(exc) from None


@router.post("/{manuscript_id}/cascade/items/{item_id}/complete")
def complete_cascade_item(manuscript_id: str, item_id: str, actor: CurrentActor,
                          comment: str = Query(default="", max_length=2000)):
    try:
        return lifecycle.complete_cascade_item(actor, manuscript_id, item_id, comment)
    except lifecycle.LifecycleError as exc:
        raise _error(exc) from None
