# -*- coding: utf-8 -*-
"""M8: KPI и affiliation-check публикаций, связанных с грантами/проектами.

Отчёт строится только по данным реестра. Он не заменяет бухгалтерскую или
грантовую отчётность и не приписывает публикации без явной связи.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from ..access import AccessDenied, Actor
from ..db import query
from ..domain.taxonomy import (
    ROLE_COUNCIL, ROLE_PRORECTOR, ROLE_RECTOR, ROLE_SECRETARY, ROLE_SYSADMIN,
)

VIEW_ROLES = {ROLE_SECRETARY, ROLE_PRORECTOR, ROLE_RECTOR, ROLE_COUNCIL, ROLE_SYSADMIN}
AFFILIATION_MARKERS = ("иубип", "южный университет", "iubip", "southern university")


def _require_view(actor: Actor) -> None:
    if not actor.global_roles & VIEW_ROLES:
        raise AccessDenied("KPI публикаций доступен руководящим ролям и секретарю")


def _affiliated(value: str | None) -> bool:
    text = str(value or "").casefold()
    return any(marker in text for marker in AFFILIATION_MARKERS)


def report(actor: Actor) -> dict:
    _require_view(actor)
    manuscripts = [dict(row) for row in query(
        "SELECT id,title,status,grant_id,project_id,doi,published_at,created_at"
        " FROM publication_manuscripts ORDER BY created_at")]
    author_rows = [dict(row) for row in query(
        "SELECT a.manuscript_id,a.person_id,a.approval_status,p.full_name,p.work_place"
        " FROM publication_manuscript_authors a JOIN persons p ON p.id=a.person_id")]
    authors_by_manuscript: dict[str, list[dict]] = {}
    for row in author_rows:
        authors_by_manuscript.setdefault(row["manuscript_id"], []).append(row)

    grants = {row["id"]: dict(row) for row in query(
        "SELECT id,title,funder,funding_max,currency FROM grants")}
    projects = {row["id"]: dict(row) for row in query(
        "SELECT id,code,title,status FROM projects")}

    by_status: dict[str, int] = {}
    by_grant: dict[str, dict] = {}
    by_project: dict[str, dict] = {}
    missing_grant, missing_project, missing_doi = [], [], []
    affiliation_mismatch = []
    total_authors = affiliated_authors = missing_affiliation = 0
    published = indexed = 0
    for manuscript in manuscripts:
        status = manuscript["status"]
        by_status[status] = by_status.get(status, 0) + 1
        if status in {"published", "indexed"}:
            published += 1
        if status == "indexed":
            indexed += 1
        if not manuscript["grant_id"]:
            missing_grant.append(manuscript["id"])
        else:
            grant = grants.get(manuscript["grant_id"])
            bucket = by_grant.setdefault(manuscript["grant_id"], {
                "grant_id": manuscript["grant_id"],
                "title": grant["title"] if grant else None,
                "funder": grant["funder"] if grant else None,
                "count": 0, "published": 0})
            bucket["count"] += 1
            bucket["published"] += int(status in {"published", "indexed"})
        if not manuscript["project_id"]:
            missing_project.append(manuscript["id"])
        else:
            project = projects.get(manuscript["project_id"])
            bucket = by_project.setdefault(manuscript["project_id"], {
                "project_id": manuscript["project_id"],
                "code": project["code"] if project else None,
                "title": project["title"] if project else None,
                "count": 0, "published": 0})
            bucket["count"] += 1
            bucket["published"] += int(status in {"published", "indexed"})
        if not manuscript["doi"]:
            missing_doi.append(manuscript["id"])
        authors = authors_by_manuscript.get(manuscript["id"], [])
        total_authors += len(authors)
        manuscript_affiliated = False
        for author in authors:
            if not author.get("work_place"):
                missing_affiliation += 1
            elif _affiliated(author["work_place"]):
                affiliated_authors += 1
                manuscript_affiliated = True
        if authors and not manuscript_affiliated:
            affiliation_mismatch.append({
                "manuscript_id": manuscript["id"], "title": manuscript["title"],
                "authors": [author.get("full_name") for author in authors],
            })

    return {
        "as_of": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "total_manuscripts": len(manuscripts),
        "published": published,
        "indexed": indexed,
        "by_status": [{"status": key, "title": key, "count": value}
                      for key, value in sorted(by_status.items())],
        "by_grant": sorted(by_grant.values(), key=lambda item: (-item["count"], item["grant_id"])),
        "by_project": sorted(by_project.values(), key=lambda item: (-item["count"], item["project_id"])),
        "authors": {
            "total": total_authors,
            "affiliated": affiliated_authors,
            "missing_work_place": missing_affiliation,
        },
        "missing": {
            "grant": len(missing_grant),
            "project": len(missing_project),
            "doi": len(missing_doi),
            "manuscripts_without_affiliated_author": len(affiliation_mismatch),
        },
        "affiliation_mismatch": affiliation_mismatch[:100],
        "denominators": {
            "published": "status in published,indexed",
            "affiliated": "work_place contains IUBIP/Южный университет marker",
            "missing_grant": "manuscripts without explicit grant_id",
        },
        "note": "KPI по данным реестра; funding_max гранта не является потраченной суммой. "
                "Отсутствие связи не означает отсутствие публикации.",
    }
