# -*- coding: utf-8 -*-
"""M5: версионируемые требования журналов и compliance-движок.

Правила хранятся как данные YAML/JSON и связаны с source claim/snapshot.
Движок детерминированный: DOCX/PDF/LaTeX/TXT, DOI через Crossref, без внешних LLM.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
from datetime import datetime, timezone
from typing import Any

import yaml

from .. import audit
from ..access import AccessDenied, Actor
from ..db import execute, query, query_one, transaction
from ..domain.taxonomy import (
    ROLE_COUNCIL, ROLE_PRORECTOR, ROLE_RECTOR, ROLE_SECRETARY, ROLE_SYSADMIN,
)
from ..services import publication_journals, publication_lifecycle, publication_sources
from ..utils import new_id, now_iso

MANAGE_ROLES = {ROLE_SECRETARY, ROLE_PRORECTOR, ROLE_RECTOR, ROLE_COUNCIL, ROLE_SYSADMIN}

RULE_TYPES: dict[str, dict] = {
    "word_count_min": {"title": "Минимальный объём текста", "severity": "blocker",
                       "params": {"min": 3000}, "fix": "Дополните текст до требуемого объёма."},
    "word_count_max": {"title": "Максимальный объём текста", "severity": "warning",
                       "params": {"max": 12000}, "fix": "Сократите текст или уточните лимит."},
    "abstract_min": {"title": "Минимальный объём аннотации", "severity": "blocker",
                     "params": {"min": 150}, "fix": "Добавьте аннотацию требуемого объёма."},
    "abstract_max": {"title": "Максимальный объём аннотации", "severity": "warning",
                     "params": {"max": 500}, "fix": "Сократите аннотацию."},
    "keywords_min": {"title": "Минимальное число ключевых слов", "severity": "blocker",
                     "params": {"min": 5}, "fix": "Добавьте ключевые слова."},
    "keywords_max": {"title": "Максимальное число ключевых слов", "severity": "warning",
                     "params": {"max": 12}, "fix": "Сократите список ключевых слов."},
    "keywords_unique": {"title": "Ключевые слова без повторов", "severity": "warning",
                        "params": {}, "fix": "Удалите повторяющиеся ключевые слова."},
    "language_allowed": {"title": "Допустимый язык статьи", "severity": "blocker",
                         "params": {"languages": ["ru", "en"]}, "fix": "Подготовьте версию на допустимом языке."},
    "title_required": {"title": "Наличие названия", "severity": "blocker",
                       "params": {}, "fix": "Добавьте название статьи."},
    "references_min": {"title": "Минимальное число ссылок", "severity": "blocker",
                       "params": {"min": 10}, "fix": "Добавьте недостающие библиографические ссылки."},
    "references_recent_ratio": {"title": "Доля ссылок за последние 5 лет", "severity": "warning",
                                "params": {"min_ratio": 0.3}, "fix": "Обновите список литературы."},
    "references_doi_ratio": {"title": "Доля ссылок с DOI", "severity": "info",
                             "params": {"min_ratio": 0.2}, "fix": "Добавьте DOI там, где они доступны."},
    "self_citation_max": {"title": "Максимальная доля самоцитирования", "severity": "warning",
                          "params": {"max_ratio": 0.2}, "fix": "Проверьте самоцитирование и расширьте источники."},
    "doi_valid": {"title": "Валидность DOI в ссылках", "severity": "blocker",
                  "params": {"max_dois": 20}, "fix": "Исправьте или удалите невалидные DOI."},
    "orcid_required": {"title": "Наличие ORCID авторов", "severity": "warning",
                       "params": {}, "fix": "Добавьте ORCID авторов."},
    "funding_required": {"title": "Наличие funding statement", "severity": "blocker",
                         "params": {}, "fix": "Добавьте сведения о финансировании или укажите отсутствие гранта."},
    "conflict_required": {"title": "Наличие conflict of interest", "severity": "blocker",
                          "params": {}, "fix": "Добавьте заявление о конфликте интересов."},
    "data_availability_required": {"title": "Наличие data availability", "severity": "warning",
                                   "params": {}, "fix": "Добавьте заявление о доступности данных."},
    "ethics_required": {"title": "Наличие этического заявления", "severity": "warning",
                        "params": {}, "fix": "Добавьте сведения об этическом согласовании."},
    "acknowledgements_clean": {"title": "Благодарности без идентификаторов", "severity": "blocker",
                               "params": {}, "fix": "Удалите имена, аффилиации и гранты из благодарностей."},
    "double_blind_clean": {"title": "Double-blind: отсутствие идентификаторов", "severity": "blocker",
                           "params": {}, "fix": "Обезличьте текст, метаданные и контакты."},
    "figures_max": {"title": "Максимальное число рисунков", "severity": "warning",
                    "params": {"max": 10}, "fix": "Объедините или уберите лишние рисунки."},
    "tables_max": {"title": "Максимальное число таблиц", "severity": "warning",
                   "params": {"max": 10}, "fix": "Объедините или уберите лишние таблицы."},
    "file_format_allowed": {"title": "Допустимый формат файла", "severity": "blocker",
                            "params": {"formats": ["docx", "pdf", "tex"]}, "fix": "Конвертируйте файл в допустимый формат."},
    "license_allowed": {"title": "Совместимая лицензия", "severity": "blocker",
                        "params": {"licenses": ["cc-by", "cc-by-nc", "cc0"]}, "fix": "Укажите совместимую лицензию."},
    "apc_budget": {"title": "APC в пределах бюджета", "severity": "blocker",
                   "params": {"max": 0, "currency": "EUR"}, "fix": "Выберите журнал без APC или оформите waiver."},
    "specialty_match": {"title": "Соответствие шифру специальности", "severity": "blocker",
                        "params": {"vak_codes": []}, "fix": "Выберите журнал с подходящим шифром ВАК."},
    "indexing_required": {"title": "Наличие требуемой индексации", "severity": "blocker",
                          "params": {"systems": ["vak"]}, "fix": "Выберите журнал с требуемой индексацией."},
    "reference_style": {"title": "Стиль библиографических ссылок", "severity": "warning",
                        "params": {"styles": ["gost", "apa", "vancouver"]}, "fix": "Оформите ссылки в требуемом стиле."},
    "english_abstract": {"title": "Наличие английской аннотации", "severity": "warning",
                         "params": {}, "fix": "Добавьте английскую аннотацию."},
    "corresponding_author": {"title": "Указан корреспондирующий автор", "severity": "warning",
                             "params": {}, "fix": "Добавьте контакт корреспондирующего автора."},
    "plagiarism_adapter": {"title": "Проверка Антиплагиата.ВУЗ", "severity": "manual",
                           "params": {}, "fix": "Подключите адаптер или выполните ручную проверку."},
    "structure_imrad": {"title": "Структура IMRaD", "severity": "warning",
                        "params": {}, "fix": "Добавьте разделы Introduction, Methods, Results, Discussion."},
    "udc_required": {"title": "Наличие УДК", "severity": "warning",
                    "params": {}, "fix": "Добавьте индекс УДК."},
    "jel_required": {"title": "Наличие JEL", "severity": "warning",
                     "params": {}, "fix": "Добавьте коды JEL для экономической статьи."},
    "page_count_max": {"title": "Максимальное число страниц", "severity": "warning",
                       "params": {"max": 20}, "fix": "Сократите рукопись до лимита страниц."},
    "author_count_max": {"title": "Максимальное число авторов", "severity": "warning",
                         "params": {"max": 10}, "fix": "Проверьте состав авторов."},
}


class ComplianceError(ValueError):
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


def _require_manage(actor: Actor) -> None:
    if not actor.global_roles & MANAGE_ROLES:
        raise AccessDenied("Управление требованиями: секретарь, проректор, ректор, совет или администратор")


def _word_count(text: str) -> int:
    return len(re.findall(r"[A-Za-zА-Яа-яЁё0-9]+(?:[-'][A-Za-zА-Яа-яЁё0-9]+)*", text or ""))


def _section(text: str, names: str, stop: str = r"(?im)^\s*(keywords|ключевые слова|references|литература|список литературы|introduction|methods|results|discussion|conclusion)\b",
             limit: int = 5000) -> str:
    match = re.search(rf"(?im)^\s*(?:{names})\s*:?\s*$", text or "")
    if not match:
        match = re.search(rf"(?i)\b(?:{names})\s*:\s*", text or "")
    if not match:
        return ""
    rest = text[match.end():]
    end = re.search(stop, rest)
    return rest[:end.start()].strip() if end else rest[:limit].strip()


def parse_document(version: dict) -> dict:
    visible = version.get("visible_text")
    text = visible if visible is not None else version.get("text_content") or ""
    abstract = _section(text, r"abstract|аннотация")
    keywords_text = _section(text, r"keywords|ключевые слова")
    references = _section(text, r"references|литература|список литературы",
                          r"(?im)^\s*(appendix|приложение|annex)\b", limit=2_000_000)
    acknowledgements = _section(text, r"acknowledgements?|благодарности|funding")
    paragraphs = [part.strip() for part in re.split(r"\n\s*\n", references) if part.strip()]
    entries: list[str] = []
    if len(paragraphs) > 1:
        entries = [" ".join(part.split()) for part in paragraphs]
    else:
        for raw_line in references.splitlines():
            line = raw_line.strip()
            if not line:
                continue
            starts_entry = re.match(
                r"^(?:\[\d+\]|\d+[.)]|[A-Z][A-Za-z'’-]+,\s*[A-Z][A-Za-z'’-]*\s*\(?\d{4}|"
                r"[A-Z][A-Za-z-]+\s+\(?\d{4}|DOI\s*:|https?://)", line)
            if not entries or starts_entry:
                entries.append(line)
            else:
                entries[-1] += " " + line
    lines = entries
    dois = []
    for match in re.finditer(r"10\.\d{4,9}/[^\s<>\"']+", text or ""):
        doi = match.group().rstrip(".,;:)]}")
        if doi not in dois:
            dois.append(doi)
    years = [int(value) for value in re.findall(r"\b(?:19|20)\d{2}\b", references)]
    current_year = datetime.now(timezone.utc).year
    recent_entries = sum(1 for line in lines
                         if any(int(value) >= current_year - 5
                                for value in re.findall(r"\b(?:19|20)\d{2}\b", line)))
    cyrillic = len(re.findall(r"[А-Яа-яЁё]", text))
    latin = len(re.findall(r"[A-Za-z]", text))
    language = "ru" if cyrillic > latin else "en" if latin else "unknown"
    title = next((line.strip("# ") for line in text.splitlines() if line.strip()), "")[:500]
    return {
        "text": text,
        "identity_text": version.get("identity_text") if version.get("identity_text") is not None
                         else version.get("text_content") or text,
        "title": title, "word_count": _word_count(text),
        "char_count": len(text), "abstract": abstract,
        "abstract_word_count": _word_count(abstract),
        "keywords_text": keywords_text,
        "keywords": [item.strip(" .;,") for item in re.split(r"[,;]", keywords_text) if item.strip(" .;,")],
        "references": lines, "references_count": len(lines),
        "references_dois": [doi for doi in dois if doi in references],
        "recent_references_ratio": recent_entries / len(lines) if lines else None,
        "doi_ratio": sum(1 for line in lines if re.search(r"10\.\d{4,9}/", line)) / len(lines) if lines else None,
        "dois": dois, "years": years, "language": language,
        "has_orcid": bool(re.search(r"\d{4}[\s-]*\d{4}[\s-]*\d{4}[\s-]*[\dX]{4}", text, re.I)),
        "has_funding": bool(re.search(
            r"(?im)(^\s*(?:funding|финансирование)\s*:|funding statement|funded by|"
            r"no (?:external )?funding|without funding|"
            r"grant\s*(?:no\.?|number|#)\s*[A-Za-z0-9-]+|"
            r"award\s*(?:no\.?|number|#)\s*[A-Za-z0-9-]+|грант\s*(?:№|#)|"
            r"при поддержке гранта|финансирование исследования)", text)),
        "has_conflict": bool(re.search(
            r"(?i)(conflicts? of interest|competing interests?|no competing interests|"
            r"конфликт интересов|отсутстви[еяи] конфликта интересов|"
            r"заявляю об отсутствии конфликта)", text)),
        "has_data_availability": bool(re.search(r"(?i)\b(data availability|availability of data|доступность данных)\b", text)),
        "has_ethics": bool(re.search(r"(?i)\b(ethics|ethical approval|этическ)", text)),
        "acknowledgements": acknowledgements,
        "figures": len(re.findall(r"(?i)\b(рис\.|рисунок|figure)\s*\d+", text)),
        "tables": len(re.findall(r"(?i)\b(табл\.|таблица|table)\s*\d+", text)),
        "format": (version.get("original_filename") or "").rsplit(".", 1)[-1].lower(),
        "mime_type": version.get("mime_type"), "page_count": version.get("page_count"),
        "license": next((value for value in ("CC BY-NC-ND", "CC BY-ND", "CC BY-NC-SA",
                                              "CC BY-SA", "CC BY-NC", "CC BY", "CC0")
                         if re.search(rf"(?i)(?<![A-Z-]){re.escape(value)}(?![A-Z-])", text)), None),
        "reference_styles": [style for style, pattern in (
            ("gost", r"ГОСТ|GOST"), ("apa", r"\bAPA\b"), ("vancouver", r"Vancouver"))
            if re.search(pattern, text, re.I)],
        "english_abstract": bool(re.search(r"[A-Za-z]{20,}", abstract)),
        "corresponding_author": bool(re.search(r"(?i)(corresponding author|корреспондирующий автор|\*e-?mail)", text)),
        "imrad": {name: bool(re.search(rf"(?im)^\s*(?:\d+\.?\s*)?{name}\b", text)) for name in
                  ("introduction", "methods", "results", "discussion")},
        "udc": bool(re.search(r"\bУДК\b|\bUDC\b", text, re.I)),
        "jel": bool(re.search(r"\bJEL\b", text)),
    }


def _validate_rules(raw_rules: Any) -> list[dict]:
    if not isinstance(raw_rules, list) or not raw_rules:
        raise ComplianceError("Нужен непустой список правил")
    result = []
    seen = set()
    allowed_keys = {"id", "type", "title", "severity", "params", "fix_hint", "source_quote"}
    for index, raw in enumerate(raw_rules, 1):
        if not isinstance(raw, dict):
            raise ComplianceError(f"Правило {index}: ожидается объект")
        if set(raw) - allowed_keys:
            raise ComplianceError(f"Правило {index}: неизвестные поля {sorted(set(raw) - allowed_keys)}")
        rule_id = str(raw.get("id") or "").strip()
        rule_type = str(raw.get("type") or "").strip()
        if not re.fullmatch(r"[a-z0-9_]{2,80}", rule_id) or rule_id in seen:
            raise ComplianceError(f"Правило {index}: некорректный или повторяющийся id")
        if rule_type not in RULE_TYPES:
            raise ComplianceError(f"Правило {rule_id}: неизвестный type {rule_type}")
        seen.add(rule_id)
        severity = raw.get("severity", RULE_TYPES[rule_type]["severity"])
        if not isinstance(severity, str) or severity not in {"blocker", "warning", "info", "manual"}:
            raise ComplianceError(f"Правило {rule_id}: некорректная severity")
        if severity == "manual" and rule_type != "plagiarism_adapter":
            raise ComplianceError(f"Правило {rule_id}: manual разрешён только для plagiarism_adapter")
        params = raw.get("params", {})
        if not isinstance(params, dict):
            raise ComplianceError(f"Правило {rule_id}: params должен быть объектом")
        defaults = RULE_TYPES[rule_type]["params"]
        unknown = set(params) - set(defaults)
        if unknown:
            raise ComplianceError(f"Правило {rule_id}: неизвестные params {sorted(unknown)}")
        merged = {**defaults, **params}
        for key in ("min", "max", "min_ratio", "max_ratio", "max_dois"):
            if key not in merged:
                continue
            value = merged[key]
            if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0 or abs(value) > 1_000_000_000:
                raise ComplianceError(f"Правило {rule_id}: {key} должно быть числом от 0 до 1000000000")
            if not math.isfinite(float(value)):
                raise ComplianceError(f"Правило {rule_id}: {key} должно быть конечным")
            if key in {"min", "max", "max_dois"} and rule_type != "apc_budget" and not isinstance(value, int):
                raise ComplianceError(f"Правило {rule_id}: {key} должно быть целым")
            if key.endswith("ratio") and value > 1:
                raise ComplianceError(f"Правило {rule_id}: {key} должно быть от 0 до 1")
            if key == "max_dois" and value > 20:
                raise ComplianceError(f"Правило {rule_id}: max_dois не может превышать 20")
        for key in ("languages", "formats", "licenses", "vak_codes", "systems", "styles"):
            if key not in merged:
                continue
            if (not isinstance(merged[key], list)
                    or (not merged[key] and not (key == "vak_codes" and rule_type == "specialty_match"))
                    or not all(isinstance(v, str) and v.strip() for v in merged[key])):
                raise ComplianceError(f"Правило {rule_id}: {key} должен быть списком строк")
            if key in {"languages", "formats", "systems", "styles"}:
                merged[key] = [v.strip().lower() for v in merged[key]]
            elif key == "vak_codes":
                merged[key] = [re.sub(r"\s+", "", v).upper() for v in merged[key]]
        if "currency" in merged and (not isinstance(merged["currency"], str)
                                     or not re.fullmatch(r"[A-Z]{3}", merged["currency"])):
            raise ComplianceError(f"Правило {rule_id}: currency должен быть кодом ISO из 3 букв")
        if "systems" in merged and set(merged["systems"]) - set(publication_journals.INDEXING_FIELDS):
            raise ComplianceError(f"Правило {rule_id}: неизвестная система индексации")
        source_quote = raw.get("source_quote")
        if not isinstance(source_quote, str) or not source_quote.strip():
            raise ComplianceError(f"Правило {rule_id}: нужна цитата/подтверждение источника")
        try:
            _dumps(merged)
        except (TypeError, ValueError):
            raise ComplianceError(f"Правило {rule_id}: params содержит не-JSON значение") from None
        result.append({
            "id": rule_id, "type": rule_type,
            "title": str(raw.get("title") or RULE_TYPES[rule_type]["title"]),
            "severity": severity, "params": merged,
            "fix_hint": str(raw.get("fix_hint") or RULE_TYPES[rule_type]["fix"]),
            "source_quote": source_quote.strip(),
        })
    return result


def create_requirement_set(actor: Actor, journal_id: str, data: dict) -> dict:
    _require_manage(actor)
    if query_one("SELECT 1 FROM publication_journals WHERE id=?", (journal_id,)) is None:
        raise ComplianceError("Журнал не найден", 404)
    claim = query_one(
        "SELECT c.*,s.title AS source_title FROM publication_claims c"
        " JOIN publication_sources s ON s.id=c.source_id"
        " WHERE c.entity_type='journal' AND c.entity_id=? AND c.status='active' AND c.id=?",
        (journal_id, data.get("source_claim_id")),
    )
    if claim is None:
        raise ComplianceError("Source claim не найден или не относится к журналу", 404)
    raw_rules = data.get("rules")
    rules_yaml = data.get("rules_yaml")
    if raw_rules is not None and rules_yaml:
        raise ComplianceError("Укажите либо rules JSON, либо rules_yaml")
    if raw_rules is None and rules_yaml:
        try:
            raw_rules = yaml.safe_load(rules_yaml)
            if isinstance(raw_rules, dict) and "rules" in raw_rules:
                raw_rules = raw_rules["rules"]
        except yaml.YAMLError:
            raise ComplianceError("Некорректный YAML правил") from None
    rules = _validate_rules(raw_rules)
    version = str(data.get("version") or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,50}", version):
        raise ComplianceError("Версия должна содержать только буквы, цифры, точку, дефис или подчёркивание")
    if query_one("SELECT 1 FROM publication_requirement_sets WHERE journal_id=? AND version=?",
                 (journal_id, version)):
        raise ComplianceError("Версия требований уже существует", 409)
    set_id = new_id(); now = now_iso()
    with transaction():
        execute(
            "INSERT INTO publication_requirement_sets"
            " (id,journal_id,version,title,status,source_claim_id,source_snapshot_id,source_url,"
            " license_note,rules_json,rules_yaml,created_by,created_at,updated_at)"
            " VALUES(?,?,?,?,'draft',?,?,?,?,?,?,?,?,?)",
            (set_id, journal_id, version, str(data.get("title") or f"Требования {version}"),
             claim["id"], claim["snapshot_id"], claim["url"], claim["license_note"],
             _dumps(rules), rules_yaml, actor.id, now, now),
        )
        audit.record(group_name="admin", object_type="publication_requirement_set", object_id=set_id,
                     action="Создан набор требований журнала", user_id=actor.id, user_login=actor.login,
                     new_value={"journal_id": journal_id, "version": version})
    return get_requirement_set(set_id)


def publish_requirement_set(actor: Actor, set_id: str) -> dict:
    _require_manage(actor)
    with transaction():
        row = query_one("SELECT * FROM publication_requirement_sets WHERE id=?", (set_id,))
        if row is None:
            raise ComplianceError("Набор требований не найден", 404)
        if row["status"] == "published":
            return get_requirement_set(set_id)
        if row["status"] == "archived":
            raise ComplianceError("Архивный набор нельзя опубликовать", 409)
        now = now_iso()
        execute("UPDATE publication_requirement_sets SET status='published',published_at=?,updated_at=?"
                " WHERE id=?", (now, now, set_id))
        audit.record(group_name="admin", object_type="publication_requirement_set", object_id=set_id,
                     action="Опубликован набор требований журнала", user_id=actor.id,
                     user_login=actor.login, new_value={"version": row["version"]})
    return get_requirement_set(set_id)


def get_requirement_set(set_id: str) -> dict:
    row = query_one(
        "SELECT r.*,s.title AS source_title,snap.retrieved_at AS source_retrieved_at"
        " FROM publication_requirement_sets r"
        " JOIN publication_claims c ON c.id=r.source_claim_id"
        " JOIN publication_sources s ON s.id=c.source_id"
        " JOIN publication_source_snapshots snap ON snap.id=r.source_snapshot_id"
        " WHERE r.id=?", (set_id,))
    if row is None:
        raise ComplianceError("Набор требований не найден", 404)
    item = dict(row); item["rules"] = _loads(item.get("rules_json"), [])
    return item


def list_requirement_sets(journal_id: str = "") -> list[dict]:
    base = ("SELECT r.*,s.title AS source_title,snap.retrieved_at AS source_retrieved_at"
            " FROM publication_requirement_sets r"
            " JOIN publication_claims c ON c.id=r.source_claim_id"
            " JOIN publication_sources s ON s.id=c.source_id"
            " JOIN publication_source_snapshots snap ON snap.id=r.source_snapshot_id")
    if journal_id:
        rows = query(base + " WHERE r.journal_id=? ORDER BY r.created_at DESC", (journal_id,))
    else:
        rows = query(base + " ORDER BY r.created_at DESC")
    items = []
    for row in rows:
        item = dict(row); item["rules"] = _loads(item.get("rules_json"), []); items.append(item)
    return items


def _pass(evidence: dict, fix: str = "") -> tuple[str, dict, str]:
    return "pass", evidence, fix


def _fail(evidence: dict, fix: str) -> tuple[str, dict, str]:
    return "fail", evidence, fix


def _manual(evidence: dict, fix: str) -> tuple[str, dict, str]:
    return "manual", evidence, fix


INDEXING_NEGATIVE = {"excluded", "removed", "discontinued", "ceased", "inactive", "not_indexed",
                     "not_included", "not_listed", "delisted", "rejected", "нет", "исключен",
                     "исключён", "прекращён", "прекращен"}
INDEXING_POSITIVE = {"included", "active", "covered", "listed", "present", "true", "yes", "да"}


def _indexing_value_state(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, dict):
        for key in ("vak_status", "scopus_status", "wos_status", "white_list_status"):
            if key not in value:
                continue
            state = _indexing_value_state(value[key])
            if state is not None:
                return state
        for key in ("wos_index", "doaj_listed", "rcsi"):
            if key in value:
                state = _indexing_value_state(value[key])
                if state is not None:
                    return state
        for key in ("vak_group", "specialty_codes", "white_list_level", "coverage_years"):
            if value.get(key):
                return True
        return None
    if isinstance(value, str):
        normalized = value.strip().casefold().replace("-", "_")
        if normalized in INDEXING_NEGATIVE:
            return False
        if normalized in INDEXING_POSITIVE:
            return True
    return None


def _evaluate(rule: dict, doc: dict, manuscript: dict, journal: dict, doi_results: dict) -> tuple[str, dict, str]:
    kind = rule["type"]; params = rule["params"]; fix = rule["fix_hint"]
    if kind == "word_count_min":
        return _pass({"actual": doc["word_count"], "required": params["min"]}, fix) if doc["word_count"] >= params["min"] else _fail({"actual": doc["word_count"], "required": params["min"]}, fix)
    if kind == "word_count_max":
        return _pass({"actual": doc["word_count"], "limit": params["max"]}, fix) if doc["word_count"] <= params["max"] else _fail({"actual": doc["word_count"], "limit": params["max"]}, fix)
    if kind == "abstract_min":
        return _pass({"actual": doc["abstract_word_count"], "required": params["min"]}, fix) if doc["abstract_word_count"] >= params["min"] else _fail({"actual": doc["abstract_word_count"], "required": params["min"]}, fix)
    if kind == "abstract_max":
        return _pass({"actual": doc["abstract_word_count"], "limit": params["max"]}, fix) if doc["abstract_word_count"] <= params["max"] else _fail({"actual": doc["abstract_word_count"], "limit": params["max"]}, fix)
    if kind in {"keywords_min", "keywords_max"}:
        count = len(doc["keywords"]); limit = params.get("min" if kind.endswith("min") else "max")
        ok = count >= limit if kind.endswith("min") else count <= limit
        return (_pass if ok else _fail)({"actual": count, "required": limit}, fix)
    if kind == "keywords_unique":
        unique = len(set(value.casefold() for value in doc["keywords"]))
        ok = unique == len(doc["keywords"])
        return (_pass if ok else _fail)({"actual": len(doc["keywords"]), "unique": unique}, fix)
    if kind == "language_allowed":
        ok = doc["language"] in params["languages"]
        return (_pass if ok else _fail)({"detected": doc["language"], "allowed": params["languages"]}, fix)
    if kind == "title_required":
        return (_pass if doc["title"] else _fail)({"title": doc["title"]}, fix)
    if kind == "references_min":
        return _pass({"actual": doc["references_count"], "required": params["min"]}, fix) if doc["references_count"] >= params["min"] else _fail({"actual": doc["references_count"], "required": params["min"]}, fix)
    if kind in {"references_recent_ratio", "references_doi_ratio"}:
        key = "recent_references_ratio" if kind == "references_recent_ratio" else "doi_ratio"
        value = doc[key]
        if value is None:
            return _manual({"reason": "Ссылки не распознаны"}, fix)
        ok = value >= params["min_ratio"]
        return (_pass if ok else _fail)({"actual": value, "required": params["min_ratio"]}, fix)
    if kind == "self_citation_max":
        surnames = [author["full_name"].split()[0].casefold() for author in manuscript["authors"] if author["full_name"]]
        hits = sum(1 for line in doc["references"] if any(surname and surname in line.casefold() for surname in surnames))
        ratio = hits / len(doc["references"]) if doc["references"] else 0
        return (_pass if ratio <= params["max_ratio"] else _fail)({"self_citations": hits, "total": len(doc["references"]), "ratio": ratio}, fix)
    if kind == "doi_valid":
        references_dois = doc["references_dois"]
        if not references_dois:
            return _pass({"dois": [], "reason": "DOI в ссылках не найдены"}, fix)
        observed = [doi for doi in references_dois if doi in doi_results]
        invalid = [doi for doi in observed if doi_results.get(doi, {}).get("valid") is False]
        manual = [doi for doi in observed if doi_results.get(doi, {}).get("status") == "manual"]
        unchecked = [doi for doi in references_dois if doi not in doi_results]
        if invalid:
            return _fail({"invalid": invalid, "manual": manual, "unchecked": unchecked,
                          "checked": observed}, fix)
        if manual or unchecked:
            return _manual({"manual": manual, "unchecked": unchecked, "checked": observed}, fix)
        return _pass({"valid": observed}, fix)
    if kind == "orcid_required":
        pattern = r"\d{4}[\s-]*\d{4}[\s-]*\d{4}[\s-]*[\dX]{4}"
        missing = [author.get("full_name") or author.get("person_id") or "автор"
                   for author in manuscript["authors"]
                   if not re.fullmatch(pattern, str(author.get("orcid") or "").strip(), re.I)]
        return (_fail if missing else _pass)({"missing_authors": missing,
                                              "required": "ORCID каждого автора"}, fix)
    statement_map = {
        "funding_required": ("has_funding", "funding"),
        "conflict_required": ("has_conflict", "conflict of interest"),
        "data_availability_required": ("has_data_availability", "data availability"),
        "ethics_required": ("has_ethics", "ethics"),
    }
    if kind in statement_map:
        key, label = statement_map[kind]
        return (_pass if doc[key] else _fail)({key: doc[key], "expected": label}, fix)
    if kind in {"acknowledgements_clean", "double_blind_clean"}:
        target = doc["acknowledgements"] if kind == "acknowledgements_clean" else doc["identity_text"]
        findings, _ = publication_lifecycle._identity_findings(manuscript, target)
        blockers = [item for item in findings if item["severity"] == "blocker"]
        return (_fail if blockers else _pass)({"findings": blockers[:20]}, fix)
    if kind in {"figures_max", "tables_max"}:
        key = "figures" if kind == "figures_max" else "tables"
        return (_pass if doc[key] <= params["max"] else _fail)({"actual": doc[key], "limit": params["max"]}, fix)
    if kind == "file_format_allowed":
        ok = doc["format"] in params["formats"]
        return (_pass if ok else _fail)({"format": doc["format"], "allowed": params["formats"]}, fix)
    if kind == "license_allowed":
        if not doc["license"]:
            return _manual({"reason": "Лицензия не распознана"}, fix)
        normalize = lambda value: re.sub(r"[^a-z0-9]", "", str(value).lower())
        ok = normalize(doc["license"]) in {normalize(value) for value in params["licenses"]}
        return (_pass if ok else _fail)({"license": doc["license"], "allowed": params["licenses"]}, fix)
    if kind == "apc_budget":
        options = journal.get("apc", {}).get("options", [])
        selected = next((item for item in options if (item.get("currency") or "").upper() == params["currency"].upper()), None)
        if selected is None:
            return _manual({"reason": "Нет APC в выбранной валюте"}, fix)
        return (_pass if selected["value"] <= params["max"] else _fail)({"apc": selected, "budget": params["max"], "currency": params["currency"]}, fix)
    if kind == "specialty_match":
        resolution = journal.get("fields", {}).get("specialty_codes")
        codes = set(resolution.get("value") or []) if resolution else set()
        required = set(params["vak_codes"])
        if not codes or not required:
            return _manual({"journal_codes": sorted(codes), "required": sorted(required)}, fix)
        ok = bool(codes & required)
        return (_pass if ok else _fail)({"journal_codes": sorted(codes), "required": sorted(required)}, fix)
    if kind == "indexing_required":
        matrix = {item["key"]: item for item in journal.get("indexing", [])}
        states = {system: _indexing_value_state(matrix.get(system, {}).get("value"))
                  for system in params["systems"]}
        negative = [system for system, state in states.items() if state is False]
        uncertain = [system for system in params["systems"]
                     if states[system] is not False and (
                         states[system] is not True
                         or matrix.get(system, {}).get("status") in {"stale", "conflict"})]
        if negative:
            return _fail({"systems": params["systems"], "negative": negative,
                          "uncertain": uncertain, "states": states}, fix)
        if uncertain:
            return _manual({"systems": params["systems"], "uncertain": uncertain,
                            "states": states}, fix)
        return _pass({"systems": params["systems"], "states": states}, fix)
    if kind == "reference_style":
        ok = any(style in params["styles"] for style in doc["reference_styles"])
        return (_pass if ok else _fail)({"detected": doc["reference_styles"], "allowed": params["styles"]}, fix)
    if kind == "english_abstract":
        return (_pass if doc["english_abstract"] else _fail)({"english_abstract": doc["english_abstract"]}, fix)
    if kind == "corresponding_author":
        return (_pass if doc["corresponding_author"] else _fail)({"corresponding_author": doc["corresponding_author"]}, fix)
    if kind == "plagiarism_adapter":
        return _manual({"provider": "Антиплагиат.ВУЗ", "status": "not_configured",
                        "reason": "Адаптер не подключён; процент сходства не выдумывается"}, fix)
    if kind == "structure_imrad":
        missing = [name for name, present in doc["imrad"].items() if not present]
        return (_fail if missing else _pass)({"sections": doc["imrad"], "missing": missing}, fix)
    if kind == "udc_required":
        return (_pass if doc["udc"] else _fail)({"udc": doc["udc"]}, fix)
    if kind == "jel_required":
        return (_pass if doc["jel"] else _fail)({"jel": doc["jel"]}, fix)
    if kind == "page_count_max":
        if doc["page_count"] is None:
            return _manual({"reason": "Число страниц не извлечено"}, fix)
        return (_pass if doc["page_count"] <= params["max"] else _fail)(
            {"actual": doc["page_count"], "limit": params["max"]}, fix)
    if kind == "author_count_max":
        count = len(manuscript["authors"])
        return (_pass if count <= params["max"] else _fail)({"actual": count, "limit": params["max"]}, fix)
    return _manual({"reason": "Обработчик правила отсутствует"}, fix)


def _validate_dois(actor: Actor, manuscript_id: str, dois: list[str], limit: int = 20) -> dict:
    source = query_one("SELECT * FROM publication_sources WHERE id='crossref' AND enabled=1")
    if source is None:
        return {doi: {"status": "manual", "valid": None, "error": "Источник Crossref не настроен"}
                for doi in dois}
    results = {}
    with publication_sources.SourceHttpClient(dict(source)) as client:
        for doi in dois[:max(0, min(int(limit), 20))]:
            entity_id = f"doi:{doi.lower()}"
            cached = query_one(
                "SELECT * FROM publication_claims WHERE source_id='crossref'"
                " AND entity_type='publication' AND entity_id=? AND field='doi_validation'"
                " AND status='active' ORDER BY retrieved_at DESC LIMIT 1", (entity_id,))
            cached_value = _loads(cached["value_json"], {}) if cached else {}
            cached_time = publication_sources.parse_time(cached["retrieved_at"]) if cached else None
            cache_shape_ok = (
                isinstance(cached_value, dict) and isinstance(cached_value.get("valid"), bool)
                and cached_value.get("http_status") in {200, 404}
                and isinstance(cached_value.get("checked_at"), str)
                and (not cached_value["valid"] or (isinstance(cached_value.get("title"), str)
                                                   and cached_value["title"]
                                                   and str(cached_value.get("doi", "")).lower() == doi.lower()))
            )
            if (cached_time and cache_shape_ok
                    and (datetime.now(timezone.utc) - cached_time).total_seconds() < 30 * 86400):
                results[doi] = {**cached_value, "status": "checked",
                                "claim_id": cached["id"], "snapshot_id": cached["snapshot_id"]}
                continue
            url = f"{str(source['base_url']).rstrip('/')}/works/{publication_sources.quote(doi, safe='')}"
            params = ({"mailto": publication_sources.env("CROSSREF_MAILTO")}
                      if publication_sources.env("CROSSREF_MAILTO") else None)
            try:
                # Валидатор кэшируется отдельно; условный 304 здесь не означает
                # ни valid, ни invalid и не должен создавать ложный blocker.
                response = client.request("GET", url, params=params,
                                          allow_status={304, 404}, conditional=False)
                if response.status_code == 304:
                    results[doi] = {"status": "manual", "valid": None,
                                    "error": "Crossref вернул 304 без отдельного кэша"}
                    continue
                status = "checked"
                if response.status_code == 404:
                    valid = False
                    data = {"status": 404}
                    value = {"valid": False, "http_status": 404, "checked_at": now_iso()}
                elif response.status_code == 200:
                    try:
                        data = response.json()
                        message = data.get("message") if isinstance(data, dict) else None
                        raw_title = message.get("title") if isinstance(message, dict) else None
                        title = (raw_title[0] if isinstance(raw_title, list) and raw_title
                                 else raw_title if isinstance(raw_title, str) else None)
                        response_doi = message.get("DOI") if isinstance(message, dict) else None
                        if (not isinstance(message, dict) or not isinstance(title, str) or not title.strip()
                                or str(response_doi or "").lower() != doi.lower()):
                            raise ValueError("schema")
                        valid = True
                        value = {"valid": True, "http_status": 200, "title": title,
                                 "doi": str(response_doi).lower(), "checked_at": now_iso()}
                    except (ValueError, AttributeError, TypeError):
                        valid = None; status = "manual"
                        data = {"error": "Некорректный JSON/схема ответа Crossref"}
                        value = {"valid": None, "http_status": 200,
                                 "error": data["error"], "checked_at": now_iso()}
                else:
                    valid = None; status = "manual"
                    data = {"status": response.status_code}
                    value = {"valid": None, "http_status": response.status_code,
                             "error": "Неожиданный статус Crossref", "checked_at": now_iso()}
            except publication_sources.SourceError as exc:
                status = "manual"; valid = None
                value = {"valid": None, "error": str(exc), "checked_at": now_iso()}
                response = None; data = {"error": str(exc)}
            if response is not None:
                body = response.text
                with transaction():
                    snapshot, _created, _diff = publication_sources.upsert_snapshot(
                        source_id="crossref", request_url=url, body=body,
                        content_hash=hashlib.sha256(body.encode()).hexdigest(),
                        content_type=response.headers.get("Content-Type"),
                        status_code=response.status_code, method="api",
                        license_note=source["license_note"], parsed=data,
                        force_observation=True)
                    publication_sources.store_claims(
                        snapshot, [publication_sources.ClaimDraft(
                            "publication", entity_id, "doi_validation", value, url)],
                        actor_id=actor.id, actor_login=actor.login)
                    claim = query_one(
                        "SELECT id FROM publication_claims WHERE source_id='crossref'"
                        " AND entity_type='publication' AND entity_id=?"
                        " AND field='doi_validation' AND snapshot_id=?",
                        (entity_id, snapshot["id"]))
                value.update({"claim_id": claim["id"] if claim else None,
                              "snapshot_id": snapshot["id"], "url": url})
            results[doi] = {**value, "status": status}
    return results


def run_compliance(actor: Actor, manuscript_id: str, version_id: str, set_id: str) -> dict:
    manuscript = publication_lifecycle.get_manuscript(actor, manuscript_id)
    publication_lifecycle._require_edit(actor, manuscript)
    version = publication_lifecycle._version(version_id)
    if version["manuscript_id"] != manuscript_id:
        raise ComplianceError("Версия относится к другой рукописи", 400)
    requirement_set = get_requirement_set(set_id)
    if requirement_set["status"] != "published":
        raise ComplianceError("Можно проверять только опубликованный набор требований", 409)
    if requirement_set["journal_id"] != manuscript.get("journal_id"):
        raise ComplianceError("Набор требований относится к другому журналу", 400)
    journal = publication_journals.get_journal(requirement_set["journal_id"])
    doc = parse_document(version)
    rules = requirement_set["rules"]
    doi_rules = [rule for rule in rules if rule["type"] == "doi_valid"]
    doi_results = _validate_dois(
        actor, manuscript_id, doc["references_dois"],
        max((int(rule["params"].get("max_dois", 20)) for rule in doi_rules), default=20),
    ) if doi_rules else {}
    checks = []
    for rule in rules:
        result, evidence, fix = _evaluate(rule, doc, manuscript, journal, doi_results)
        if rule["type"] == "doi_valid":
            evidence["dois"] = doi_results
        checks.append({"rule": rule, "result": result, "evidence": evidence, "fix_hint": fix})
    blocker_count = sum(1 for check in checks if check["rule"]["severity"] == "blocker" and check["result"] == "fail")
    warning_count = sum(1 for check in checks if check["rule"]["severity"] == "warning" and check["result"] == "fail")
    info_count = sum(1 for check in checks if check["rule"]["severity"] == "info" and check["result"] == "fail")
    manual = any(check["result"] == "manual" for check in checks)
    passed = blocker_count == 0
    status = "failed" if not passed else "manual_review" if manual else "passed"
    report_id = new_id(); now = now_iso()
    with transaction():
        execute(
            "INSERT INTO publication_compliance_reports"
            " (id,manuscript_id,version_id,requirement_set_id,status,passed,blocker_count,"
            " warning_count,info_count,summary_json,created_by,created_at)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (report_id, manuscript_id, version_id, set_id, status, int(passed), blocker_count,
             warning_count, info_count, _dumps({"word_count": doc["word_count"],
                                                "references_count": doc["references_count"],
                                                "language": doc["language"]}), actor.id, now),
        )
        for check in checks:
            rule = check["rule"]
            execute(
                "INSERT INTO publication_compliance_checks"
                " (id,report_id,rule_id,rule_json,title,severity,result,evidence_json,fix_hint,"
                " requirement_set_id,requirement_version,source_claim_id,source_snapshot_id,"
                " source_url,source_title,rule_source_quote,created_at)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (new_id(), report_id, rule["id"], _dumps(rule), rule["title"], rule["severity"],
                 check["result"],
                 _dumps(check["evidence"]), check["fix_hint"], set_id, requirement_set["version"],
                 requirement_set["source_claim_id"], requirement_set["source_snapshot_id"],
                 requirement_set["source_url"], requirement_set.get("source_title"),
                 rule["source_quote"], now),
            )
        publication_lifecycle._event(manuscript_id, "compliance_checked", actor,
                                     metadata={"report_id": report_id, "requirement_set_id": set_id,
                                               "status": status, "blockers": blocker_count})
    return get_compliance_report(report_id)


def get_compliance_report(report_id: str) -> dict:
    row = query_one("SELECT * FROM publication_compliance_reports WHERE id=?", (report_id,))
    if row is None:
        raise ComplianceError("Отчёт не найден", 404)
    report = dict(row); report["passed"] = bool(report["passed"]); report["summary"] = _loads(report.get("summary_json"), {})
    report["checks"] = []
    for check in query("SELECT * FROM publication_compliance_checks WHERE report_id=? ORDER BY rowid",
                       (report_id,)):
        item = dict(check); item["evidence"] = _loads(item.get("evidence_json"), {})
        item["rule"] = _loads(item.get("rule_json"), {}); report["checks"].append(item)
    return report


def list_compliance_reports(manuscript_id: str) -> list[dict]:
    rows = query("SELECT * FROM publication_compliance_reports WHERE manuscript_id=?"
                 " ORDER BY created_at DESC", (manuscript_id,))
    items = []
    for row in rows:
        item = dict(row); item["passed"] = bool(item["passed"]); item["summary"] = _loads(item.get("summary_json"), {}); items.append(item)
    return items


def rule_catalog() -> dict:
    return {"items": [{"type": key, **value} for key, value in RULE_TYPES.items()],
            "total": len(RULE_TYPES)}
