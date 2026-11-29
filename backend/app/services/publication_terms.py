# -*- coding: utf-8 -*-
"""M6: локальный ru/en словарь для поиска по каталогу журналов.

Словарь версионирован и не обращается к внешним сервисам или LLM.
Неизвестные термины остаются как есть; перевод не выдумывается.
"""
from __future__ import annotations

import re

DICTIONARY_VERSION = "m6-1"
DICTIONARY_SOURCE = "local-controlled-vocabulary"
PAIRS = {
    ("экономика", "economics"),
    ("экономический", "economic"),
    ("право", "law"),
    ("правовой", "legal"),
    ("управление", "management"),
    ("менеджмент", "management"),
    ("наука", "science"),
    ("научный", "scientific"),
    ("публикация", "publication"),
    ("издание", "publication"),
    ("журнал", "journal"),
    ("периодическое издание", "journal"),
    ("исследования", "research"),
    ("исследование", "research"),
    ("инновации", "innovation"),
    ("технологии", "technology"),
    ("технология", "technology"),
    ("образование", "education"),
    ("педагогика", "education"),
    ("медицина", "medicine"),
    ("история", "history"),
    ("психология", "psychology"),
    ("социология", "sociology"),
    ("финансы", "finance"),
    ("бухгалтерия", "accounting"),
    ("математика", "mathematics"),
    ("информатика", "computer science"),
}

_INDEX: dict[str, set[str]] = {}
for _ru, _en in PAIRS:
    for _left, _right in ((_ru, _en), (_en, _ru)):
        for _part in _left.split():
            _INDEX.setdefault(_part.casefold(), set()).add(_right)
            _INDEX.setdefault(_right.casefold(), set()).add(_part)


def tokenize(value: str) -> list[str]:
    tokens = re.findall(r"[^\W_]+", value or "", flags=re.UNICODE)
    return tokens[:20]


def expand(query: str) -> dict:
    tokens = tokenize(query)
    groups = []
    for token in tokens:
        variants = [token.casefold()]
        for alias in sorted(_INDEX.get(token.casefold(), set())):
            for part in alias.split():
                if part not in variants:
                    variants.append(part)
        groups.append({"token": token, "variants": variants[:8],
                       "translated": len(variants) > 1})
    return {"query": query, "tokens": tokens, "groups": groups,
            "dictionary_version": DICTIONARY_VERSION,
            "source": DICTIONARY_SOURCE,
            "note": "Локальный словарь; неизвестные термины не переводятся."}


def fts_query(query: str) -> str:
    groups = expand(query)["groups"]
    parts = []
    for group in groups:
        variants = group["variants"][:8]
        parts.append("(" + " OR ".join(f'"{token}"*' for token in variants) + ")")
    return " AND ".join(parts)
