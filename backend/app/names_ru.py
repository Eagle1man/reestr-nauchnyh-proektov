# -*- coding: utf-8 -*-
"""Русские имена персон: транслитерация и нормализация.

Зачем модуль. Импорт eLIBRARY/SIO хранит ФИО ровно так, как оно записано
в источнике. У части авторов источник отдаёт латиницу: «Orlov A. S.»,
«Piskova Anastasia Sergeevna», а вместе с ней и англоязычное место работы
(«PEI HE SU (IMBL)»). В интерфейсе такие люди выглядят как иностранцы,
хотя это преподаватели университета.

Правило отдела: ФИО человека — это данные, а не оформление. Поэтому
переименование делается не «на лету» в UI, а миграцией данных
(``scripts/persons_ru_names.py``), с журналом и откатом. Этот модуль даёт
только детерминированные функции, которые использует миграция:

* ``transliterate_name`` — запасной вариант, когда первоисточника нет;
* ``normalize_work_place`` — «PEI HE SU (IMBL)» → «Южный университет (ИУБиП)»;
* ``is_latin_only`` / ``is_cyrillic`` — отбор записей.

Основной источник русских имён — не транслитерация, а сам первоисточник:
варианты написания в уже загруженных публикациях и справочник
``backend/data/persons_ru_names.csv`` (сверен вручную).
"""
from __future__ import annotations

import csv
import re
from pathlib import Path

UNIVERSITY = "Южный университет (ИУБиП)"
DEFAULT_MAP_PATH = Path(__file__).resolve().parent.parent / "reference" / "persons_ru_names.csv"

_MAP_CACHE: dict[str, dict] | None = None

_CYRILLIC = re.compile(r"[А-Яа-яЁё]")
_LATIN = re.compile(r"[A-Za-z]")

# Транслитерация в обратную сторону: латиница → кириллица. Пары идут от
# длинных к коротким, иначе «shch» распадётся на «s»+«h»+«ch».
_PAIRS = (
    ("shch", "щ"), ("sch", "щ"), ("tch", "ч"), ("zh", "ж"), ("kh", "х"),
    ("ts", "ц"), ("ch", "ч"), ("sh", "ш"), ("ph", "ф"), ("th", "т"),
    ("yu", "ю"), ("ju", "ю"), ("ya", "я"), ("ja", "я"), ("yo", "ё"),
    ("jo", "ё"), ("ye", "е"), ("je", "е"), ("qu", "кв"), ("ks", "кс"),
    ("a", "а"), ("b", "б"), ("c", "к"), ("d", "д"), ("e", "е"), ("f", "ф"),
    ("g", "г"), ("h", "х"), ("i", "и"), ("j", "дж"), ("k", "к"), ("l", "л"),
    ("m", "м"), ("n", "н"), ("o", "о"), ("p", "п"), ("q", "к"), ("r", "р"),
    ("s", "с"), ("t", "т"), ("u", "у"), ("v", "в"), ("w", "в"), ("x", "кс"),
    ("y", "ы"), ("z", "з"),
)

_INITIALS = {
    "A": "А", "B": "Б", "C": "К", "D": "Д", "E": "Е", "F": "Ф", "G": "Г",
    "H": "Х", "I": "И", "J": "Ю", "K": "К", "L": "Л", "M": "М", "N": "Н",
    "O": "О", "P": "П", "Q": "К", "R": "Р", "S": "С", "T": "Т", "U": "У",
    "V": "В", "W": "В", "X": "Кс", "Y": "Ю", "Z": "З",
}

# Окончания фамилий и имён: таблица посимвольной транслитерации их портит.
_SUFFIXES = (
    ("aya", "ая"), ("iya", "ия"), ("ia", "ия"), ("iy", "ий"),
    ("yy", "ый"), ("oy", "ой"), ("ay", "ай"), ("ey", "ей"), ("uy", "уй"),
)


def is_latin_only(name: str | None) -> bool:
    """ФИО целиком латиницей — такие записи и переименовываем."""
    value = (name or "").strip()
    return bool(value) and bool(_LATIN.search(value)) and not _CYRILLIC.search(value)


def has_latin(name: str | None) -> bool:
    """В ФИО есть латинские буквы (в том числе вперемешку с кириллицей).

    Смешанная раскладка — частая ошибка ручного ввода: «Cемерентьева М.А.»,
    «Попова Ю.C.». Такие записи тоже нужно приводить к кириллице.
    """
    return bool(_LATIN.search(name or ""))


def is_cyrillic(name: str | None) -> bool:
    return bool(_CYRILLIC.search(name or ""))


def name_key(full_name: str) -> tuple[str, str]:
    """(фамилия, инициалы) — «Орлов А.С.» → («орлов», «АС»).

    Сравнивать ФИО целиком нельзя: один профиль хранит «Дынник Д. И.»,
    другой — «Дынник Дмитрий Игоревич». Фамилия + инициалы устойчивы.
    """
    parts = [part for part in (full_name or "").replace(".", ". ").split() if part]
    if not parts:
        return "", ""
    initials = "".join(part[0] for part in parts[1:] if part[0].isalpha())
    return parts[0].lower(), initials.upper()


def transliterate_word(word: str) -> str:
    """Латинское слово → кириллица. Регистр сохраняется по первой букве."""
    source = (
        (word or "").strip().lower()
        .replace("ü", "u").replace("ö", "o").replace("ı", "y")
        .replace("ş", "sh").replace("ğ", "g").replace("ç", "ch")
        .replace("'", "").replace("’", "")
    )
    if not source:
        return ""
    # Окончания обрабатываются до посимвольной таблицы: иначе «-skaya»
    # превращается в «-скайа», а «Anastasia» — в «Анастасиа».
    for latin_suffix, cyrillic_suffix in _SUFFIXES:
        if len(source) > len(latin_suffix) and source.endswith(latin_suffix):
            return transliterate_word(source[: -len(latin_suffix)]) + cyrillic_suffix
    result: list[str] = []

    index = 0
    while index < len(source):
        for latin, cyrillic in _PAIRS:
            if source.startswith(latin, index):
                result.append(cyrillic)
                index += len(latin)
                break
        else:
            result.append(source[index])
            index += 1
    text = "".join(result)
    return text[:1].upper() + text[1:] if text else ""


def transliterate_name(name: str) -> str:
    """«Orlov A. S.» → «Орлов А.С.», «Piskova Anastasia Sergeevna» → «Пискова Анастасия Сергеевна».

    Функция запасная: если ФИО есть в справочнике или в публикациях,
    используется первоисточник, а не догадка.
    """
    parts = [part for part in re.split(r"[\s.]+", (name or "").strip()) if part]
    if not parts:
        return ""
    surname = transliterate_word(parts[0])
    tail: list[str] = []
    for part in parts[1:]:
        if len(part) <= 2 and part.isalpha():
            tail.append(_INITIALS.get(part[0].upper(), part[0].upper()) + ".")
        else:
            tail.append(transliterate_word(part))
    if not tail:
        return surname
    if all(item.endswith(".") and len(item) == 2 for item in tail):
        return f"{surname} {''.join(tail)}"
    return f"{surname} {' '.join(tail)}"


def initials_from_latin(name: str) -> str:
    """«Orlov A. S.» → «А.С.» (только инициалы, без фамилии)."""
    return transliterate_name(name).split(" ", 1)[1] if " " in transliterate_name(name) else ""


_UNIVERSITY_MARKERS = (
    "imbl", "iubip", "iubip", "юуб", "иубип", "иубип", "southern university",
    "sothern university", "southern univercity", "чоу во", "южный университет",
    "южный университет", "pe i he", "pei he", "chou vo", "юу",
)


def normalize_work_place(value: str | None) -> str | None:
    """Англоязычные названия вуза → «Южный университет (ИУБиП)».

    Возвращает ``None``, если место работы к университету не относится:
    чужой вуз переписывать нельзя, это уже искажение данных.
    """
    text = (value or "").strip()
    if not text:
        return None
    lowered = text.lower()
    if not any(marker in lowered for marker in _UNIVERSITY_MARKERS):
        return None
    return UNIVERSITY


def load_name_map(path: Path | str | None = None) -> dict[str, dict]:
    """Справочник «латиница → русское ФИО» из ``backend/data/persons_ru_names.csv``.

    Справочник — единственный источник русских написаний. Транслитерация
    остаётся запасным вариантом только для тех, кого в нём ещё нет.
    """
    source = Path(path) if path else DEFAULT_MAP_PATH
    with source.open(encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle, delimiter=";"))
    mapping: dict[str, dict] = {}
    for row in rows:
        latin = (row.get("latin_name") or "").strip()
        russian = (row.get("ru_name") or "").strip()
        if not latin or not russian:
            raise ValueError(f"пустая строка справочника: {row}")
        mapping[latin] = {
            "ru_name": russian,
            "confidence": (row.get("confidence") or "high").strip(),
            "source": (row.get("source") or "manual").strip(),
            "note": (row.get("note") or "").strip(),
        }
    return mapping


def localize_name(name: str | None) -> str | None:
    """Русское ФИО из справочника или ``None``, если человека там нет."""
    global _MAP_CACHE
    if _MAP_CACHE is None:
        _MAP_CACHE = load_name_map()
    item = _MAP_CACHE.get((name or "").strip())
    return item["ru_name"] if item else None
