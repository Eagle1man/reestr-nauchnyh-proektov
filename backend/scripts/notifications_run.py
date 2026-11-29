# -*- coding: utf-8 -*-
"""M9: запуск напоминаний из планировщика.

Примеры:
  python backend/scripts/notifications_run.py --queue
  python backend/scripts/notifications_run.py --dispatch --limit 50
  python backend/scripts/notifications_run.py --all --dry-run
  python backend/scripts/notifications_run.py --all --now 2026-11-29T09:00:00+03:00

По умолчанию ничего не отправляется: NOTIFICATIONS_ENABLED=false. Без
--dry-run выключенный конвейер завершает работу с кодом 2 и объяснением.
В dry-run очередь и доставка только показывают, что было бы сделано.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from app.db import run_migrations  # noqa: E402
from app.services import notifications  # noqa: E402


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="M9: напоминания реестра")
    parser.add_argument("--queue", action="store_true", help="только собрать очередь")
    parser.add_argument("--dispatch", action="store_true", help="только отправить очередь")
    parser.add_argument("--all", action="store_true", help="собрать и отправить")
    parser.add_argument("--dry-run", action="store_true",
                        help="ничего не писать и не отправлять")
    parser.add_argument("--limit", type=int, default=200,
                        help="предел строк на действие (по умолчанию 200)")
    parser.add_argument("--now", default=None,
                        help="момент расчёта слотов, ISO 8601 (МСК)")
    parser.add_argument("--json", action="store_true", help="вывести JSON")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if not (args.queue or args.dispatch or args.all):
        print("Укажите --queue, --dispatch или --all. "
              "Состояние: NOTIFICATIONS_ENABLED="
              f"{'true' if notifications.enabled() else 'false'}")
        return 0

    if not notifications.enabled() and not args.dry_run:
        print("NOTIFICATIONS_ENABLED=false: очередь и отправка выключены. "
              "Для проверки без отправки используйте --dry-run.", file=sys.stderr)
        return 2

    run_migrations()
    mode = "all" if args.all else ("queue" if args.queue else "dispatch")
    result = notifications.run(mode, now=args.now, dry_run=args.dry_run,
                               limit=max(1, args.limit))
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        for part in ("queue", "dispatch"):
            if part in result:
                data = result[part]
                print(f"{part}: queued={data.get('queued', 0)} "
                      f"sent={data.get('sent', 0)} skipped={data.get('skipped', 0)} "
                      f"failed={data.get('failed', 0)} status={data.get('status', 'ok')}")
                if data.get("note"):
                    print(f"  {data['note']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
