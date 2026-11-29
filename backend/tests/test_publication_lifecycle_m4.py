# -*- coding: utf-8 -*-
"""M4: state machine, версии/docx diff, анонимизация, согласование и каскад."""
from __future__ import annotations

import hashlib
import io
import json
import uuid
import zipfile

import pytest

from app.db import execute, query_one, scalar
from app.services import publication_journals
from app.services.publication_lifecycle import ACTIONS, STATUS_TITLES
from app.utils import now_iso


def ensure_journal(journal_id: str = "issn:22190279") -> None:
    now = now_iso()
    execute(
        "INSERT OR IGNORE INTO publication_sources"
        " (id,title,base_url,docs_url,priority,auth_type,rate_limit_per_sec,ttl_seconds,"
        " license_note,allowed_use,enabled,created_at,updated_at)"
        " VALUES('manual-journal','Manual journal','https://example.org','https://example.org/docs',"
        " 90,'none',1,2592000,'test','test',1,?,?)", (now, now))
    body = json.dumps({"title": "Test journal"}, ensure_ascii=False)
    snapshot_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"m4-journal-snapshot:{journal_id}"))
    execute(
        "INSERT OR IGNORE INTO publication_source_snapshots"
        " (id,source_id,request_url,content_hash,body,retrieved_at,created_at,license_note)"
        " VALUES(?,?,?,?,?,?,?,'test')",
        (snapshot_id, "manual-journal", f"https://example.org/{journal_id}",
         hashlib.sha256(body.encode()).hexdigest(), body, now, now),
    )
    claim_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"m4-journal-claim:{journal_id}"))
    execute(
        "INSERT OR IGNORE INTO publication_claims"
        " (id,entity_type,entity_id,field,value_json,source_id,snapshot_id,url,retrieved_at,"
        " method,license_note,status,created_at,updated_at)"
        " VALUES(?,'journal',?,'title',?,'manual-journal',?,?,?,'api','test','active',?,?)",
        (claim_id, journal_id, json.dumps("Test journal", ensure_ascii=False), snapshot_id,
         f"https://example.org/{journal_id}", now, now, now),
    )
    publication_journals.refresh_entity("journal", journal_id)


def create_manuscript(api, users, *, double_blind: bool = False, grant_id: str | None = None):
    ensure_journal()
    response = api.post("/api/publication-cycle/manuscripts", login="leader1", json={
        "title": "Исследование публикационного цикла",
        "abstract": "Синтетическая рукопись для тестов M4",
        "article_type": "article", "language": "ru", "journal_id": "issn:22190279",
        "double_blind": double_blind, "grant_id": grant_id,
        "authors": [users["leader1"].person_id, users["leader2"].person_id],
    })
    assert response.status_code == 201, response.text
    return response.json()


def upload(api, manuscript_id: str, text: str, *, filename: str = "manuscript.txt",
           label: str = "", anonymized: bool = False):
    response = api.post(
        f"/api/publication-cycle/manuscripts/{manuscript_id}/versions", login="leader1",
        files={"file": (filename, text.encode("utf-8"), "text/plain")},
        data={"label": label, "is_anonymized": str(anonymized).lower()},
    )
    assert response.status_code == 201, response.text
    return response.json()


def approve_all(api, users, manuscript: dict) -> None:
    logins = {user.person_id: login for login, user in users.items() if user.person_id}
    for author in manuscript["authors"]:
        if author["approval_status"] != "approved":
            response = api.post(
                f"/api/publication-cycle/manuscripts/{manuscript['id']}/authors/{author['id']}/approve",
                login=logins[author["person_id"]])
            assert response.status_code == 200, response.text


def action(api, manuscript_id: str, name: str, **extra):
    response = api.post(f"/api/publication-cycle/manuscripts/{manuscript_id}/transitions",
                        login="leader1", json={"action": name, **extra})
    assert response.status_code == 200, response.text
    return response.json()


def test_transition_table_is_explicit_and_complete() -> None:
    expected = {
        "select_journal": {"draft"}, "change_journal": {"journal_selection"},
        "submit": {"journal_selection"}, "start_review": {"submitted"},
        "request_revision": {"review"}, "resubmit": {"revision"},
        "accept": {"review"}, "reject": {"submitted", "review"},
        "start_cascade": {"rejected"}, "return_to_draft": {"cascade"},
        "publish": {"accepted"}, "confirm_indexing": {"published"},
        "withdraw": {"draft", "journal_selection", "submitted", "review", "revision", "accepted"},
    }
    assert set(ACTIONS) == set(expected)
    for action_name, definition in ACTIONS.items():
        assert definition["to"] in STATUS_TITLES
        assert set(definition["from"]) == expected[action_name]
        assert all(status in STATUS_TITLES for status in definition["from"])


def test_spa_rejects_path_traversal() -> None:
    from app.main import app
    route = next(route for route in app.routes if getattr(route, "name", "") == "spa_catchall")
    response = route.endpoint("../../backend/app/config.py")
    assert response.status_code == 404


def test_forbidden_transition_is_rejected(api, users) -> None:
    manuscript = create_manuscript(api, users)
    response = api.post(f"/api/publication-cycle/manuscripts/{manuscript['id']}/transitions",
                        login="leader1", json={"action": "submit"})
    assert response.status_code == 409
    events = api.get(f"/api/publication-cycle/manuscripts/{manuscript['id']}", login="leader1").json()["events"]
    assert len(events) == 1  # неудачный переход не пишет event


def test_submission_revalidates_journal_existence(api, users) -> None:
    manuscript = create_manuscript(api, users)
    upload(api, manuscript["id"], "Draft")
    manuscript = action(api, manuscript["id"], "select_journal")
    manuscript = api.get(f"/api/publication-cycle/manuscripts/{manuscript['id']}", login="leader1").json()
    approve_all(api, users, manuscript)
    execute("DELETE FROM publication_journals WHERE id='issn:22190279'")
    response = api.post(f"/api/publication-cycle/manuscripts/{manuscript['id']}/transitions",
                        login="leader1", json={"action": "submit"})
    assert response.status_code == 409
    assert "журнал" in response.json()["detail"].lower()


def test_versions_sha_diff_and_docx_extraction(api, users) -> None:
    manuscript = create_manuscript(api, users)

    def docx(text: str) -> bytes:
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr("word/document.xml",
                             f'<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                             f'<w:body><w:p><w:r><w:t>{text}</w:t></w:r></w:p></w:body></w:document>')
        return buffer.getvalue()

    raw_first = docx("First version")
    first_response = api.post(
        f"/api/publication-cycle/manuscripts/{manuscript['id']}/versions", login="leader1",
        files={"file": ("v1.docx", raw_first, "application/octet-stream")},
        data={"label": "initial", "is_anonymized": "false"})
    assert first_response.status_code == 201, first_response.text
    first = first_response.json()
    raw = docx("Second version with new paragraph")
    response = api.post(
        f"/api/publication-cycle/manuscripts/{manuscript['id']}/versions", login="leader1",
        files={"file": ("v2.docx", raw, "application/vnd.openxmlformats-officedocument.wordprocessingml.document")},
        data={"label": "revision", "is_anonymized": "false"})
    assert response.status_code == 201, response.text
    second = response.json()
    assert first["version_no"] == 1 and second["version_no"] == 2
    assert first["sha256"] == hashlib.sha256(raw_first).hexdigest()
    diff = api.get(f"/api/publication-cycle/manuscripts/{manuscript['id']}/versions/{second['id']}/diff",
                   login="leader1").json()
    assert diff["changed"] is True
    assert diff["other_version_id"] == first["id"]
    assert "Second version" in diff["unified_diff"]
    duplicate = api.post(
        f"/api/publication-cycle/manuscripts/{manuscript['id']}/versions", login="leader1",
        files={"file": ("v2-copy.docx", raw, "application/octet-stream")},
        data={"label": "copy", "is_anonymized": "false"})
    assert duplicate.status_code == 201
    assert duplicate.json()["id"] == second["id"]
    assert scalar("SELECT COUNT(*) FROM publication_manuscript_versions") == 2


def test_anonymization_detects_author_affiliation_grant_and_acknowledgements(api, users) -> None:
    grant = api.post("/api/grants", login="secretary", json={
        "funder": "Российский научный фонд", "title": "Грант Уникальный-123",
        "deadline_at": "2099-12-31", "status": "open",
    }).json()
    manuscript = create_manuscript(api, users, double_blind=True, grant_id=grant["id"])
    version = upload(api, manuscript["id"],
                     "Автор Иванов\tИван\u00a0Иванович. Аффилиация: Южный университет (ИУБиП). "
                     "Грант Уникальный-123. Благодарности. Контакт ivan@example.ru. "
                     "ORCID 0000000218250097. Телефон +1 202 555 0147. "
                     "Европа +39 06 6982 1234, +44 20 7946 0958, +33 1 42 68 53 00, +49 30 1234567")
    response = api.post(
        f"/api/publication-cycle/manuscripts/{manuscript['id']}/versions/{version['id']}/anonymize",
        login="leader1")
    assert response.status_code == 200, response.text
    report = response.json()
    assert report["passed"] is False
    kinds = {item["kind"] for item in report["findings"]}
    assert {"author", "affiliation", "grant", "contact", "acknowledgements"} <= kinds
    assert "Иванов Иван Иванович" not in report["anonymized_text"]
    assert "ivan@example.ru" not in report["anonymized_text"]
    assert "0000000218250097" not in report["anonymized_text"]
    assert "+1 202 555 0147" not in report["anonymized_text"]
    assert "+39 06 6982 1234" not in report["anonymized_text"]
    assert "+44 20 7946 0958" not in report["anonymized_text"]
    assert "[АВТОР]" in report["anonymized_text"]


def test_submission_requires_approvals_anonymized_version_and_locks(api, users) -> None:
    manuscript = create_manuscript(api, users, double_blind=True)
    upload(api, manuscript["id"], "Обычный черновик")
    manuscript = action(api, manuscript["id"], "select_journal")
    blocked = api.post(f"/api/publication-cycle/manuscripts/{manuscript['id']}/transitions",
                       login="leader1", json={"action": "submit"})
    assert blocked.status_code == 409
    upload(api, manuscript["id"], "Обезличенный черновик", anonymized=True)
    manuscript = api.get(f"/api/publication-cycle/manuscripts/{manuscript['id']}", login="leader1").json()
    latest = manuscript["versions"][0]
    checked = api.post(
        f"/api/publication-cycle/manuscripts/{manuscript['id']}/versions/{latest['id']}/anonymize",
        login="leader1")
    assert checked.json()["passed"] is True
    added = api.post(f"/api/publication-cycle/manuscripts/{manuscript['id']}/authors",
                     login="leader1", json={"person_id": users["outsider"].person_id})
    assert added.status_code == 200, added.text
    manuscript = api.get(f"/api/publication-cycle/manuscripts/{manuscript['id']}", login="leader1").json()
    latest = manuscript["versions"][0]
    assert latest["anonymization_status"] == "not_checked"
    assert api.post(
        f"/api/publication-cycle/manuscripts/{manuscript['id']}/versions/{latest['id']}/anonymize",
        login="leader1").json()["passed"] is True
    approve_all(api, users, manuscript)
    manuscript = action(api, manuscript["id"], "submit", external_id="MS-123",
                        due_date="2027-01-15")
    assert manuscript["status"] == "submitted"
    assert manuscript["locked_version_id"] == latest["id"]
    locked = api.post(
        f"/api/publication-cycle/manuscripts/{manuscript['id']}/versions", login="leader1",
        files={"file": ("new.txt", b"new", "text/plain")}, data={"label": "new", "is_anonymized": "false"})
    assert locked.status_code == 409
    author = next(item for item in manuscript["authors"] if item["person_id"] == users["leader2"].person_id)
    changed_approval = api.post(
        f"/api/publication-cycle/manuscripts/{manuscript['id']}/authors/{author['id']}/approve?approved=false",
        login="leader2")
    assert changed_approval.status_code == 409
    changed_check = api.post(
        f"/api/publication-cycle/manuscripts/{manuscript['id']}/versions/{latest['id']}/anonymize",
        login="leader1")
    assert changed_check.status_code == 409
    tasks = manuscript["tasks"]
    assert any(item["kind"] == "expected_decision" for item in tasks)


def test_revision_resubmission_and_publication_flow(api, users) -> None:
    manuscript = create_manuscript(api, users)
    first_version = upload(api, manuscript["id"], "Version one")
    manuscript = action(api, manuscript["id"], "select_journal")
    manuscript = api.get(f"/api/publication-cycle/manuscripts/{manuscript['id']}", login="leader1").json()
    assert api.post(
        f"/api/publication-cycle/manuscripts/{manuscript['id']}/versions/{first_version['id']}/anonymize",
        login="leader1").json()["passed"] is True
    approve_all(api, users, manuscript)
    manuscript = action(api, manuscript["id"], "submit")
    manuscript = action(api, manuscript["id"], "start_review")
    manuscript = action(api, manuscript["id"], "request_revision", comment="Major revision",
                        due_date="2027-02-01")
    assert manuscript["status"] == "revision"
    assert any(item["kind"] == "expected_decision" and item["status"] == "done"
               for item in manuscript["tasks"])
    added = api.post(f"/api/publication-cycle/manuscripts/{manuscript['id']}/authors",
                     login="leader1", json={"person_id": users["outsider"].person_id})
    assert added.status_code == 200, added.text
    unchanged = query_one("SELECT anonymization_status,anonymization_json"
                          " FROM publication_manuscript_versions WHERE id=?", (first_version["id"],))
    assert unchanged["anonymization_status"] == "passed"
    assert unchanged["anonymization_json"]
    upload(api, manuscript["id"], "Version two revised")
    manuscript = api.get(f"/api/publication-cycle/manuscripts/{manuscript['id']}", login="leader1").json()
    approve_all(api, users, manuscript)
    manuscript = action(api, manuscript["id"], "resubmit")
    assert manuscript["status"] == "review" and manuscript["round"] == 2
    old_check = api.post(
        f"/api/publication-cycle/manuscripts/{manuscript['id']}/versions/{first_version['id']}/anonymize",
        login="leader1")
    assert old_check.status_code == 409
    assert any(item["kind"] == "revision" and item["status"] == "done"
               for item in manuscript["tasks"])
    manuscript = action(api, manuscript["id"], "accept", comment="Accepted")
    manuscript = action(api, manuscript["id"], "publish", doi="10.1234/m4")
    manuscript = action(api, manuscript["id"], "confirm_indexing", evidence="https://example.org/indexing")
    assert manuscript["status"] == "indexed"
    assert manuscript["doi"] == "10.1234/m4"
    assert len(manuscript["submissions"]) == 2


def test_rejection_creates_cascade_and_blocks_return_until_completed(api, users) -> None:
    manuscript = create_manuscript(api, users)
    upload(api, manuscript["id"], "Draft")
    manuscript = action(api, manuscript["id"], "select_journal")
    manuscript = api.get(f"/api/publication-cycle/manuscripts/{manuscript['id']}", login="leader1").json()
    approve_all(api, users, manuscript)
    manuscript = action(api, manuscript["id"], "submit")
    manuscript = action(api, manuscript["id"], "start_review")
    manuscript = action(api, manuscript["id"], "reject", comment="Desk rejection")
    assert manuscript["status"] == "rejected"
    assert len(manuscript["cascade"]) == 6
    manuscript = action(api, manuscript["id"], "start_cascade")
    blocked = api.post(f"/api/publication-cycle/manuscripts/{manuscript['id']}/transitions",
                       login="leader1", json={"action": "return_to_draft"})
    assert blocked.status_code == 409
    for item in manuscript["cascade"]:
        response = api.post(
            f"/api/publication-cycle/manuscripts/{manuscript['id']}/cascade/items/{item['id']}/complete",
            login="leader1", params={"comment": "Готово"})
        assert response.status_code == 200, response.text
    manuscript = action(api, manuscript["id"], "return_to_draft")
    assert manuscript["status"] == "draft"
    assert manuscript["locked_version_id"] is None
    upload(api, manuscript["id"], "Reformatted for another journal")
    manuscript = action(api, manuscript["id"], "select_journal")
    manuscript = api.get(f"/api/publication-cycle/manuscripts/{manuscript['id']}", login="leader1").json()
    approve_all(api, users, manuscript)
    manuscript = action(api, manuscript["id"], "submit")
    assert manuscript["round"] == 2
    assert len(manuscript["submissions"]) == 2
    manuscript = action(api, manuscript["id"], "start_review")
    manuscript = action(api, manuscript["id"], "reject", comment="Second rejection")
    assert len(manuscript["cascade"]) == 12
    assert sum(1 for item in manuscript["cascade"] if item["round"] == 2) == 6


def test_docx_headers_are_checked_and_malformed_docx_is_rejected(api, users) -> None:
    from app.services.publication_lifecycle import _extract_text
    buffer = io.BytesIO()
    namespace = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("word/document.xml",
                         f'<w:document xmlns:w="{namespace}"><w:body><w:p><w:r><w:t>Body</w:t>'
                         '<w:tab/><w:t>after tab</w:t><w:br/><w:t>new line</w:t></w:r></w:p></w:body></w:document>')
        archive.writestr("word/header1.xml",
                         f'<w:hdr xmlns:w="{namespace}"><w:p><w:r><w:t>Иванов Иван Иванович</w:t>'
                         '</w:r></w:p></w:hdr>')
        archive.writestr("docProps/core.xml",
                         '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" '
                         'xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:creator>Смирнова Ольга Петровна</dc:creator>'
                         '</cp:coreProperties>')
        archive.writestr("docProps/app.xml",
                         '<Properties xmlns="http://schemas.openxmlformats.org/officeDocument/2006/extended-properties">'
                         '<Company>Secret Company</Company><Manager>Hidden Manager</Manager></Properties>')
    text = _extract_text("manuscript.docx", buffer.getvalue())
    assert "Body\tafter tab\nnew line" in text
    assert "Иванов Иван Иванович" in text
    assert "Смирнова Ольга Петровна" in text
    assert "Secret Company" in text and "Hidden Manager" in text
    manuscript = create_manuscript(api, users)
    bad = api.post(f"/api/publication-cycle/manuscripts/{manuscript['id']}/versions",
                   login="leader1", files={"file": ("bad.docx", b"not a zip", "application/octet-stream")},
                   data={"label": "bad", "is_anonymized": "false"})
    assert bad.status_code == 400


def test_large_diff_counts_are_complete_but_output_is_bounded() -> None:
    from app.services.publication_lifecycle import _diff_text
    old = "\n".join(f"old-{index}" for index in range(1000))
    new = "\n".join(f"new-{index}" for index in range(1000))
    diff = _diff_text(old, new)
    assert diff["added_lines"] == 1000
    assert diff["removed_lines"] == 1000
    assert diff["truncated"] is True
    assert len(diff["unified_diff"].splitlines()) <= 400


def test_anonymization_offsets_are_safe_for_unicode_casefold(api, users) -> None:
    from app.services.publication_lifecycle import _identity_findings
    manuscript = create_manuscript(api, users)
    text = "Straße ИВАНОВ ИВАН ИВАНОВИЧ tail"
    findings, anonymized = _identity_findings(manuscript, text)
    assert any(item["kind"] == "author" for item in findings)
    assert anonymized.startswith("Straße ")
    assert "ИВАНОВ ИВАН ИВАНОВИЧ" not in anonymized


def test_permissions_and_private_download(api, users) -> None:
    manuscript = create_manuscript(api, users)
    version = upload(api, manuscript["id"], "Confidential text")
    assert api.get(f"/api/publication-cycle/manuscripts/{manuscript['id']}", login="outsider").status_code == 403
    outsider_upload = api.post(
        f"/api/publication-cycle/manuscripts/{manuscript['id']}/versions", login="outsider",
        files={"file": ("bad.docx", b"not a zip", "application/octet-stream")},
        data={"label": "bad", "is_anonymized": "false"})
    assert outsider_upload.status_code == 403
    assert api.get(f"/api/publication-cycle/manuscripts/{manuscript['id']}", login="leader2").status_code == 200
    denied = api.get(
        f"/api/publication-cycle/manuscripts/{manuscript['id']}/versions/{version['id']}/download",
        login="outsider")
    assert denied.status_code == 403
    allowed = api.get(
        f"/api/publication-cycle/manuscripts/{manuscript['id']}/versions/{version['id']}/download",
        login="leader1")
    assert allowed.status_code == 200
    assert allowed.content == b"Confidential text"
