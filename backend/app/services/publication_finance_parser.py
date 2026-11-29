# -*- coding: utf-8 -*-
"""M7: разбор CSV/JSON с финансовыми условиями журналов.

Парсер только нормализует и валидирует данные. Запись claims выполняется
отдельно после проверки человеком; непроверенный файл не меняет каталог.
"""
from __future__ import annotations

import csv
import io
import json
import math
import re
from datetime import date
from typing import Any

from ..services import publication_journals

MAX_BYTES = 5 * 1024 * 1024
FIELDS = {"waiver", "transformative_agreement"}


class FinanceParseError(ValueError):
    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.status_code = status_code


def _text(value: Any) -> str:
    return str(value or "").strip()


def _number(value: Any) -> float | None:
    if value in (None, ""):
        return None
    try:
        number = float(str(value).replace(",", "."))
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) and 0 <= number <= 100 else None


def _issn(value: Any) -> str:
    raw = re.sub(r"[^0-9Xx]", "", _text(value)).upper()
    if not publication_journals._valid_issn(raw):
        raise FinanceParseError("Некорректный ISSN", 422)
    return raw


def _row(raw: dict, row_number: int) -> dict:
    field = _text(raw.get("field")).lower()
    if field not in FIELDS:
        raise FinanceParseError("field должен быть waiver или transformative_agreement", 422)
    issn = _issn(raw.get("issn"))
    value: Any
    if field == "waiver":
        full = _text(raw.get("full")).lower() in {"1", "true", "yes", "да"}
        percent = _number(raw.get("percent"))
        if full:
            value = {"type": "full"}
        elif percent is not None:
            value = {"type": "percent", "percent": percent}
        else:
            raise FinanceParseError("waiver требует full=true или percent 0..100", 422)
    else:
        percent = _number(raw.get("discount_percent", raw.get("percent")))
        if percent is None:
            raise FinanceParseError("agreement требует discount_percent 0..100", 422)
        value = {"discount_percent": percent}
        for key in ("agreement_id", "funder", "valid_until"):
            if _text(raw.get(key)):
                value[key] = _text(raw.get(key))
        if "valid_until" in value:
            try:
                date.fromisoformat(value["valid_until"])
            except ValueError:
                raise FinanceParseError("valid_until должен быть YYYY-MM-DD", 422) from None
    return {"row": row_number, "entity_type": "journal", "entity_id": f"issn:{issn}",
            "field": field, "value": value, "status": "accepted"}


def _decode(raw: bytes) -> str:
    if len(raw) > MAX_BYTES:
        raise FinanceParseError("Файл больше 5 МБ", 413)
    for encoding in ("utf-8-sig", "utf-8", "cp1251"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise FinanceParseError("Не удалось определить кодировку", 422)


def parse(filename: str, raw: bytes) -> dict:
    text = _decode(raw)
    suffix = (filename.rsplit(".", 1)[-1] if "." in filename else "").lower()
    try:
        if suffix == "json":
            data = json.loads(text)
            if isinstance(data, dict) and isinstance(data.get("items"), list):
                data = data["items"]
            if not isinstance(data, list):
                raise FinanceParseError("JSON должен быть массивом или {items: [...]}", 422)
            source_rows = [(index + 1, item) for index, item in enumerate(data)]
        elif suffix in {"csv", "txt"}:
            reader = csv.DictReader(io.StringIO(text))
            source_rows = list(enumerate(reader, 2))
        else:
            raise FinanceParseError("Поддерживаются CSV и JSON", 415)
    except (ValueError, csv.Error) as exc:
        raise FinanceParseError(f"Файл не разобран: {exc}", 422) from None

    items, errors = [], []
    for row_number, raw_row in source_rows:
        if not isinstance(raw_row, dict):
            errors.append({"row": row_number, "reason": "Ожидается объект"})
            continue
        try:
            items.append(_row(raw_row, row_number))
        except FinanceParseError as exc:
            errors.append({"row": row_number, "reason": str(exc)})
    return {"items": items, "accepted_count": len(items), "rejected_count": len(errors),
            "errors": errors[:100], "total": len(source_rows),
            "note": "Preview only: данные не записаны; после проверки создайте claims со source/snapshot."}
