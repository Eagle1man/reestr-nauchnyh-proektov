# -*- coding: utf-8 -*-
"""M5: требования, compliance, DOI, PDF/YAML и precision на синтетике."""
from __future__ import annotations

import base64
import hashlib
import json
import uuid
from urllib.parse import unquote

import httpx
import respx

from app.db import execute, query_one, scalar
from app.services import publication_journals
from app.services.publication_compliance import RULE_TYPES, parse_document
from app.utils import now_iso


def ensure_journal() -> str:
    journal_id = "issn:22190279"; now = now_iso()
    execute(
        "INSERT OR IGNORE INTO publication_sources"
        " (id,title,base_url,docs_url,priority,auth_type,rate_limit_per_sec,ttl_seconds,"
        " license_note,allowed_use,enabled,created_at,updated_at)"
        " VALUES('requirements-source','Requirements source','https://example.org',"
        " 'https://example.org/docs',90,'none',1,2592000,'test','test',1,?,?)", (now, now))
    execute(
        "INSERT OR IGNORE INTO publication_sources"
        " (id,title,base_url,docs_url,priority,auth_type,rate_limit_per_sec,ttl_seconds,"
        " license_note,allowed_use,enabled,created_at,updated_at)"
        " VALUES('crossref','Crossref','https://api.crossref.org','https://api.crossref.org/docs',"
        " 90,'none',1000,2592000,'CC0','DOI',1,?,?)", (now, now))
    body = json.dumps({"journal": journal_id}, ensure_ascii=False)
    snapshot_id = str(uuid.uuid5(uuid.NAMESPACE_URL, "m5-journal-snapshot"))
    execute(
        "INSERT OR IGNORE INTO publication_source_snapshots"
        " (id,source_id,request_url,content_hash,body,retrieved_at,created_at,license_note)"
        " VALUES(?,?,?,?,?,?,?,'test')",
        (snapshot_id, "requirements-source", f"https://example.org/{journal_id}",
         hashlib.sha256(body.encode()).hexdigest(), body, now, now))
    values = {
        "title": "Compliance journal", "specialty_codes": ["5.2.3"], "vak_group": "K2",
        "vak_status": "included", "apc": {"charge": {"value": 500, "currency": "EUR"}},
    }
    claim_ids = {}
    for field, value in values.items():
        claim_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"m5-journal-claim:{field}"))
        execute(
            "INSERT OR IGNORE INTO publication_claims"
            " (id,entity_type,entity_id,field,value_json,source_id,snapshot_id,url,retrieved_at,"
            " method,license_note,status,created_at,updated_at)"
            " VALUES(?,'journal',?,?,?,?,?,?,?,'api','test','active',?,?)",
            (claim_id, journal_id, field, json.dumps(value, ensure_ascii=False),
             "requirements-source", snapshot_id, f"https://example.org/{field}", now, now, now))
        claim_ids[field] = claim_id
    publication_journals.refresh_entity("journal", journal_id)
    return claim_ids["title"]


def create_manuscript(api, users):
    ensure_journal()
    response = api.post("/api/publication-cycle/manuscripts", login="leader1", json={
        "title": "Compliance manuscript", "journal_id": "issn:22190279",
        "double_blind": False, "authors": [users["leader1"].person_id, users["leader2"].person_id],
    })
    assert response.status_code == 201, response.text
    return response.json()


def upload(api, manuscript_id: str, text: str, filename: str = "manuscript.txt"):
    response = api.post(
        f"/api/publication-cycle/manuscripts/{manuscript_id}/versions", login="leader1",
        files={"file": (filename, text.encode("utf-8"), "text/plain")},
        data={"label": "compliance", "is_anonymized": "false"})
    assert response.status_code == 201, response.text
    return response.json()


def document_text() -> str:
    references = "\n".join(f"{index}. Author {index}. A study. 2024. doi:10.1234/ref{index}"
                           for index in range(1, 11))
    return (
        "Compliance manuscript\n\n"
        "Abstract\nThis abstract describes the research aim, methods, data and results in enough detail for the journal.\n\n"
        "Keywords: economics, management, law, science, publication\n\n"
        "Introduction\n" + ("research text " * 700) + "\n\n"
        "Methods\nDeterministic analysis.\n\nResults\nMeasured outcomes.\n\nDiscussion\nInterpretation.\n\n"
        "Funding: Grant No. 123\nData availability: Data are available.\n"
        "Ethics: Ethical approval obtained.\nLicense: CC BY\n\n"
        f"References\n{references}\n"
    )


def base_rules() -> list[dict]:
    rules = [
        {"id": "words", "type": "word_count_min", "params": {"min": 100}},
        {"id": "abstract", "type": "abstract_min", "params": {"min": 10}},
        {"id": "keywords", "type": "keywords_min", "params": {"min": 3}},
        {"id": "references", "type": "references_min", "params": {"min": 2}},
        {"id": "funding", "type": "funding_required"},
        {"id": "conflict", "type": "conflict_required"},
        {"id": "doi", "type": "doi_valid", "params": {"max_dois": 20}},
        {"id": "blind", "type": "double_blind_clean"},
        {"id": "format", "type": "file_format_allowed", "params": {"formats": ["txt"]}},
        {"id": "license", "type": "license_allowed"},
        {"id": "indexing", "type": "indexing_required", "params": {"systems": ["vak"]}},
        {"id": "specialty", "type": "specialty_match", "params": {"vak_codes": ["5.2.3"]}},
        {"id": "apc", "type": "apc_budget", "params": {"max": 500, "currency": "EUR"}},
        {"id": "plagiarism", "type": "plagiarism_adapter"},
    ]
    return [dict(rule, source_quote="Synthetic verified requirement") for rule in rules]


def create_set(api, claim_id: str, rules: list[dict], version: str = "1"):
    response = api.post("/api/publication-cycle/compliance/journals/issn:22190279/requirements",
                        login="secretary", json={"version": version, "title": "Test requirements",
                                                  "source_claim_id": claim_id, "rules": rules})
    assert response.status_code == 201, response.text
    set_id = response.json()["id"]
    published = api.post(f"/api/publication-cycle/compliance/requirements/{set_id}/publish",
                         login="secretary")
    assert published.status_code == 200, published.text
    return set_id


def test_rule_catalog_has_at_least_25_rules() -> None:
    assert len(RULE_TYPES) >= 25
    assert "doi_valid" in RULE_TYPES and "plagiarism_adapter" in RULE_TYPES


def test_compliance_precision_provenance_and_different_reports(api, users) -> None:
    manuscript = create_manuscript(api, users)
    version = upload(api, manuscript["id"], document_text())
    claim_id = ensure_journal()
    set_id = create_set(api, claim_id, base_rules())
    with respx.mock(assert_all_called=False) as router:
        route = router.get(host="api.crossref.org", path__regex=r"/works/.+").mock(
            side_effect=lambda request: httpx.Response(200, json={"message": {
                "DOI": unquote(request.url.path.split("/works/", 1)[1]), "title": ["Valid work"]}}))
        report = api.post(f"/api/publication-cycle/compliance/manuscripts/{manuscript['id']}/compliance",
                          login="leader1", json={"version_id": version["id"],
                                                  "requirement_set_id": set_id})
    assert report.status_code == 201, report.text
    body = report.json()
    assert body["status"] == "failed", [(c["rule_id"], c["result"], c["evidence"]) for c in body["checks"] if c["result"] != "pass"]
    assert body["passed"] is False
    assert body["blocker_count"] == 1
    actual_blocker_failures = {check["rule_id"] for check in body["checks"]
                               if check["severity"] == "blocker" and check["result"] == "fail"}
    assert actual_blocker_failures == {"conflict"}
    assert next(check for check in body["checks"] if check["rule_id"] == "doi")["result"] == "pass"
    assert route.call_count == 10
    for check in body["checks"]:
        assert check["source_claim_id"] == claim_id
        assert check["source_snapshot_id"]
        assert check["requirement_version"] == "1"
        assert check["evidence"] is not None
    plagiarism = next(check for check in body["checks"] if check["rule_id"] == "plagiarism")
    assert plagiarism["result"] == "manual"
    assert plagiarism["evidence"]["status"] == "not_configured"

    strict_rules = base_rules()
    strict_rules[0]["params"] = {"min": 100000}
    strict_set = create_set(api, claim_id, strict_rules, version="2")
    second = api.post(f"/api/publication-cycle/compliance/manuscripts/{manuscript['id']}/compliance",
                      login="leader1", json={"version_id": version["id"],
                                              "requirement_set_id": strict_set})
    assert second.status_code == 201, second.text
    assert second.json()["status"] == "failed"
    second_doi_check = next(c for c in second.json()["checks"] if c["rule_id"] == "doi")
    assert second.json()["blocker_count"] == 2, second_doi_check["evidence"]
    assert second_doi_check["result"] == "pass"
    assert route.call_count == 10  # повторный запуск использует кэш Crossref
    assert second.json()["id"] != body["id"]


def test_invalid_doi_is_a_provenanced_blocker(api, users) -> None:
    manuscript = create_manuscript(api, users)
    version = upload(api, manuscript["id"], document_text())
    claim_id = ensure_journal()
    set_id = create_set(api, claim_id, [{"id": "doi", "type": "doi_valid",
                                         "source_quote": "DOI must resolve"}])
    with respx.mock(assert_all_called=False) as router:
        router.get(host="api.crossref.org", path__regex=r"/works/.+").respond(404, json={"error": "not found"})
        report = api.post(f"/api/publication-cycle/compliance/manuscripts/{manuscript['id']}/compliance",
                          login="leader1", json={"version_id": version["id"],
                                                  "requirement_set_id": set_id})
    assert report.status_code == 201, report.text
    body = report.json()
    assert body["status"] == "failed"
    check = body["checks"][0]
    assert check["result"] == "fail"
    assert len(check["evidence"]["invalid"]) == 10
    assert all(item["snapshot_id"] for item in check["evidence"]["dois"].values())


def test_doi_limit_marks_unobserved_references_manual(api, users) -> None:
    manuscript = create_manuscript(api, users)
    references = "\n".join(f"{index}. Author. Study. 2024. doi:10.1234/ref{index}"
                           for index in range(1, 26))
    version = upload(api, manuscript["id"], "References\n" + references)
    claim_id = ensure_journal()
    set_id = create_set(api, claim_id, [{"id": "doi", "type": "doi_valid",
                                         "params": {"max_dois": 20},
                                         "source_quote": "DOI must resolve"}])
    with respx.mock(assert_all_called=False) as router:
        route = router.get(host="api.crossref.org", path__regex=r"/works/.+").mock(
            side_effect=lambda request: httpx.Response(200, json={"message": {
                "DOI": unquote(request.url.path.split("/works/", 1)[1]), "title": ["Valid work"]}}))
        report = api.post(f"/api/publication-cycle/compliance/manuscripts/{manuscript['id']}/compliance",
                          login="leader1", json={"version_id": version["id"],
                                                  "requirement_set_id": set_id})
    assert report.status_code == 201, report.text
    body = report.json()
    assert body["status"] == "manual_review"
    check = body["checks"][0]
    assert check["result"] == "manual"
    assert len(check["evidence"]["unchecked"]) == 5
    assert route.call_count == 20


def test_yaml_requirements_and_permissions(api, users) -> None:
    claim_id = ensure_journal()
    yaml_text = "rules:\n  - id: words\n    type: word_count_min\n    params: {min: 10}\n    source_quote: Verified minimum\n"
    denied = api.post("/api/publication-cycle/compliance/journals/issn:22190279/requirements",
                      login="leader1", json={"version": "yaml", "source_claim_id": claim_id,
                                             "rules_yaml": yaml_text})
    assert denied.status_code == 403
    created = api.post("/api/publication-cycle/compliance/journals/issn:22190279/requirements",
                       login="secretary", json={"version": "yaml", "source_claim_id": claim_id,
                                                "rules_yaml": yaml_text})
    assert created.status_code == 201, created.text
    assert created.json()["rules"][0]["id"] == "words"
    duplicate = api.post("/api/publication-cycle/compliance/journals/issn:22190279/requirements",
                         login="secretary", json={"version": "yaml", "source_claim_id": claim_id,
                                                  "rules_yaml": yaml_text})
    assert duplicate.status_code == 409
    wrong_claim = api.post("/api/publication-cycle/compliance/journals/issn:22190279/requirements",
                           login="secretary", json={"version": "wrong", "source_claim_id": "missing",
                                                    "rules": base_rules()})
    assert wrong_claim.status_code == 404


def test_pdf_fallback_and_document_parser(api, users) -> None:
    manuscript = create_manuscript(api, users)
    pdf = (b"%PDF-1.4\r1 0 obj\r<< /Type /Page >>\rendobj\r"
           b"2 0 obj\r<< /Length 40 >>\rstream\r"
           b"BT (PDF manuscript body text) Tj ET\rendstream\rendobj\r%%EOF\r")
    response = api.post(
        f"/api/publication-cycle/manuscripts/{manuscript['id']}/versions", login="leader1",
        files={"file": ("manuscript.pdf", pdf, "application/pdf")},
        data={"label": "pdf", "is_anonymized": "false"})
    assert response.status_code == 201, response.text
    parsed = parse_document(response.json())
    assert parsed["format"] == "pdf"
    assert "PDF manuscript body text" in parsed["text"]


def test_author_rules_do_not_crash_and_missing_ids_are_404(api, users) -> None:
    manuscript = create_manuscript(api, users)
    version = upload(api, manuscript["id"], document_text())
    claim_id = ensure_journal()
    rules = [
        {"id": "self", "type": "self_citation_max", "params": {"max_ratio": 1},
         "source_quote": "Self citation limit"},
        {"id": "authors", "type": "author_count_max", "params": {"max": 1},
         "source_quote": "Author limit"},
    ]
    set_id = create_set(api, claim_id, rules)
    report = api.post(f"/api/publication-cycle/compliance/manuscripts/{manuscript['id']}/compliance",
                      login="leader1", json={"version_id": version["id"],
                                              "requirement_set_id": set_id})
    assert report.status_code == 201, report.text
    assert report.json()["checks"][1]["result"] == "fail"
    missing = api.post("/api/publication-cycle/compliance/manuscripts/missing/compliance",
                       login="leader1", json={"version_id": "missing", "requirement_set_id": set_id})
    assert missing.status_code == 404


def test_strict_rule_schema_and_required_quote(api, users) -> None:
    claim_id = ensure_journal()
    invalid = [
        {"id": "bad", "type": "word_count_min", "params": [], "source_quote": "x"},
        {"id": "bad", "type": "apc_budget", "params": {"currency": None}, "source_quote": "x"},
        {"id": "bad", "type": "word_count_min", "params": {"typo": 1}, "source_quote": "x"},
        {"id": "bad", "type": "word_count_min", "params": {"min": 1}},
        {"id": "bad", "type": "word_count_min", "severity": [], "params": {"min": 1},
         "source_quote": "x"},
        {"id": "bad", "type": "word_count_min", "params": {"min": 10 ** 1000},
         "source_quote": "x"},
        {"id": "bad", "type": "doi_valid", "params": {"max_dois": 100},
         "source_quote": "x"},
    ]
    for rule in invalid:
        response = api.post("/api/publication-cycle/compliance/journals/issn:22190279/requirements",
                            login="secretary", json={"version": "bad", "source_claim_id": claim_id,
                                                     "rules": [rule]})
        assert response.status_code == 400, response.text


def test_crossref_304_is_manual_not_invalid(api, users) -> None:
    manuscript = create_manuscript(api, users)
    version = upload(api, manuscript["id"], document_text())
    claim_id = ensure_journal()
    set_id = create_set(api, claim_id, [{"id": "doi", "type": "doi_valid",
                                         "source_quote": "DOI must resolve"}])
    with respx.mock(assert_all_called=False) as router:
        router.get(host="api.crossref.org", path__regex=r"/works/.+").respond(304)
        report = api.post(f"/api/publication-cycle/compliance/manuscripts/{manuscript['id']}/compliance",
                          login="leader1", json={"version_id": version["id"],
                                                  "requirement_set_id": set_id})
    assert report.status_code == 201, report.text
    body = report.json()
    assert body["status"] == "manual_review"
    assert body["checks"][0]["result"] == "manual"
    assert all(item.get("valid") is not False for item in body["checks"][0]["evidence"]["dois"].values())


def test_latex_visible_text_and_docx_content_separation(api, users) -> None:
    manuscript = create_manuscript(api, users)
    tex = (r"\documentclass{article}" + "\n" + "% Иванов Иван Иванович" + "\n"
           + r"\begin{document}" + "\n"
           + r"\title{Visible title}" + "\n" + r"\begin{abstract}Visible abstract words here."
           + r"\end{abstract}" + "\n" + r"\begin{thebibliography}{9}"
           + r"\bibitem{a} First reference 2024." + r"\end{thebibliography}" + "\n"
           + r"\end{document}")
    version = upload(api, manuscript["id"], tex, filename="manuscript.tex")
    parsed = parse_document(version)
    assert parsed["title"] == "Visible title"
    assert parsed["abstract_word_count"] >= 4
    assert parsed["references_count"] == 1
    assert "Иванов Иван Иванович" not in parsed["text"]
    assert "Иванов Иван Иванович" in version["identity_text"]

    import io, zipfile
    buffer = io.BytesIO(); namespace = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("word/document.xml",
                         f'<w:document xmlns:w="{namespace}"><w:body><w:p><w:r><w:t>Visible body</w:t>'
                         '</w:r></w:p></w:body></w:document>')
        archive.writestr("word/header1.xml",
                         f'<w:hdr xmlns:w="{namespace}"><w:p><w:r><w:t>Иванов Иван Иванович</w:t>'
                         '</w:r></w:p></w:hdr>')
        archive.writestr("docProps/core.xml",
                         '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" '
                         'xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:creator>Неизвестный Создатель</dc:creator>'
                         '<cp:lastModifiedBy>Неизвестный Редактор</cp:lastModifiedBy></cp:coreProperties>')
        archive.writestr("word/comments.xml",
                         f'<w:comments xmlns:w="{namespace}"><w:comment w:author="Неизвестный Комментатор" '
                         'w:initials="НК"><w:p><w:r><w:t>Comment text</w:t></w:r></w:p>'
                         '</w:comment></w:comments>')
    response = api.post(
        f"/api/publication-cycle/manuscripts/{manuscript['id']}/versions", login="leader1",
        files={"file": ("visible.docx", buffer.getvalue(), "application/octet-stream")},
        data={"label": "visible", "is_anonymized": "false"})
    assert response.status_code == 201, response.text
    version = response.json(); parsed = parse_document(version)
    assert parsed["title"] == "Visible body"
    assert "Иванов Иван Иванович" not in parsed["text"]
    assert "Иванов Иван Иванович" in version["identity_text"]
    assert "DOCX_METADATA" in version["identity_text"]
    assert "Неизвестный Создатель" in version["identity_text"]
    claim_id = ensure_journal()
    set_id = create_set(api, claim_id, [{"id": "blind", "type": "double_blind_clean",
                                         "source_quote": "No identifying metadata"}])
    report = api.post(f"/api/publication-cycle/compliance/manuscripts/{manuscript['id']}/compliance",
                      login="leader1", json={"version_id": version["id"],
                                              "requirement_set_id": set_id})
    assert report.status_code == 201, report.text
    assert report.json()["checks"][0]["result"] == "fail"

    empty_buffer = io.BytesIO()
    with zipfile.ZipFile(empty_buffer, "w") as archive:
        archive.writestr("word/document.xml",
                         f'<w:document xmlns:w="{namespace}"><w:body/></w:document>')
        archive.writestr("docProps/core.xml",
                         '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" '
                         'xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:creator>Metadata Only</dc:creator></cp:coreProperties>')
    rejected = api.post(
        f"/api/publication-cycle/manuscripts/{manuscript['id']}/versions", login="leader1",
        files={"file": ("metadata-only.docx", empty_buffer.getvalue(), "application/octet-stream")},
        data={"label": "metadata-only", "is_anonymized": "false"})
    assert rejected.status_code == 400, rejected.text


def test_pdf_decompression_bomb_is_rejected(api, users) -> None:
    import zlib
    manuscript = create_manuscript(api, users)
    payload = zlib.compress(b" " * (25 * 1024 * 1024))
    cr_bomb = (b"%PDF-1.4\r1 0 obj\r<< /Length " + str(len(payload)).encode() +
               b" /Filter /FlateDecode >>\rstream\r" + payload + b"\rendstream\rendobj\r%%EOF\r")
    encoded = base64.a85encode(payload) + b"~>"
    chained_bomb = (b"%PDF-1.4\n1 0 obj\n<< /Length " + str(len(encoded)).encode() +
                    b" /Filter [/ASCII85Decode /FlateDecode] >>\nstream\n" + encoded +
                    b"\nendstream\nendobj\n%%EOF\n")
    for pdf in (cr_bomb, chained_bomb):
        response = api.post(
            f"/api/publication-cycle/manuscripts/{manuscript['id']}/versions", login="leader1",
            files={"file": ("bomb.pdf", pdf, "application/pdf")},
            data={"label": "bomb", "is_anonymized": "false"})
        assert response.status_code == 413, response.text


def test_pdf_filter_bypass_vectors_are_rejected() -> None:
    from app.services.publication_lifecycle import LifecycleError, _decode_pdf_streams
    comment_filter = (b"%PDF-1.4\n1 0 obj\n<< /Length 16 /Filter 5 0 % comment\nR >>\n"
                      b"stream\nBT (body) Tj\nendstream\nendobj\n%%EOF\n")
    literal_obj = (b"%PDF-1.4\n1 0 obj\n<< /Length 16 /Filter /LZWDecode /Note (1 0 obj) >>\n"
                   b"stream\nBT (body) Tj\nendstream\nendobj\n%%EOF\n")
    for payload in (comment_filter, literal_obj):
        try:
            _decode_pdf_streams(payload)
        except LifecycleError as exc:
            assert exc.status_code == 400
        else:
            raise AssertionError(f"PDF filter bypass not rejected: {payload[:80]!r}")


def test_license_boundaries_pdf_page_tree_and_wrapped_references() -> None:
    from app.services.publication_compliance import _evaluate
    from app.services.publication_lifecycle import _extract_tex_visible, _pdf_page_count
    for license_name in ("CC BY-ND", "CC BY-NC-ND"):
        doc = parse_document({"text_content": f"License: {license_name}", "visible_text": f"License: {license_name}",
                              "original_filename": "manuscript.txt"})
        rule = {"type": "license_allowed", "params": {"licenses": ["cc-by", "cc-by-nc"]},
                "fix_hint": "fix"}
        assert _evaluate(rule, doc, {}, {}, {})[0] == "fail"
    pdf = (b"%PDF-1.4\n1 0 obj\n<< /Type /Page >>\nendobj\n"
           b"2 0 obj\n<< /Type /Page >>\nendobj\n"
           b"3 0 obj\n<< /Length 10 >>\nstream\n/Count 999\nendstream\nendobj\n%%EOF\n")
    assert _pdf_page_count(pdf) == 2
    doc = parse_document({"text_content": "References\n1. First 2024\ncontinued details\n2. Second 2020\n",
                          "visible_text": "References\n1. First 2024\ncontinued details\n2. Second 2020\n",
                          "original_filename": "manuscript.txt"})
    assert doc["references_count"] == 2
    assert doc["recent_references_ratio"] == 0.5

    apa = parse_document({"text_content": "References\nSmith, J. (2020). First study.\n\nDoe, A. (2024). Second study.",
                          "visible_text": "References\nSmith, J. (2020). First study.\n\nDoe, A. (2024). Second study.",
                          "original_filename": "manuscript.txt"})
    assert apa["references_count"] == 2
    assert apa["recent_references_ratio"] == 0.5

    funding = parse_document({"text_content": "Funding: The authors received no external funding.",
                              "visible_text": "Funding: The authors received no external funding.",
                              "original_filename": "manuscript.txt"})
    assert funding["has_funding"] is True

    orcid_doc = parse_document({"text_content": "References\n1. Author. ORCID 0000-0002-1825-0097.",
                                "visible_text": "References\n1. Author. ORCID 0000-0002-1825-0097.",
                                "original_filename": "manuscript.txt"})
    orcid_rule = {"type": "orcid_required", "params": {}, "fix_hint": "add"}
    assert _evaluate(orcid_rule, orcid_doc, {"authors": [{"full_name": "Writer", "orcid": None}]}, {}, {})[0] == "fail"

    doi_doc = parse_document({"text_content": "Body doi:10.1234/not-a-reference\nReferences\n1. Study 2024.",
                              "visible_text": "Body doi:10.1234/not-a-reference\nReferences\n1. Study 2024.",
                              "original_filename": "manuscript.txt"})
    doi_rule = {"type": "doi_valid", "params": {"max_dois": 20}, "fix_hint": "fix"}
    assert _evaluate(doi_rule, doi_doc, {}, {}, {})[0] == "pass"

    for system, value in (("doaj", False), ("scopus", {"scopus_status": "discontinued"}),
                          ("vak", {"vak_status": "excluded"})):
        journal = {"indexing": [{"key": system, "value": value, "status": "confirmed"}]}
        rule = {"type": "indexing_required", "params": {"systems": [system]}, "fix_hint": "fix"}
        assert _evaluate(rule, {}, {}, journal, {})[0] == "fail"
    journal = {"indexing": [{"key": "doaj", "value": True, "status": "stale"}]}
    rule = {"type": "indexing_required", "params": {"systems": ["doaj"]}, "fix_hint": "fix"}
    assert _evaluate(rule, {}, {}, journal, {})[0] == "manual"

    assert _extract_tex_visible("Visible\\\\% hidden comment\nnext") == "Visible\\\\\nnext"
    empty_visible = parse_document({"text_content": "DOCX_METADATA creator: Secret", "visible_text": "",
                                    "original_filename": "manuscript.docx"})
    assert empty_visible["text"] == ""


def test_crossref_malformed_200_and_204_are_manual(api, users) -> None:
    manuscript = create_manuscript(api, users)
    version = upload(api, manuscript["id"], document_text())
    claim_id = ensure_journal()
    set_id = create_set(api, claim_id, [{"id": "doi", "type": "doi_valid",
                                         "source_quote": "DOI must resolve"}])
    for payload in ({}, "not-json"):
        with respx.mock(assert_all_called=False) as router:
            route = router.get(host="api.crossref.org", path__regex=r"/works/.+")
            if payload == "not-json":
                route.respond(200, text="not-json")
            else:
                route.respond(200, json=payload)
            report = api.post(f"/api/publication-cycle/compliance/manuscripts/{manuscript['id']}/compliance",
                              login="leader1", json={"version_id": version["id"],
                                                      "requirement_set_id": set_id})
        assert report.status_code == 201, report.text
        assert report.json()["status"] == "manual_review"
    with respx.mock(assert_all_called=False) as router:
        router.get(host="api.crossref.org", path__regex=r"/works/.+").mock(
            side_effect=lambda request: httpx.Response(200, json={"message": {
                "DOI": unquote(request.url.path.split("/works/", 1)[1]), "title": [123]}}))
        report = api.post(f"/api/publication-cycle/compliance/manuscripts/{manuscript['id']}/compliance",
                          login="leader1", json={"version_id": version["id"],
                                                  "requirement_set_id": set_id})
    assert report.status_code == 201, report.text
    assert report.json()["status"] == "manual_review"
    with respx.mock(assert_all_called=False) as router:
        router.get(host="api.crossref.org", path__regex=r"/works/.+").respond(204)
        report = api.post(f"/api/publication-cycle/compliance/manuscripts/{manuscript['id']}/compliance",
                          login="leader1", json={"version_id": version["id"],
                                                  "requirement_set_id": set_id})
    assert report.status_code == 201, report.text
    assert report.json()["status"] == "manual_review"


def test_report_listing_and_access(api, users) -> None:
    manuscript = create_manuscript(api, users)
    version = upload(api, manuscript["id"], document_text())
    claim_id = ensure_journal()
    set_id = create_set(api, claim_id, [{"id": "words", "type": "word_count_min",
                                         "params": {"min": 1},
                                         "source_quote": "Verified minimum"}])
    report = api.post(f"/api/publication-cycle/compliance/manuscripts/{manuscript['id']}/compliance",
                      login="leader1", json={"version_id": version["id"],
                                              "requirement_set_id": set_id}).json()
    assert api.get(f"/api/publication-cycle/compliance/manuscripts/{manuscript['id']}/compliance",
                   login="leader2").json()["items"][0]["id"] == report["id"]
    assert api.get(f"/api/publication-cycle/compliance/reports/{report['id']}", login="outsider").status_code == 403
