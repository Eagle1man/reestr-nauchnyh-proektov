# -*- coding: utf-8 -*-
"""Наполнение реестра источников publication-cycle (M0 → production)."""
from __future__ import annotations

import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from app.db import execute  # noqa: E402
from app.utils import now_iso  # noqa: E402

SOURCES = [
    ("crossref", "Crossref REST API", "https://api.crossref.org",
     "https://api.crossref.org/swagger-ui/index.html", 90, "none", 1, 86400,
     "CC0 metadata; polite pool", "DOI, dates, licenses, funders, journal metadata"),
    ("openalex", "OpenAlex API", "https://api.openalex.org",
     "https://docs.openalex.org/how-to-use-the-api/rate-limits-and-authentication",
     85, "optional_key", 1, 2592000, "CC0; budget and terms apply",
     "sources, metrics, OA, APC estimates, topics"),
    ("doaj", "DOAJ API v3", "https://doaj.org/api/v3", "https://doaj.org/api/",
     95, "none", 2, 2592000, "CC BY-SA metadata",
     "APC, license, review type, publication time, waiver"),
    ("unpaywall", "Unpaywall API", "https://api.unpaywall.org/v2",
     "https://unpaywall.org/products/api", 90, "email", 1, 7776000,
     "institutional email required", "OA status, best OA copy, embargo"),
    ("ror", "Research Organization Registry", "https://api.ror.org/v2",
     "https://ror.readme.io/docs", 95, "none", 1, 7776000, "CC0",
     "organization identifiers and hierarchy"),
    ("orcid", "ORCID Public API", "https://pub.orcid.org/v3.0",
     "https://info.orcid.org/documentation/integration-guide/", 95, "optional_key",
     1, 2592000, "public API terms and privacy", "authors, works, affiliations"),
    ("openaire", "OpenAIRE Graph API", "https://api.openaire.eu/search",
     "https://api.openaire.eu/", 80, "none", 1, 2592000,
     "respect metadata license", "publications, projects, grants"),
    ("cbr", "ЦБ РФ — курсы валют", "https://www.cbr.ru/scripts/XML_daily.asp",
     "https://www.cbr.ru/development/DXML/", 100, "none", 1, 86400,
     "official public data", "currency rates"),
    ("sherpa-romeo", "Sherpa Romeo API v2", "https://v2.sherpa.ac.uk/api",
     "https://v2.sherpa.ac.uk/api/", 90, "api_key", 1, 7776000,
     "API key required", "green OA version, embargo, conditions"),
    ("vak-list", "Перечень ВАК", "https://vak.minobrnauki.gov.ru/",
     "https://vak.minobrnauki.gov.ru/", 100, "file", 1, 604800,
     "official file; checksum and manual verification", "K1/K2/K3, specialty codes"),
    ("white-list-rcsi", "Белый список / РЦСИ", "https://journalrank.rcsi.science/",
     "https://journalrank.rcsi.science/", 95, "file", 1, 604800,
     "official export", "white-list level, RSCI"),
    ("scopus-sources", "Scopus source lists", "https://www.elsevier.com/solutions/scopus",
     "https://www.elsevier.com/solutions/scopus", 90, "licensed_file", 1, 2592000,
     "licensed file only; no scraping", "active/discontinued, coverage"),
    ("sjr", "SCImago Journal Rank", "https://www.scimagojr.com/",
     "https://www.scimagojr.com/", 85, "file", 1, 31536000,
     "respect SCImago terms", "SJR, quartile, subject area"),
    ("wos-mjl", "Web of Science / MJL", "https://clarivate.com/webofscience",
     "https://clarivate.com/webofscience", 90, "licensed_file", 1, 2592000,
     "licensed/manual only", "SCIE/SSCI/ESCI/AHCI"),
    ("hijacked-signals", "Hijacked journal risk signals",
     "https://retractionwatch.com/category/hijacked-journals/",
     "https://retractionwatch.com/category/hijacked-journals/", 70, "manual", 1, 604800,
     "signals only; evidence required", "risk signals, domain changes"),
    ("bealls-historical", "Beall's list (historical)", "https://beallslist.net/",
     "https://beallslist.net/", 20, "manual", 1, 31536000,
     "historical low-weight signal", "historical context only"),
]


def main() -> int:
    now = now_iso()
    for row in SOURCES:
        execute(
            "INSERT INTO publication_sources"
            " (id,title,base_url,docs_url,priority,auth_type,rate_limit_per_sec,ttl_seconds,"
            " license_note,allowed_use,enabled,created_at,updated_at)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,1,?,?)"
            " ON CONFLICT(id) DO UPDATE SET title=excluded.title,base_url=excluded.base_url,"
            " docs_url=excluded.docs_url,priority=excluded.priority,auth_type=excluded.auth_type,"
            " rate_limit_per_sec=excluded.rate_limit_per_sec,ttl_seconds=excluded.ttl_seconds,"
            " license_note=excluded.license_note,allowed_use=excluded.allowed_use,updated_at=excluded.updated_at",
            (*row, now, now),
        )
    print("sources seeded:", len(SOURCES))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
