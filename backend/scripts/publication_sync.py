# -*- coding: utf-8 -*-
"""Запуск M2-коннекторов и импорт проверенных официальных файлов.

Примеры:
  python backend/scripts/publication_sync.py --source crossref --doi 10.1234/example
  python backend/scripts/publication_sync.py --source openalex --issn 2219-0279
  python backend/scripts/publication_sync.py --source cbr
  python backend/scripts/publication_sync.py --source vak-list --file VAK.xlsx \
      --source-url https://vak.minobrnauki.gov.ru/... --release-date 2026-11-28 \
      --license-note "Официальный файл; использование внутри вуза" --verified

Еженедельный режим НЕ скачивает сайты. Он импортирует только заранее положенные
в approved-каталог официальные файлы, если владелец явно разрешил это в .env.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from app.config import env, env_bool, settings  # noqa: E402
from app.services import publication_sources as etl  # noqa: E402

WEEKLY_FILES = {
    "scopus-sources": {
        "path": "SCOPUS_DISCONTINUED_FILE",
        "url": "SCOPUS_SOURCE_URL",
        "license": "SCOPUS_SOURCE_LICENSE",
        "date": "SCOPUS_SOURCE_RELEASE_DATE",
    },
    "hijacked-signals": {
        "path": "HIJACKED_SIGNALS_FILE",
        "url": "HIJACKED_SIGNALS_URL",
        "license": "HIJACKED_SIGNALS_LICENSE",
        "date": "HIJACKED_SIGNALS_RELEASE_DATE",
    },
}


def read_checked_file(path: Path) -> bytes:
    if path.stat().st_size > settings.upload_max_bytes:
        raise etl.SourceError("Файл превышает допустимый размер", 413)
    return path.read_bytes()


def weekly_files() -> list[dict]:
    results = []
    approved = env_bool("PUBLICATION_WEEKLY_FILES_VERIFIED", False)
    for source_id, names in WEEKLY_FILES.items():
        path_value = env(names["path"]).strip()
        source_url = env(names["url"]).strip()
        license_note = env(names["license"]).strip()
        release_date = env(names["date"]).strip()
        if not path_value:
            results.append(etl.record_skipped_file(
                source_id, f"Не задан {names['path']}: нужен проверенный официальный файл"))
            continue
        path = Path(path_value)
        if not path.is_file():
            results.append(etl.record_skipped_file(source_id, f"Файл не найден: {path.name}"))
            continue
        if not approved:
            results.append(etl.record_skipped_file(
                source_id, "Не задан PUBLICATION_WEEKLY_FILES_VERIFIED=true; "
                           "автоматический импорт файла не выполнен"))
            continue
        if not source_url or not license_note:
            results.append(etl.record_skipped_file(
                source_id, f"Нужны {names['url']} и {names['license']}"))
            continue
        if not release_date:
            results.append(etl.record_skipped_file(
                source_id, f"Не задан {names['date']}: дата версии файла должна быть явной"))
            continue
        try:
            results.append(etl.import_official_file(
                source_id, filename=path.name, raw=read_checked_file(path), source_url=source_url,
                license_note=license_note, release_date=release_date, verified=True,
                actor_login="publication-sources-weekly", trigger_type="weekly",
            ))
        except etl.SourceError as exc:
            results.append({"source_id": source_id, "status": "error", "error": str(exc)})
    return results


def main() -> int:
    parser = argparse.ArgumentParser(description="M2: обновление источников публикационного цикла")
    parser.add_argument("--source", required=False)
    parser.add_argument("--doi", default="")
    parser.add_argument("--issn", default="")
    parser.add_argument("--orcid", default="")
    parser.add_argument("--query", default="")
    parser.add_argument("--currency", action="append", default=[])
    parser.add_argument("--max-pages", type=int, default=10)
    parser.add_argument("--file")
    parser.add_argument("--source-url", default="")
    parser.add_argument("--license-note", default="")
    parser.add_argument("--release-date", default="")
    parser.add_argument("--verified", action="store_true")
    parser.add_argument("--weekly-files", action="store_true")
    args = parser.parse_args()
    if not 1 <= args.max_pages <= 50:
        parser.error("--max-pages должен быть от 1 до 50")

    try:
        if args.weekly_files:
            result = {"items": weekly_files()}
        elif not args.source:
            parser.error("укажите --source или --weekly-files")
        elif args.file:
            if not args.release_date:
                raise etl.SourceError("Для файлового импорта явно укажите --release-date")
            path = Path(args.file)
            result = etl.import_official_file(
                args.source, filename=path.name, raw=read_checked_file(path),
                source_url=args.source_url, license_note=args.license_note,
                release_date=args.release_date, verified=args.verified,
                actor_login="publication-sync-cli",
            )
        else:
            request = etl.ConnectorRequest(
                doi=args.doi, issn=args.issn, orcid=args.orcid, query=args.query,
                currency_codes=args.currency, max_pages=args.max_pages,
            )
            result = etl.run_connector(args.source, request, actor_login="publication-sync-cli")
        print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
        return 0
    except etl.SourceError as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2
    except OSError as exc:
        print(json.dumps({"error": f"Ошибка чтения файла: {exc.strerror or type(exc).__name__}"},
                         ensure_ascii=False), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
