# -*- coding: utf-8 -*-
"""Выгрузить обращения пользователей для разбора.

ЗАЧЕМ. Отчёты «Сообщить разработчику» лежат в feedback_reports. Чтобы
поправить то, что не работает, их нужно забрать с ВМ одним файлом, а не
листать в интерфейсе. Скрипт печатает JSON или читаемый Markdown.

ЗАПУСК:
    python backend/scripts/feedback_export.py --format md > feedback.md
    python backend/scripts/feedback_export.py --format json --out feedback.json
    python backend/scripts/feedback_export.py --status new
"""
from __future__ import annotations

import argparse
import io
import json
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from app.db import query  # noqa: E402


def _loads(value, default):
    if not value:
        return default
    try:
        parsed = json.loads(value)
    except (TypeError, ValueError):
        return default
    return parsed if isinstance(parsed, type(default)) else default


def rows(status: str | None) -> list[dict]:
    where = "WHERE status = ?" if status else ""
    params = (status,) if status else ()
    result = []
    for row in query(
        f"SELECT * FROM feedback_reports {where} ORDER BY created_at",
        params,
    ):
        item = dict(row)
        item["roles"] = _loads(item.get("roles"), [])
        item["client_errors"] = _loads(item.get("client_errors"), [])
        result.append(item)
    return result


def as_markdown(items: list[dict]) -> str:
    lines = ["# Обращения пользователей", ""]
    if not items:
        lines.append("Обращений нет.")
        return "\n".join(lines)
    counts: dict[str, int] = {}
    for item in items:
        counts[item["status"]] = counts.get(item["status"], 0) + 1
    lines.append("Всего: {} ({})".format(
        len(items), ", ".join(f"{k}: {v}" for k, v in sorted(counts.items()))))
    lines.append("")
    for index, item in enumerate(items, start=1):
        lines.append("## {}. {} — {}".format(
            index, item["created_at"], item["kind"]))
        lines.append("")
        lines.append("- Логин: {}".format(item.get("login") or "—"))
        if item.get("roles"):
            lines.append("- Роли: {}".format(", ".join(item["roles"])))
        if item.get("page_url"):
            lines.append("- Страница: {}".format(item["page_url"]))
        lines.append("- Статус: {}".format(item["status"]))
        if item.get("resolution"):
            lines.append("- Решение: {}".format(item["resolution"]))
        lines.append("")
        lines.append("**Что сообщил пользователь**")
        lines.append("")
        lines.append(item["note"])
        lines.append("")
        if item.get("client_errors"):
            lines.append("**Ошибки браузера**")
            lines.append("")
            lines.append("```json")
            lines.append(json.dumps(item["client_errors"], ensure_ascii=False, indent=1))
            lines.append("```")
            lines.append("")
        if item.get("server_errors"):
            lines.append("**Ошибки сервера**")
            lines.append("")
            lines.append("```")
            lines.append(item["server_errors"])
            lines.append("```")
            lines.append("")
        lines.append("**Собранный отчёт**")
        lines.append("")
        lines.append("```")
        lines.append(item.get("report_text") or "")
        lines.append("```")
        lines.append("")
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="Выгрузка обращений пользователей")
    parser.add_argument("--format", choices=("json", "md"), default="json")
    parser.add_argument("--status", default=None)
    parser.add_argument("--out", default=None)
    args = parser.parse_args()

    items = rows(args.status)
    text = (json.dumps(items, ensure_ascii=False, indent=1)
            if args.format == "json" else as_markdown(items))
    if args.out:
        io.open(args.out, "w", encoding="utf-8").write(text)
        print("записано: {} ({} обращений)".format(args.out, len(items)))
    else:
        print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
