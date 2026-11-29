# -*- coding: utf-8 -*-
"""M4: жизненный цикл публикации, версии, diff, анонимизация и каскад отказа.

Файлы рукописей находятся только в защищённом storage каталоге. Переходы
выполняются исключительно по таблице, пишут event/audit и при подаче блокируют
версию. Анонимизация детерминированная: имена, аффилиации, гранты и контакты.
"""
from __future__ import annotations

import base64
import bisect
import difflib
import hashlib
import io
import itertools
import json
import re
import uuid
import zipfile
import zlib
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET

from .. import audit
from ..access import AccessDenied, Actor, attach_relations, can_view_project
from ..config import settings
from ..db import execute, query, query_one, transaction
from ..domain.taxonomy import (
    ROLE_COUNCIL, ROLE_PRORECTOR, ROLE_RECTOR, ROLE_SECRETARY, ROLE_SYSADMIN,
)
from ..services import publication_journals
from ..utils import new_id, now_iso

MANAGE_ROLES = {ROLE_SECRETARY, ROLE_PRORECTOR, ROLE_RECTOR, ROLE_COUNCIL, ROLE_SYSADMIN}
LOCKED_STATUSES = {"submitted", "review", "accepted", "published", "indexed"}
EDITABLE_STATUSES = {"idea", "draft", "journal_selection", "revision", "cascade"}

#: Предел на одну XML-часть DOCX. Проверяется ДО распаковки в память:
#: размер из заголовка ZIP можно подделать, поэтому чтение ограничивается
#: явно, а не только сравнением info.file_size.
DOCX_MAX_XML_BYTES = 20 * 1024 * 1024
DOCX_MAX_TOTAL_BYTES = 50 * 1024 * 1024

STATUS_TITLES = {
    "idea": "Идея", "draft": "Черновик", "journal_selection": "Выбор журнала",
    "submitted": "Подача", "review": "Рецензирование", "revision": "Ревизия",
    "accepted": "Принятие", "published": "Публикация", "indexed": "Индексация подтверждена",
    "rejected": "Отказ", "cascade": "Каскад в другой журнал", "withdrawn": "Отозвано",
}

ACTIONS: dict[str, dict] = {
    "select_journal": {"from": ("draft",), "to": "journal_selection", "title": "Выбрать журнал"},
    "change_journal": {"from": ("journal_selection",), "to": "draft", "title": "Изменить журнал"},
    "submit": {"from": ("journal_selection",), "to": "submitted", "title": "Подать в журнал"},
    "start_review": {"from": ("submitted",), "to": "review", "title": "Передать на рецензирование"},
    "request_revision": {"from": ("review",), "to": "revision", "title": "Запросить ревизию"},
    "resubmit": {"from": ("revision",), "to": "review", "title": "Повторно подать ревизию"},
    "accept": {"from": ("review",), "to": "accepted", "title": "Зафиксировать принятие"},
    "reject": {"from": ("submitted", "review"), "to": "rejected", "title": "Зафиксировать отказ"},
    "start_cascade": {"from": ("rejected",), "to": "cascade", "title": "Начать каскад"},
    "return_to_draft": {"from": ("cascade",), "to": "draft", "title": "Вернуться к черновику"},
    "publish": {"from": ("accepted",), "to": "published", "title": "Зафиксировать публикацию"},
    "confirm_indexing": {"from": ("published",), "to": "indexed", "title": "Подтвердить индексацию"},
    "withdraw": {"from": ("draft", "journal_selection", "submitted", "review", "revision", "accepted"),
                 "to": "withdrawn", "title": "Отозвать рукопись"},
}

CASCADE_TEMPLATE = (
    ("decision", "Разобрать причину отказа и замечания редактора"),
    ("alternative", "Выбрать альтернативный журнал"),
    ("reformat", "Переформатировать текст и ссылки под требования"),
    ("authors", "Повторно согласовать версию со всеми соавторами"),
    ("compliance", "Проверить требования и анонимизацию"),
    ("resubmit", "Подготовить повторную подачу"),
)


class LifecycleError(ValueError):
    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.status_code = status_code


def _loads(value: str | None, default: Any = None) -> Any:
    try:
        return json.loads(value or "")
    except (TypeError, ValueError):
        return default


def _dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str, allow_nan=False)


def _manuscript(manuscript_id: str) -> dict:
    row = query_one("SELECT * FROM publication_manuscripts WHERE id=?", (manuscript_id,))
    if row is None:
        raise LifecycleError("Рукопись не найдена", 404)
    return dict(row)


def _version(version_id: str) -> dict:
    row = query_one("SELECT * FROM publication_manuscript_versions WHERE id=?", (version_id,))
    if row is None:
        raise LifecycleError("Версия не найдена", 404)
    return dict(row)


def _can_view(actor: Actor, manuscript: dict) -> bool:
    if actor.global_roles & MANAGE_ROLES or manuscript["created_by"] == actor.id:
        return True
    if actor.person_id and query_one(
            "SELECT 1 FROM publication_manuscript_authors WHERE manuscript_id=? AND person_id=?",
            (manuscript["id"], actor.person_id)):
        return True
    if manuscript.get("project_id"):
        return can_view_project(attach_relations(actor, manuscript["project_id"]), manuscript["project_id"])
    return False


def _can_edit(actor: Actor, manuscript: dict) -> bool:
    if actor.global_roles & MANAGE_ROLES or manuscript["created_by"] == actor.id:
        return True
    return bool(actor.person_id and query_one(
        "SELECT 1 FROM publication_manuscript_authors WHERE manuscript_id=? AND person_id=?"
        " AND is_corresponding=1", (manuscript["id"], actor.person_id)))


def _require_view(actor: Actor, manuscript: dict) -> None:
    if not _can_view(actor, manuscript):
        raise AccessDenied("Рукопись недоступна вашей роли")


def _require_edit(actor: Actor, manuscript: dict) -> None:
    if not _can_edit(actor, manuscript):
        raise AccessDenied("Изменять рукопись может автор, корреспондирующий автор или руководство")


def _invalidate_current_anonymization(manuscript: dict) -> None:
    version_id = manuscript.get("current_version_id")
    if not version_id or version_id == manuscript.get("locked_version_id"):
        return
    if query_one("SELECT 1 FROM publication_submissions WHERE manuscript_id=? AND version_id=?",
                 (manuscript["id"], version_id)):
        return
    execute("UPDATE publication_manuscript_versions SET anonymization_status='not_checked',"
            " anonymized_text=NULL,anonymization_json=NULL WHERE id=?", (version_id,))


def _event(manuscript_id: str, action: str, actor: Actor, *, from_status: str | None = None,
           to_status: str | None = None, comment: str | None = None, metadata: dict | None = None) -> str:
    event_id = new_id()
    now = now_iso()
    execute(
        "INSERT INTO publication_manuscript_events"
        " (id,manuscript_id,action,from_status,to_status,comment,actor_id,actor_login,"
        " metadata_json,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
        (event_id, manuscript_id, action, from_status, to_status, comment, actor.id, actor.login,
         _dumps(metadata or {}), now),
    )
    audit.record(group_name="admin", object_type="publication_manuscript", object_id=manuscript_id,
                 action=action, user_id=actor.id, user_login=actor.login,
                 old_value={"status": from_status} if from_status else None,
                 new_value={"status": to_status, **(metadata or {})} if to_status else metadata)
    return event_id


def _task(manuscript_id: str, kind: str, title: str, due_at: str | None,
          metadata: dict | None = None) -> str:
    task_id = new_id()
    execute(
        "INSERT INTO publication_manuscript_tasks"
        " (id,manuscript_id,kind,title,due_at,status,metadata_json,created_at)"
        " VALUES(?,?,?,?,?,'open',?,?)",
        (task_id, manuscript_id, kind, title, due_at, _dumps(metadata or {}), now_iso()),
    )
    return task_id


def _validate_optional_links(actor: Actor, project_id: str | None, grant_id: str | None) -> None:
    if project_id:
        project = query_one("SELECT id FROM projects WHERE id=?", (project_id,))
        if project is None:
            raise LifecycleError("Проект не найден", 404)
        if not can_view_project(attach_relations(actor, project_id), project_id):
            raise AccessDenied("Проект недоступен вашей роли")
    if grant_id and query_one("SELECT 1 FROM grants WHERE id=?", (grant_id,)) is None:
        raise LifecycleError("Грант не найден", 404)


def _validate_journal(journal_id: str | None) -> None:
    if journal_id and query_one("SELECT 1 FROM publication_journals WHERE id=?", (journal_id,)) is None:
        raise LifecycleError("Журнал не найден в каталоге", 404)


def create_manuscript(actor: Actor, data: dict) -> dict:
    title = str(data.get("title") or "").strip()
    if not title:
        raise LifecycleError("Укажите название рукописи")
    author_ids = list(dict.fromkeys(data.get("authors") or []))
    if not author_ids:
        raise LifecycleError("Нужен хотя бы один автор")
    for person_id in author_ids:
        if query_one("SELECT 1 FROM persons WHERE id=?", (person_id,)) is None:
            raise LifecycleError("Один из авторов не найден", 404)
    _validate_optional_links(actor, data.get("project_id"), data.get("grant_id"))
    corresponding_person = actor.person_id if actor.person_id in author_ids else author_ids[0]
    manuscript_id = new_id()
    now = now_iso()
    with transaction():
        _validate_journal(data.get("journal_id"))
        execute(
            "INSERT INTO publication_manuscripts"
            " (id,title,abstract,article_type,language,journal_id,project_id,grant_id,status,"
            " round,double_blind,created_by,created_at,updated_at)"
            " VALUES(?,?,?,?,?,?,?,?,'idea',1,?,?,?,?)",
            (manuscript_id, title, data.get("abstract"), data.get("article_type") or "article",
             data.get("language") or "ru", data.get("journal_id"), data.get("project_id"),
             data.get("grant_id"), int(bool(data.get("double_blind", True))), actor.id, now, now),
        )
        for index, person_id in enumerate(author_ids):
            corresponding = int(person_id == corresponding_person)
            execute(
                "INSERT INTO publication_manuscript_authors"
                " (id,manuscript_id,person_id,orcid,is_corresponding,approval_status,approved_at,"
                " sort_order,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
                (new_id(), manuscript_id, person_id, None, corresponding,
                 "approved" if person_id == actor.person_id else "pending",
                 now if person_id == actor.person_id else None, index, now),
            )
        _event(manuscript_id, "created", actor, to_status="idea", metadata={"title": title})
    return get_manuscript(actor, manuscript_id)


def list_manuscripts(actor: Actor, *, status: str = "", project_id: str = "", mine: bool = False,
                     q: str = "", limit: int = 50, offset: int = 0) -> dict:
    rows = query("SELECT * FROM publication_manuscripts ORDER BY updated_at DESC")
    items = []
    for row in rows:
        manuscript = dict(row)
        if not _can_view(actor, manuscript):
            continue
        if status and manuscript["status"] != status:
            continue
        if project_id and manuscript["project_id"] != project_id:
            continue
        if q and q.casefold() not in manuscript["title"].casefold():
            continue
        if mine and manuscript["created_by"] != actor.id and not (actor.person_id and query_one(
                "SELECT 1 FROM publication_manuscript_authors WHERE manuscript_id=? AND person_id=?",
                (manuscript["id"], actor.person_id))):
            continue
        manuscript["status_title"] = STATUS_TITLES[manuscript["status"]]
        manuscript["authors_count"] = scalar_count(
            "SELECT COUNT(*) FROM publication_manuscript_authors WHERE manuscript_id=?",
            (manuscript["id"],))
        manuscript["open_tasks"] = scalar_count(
            "SELECT COUNT(*) FROM publication_manuscript_tasks WHERE manuscript_id=? AND status='open'",
            (manuscript["id"],))
        manuscript["can_edit"] = _can_edit(actor, manuscript)
        items.append(manuscript)
    total = len(items)
    return {"items": items[offset:offset + limit], "total": total, "limit": limit, "offset": offset}


def scalar_count(sql: str, params: tuple) -> int:
    row = query_one(sql, params)
    return int(row[0]) if row else 0


def _allowed_actions(manuscript: dict) -> list[dict]:
    result = []
    for action, definition in ACTIONS.items():
        if manuscript["status"] in definition["from"]:
            result.append({"action": action, "title": definition["title"],
                           "to": definition["to"], "to_title": STATUS_TITLES[definition["to"]]})
    return result


def _identity_hash(manuscript: dict) -> str:
    authors = [dict(row) for row in query(
        "SELECT a.person_id,a.orcid,p.full_name,p.work_place,p.service_contact"
        " FROM publication_manuscript_authors a JOIN persons p ON p.id=a.person_id"
        " WHERE a.manuscript_id=? ORDER BY a.person_id", (manuscript["id"],))]
    grant = query_one("SELECT id,title,funder,short_description FROM grants WHERE id=?",
                      (manuscript.get("grant_id"),)) if manuscript.get("grant_id") else None
    payload = {"authors": authors, "grant": dict(grant) if grant else None}
    return hashlib.sha256(_dumps(payload).encode("utf-8")).hexdigest()


def _submission_ready(manuscript: dict) -> dict:
    reasons = []
    if not manuscript.get("journal_id"):
        reasons.append("Не выбран журнал")
    elif query_one("SELECT 1 FROM publication_journals WHERE id=?", (manuscript["journal_id"],)) is None:
        reasons.append("Выбранный журнал удалён из каталога")
    if not manuscript.get("current_version_id"):
        reasons.append("Нет версии рукописи")
    pending = scalar_count(
        "SELECT COUNT(*) FROM publication_manuscript_authors WHERE manuscript_id=?"
        " AND (approval_status<>'approved' OR approved_version_id IS NOT ?)",
        (manuscript["id"], manuscript.get("current_version_id")))
    if pending:
        reasons.append(f"Не согласовано авторами: {pending}")
    if manuscript.get("current_version_id"):
        version = _version(manuscript["current_version_id"])
        if manuscript.get("double_blind"):
            if not version["is_anonymized"]:
                reasons.append("Нужна обезличенная версия")
            if version["anonymization_status"] != "passed":
                reasons.append("Проверка анонимизации не пройдена")
            elif _loads(version.get("anonymization_json"), {}).get("identity_hash") != _identity_hash(manuscript):
                reasons.append("Проверка анонимизации устарела после изменения авторов или гранта")
    return {"ready": not reasons, "reasons": reasons}


def get_manuscript(actor: Actor, manuscript_id: str) -> dict:
    manuscript = _manuscript(manuscript_id)
    _require_view(actor, manuscript)
    manuscript["status_title"] = STATUS_TITLES[manuscript["status"]]
    manuscript["can_edit"] = _can_edit(actor, manuscript)
    manuscript["allowed_actions"] = _allowed_actions(manuscript)
    manuscript["submission_ready"] = _submission_ready(manuscript)
    manuscript["authors"] = [dict(row) for row in query(
        "SELECT a.*,p.full_name,p.work_place,p.position,p.service_contact"
        " FROM publication_manuscript_authors a JOIN persons p ON p.id=a.person_id"
        " WHERE a.manuscript_id=? ORDER BY a.sort_order,a.created_at", (manuscript_id,))]
    manuscript["versions"] = [dict(row) for row in query(
        "SELECT id,manuscript_id,version_no,label,original_filename,sha256,mime_type,size_bytes,"
        " is_anonymized,anonymization_status,diff_json,created_by,created_at"
        " FROM publication_manuscript_versions WHERE manuscript_id=? ORDER BY version_no DESC",
        (manuscript_id,))]
    manuscript["events"] = [dict(row) for row in query(
        "SELECT * FROM publication_manuscript_events WHERE manuscript_id=? ORDER BY created_at DESC",
        (manuscript_id,))]
    for event in manuscript["events"]:
        event["metadata"] = _loads(event.get("metadata_json"), {})
    manuscript["tasks"] = [dict(row) for row in query(
        "SELECT * FROM publication_manuscript_tasks WHERE manuscript_id=? ORDER BY due_at,created_at",
        (manuscript_id,))]
    manuscript["submissions"] = [dict(row) for row in query(
        "SELECT * FROM publication_submissions WHERE manuscript_id=? ORDER BY round DESC",
        (manuscript_id,))]
    submitted_versions = {row["version_id"] for row in manuscript["submissions"] if row.get("version_id")}
    for version in manuscript["versions"]:
        version["can_anonymize"] = bool(
            manuscript["can_edit"] and manuscript["status"] in EDITABLE_STATUSES
            and version["id"] not in submitted_versions
            and version["id"] != manuscript.get("locked_version_id"))
    manuscript["cascade"] = [dict(row) for row in query(
        "SELECT * FROM publication_cascade_items WHERE manuscript_id=? ORDER BY created_at",
        (manuscript_id,))]
    return manuscript


def update_manuscript(actor: Actor, manuscript_id: str, data: dict) -> dict:
    with transaction():
        manuscript = _manuscript(manuscript_id)
        _require_edit(actor, manuscript)
        if manuscript["status"] not in EDITABLE_STATUSES:
            raise LifecycleError("Рукопись заблокирована в текущем статусе", 409)
        allowed = ("title", "abstract", "article_type", "language", "journal_id", "project_id",
                   "grant_id", "double_blind")
        changes = {key: data[key] for key in allowed if key in data}
        if not changes:
            raise LifecycleError("Нет полей для изменения")
        if "title" in changes and not str(changes["title"] or "").strip():
            raise LifecycleError("Название не может быть пустым")
        _validate_optional_links(actor, changes.get("project_id"), changes.get("grant_id"))
        _validate_journal(changes.get("journal_id"))
        assignments = ",".join(f"{key}=?" for key in changes)
        execute(f"UPDATE publication_manuscripts SET {assignments},updated_at=? WHERE id=?",
                (*changes.values(), now_iso(), manuscript_id))
        if "grant_id" in changes:
            _invalidate_current_anonymization(manuscript)
        _event(manuscript_id, "updated", actor, from_status=manuscript["status"],
               to_status=manuscript["status"], metadata=changes)
    return get_manuscript(actor, manuscript_id)


def add_author(actor: Actor, manuscript_id: str, data: dict) -> dict:
    with transaction():
        manuscript = _manuscript(manuscript_id)
        _require_edit(actor, manuscript)
        if manuscript["status"] not in EDITABLE_STATUSES:
            raise LifecycleError("Рукопись заблокирована", 409)
        person_id = data.get("person_id")
        if query_one("SELECT 1 FROM persons WHERE id=?", (person_id,)) is None:
            raise LifecycleError("Автор не найден", 404)
        if query_one("SELECT 1 FROM publication_manuscript_authors WHERE manuscript_id=? AND person_id=?",
                     (manuscript_id, person_id)):
            raise LifecycleError("Автор уже добавлен", 409)
        now = now_iso()
        if data.get("is_corresponding"):
            execute("UPDATE publication_manuscript_authors SET is_corresponding=0 WHERE manuscript_id=?",
                    (manuscript_id,))
        execute(
            "INSERT INTO publication_manuscript_authors"
            " (id,manuscript_id,person_id,orcid,is_corresponding,approval_status,approved_version_id,"
            " sort_order,created_at) VALUES(?,?,?,?,?,'pending',NULL,?,?)",
            (new_id(), manuscript_id, person_id, data.get("orcid"),
             int(bool(data.get("is_corresponding"))), int(data.get("sort_order") or 0), now),
        )
        _invalidate_current_anonymization(manuscript)
        _event(manuscript_id, "author_added", actor, metadata={"person_id": person_id})
    return get_manuscript(actor, manuscript_id)


def approve_author(actor: Actor, manuscript_id: str, author_id: str, approved: bool) -> dict:
    with transaction():
        manuscript = _manuscript(manuscript_id)
        _require_view(actor, manuscript)
        if manuscript["status"] not in EDITABLE_STATUSES or not manuscript.get("current_version_id"):
            raise LifecycleError("Согласование привязано к редактируемой версии", 409)
        author = query_one("SELECT * FROM publication_manuscript_authors WHERE id=? AND manuscript_id=?",
                           (author_id, manuscript_id))
        if author is None:
            raise LifecycleError("Автор не найден", 404)
        if author["person_id"] != actor.person_id and not (actor.global_roles & MANAGE_ROLES):
            raise AccessDenied("Согласовать может только сам автор")
        now = now_iso()
        execute(
            "UPDATE publication_manuscript_authors SET approval_status=?,approved_version_id=?,"
            " approved_at=? WHERE id=?",
            ("approved" if approved else "rejected", manuscript["current_version_id"],
             now if approved else None, author_id),
        )
        _event(manuscript_id, "author_approved" if approved else "author_rejected", actor,
               metadata={"author_id": author_id, "person_id": author["person_id"],
                         "version_id": manuscript["current_version_id"]})
    return get_manuscript(actor, manuscript_id)


PDF_DECODED_LIMIT = 20 * 1024 * 1024
PDF_PAGE_LIMIT = 500
PDF_OPAQUE_IMAGE_FILTERS = {"DCTDecode", "JPXDecode", "CCITTFaxDecode", "JBIG2Decode"}


def _bounded_zlib(data: bytes, limit: int) -> bytes:
    if limit < 0:
        raise LifecycleError("PDF распаковывается в слишком большой объём", 413)
    decompressor = zlib.decompressobj()
    output = decompressor.decompress(data, limit + 1)
    if len(output) > limit or decompressor.unconsumed_tail:
        raise LifecycleError("Слишком большой распакованный поток PDF", 413)
    if not decompressor.eof:
        raise LifecycleError("Повреждённый поток PDF")
    return output


def _bounded_runlength(data: bytes, limit: int) -> bytes:
    output = bytearray()
    index = 0
    while index < len(data):
        length = data[index]
        index += 1
        if length == 128:
            break
        if length <= 127:
            count = length + 1
            if index + count > len(data) or len(output) + count > limit:
                raise LifecycleError("Слишком большой распакованный поток PDF", 413)
            output.extend(data[index:index + count])
            index += count
        else:
            if index >= len(data) or len(output) + 257 - length > limit:
                raise LifecycleError("Слишком большой распакованный поток PDF", 413)
            output.extend(bytes([data[index]]) * (257 - length))
            index += 1
    return bytes(output)


def _decode_pdf_filter(data: bytes, name: str, limit: int) -> bytes:
    try:
        if name == "ASCII85Decode":
            value = re.sub(rb"\s+", b"", data)
            if value.startswith(b"<~"):
                value = value[2:]
            if value.endswith(b"~>"):
                value = value[:-2]
            output = base64.a85decode(value, adobe=False)
        elif name == "ASCIIHexDecode":
            value = re.sub(rb"\s+", b"", data).split(b">", 1)[0]
            if len(value) % 2:
                value += b"0"
            output = bytes.fromhex(value.decode("ascii"))
        elif name == "RunLengthDecode":
            return _bounded_runlength(data, limit)
        elif name == "FlateDecode":
            return _bounded_zlib(data, limit)
        else:
            raise LifecycleError(f"Неподдерживаемый фильтр PDF: {name}", 400)
    except LifecycleError:
        raise
    except (ValueError, TypeError, zlib.error):
        raise LifecycleError("Повреждённый поток PDF") from None
    if len(output) > limit:
        raise LifecycleError("Слишком большой распакованный поток PDF", 413)
    return output


def _mask_pdf_syntax(raw: bytes) -> bytes:
    """Заменяет комментарии и строковые литералы пробелами, сохраняя длину.

    Это убирает ложные `obj`/`stream`/`/Filter` внутри комментариев и строк
    перед структурным разбором PDF.
    """
    masked = bytearray(raw)
    index = 0
    size = len(raw)
    while index < size:
        char = raw[index]
        if char == 0x25:  # % comment
            while index < size and raw[index] not in (0x0A, 0x0D):
                masked[index] = 0x20
                index += 1
        elif char == 0x28:  # (literal string)
            depth = 1
            masked[index] = 0x20
            index += 1
            while index < size and depth:
                if raw[index] == 0x5C:  # backslash escape
                    masked[index] = 0x20
                    index += 1
                    if index < size:
                        masked[index] = 0x20
                        index += 1
                    continue
                if raw[index] == 0x28:
                    depth += 1
                elif raw[index] == 0x29:
                    depth -= 1
                masked[index] = 0x20
                index += 1
        elif char == 0x3C:  # << dictionary/open or <hex>
            if index + 1 < size and raw[index + 1] == 0x3C:
                index += 2
                continue
            masked[index] = 0x20
            index += 1
            while index < size and raw[index] != 0x3E:
                masked[index] = 0x20
                index += 1
            if index < size:
                masked[index] = 0x20
                index += 1
        else:
            index += 1
    return bytes(masked)


def _pdf_stream_records(raw: bytes) -> list[tuple[bytes, bytes]]:
    masked = _mask_pdf_syntax(raw)
    starts = list(re.finditer(rb"(?<![A-Za-z])stream(?:\r\n|\n|\r)", masked))
    ends = list(re.finditer(rb"(?:\r\n|\n|\r)endstream\b", masked))
    if not starts or len(starts) != len(ends):
        raise LifecycleError("Не удалось надёжно разобрать потоки PDF", 400)
    object_starts = [
        match.end() for match in re.finditer(
            rb"(?<![A-Za-z0-9])\d+\s+\d+\s+obj\b", masked)
    ]
    records = []
    end_index = 0
    for stream_index, start in enumerate(starts):
        while end_index < len(ends) and ends[end_index].start() < start.end():
            raise LifecycleError("Несогласованная структура потоков PDF", 400)
        if end_index >= len(ends):
            raise LifecycleError("Обрыв потока PDF", 400)
        end = ends[end_index]
        end_index += 1
        if stream_index + 1 < len(starts) and end.start() > starts[stream_index + 1].start():
            raise LifecycleError("Несогласованная структура потоков PDF", 400)
        object_index = bisect.bisect_right(object_starts, start.start()) - 1
        if object_index < 0:
            raise LifecycleError("Поток PDF вне объекта", 400)
        header = raw[object_starts[object_index]:start.start()]
        records.append((header, raw[start.end():end.start()]))
    if end_index != len(ends):
        raise LifecycleError("Лишний endstream в PDF", 400)
    return records


def _pdf_filters(header: bytes) -> list[str]:
    masked = _mask_pdf_syntax(header)
    matches = list(re.finditer(
        rb"/Filter\s*(\[[^\]]*\]|/[A-Za-z0-9]+|\d+\s+\d+\s+R)", masked, flags=re.DOTALL))
    if len(matches) > 1:
        raise LifecycleError("Неоднозначный фильтр PDF", 400)
    if not matches:
        return []
    token = matches[0].group(1)
    if token.startswith(b"["):
        values = re.findall(rb"/([A-Za-z0-9]+)", token)
    elif token.startswith(b"/"):
        values = [token[1:]]
    else:
        raise LifecycleError("Косвенный фильтр PDF не поддерживается", 400)
    return [value.decode("ascii") for value in values]


def _decode_pdf_streams(raw: bytes) -> tuple[list[bytes], bool]:
    if re.search(rb"/Encrypt\b", raw):
        raise LifecycleError("Зашифрованный PDF не поддерживается")
    decoded = []
    total = 0
    safe_for_pypdf = True
    for header, data in _pdf_stream_records(raw):
        filters = _pdf_filters(header)
        is_image = bool(re.search(rb"/Subtype\s*/Image\b", header))
        if is_image and filters and all(name in PDF_OPAQUE_IMAGE_FILTERS for name in filters):
            # Бинарные изображения не декодируются текстовым fallback. Сырой
            # поток ограничен размером upload; pypdf для такого PDF не зовём.
            safe_for_pypdf = False
            continue
        value = data
        for name in filters:
            value = _decode_pdf_filter(value, name, PDF_DECODED_LIMIT - total)
        total += len(value)
        if total > PDF_DECODED_LIMIT:
            raise LifecycleError("PDF распаковывается в слишком большой объём", 413)
        decoded.append(value)
    return decoded, safe_for_pypdf


def _validate_pdf_streams(raw: bytes) -> bool:
    return _decode_pdf_streams(raw)[1]


def _pdf_page_count(raw: bytes) -> int | None:
    _streams, safe_for_pypdf = _decode_pdf_streams(raw)
    if safe_for_pypdf:
        try:
            from pypdf import PdfReader
            reader = PdfReader(io.BytesIO(raw))
            if reader.is_encrypted:
                raise LifecycleError("Зашифрованный PDF не поддерживается")
            if len(reader.pages) > PDF_PAGE_LIMIT:
                raise LifecycleError("Слишком много страниц PDF", 413)
            return len(reader.pages)
        except ImportError:
            pass
        except LifecycleError:
            raise
        except Exception:
            pass
    # Fallback считает только объекты страниц, а не произвольный текст /Count.
    count = 0
    for match in re.finditer(rb"\d+\s+\d+\s+obj\b(.*?)endobj", raw, flags=re.DOTALL):
        header = match.group(1).split(b"stream", 1)[0]
        if re.search(rb"/Type\s*/Page(?!s)\b", header):
            count += 1
    if count > PDF_PAGE_LIMIT:
        raise LifecycleError("Слишком много страниц PDF", 413)
    if not count:
        raise LifecycleError("Не удалось надёжно определить число страниц PDF", 400)
    return count


def _extract_pdf_fallback(raw: bytes, streams: list[bytes] | None = None) -> str:
    """Минимальный парсер текстовых PDF; сложные/сканированные — fail closed."""
    decoded, _safe = _decode_pdf_streams(raw) if streams is None else (streams, False)
    chunks = []
    for stream in decoded:
        for literal in re.finditer(rb"\((?:\\\\.|[^\\)])*\)\s*Tj", stream):
            value = literal.group()[:-2].strip()[1:-1]
            value = re.sub(rb"\\([0-7]{1,3})", lambda m: bytes([int(m.group(1), 8) & 0xFF]), value)
            value = value.replace(rb"\n", b"\n").replace(rb"\r", b"\r").replace(rb"\t", b"\t")
            value = re.sub(rb"\\(.)", rb"\1", value)
            chunks.append(value.decode("latin-1", "replace"))
        for hexmatch in re.finditer(rb"<([0-9A-Fa-f\s]+)>\s*Tj", stream):
            try:
                chunks.append(bytes.fromhex(hexmatch.group(1).decode()).decode("latin-1", "replace"))
            except ValueError:
                continue
        for array in re.finditer(rb"\[(.*?)\]\s*TJ", stream, flags=re.DOTALL):
            for token in re.finditer(rb"\((?:\\\\.|[^\\)])*\)|<([0-9A-Fa-f\s]+)>", array.group(1)):
                value = token.group()
                if value.startswith(b"("):
                    value = value[1:-1]
                    value = re.sub(rb"\\(.)", rb"\1", value)
                    chunks.append(value.decode("latin-1", "replace"))
                else:
                    try:
                        chunks.append(bytes.fromhex(value[1:-1].decode()).decode("latin-1", "replace"))
                    except ValueError:
                        continue
    text = "\n".join(chunks).strip()
    if not text:
        raise LifecycleError("Не удалось извлечь текст PDF; нужен текстовый PDF или OCR")
    return text


def _strip_tex_comments(text: str) -> str:
    output = []
    for line in text.splitlines(keepends=True):
        slash_count = 0
        cut = len(line)
        for index, char in enumerate(line):
            if char == "\\":
                slash_count += 1
                continue
            if char == "%" and slash_count % 2 == 0:
                cut = index
                break
            slash_count = 0
        output.append(line[:cut] + ("\n" if line[cut:].endswith(("\n", "\r")) else ""))
    return "".join(output)


def _extract_tex_visible(text: str) -> str:
    text = _strip_tex_comments(text)
    match = re.search(r"\\begin\{document\}(.*?)\\end\{document\}", text, flags=re.DOTALL)
    if match:
        text = match.group(1)
    text = re.sub(r"\\begin\{abstract\}(.*?)\\end\{abstract\}",
                  lambda m: "\nAbstract\n" + m.group(1) + "\n", text, flags=re.DOTALL | re.I)
    text = re.sub(r"\\begin\{thebibliography\}(?:\s*\{[^}]*\})?(.*?)\\end\{thebibliography\}",
                  lambda m: "\nReferences\n" + m.group(1) + "\n", text, flags=re.DOTALL | re.I)
    text = re.sub(r"\\(?:sub)*section\*?\{([^}]*)\}", r"\n\1\n", text)
    text = re.sub(r"\\title\{([^}]*)\}", r"\n\1\n", text)
    text = re.sub(r"\\bibitem(?:\[[^]]*\])?\{[^}]*\}", "\n", text)
    text = re.sub(r"\\(?:cite|citep|citet|ref|eqref|label)\s*(?:\[[^]]*\])?\{[^}]*\}", "[ref]", text)
    text = re.sub(r"\\(?:textbf|textit|emph|texttt|mathrm|mathbf)\{([^}]*)\}", r"\1", text)
    text = re.sub(r"\\[a-zA-Z]+\*?(?:\[[^]]*\])?", "", text)
    text = text.replace("{", "").replace("}", "")
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _read_docx_part(archive: zipfile.ZipFile, info: zipfile.ZipInfo) -> bytes:
    """Прочитать часть DOCX с жёстким пределом распакованного объёма.

    ``info.file_size`` берётся из заголовка ZIP и может быть подделан. Поэтому
    читаем не больше предела + 1 байт и отвергаем часть, если предел превышен.
    Так «бомба» не успевает занять память до проверки.
    """
    if info.file_size > DOCX_MAX_XML_BYTES:
        raise LifecycleError("Слишком большая XML-часть DOCX", 413)
    with archive.open(info, "r") as handle:
        data = handle.read(DOCX_MAX_XML_BYTES + 1)
    if len(data) > DOCX_MAX_XML_BYTES:
        raise LifecycleError("Слишком большая XML-часть DOCX", 413)
    return data


def _extract_docx_visible(raw: bytes) -> str:
    namespace = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            info = archive.getinfo("word/document.xml")
            root = ET.fromstring(_read_docx_part(archive, info))
    except LifecycleError:
        raise
    except (zipfile.BadZipFile, KeyError, ET.ParseError, RuntimeError, OSError, zlib.error):
        raise LifecycleError("Некорректный DOCX-файл") from None
    paragraphs = []
    for paragraph in root.iter(namespace + "p"):
        pieces = []
        for node in paragraph.iter():
            if node.tag == namespace + "t":
                pieces.append(node.text or "")
            elif node.tag == namespace + "tab":
                pieces.append("\t")
            elif node.tag in {namespace + "br", namespace + "cr"}:
                pieces.append("\n")
        value = "".join(pieces)
        if value:
            paragraphs.append(value)
    return "\n".join(paragraphs)


def _extract_visible_text(filename: str, raw: bytes, all_text: str) -> str:
    suffix = Path(filename).suffix.lower()
    if suffix == ".docx":
        return _extract_docx_visible(raw)
    if suffix == ".tex":
        return _extract_tex_visible(all_text)
    return all_text


def _extract_text(filename: str, raw: bytes) -> str:
    suffix = Path(filename).suffix.lower()
    if suffix == ".pdf":
        streams, safe_for_pypdf = _decode_pdf_streams(raw)
        try:
            from pypdf import PdfReader
        except ImportError:
            return _extract_pdf_fallback(raw, streams)
        if not safe_for_pypdf:
            return _extract_pdf_fallback(raw, streams)
        try:
            reader = PdfReader(io.BytesIO(raw))
            if reader.is_encrypted:
                raise LifecycleError("Зашифрованный PDF не поддерживается")
            if len(reader.pages) > 500:
                raise LifecycleError("Слишком много страниц PDF", 413)
            parts = []
            total = 0
            for page in reader.pages:
                value = page.extract_text() or ""
                total += len(value)
                if total > 20 * 1024 * 1024:
                    raise LifecycleError("Слишком большой извлечённый текст PDF", 413)
                parts.append(value)
            text = "\n".join(parts)
        except LifecycleError:
            raise
        except Exception:
            return _extract_pdf_fallback(raw, streams)
        if not text.strip():
            raise LifecycleError("Не удалось извлечь текст PDF; нужен текстовый PDF или OCR")
        return text
    if suffix in {".txt", ".tex"}:
        for encoding in ("utf-8-sig", "utf-8", "cp1251", "windows-1251"):
            try:
                return raw.decode(encoding)
            except UnicodeDecodeError:
                continue
        raise LifecycleError("Не удалось определить кодировку текста")
    if suffix == ".docx":
        namespace = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
        try:
            with zipfile.ZipFile(io.BytesIO(raw)) as archive:
                infos = archive.infolist()
                if sum(info.file_size for info in infos) > DOCX_MAX_TOTAL_BYTES:
                    raise LifecycleError("DOCX распаковывается в слишком большой объём", 413)
                names = set(archive.namelist())
                parts = [name for name in names if name == "word/document.xml"
                         or re.fullmatch(r"word/(header|footer|footnotes|endnotes|comments)\d*\.xml", name)
                         or re.fullmatch(r"word/glossary/.*\.xml", name)
                         or name == "word/people.xml"
                         or re.fullmatch(r"docProps/.*\.xml", name)
                         or re.fullmatch(r"customXml/.*\.xml", name)]
                if "word/document.xml" not in parts:
                    raise LifecycleError("В DOCX нет word/document.xml")
                chunks = []
                for name in sorted(parts):
                    info = archive.getinfo(name)
                    if info.compress_size and info.file_size / max(1, info.compress_size) > 500:
                        raise LifecycleError("Подозрительно высокая компрессия DOCX", 400)
                    xml = _read_docx_part(archive, info)
                    root = ET.fromstring(xml)
                    if name.startswith(("docProps/", "customXml/")) or name == "word/people.xml":
                        values = []
                        for node in root.iter():
                            if node.text and str(node.text).strip():
                                values.append(str(node.text).strip())
                            values.extend(str(value).strip() for value in node.attrib.values()
                                          if str(value).strip())
                        if values:
                            chunks.append("DOCX_METADATA " + " ".join(dict.fromkeys(values)))
                        continue
                    metadata_values = []
                    for node in root.iter():
                        for attribute, value in node.attrib.items():
                            if attribute.rsplit("}", 1)[-1] in {"author", "initials"} and str(value).strip():
                                metadata_values.append(str(value).strip())
                    if metadata_values:
                        chunks.append("DOCX_METADATA " + " ".join(dict.fromkeys(metadata_values)))
                    for paragraph in root.iter(namespace + "p"):
                        pieces = []
                        for node in paragraph.iter():
                            if node.tag in {namespace + "t", namespace + "delText",
                                            namespace + "instrText", namespace + "delInstrText"}:
                                pieces.append(node.text or "")
                            elif node.tag == namespace + "tab":
                                pieces.append("\t")
                            elif node.tag in {namespace + "br", namespace + "cr"}:
                                pieces.append("\n")
                        text = "".join(pieces)
                        if text:
                            chunks.append(text)
                if not chunks:
                    raise LifecycleError("В DOCX не найден извлекаемый текст")
                return "\n".join(chunks)
        except LifecycleError:
            raise
        except (zipfile.BadZipFile, KeyError, ET.ParseError, RuntimeError,
                NotImplementedError, OSError, zlib.error, EOFError):
            raise LifecycleError("Некорректный или защищённый DOCX-файл") from None
    raise LifecycleError("Поддерживаются DOCX, PDF, TXT и TEX")


def _diff_text(old: str | None, new: str | None) -> dict:
    old_lines = (old or "").splitlines()
    new_lines = (new or "").splitlines()
    matcher = difflib.SequenceMatcher(a=old_lines, b=new_lines)
    changes = []
    added = removed = 0
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            continue
        if tag in {"insert", "replace"}:
            added += j2 - j1
        if tag in {"delete", "replace"}:
            removed += i2 - i1
        if len(changes) < 200:
            changes.append({"kind": tag, "old_start": i1 + 1, "old_end": i2,
                            "new_start": j1 + 1, "new_end": j2,
                            "old": "\n".join(itertools.islice(
                                itertools.islice(old_lines, i1, i2), 200))[:4000],
                            "new": "\n".join(itertools.islice(
                                itertools.islice(new_lines, j1, j2), 200))[:4000]})
    preview = list(itertools.islice(
        difflib.unified_diff(old_lines, new_lines, fromfile="previous", tofile="current",
                             lineterm=""), 401))
    return {"changed": added > 0 or removed > 0, "changes": changes,
            "added_lines": added, "removed_lines": removed,
            "truncated": len(preview) > 400,
            "unified_diff": "\n".join(preview[:400])}


def _full_path(file_uri: str) -> Path:
    root = settings.manuscript_storage_path.resolve()
    path = (root / file_uri).resolve()
    if root != path and root not in path.parents:
        raise LifecycleError("Недопустимый путь к файлу", 500)
    return path


def upload_version(actor: Actor, manuscript_id: str, *, filename: str, raw: bytes,
                   label: str = "", is_anonymized: bool = False) -> dict:
    suffix = Path(filename).suffix.lower()
    if suffix not in {".docx", ".pdf", ".txt", ".tex"}:
        raise LifecycleError("Поддерживаются DOCX, PDF, TXT и TEX")
    if not raw:
        raise LifecycleError("Файл пуст")
    if len(raw) > settings.upload_max_bytes:
        raise LifecycleError("Файл превышает допустимый размер", 413)
    preflight = _manuscript(manuscript_id)
    _require_edit(actor, preflight)
    if preflight["status"] not in EDITABLE_STATUSES:
        raise LifecycleError("Загрузка версии разрешена только в редактируемых статусах", 409)
    text = _extract_text(filename, raw)
    visible_text = _extract_visible_text(filename, raw, text)
    if not visible_text.strip():
        raise LifecycleError("В файле не найден видимый текст рукописи", 400)
    identity_text = text
    page_count = _pdf_page_count(raw) if suffix == ".pdf" else None
    digest = hashlib.sha256(raw).hexdigest()
    path: Path | None = None
    with transaction():
        manuscript = _manuscript(manuscript_id)
        _require_edit(actor, manuscript)
        if manuscript["status"] not in EDITABLE_STATUSES:
            raise LifecycleError("Загрузка версии разрешена только в редактируемых статусах", 409)
        existing = query_one(
            "SELECT * FROM publication_manuscript_versions WHERE manuscript_id=? AND sha256=?",
            (manuscript_id, digest))
        now = now_iso()
        if existing:
            execute("UPDATE publication_manuscripts SET current_version_id=?,updated_at=? WHERE id=?",
                    (existing["id"], now, manuscript_id))
            execute("UPDATE publication_manuscript_authors SET approval_status='pending',"
                    " approved_version_id=NULL,approved_at=NULL WHERE manuscript_id=?", (manuscript_id,))
            if actor.person_id:
                execute("UPDATE publication_manuscript_authors SET approval_status='approved',"
                        " approved_version_id=?,approved_at=? WHERE manuscript_id=? AND person_id=?",
                        (existing["id"], now, manuscript_id, actor.person_id))
            _event(manuscript_id, "version_selected", actor, from_status=manuscript["status"],
                   to_status=manuscript["status"],
                   metadata={"version_id": existing["id"], "sha256": digest, "idempotent": True})
            return dict(existing)
        version_id = new_id()
        file_uri = f"{manuscript_id}/{version_id}{suffix}"
        path = _full_path(file_uri)
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_suffix(path.suffix + ".part")
        temp.write_bytes(raw)
        temp.replace(path)
        try:
            previous = query_one(
                "SELECT * FROM publication_manuscript_versions WHERE manuscript_id=?"
                " ORDER BY version_no DESC LIMIT 1", (manuscript_id,))
            version_no = int(previous["version_no"]) + 1 if previous else 1
            diff = _diff_text(previous["text_content"] if previous else None, text)
            execute(
                "INSERT INTO publication_manuscript_versions"
                " (id,manuscript_id,version_no,label,file_uri,original_filename,sha256,mime_type,"
                " size_bytes,text_content,visible_text,identity_text,page_count,is_anonymized,"
                " anonymization_status,diff_json,created_by,created_at)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,'not_checked',?,?,?)",
                (version_id, manuscript_id, version_no, label or f"v{version_no}", file_uri,
                 Path(filename).name[:300], digest,
                 "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
                 if suffix == ".docx" else "application/pdf" if suffix == ".pdf" else "text/plain",
                 len(raw), text, visible_text, identity_text, page_count,
                 int(bool(is_anonymized)), _dumps(diff), actor.id, now),
            )
            from_status = manuscript["status"]
            to_status = "draft" if from_status == "idea" else from_status
            execute(
                "UPDATE publication_manuscripts SET current_version_id=?,status=?,updated_at=?"
                " WHERE id=?", (version_id, to_status, now, manuscript_id),
            )
            execute("UPDATE publication_manuscript_authors SET approval_status='pending',"
                    " approved_version_id=NULL,approved_at=NULL WHERE manuscript_id=?", (manuscript_id,))
            if actor.person_id:
                execute("UPDATE publication_manuscript_authors SET approval_status='approved',"
                        " approved_version_id=?,approved_at=? WHERE manuscript_id=? AND person_id=?",
                        (version_id, now, manuscript_id, actor.person_id))
            _event(manuscript_id, "version_uploaded", actor, from_status=from_status, to_status=to_status,
                   metadata={"version_id": version_id, "version_no": version_no, "sha256": digest,
                             "is_anonymized": bool(is_anonymized)})
        except Exception:
            path.unlink(missing_ok=True)
            raise
    return _version(version_id)


def _identity_findings(manuscript: dict, text: str) -> tuple[list[dict], str]:
    authors = query(
        "SELECT a.*,p.full_name,p.work_place,p.position,p.service_contact"
        " FROM publication_manuscript_authors a JOIN persons p ON p.id=a.person_id"
        " WHERE a.manuscript_id=?", (manuscript["id"],))
    identities: list[tuple[str, str, str]] = []
    for author in authors:
        full = str(author["full_name"] or "").strip()
        parts = full.split()
        if full:
            identities.append(("author", full, "[АВТОР]"))
            if len(parts) >= 2:
                identities.append(("author", " ".join(reversed(parts)), "[АВТОР]"))
                identities.append(("author", f"{parts[0]} {parts[1][0]}.", "[АВТОР]"))
                identities.append(("author", f"{parts[1][0]}. {parts[0]}", "[АВТОР]"))
        for field, kind, replacement in (("work_place", "affiliation", "[АФФИЛИАЦИЯ]"),
                                         ("service_contact", "contact", "[КОНТАКТ]")):
            value = str(author[field] or "").strip()
            if value:
                identities.append((kind, value, replacement))
        if author["orcid"]:
            identities.append(("contact", author["orcid"], "[ORCID]"))
    for marker, replacement in (("Южный университет", "[АФФИЛИАЦИЯ]"), ("ИУБиП", "[АФФИЛИАЦИЯ]"),
                                ("IUBIP", "[АФФИЛИАЦИЯ]")):
        identities.append(("affiliation", marker, replacement))
    if manuscript.get("grant_id"):
        grant = query_one("SELECT * FROM grants WHERE id=?", (manuscript["grant_id"],))
        if grant:
            for field, replacement in (("title", "[ГРАНТ]"), ("funder", "[ФОНД]"),
                                       ("short_description", "[ГРАНТ]")):
                value = str(grant[field] or "").strip()
                if value:
                    identities.append(("grant", value, replacement))
    findings = []
    spans: list[tuple[int, int, str]] = []

    def add_match(kind: str, value: str, replacement: str, start: int, end: int) -> None:
        if any(left <= start < right or left < end <= right for left, right, _ in spans):
            return
        findings.append({"kind": kind, "value": value, "severity": "blocker", "start": start,
                         "context": text[max(0, start - 60):end + 60]})
        spans.append((start, end, replacement))

    for match in re.finditer(r"(?m)^DOCX_METADATA[^\n]*$", text):
        add_match("docx_metadata", match.group().strip(), "[DOCX_METADATA]",
                  match.start(), match.end())

    # re.IGNORECASE сохраняет индексы исходной строки; casefold может менять
    # длину (например ß→ss) и делать замены небезопасными.
    for kind, value, replacement in sorted(identities, key=lambda item: len(item[1]), reverse=True):
        if not value:
            continue
        pattern = r"\s+".join(re.escape(part) for part in re.split(r"\s+", value.strip()))
        for match in re.finditer(pattern, text, flags=re.IGNORECASE):
            add_match(kind, match.group(), replacement, match.start(), match.end())
    for pattern, replacement in (
        (r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}", "[КОНТАКТ]"),
        (r"(?<![0-9X])\d{4}[\s-]*\d{4}[\s-]*\d{4}[\s-]*[\dX]{4}(?![0-9X])", "[ORCID]"),
        (r"(?<!\d)(?:\+7|8)[\s(-]*\d{3}[\s)-]*\d{3}[\s-]*\d{2}[\s-]*\d{2}(?!\d)", "[ТЕЛЕФОН]"),
        (r"(?<!\d)(?:\+|00)[1-9]\d{0,2}(?:[\s().-]*\d){7,12}(?!\d)", "[ТЕЛЕФОН]"),
    ):
        for match in re.finditer(pattern, text, flags=re.IGNORECASE):
            add_match("contact", match.group(), replacement, match.start(), match.end())
    acknowledgement = re.search(r"(?i)\b(благодарности|acknowledg(?:e)?ments?|funding)\b", text)
    if acknowledgement:
        findings.append({"kind": "acknowledgements", "value": acknowledgement.group(1),
                         "severity": "info", "start": acknowledgement.start(),
                         "context": text[acknowledgement.start():acknowledgement.start() + 200]})
    merged: list[tuple[int, int, str]] = []
    for start, end, replacement in sorted(spans):
        if merged and start < merged[-1][1]:
            left, right, previous = merged[-1]
            merged[-1] = (left, max(right, end), previous if previous == replacement else "[ИДЕНТИФИКАТОР]")
        else:
            merged.append((start, end, replacement))
    anonymized = text
    for start, end, replacement in reversed(merged):
        anonymized = anonymized[:start] + replacement + anonymized[end:]
    return findings, anonymized


def anonymize_version(actor: Actor, manuscript_id: str, version_id: str) -> dict:
    with transaction():
        manuscript = _manuscript(manuscript_id)
        _require_edit(actor, manuscript)
        version = _version(version_id)
        if version["manuscript_id"] != manuscript_id:
            raise LifecycleError("Версия относится к другой рукописи", 400)
        if manuscript["status"] not in EDITABLE_STATUSES or version["id"] == manuscript.get("locked_version_id"):
            raise LifecycleError("Проверка заблокированной версии неизменяема", 409)
        if query_one("SELECT 1 FROM publication_submissions WHERE manuscript_id=? AND version_id=?",
                     (manuscript_id, version_id)):
            raise LifecycleError("Проверка уже поданной версии неизменяема", 409)
        if version["text_content"] is None:
            raise LifecycleError("Не удалось извлечь текст версии")
        findings, anonymized = _identity_findings(manuscript, version["text_content"])
        passed = not any(item["severity"] == "blocker" for item in findings)
        identity_hash = _identity_hash(manuscript)
        execute(
            "UPDATE publication_manuscript_versions SET anonymization_status=?,anonymization_json=?,"
            " anonymized_text=? WHERE id=?",
            ("passed" if passed else "failed",
             _dumps({"findings": findings, "passed": passed, "identity_hash": identity_hash}),
             anonymized, version_id),
        )
        _event(manuscript_id, "anonymization_checked", actor,
               metadata={"version_id": version_id, "passed": passed, "findings": len(findings)})
    return {"version_id": version_id, "passed": passed, "findings": findings,
            "anonymized_text": anonymized}


def diff_versions(actor: Actor, manuscript_id: str, version_id: str,
                  other_version_id: str | None = None) -> dict:
    manuscript = _manuscript(manuscript_id)
    _require_view(actor, manuscript)
    version = _version(version_id)
    if version["manuscript_id"] != manuscript_id:
        raise LifecycleError("Версия относится к другой рукописи", 400)
    if other_version_id:
        other = _version(other_version_id)
        if other["manuscript_id"] != manuscript_id:
            raise LifecycleError("Версия относится к другой рукописи", 400)
    else:
        other = query_one(
            "SELECT * FROM publication_manuscript_versions WHERE manuscript_id=? AND version_no<?"
            " ORDER BY version_no DESC LIMIT 1", (manuscript_id, version["version_no"]))
    result = _diff_text(other["text_content"] if other else None, version["text_content"])
    result.update({"version_id": version_id, "other_version_id": other["id"] if other else None})
    return result


def version_download(actor: Actor, manuscript_id: str, version_id: str,
                     anonymized: bool = False) -> tuple[Path | None, str, str | None]:
    manuscript = _manuscript(manuscript_id)
    _require_view(actor, manuscript)
    version = _version(version_id)
    if version["manuscript_id"] != manuscript_id:
        raise LifecycleError("Версия относится к другой рукописи", 400)
    if anonymized:
        if not version["anonymized_text"]:
            raise LifecycleError("Сначала выполните проверку анонимизации")
        return None, f"anonymized-v{version['version_no']}.txt", version["anonymized_text"]
    return _full_path(version["file_uri"]), version["original_filename"], None


def _create_submission(manuscript: dict, actor: Actor, external_id: str | None,
                       due_at: str | None) -> str:
    submission_id = new_id()
    now = now_iso()
    row = query_one("SELECT COALESCE(MAX(round),0)+1 FROM publication_submissions WHERE manuscript_id=?",
                    (manuscript["id"],))
    next_round = int(row[0])
    version = _version(manuscript["current_version_id"])
    execute("UPDATE publication_manuscripts SET round=? WHERE id=?", (next_round, manuscript["id"]))
    manuscript["round"] = next_round
    execute(
        "INSERT INTO publication_submissions"
        " (id,manuscript_id,journal_id,round,version_id,version_sha256,external_id,submitted_at,"
        " status,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,'submitted',?,?)",
        (submission_id, manuscript["id"], manuscript["journal_id"], next_round, version["id"],
         version["sha256"], external_id, now, now, now),
    )
    _task(manuscript["id"], "expected_decision", "Ожидаемое первое решение редакции",
          due_at or (datetime.now(timezone.utc) + timedelta(days=42)).isoformat(timespec="seconds"),
          {"submission_id": submission_id, "round": next_round})
    return submission_id


def _normalize_due(value: str | None) -> str | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise LifecycleError("Некорректная дата срока") from None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.isoformat(timespec="seconds")


def transition(actor: Actor, manuscript_id: str, action: str, *, comment: str = "",
               due_date: str | None = None, external_id: str | None = None,
               doi: str | None = None, evidence: str | None = None) -> dict:
    due_date = _normalize_due(due_date)
    with transaction():
        manuscript = _manuscript(manuscript_id)
        _require_edit(actor, manuscript)
        definition = ACTIONS.get(action)
        if definition is None:
            raise LifecycleError("Неизвестное действие")
        if manuscript["status"] not in definition["from"]:
            raise LifecycleError(
                f"Переход {action} запрещён из статуса {STATUS_TITLES[manuscript['status']]}", 409)
        if action in {"reject", "withdraw"} and not comment.strip():
            raise LifecycleError("Нужна причина отказа/отзыва")
        if action == "request_revision" and not due_date:
            raise LifecycleError("Нужен срок ревизии")
        if action == "publish" and not doi:
            raise LifecycleError("Нужен DOI публикации")
        if action in {"submit", "resubmit"}:
            ready = _submission_ready(manuscript)
            if not ready["ready"]:
                raise LifecycleError("; ".join(ready["reasons"]), 409)
        if action == "resubmit" and manuscript.get("locked_version_id"):
            locked = _version(manuscript["locked_version_id"])
            current = _version(manuscript["current_version_id"])
            if current["version_no"] <= locked["version_no"]:
                raise LifecycleError("Для повторной подачи нужна новая версия", 409)
        if action == "select_journal" and not manuscript.get("journal_id"):
            raise LifecycleError("Сначала укажите журнал в карточке")
        if action == "return_to_draft":
            pending = scalar_count(
                "SELECT COUNT(*) FROM publication_cascade_items WHERE manuscript_id=? AND round=?"
                " AND status='open'", (manuscript_id, manuscript["round"]))
            if pending:
                raise LifecycleError("Сначала завершите все пункты каскада", 409)
        now = now_iso()
        from_status = manuscript["status"]
        to_status = definition["to"]
        metadata = {"comment": comment} if comment else {}
        if action == "submit":
            submission_id = _create_submission(manuscript, actor, external_id, due_date)
            execute("UPDATE publication_manuscripts SET locked_version_id=current_version_id WHERE id=?",
                    (manuscript_id,))
            metadata["submission_id"] = submission_id
        elif action == "start_review":
            execute("UPDATE publication_submissions SET status='review',external_id=COALESCE(?,external_id),"
                    "updated_at=? WHERE manuscript_id=? AND round=?",
                    (external_id, now, manuscript_id, manuscript["round"]))
        elif action == "request_revision":
            execute("UPDATE publication_submissions SET status='revision',decision=?,revision_due=?,updated_at=?"
                    " WHERE manuscript_id=? AND round=?", (comment, due_date, now, manuscript_id,
                                                           manuscript["round"]))
            execute("UPDATE publication_manuscript_tasks SET status='done',completed_at=?"
                    " WHERE manuscript_id=? AND kind='expected_decision' AND status='open'",
                    (now, manuscript_id))
            _task(manuscript_id, "revision", "Подготовить и согласовать ревизию", due_date,
                  {"round": manuscript["round"]})
        elif action == "resubmit":
            execute("UPDATE publication_manuscript_tasks SET status='done',completed_at=?"
                    " WHERE manuscript_id=? AND kind='revision' AND status='open'",
                    (now, manuscript_id))
            _create_submission(manuscript, actor, external_id, due_date)
            execute("UPDATE publication_manuscripts SET locked_version_id=current_version_id WHERE id=?",
                    (manuscript_id,))
        elif action in {"accept", "withdraw"}:
            status = {"accept": "accepted", "withdraw": "withdrawn"}[action]
            execute("UPDATE publication_submissions SET status=?,decision=?,decision_at=?,updated_at=?"
                    " WHERE manuscript_id=? AND round=?", (status, comment, now, now, manuscript_id,
                                                           manuscript["round"]))
            execute("UPDATE publication_manuscript_tasks SET status='done',completed_at=?"
                    " WHERE manuscript_id=? AND kind='expected_decision' AND status='open'",
                    (now, manuscript_id))
            if action == "withdraw":
                execute("UPDATE publication_manuscript_tasks SET status='cancelled'"
                        " WHERE manuscript_id=? AND status='open'", (manuscript_id,))
        elif action == "reject":
            execute("UPDATE publication_submissions SET status='rejected',decision=?,decision_at=?,updated_at=?"
                    " WHERE manuscript_id=? AND round=?", (comment, now, now, manuscript_id,
                                                           manuscript["round"]))
            execute("UPDATE publication_manuscript_tasks SET status='done',completed_at=?"
                    " WHERE manuscript_id=? AND kind='expected_decision' AND status='open'",
                    (now, manuscript_id))
            for code, title in CASCADE_TEMPLATE:
                execute(
                    "INSERT OR IGNORE INTO publication_cascade_items"
                    " (id,manuscript_id,round,code,title,status,created_at)"
                    " VALUES(?,?,?,?,?,'open',?)",
                    (new_id(), manuscript_id, manuscript["round"], code, title, now),
                )
        elif action == "return_to_draft":
            execute("UPDATE publication_manuscripts SET locked_version_id=NULL WHERE id=?", (manuscript_id,))
            execute("UPDATE publication_manuscript_tasks SET status='cancelled'"
                    " WHERE manuscript_id=? AND status='open'", (manuscript_id,))
        elif action == "publish":
            execute("UPDATE publication_manuscripts SET doi=?,published_at=? WHERE id=?",
                    (doi, now, manuscript_id))
            metadata["doi"] = doi
        elif action == "confirm_indexing":
            execute("UPDATE publication_manuscripts SET indexing_evidence=? WHERE id=?",
                    (evidence, manuscript_id))
            metadata["evidence"] = evidence
        cursor = execute("UPDATE publication_manuscripts SET status=?,updated_at=? WHERE id=? AND status=?",
                         (to_status, now, manuscript_id, from_status))
        if cursor.rowcount != 1:
            raise LifecycleError("Статус изменился параллельно; повторите действие", 409)
        _event(manuscript_id, action, actor, from_status=from_status, to_status=to_status,
               comment=comment or None, metadata=metadata)
    return get_manuscript(actor, manuscript_id)


def complete_cascade_item(actor: Actor, manuscript_id: str, item_id: str,
                          comment: str = "") -> dict:
    with transaction():
        manuscript = _manuscript(manuscript_id)
        _require_edit(actor, manuscript)
        if manuscript["status"] != "cascade":
            raise LifecycleError("Завершать пункты можно только в статусе каскада", 409)
        item = query_one("SELECT * FROM publication_cascade_items WHERE id=? AND manuscript_id=?",
                         (item_id, manuscript_id))
        if item is None:
            raise LifecycleError("Пункт каскада не найден", 404)
        if item["status"] != "open":
            raise LifecycleError("Пункт уже завершён", 409)
        execute("UPDATE publication_cascade_items SET status='done',completed_at=?,comment=? WHERE id=?",
                (now_iso(), comment, item_id))
        _event(manuscript_id, "cascade_item_completed", actor,
               metadata={"item_id": item_id, "code": item["code"], "round": item["round"]})
    return get_manuscript(actor, manuscript_id)


def lifecycle_definition() -> dict:
    return {"statuses": [{"code": code, "title": title} for code, title in STATUS_TITLES.items()],
            "actions": [{"action": action, "from": list(definition["from"]),
                         "to": definition["to"], "title": definition["title"]}
                        for action, definition in ACTIONS.items()],
            "cascade_template": [{"code": code, "title": title} for code, title in CASCADE_TEMPLATE]}
