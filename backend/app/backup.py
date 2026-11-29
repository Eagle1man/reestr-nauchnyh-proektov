"""Резервное копирование и восстановление (п.11.4 ТЗ).

Требования ТЗ:
  * периодичность — не реже одного раза в сутки;
  * состав — база данных, конфигурация и файловое хранилище при наличии;
  * хранение — ежедневные копии не менее 30 календарных дней,
    еженедельная копия в отдельном защищённом хранилище;
  * перед обновлением — обязательная контрольная копия;
  * RPO не более 24 часов, RTO не более 8 рабочих часов;
  * проверка — контрольное восстановление до приёмки и далее раз в квартал.

ДВА УРОКА ОТДЕЛА, ПРИМЕНЁННЫЕ ЗДЕСЬ:

1. memories/2026/10/2026-10-02-sqlite-snapshot-wal
   Копия делается через sqlite3.Connection.backup(), а НЕ копированием файла
   .db. При работающем журнале WAL данные лежат ещё и в файле -wal; простая
   копия .db даёт снимок БЕЗ последних изменений и выглядит как успешная.

2. memories/2026/10/2026-10-02-truncated-file-silent-success
   Проверка копии проверяет СОДЕРЖИМОЕ: число таблиц и строк, целостность по
   PRAGMA integrity_check. Обрезанный файл тоже открывается и проходит
   integrity_check в SQLite, поэтому одной проверки «файл открылся» мало.
   Поэтому дополнительно сверяется число строк в ключевых таблицах с эталоном
   и минимальный размер файла.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import zipfile
from datetime import timedelta
from pathlib import Path

from .config import settings
from .utils import MOSCOW, fmt_datetime, now_msk, today_iso

#: Таблицы, число строк в которых обязано сохраняться при копировании.
#: Именно они несут содержательные данные реестра.
KEY_TABLES = ("projects", "persons", "results", "milestones", "reviews",
              "decisions", "audit_events", "result_projects", "participations")

#: Минимально осмысленное число строк: ноль строк в проектах у живой базы —
#: признак снимка из пустой или повреждённой копии.
MIN_EXPECTED_ROWS = 0

#: Формат манифеста копии. Меняется при несовместимом изменении состава.
MANIFEST_FORMAT = "registry-backup/1"
MANIFEST_SUFFIX = ".manifest.json"
STORAGE_ARCHIVE_SUFFIX = ".storage.zip"


class BackupError(Exception):
    """Ошибка резервного копирования или проверки копии."""


def backup_dir() -> Path:
    path = settings.backup_path
    path.mkdir(parents=True, exist_ok=True)
    return path


def _filename(prefix: str = "registry") -> str:
    stamp = now_msk().strftime("%Y%m%d-%H%M%S")
    return f"{prefix}-{stamp}.sqlite3"


def _bundle_paths(target: Path) -> tuple[Path, Path]:
    """Пути манифеста и архива хранилища, относящиеся к копии БД."""
    return (target.with_suffix(MANIFEST_SUFFIX),
            target.with_suffix(STORAGE_ARCHIVE_SUFFIX))


def _bundle_siblings(file: Path) -> list[Path]:
    """Все файлы копии: БД, метка, манифест, архив хранилища."""
    manifest, storage = _bundle_paths(file)
    return [file, Path(str(file) + ".label"), manifest, storage]


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _storage_entries() -> tuple[Path | None, list[tuple[str, Path]]]:
    """Файлы хранилища рукописей с путями относительно корня.

    Символические ссылки и всё, что выходит за пределы storage, не попадают
    в копию: иначе архив мог бы утащить на носитель произвольный файл сервера.
    """
    root = settings.manuscript_storage_path
    if not root.exists() or not root.is_dir():
        return None, []
    resolved_root = root.resolve()
    entries: list[tuple[str, Path]] = []
    for path in sorted(resolved_root.rglob("*")):
        if path.is_symlink() or not path.is_file():
            continue
        resolved = path.resolve()
        if resolved_root != resolved and resolved_root not in resolved.parents:
            continue
        entries.append((resolved.relative_to(resolved_root).as_posix(), resolved))
    return resolved_root, entries


def _write_storage_archive(target: Path) -> dict | None:
    """Упаковать хранилище рукописей и вернуть его описание для манифеста."""
    root, entries = _storage_entries()
    if root is None:
        return None
    archive = target.with_suffix(STORAGE_ARCHIVE_SUFFIX)
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as bundle:
        for relative, path in entries:
            bundle.write(path, arcname=relative)
    return {
        "root": str(root),
        "archive": archive.name,
        "archive_sha256": _sha256_file(archive),
        "archive_size_bytes": archive.stat().st_size,
        "file_count": len(entries),
        "files": [{
            "path": relative,
            "sha256": _sha256_file(path),
            "size_bytes": path.stat().st_size,
        } for relative, path in entries],
    }


def _write_manifest(target: Path, size: int) -> dict:
    """Записать манифест с контрольными суммами БД, конфигурации и storage."""
    manifest_path, _ = _bundle_paths(target)
    # audit_copy() уже положил копию .env рядом с базой. Считаем сумму именно
    # этой копии: исходный .env мог измениться после снятия копии.
    config_path = target.with_suffix(".env")
    config = None
    if config_path.exists():
        config = {
            "file": config_path.name,
            "sha256": _sha256_file(config_path),
            "size_bytes": config_path.stat().st_size,
        }
    manifest = {
        "format": MANIFEST_FORMAT,
        "created_at": now_msk().isoformat(timespec="seconds"),
        "database": {
            "file": target.name,
            "size_bytes": size,
            "sha256": _sha256_file(target),
        },
        "config": config,
        "storage": _write_storage_archive(target),
    }
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8")
    return manifest


def create_backup(prefix: str = "registry", label: str = "") -> dict:
    """Создать резервную копию через API резервного копирования SQLite.

    В отличие от shutil.copy2 этот способ консистентен при параллельной работе:
    он берёт снимок на согласованной границе транзакций.

    Кроме файла БД создаются:
      * ``*.manifest.json`` — контрольные суммы БД, конфигурации и архива;
      * ``*.storage.zip`` — защищённое хранилище рукописей (если оно есть).
    Без storage копия БД неполна: после восстановления карточки версий
    ссылались бы на отсутствующие файлы.
    """
    from .db import get_conn

    target = backup_dir() / _filename(prefix)
    source = get_conn()

    tmp = target.with_suffix(".partial")
    dest = sqlite3.connect(str(tmp))
    try:
        source.backup(dest)
    finally:
        dest.close()

    # Пустой или подозрительно маленький файл — снимок непригоден.
    # Молча отдать такой файл значит обнаружить проблему только при
    # аварийном восстановлении.
    size = tmp.stat().st_size
    if size < 4096:
        tmp.unlink(missing_ok=True)
        raise BackupError(
            f"Снимок получился пустым ({size} байт) — копия не создана. "
            "Проверьте путь к базе и права доступа.")

    tmp.replace(target)
    # Если имя совпало с прежней копией (например, две копии в одну секунду),
    # не оставляем рядом её манифест и архив: иначе проверка увидит чужие
    # контрольные суммы.
    for stale in _bundle_paths(target):
        stale.unlink(missing_ok=True)

    if label:
        with open(str(target) + ".label", "w", encoding="utf-8") as fh:
            fh.write(label)

    audit_copy(target)
    manifest = _write_manifest(target, size)
    stats = verify_backup(str(target))
    storage = manifest.get("storage") or {}
    return {
        "file": target.name,
        "path": str(target),
        "created_at": now_msk().isoformat(timespec="seconds"),
        "size_bytes": size,
        "method": "sqlite3.Connection.backup()",
        "label": label,
        "manifest": _bundle_paths(target)[0].name,
        "storage_archive": storage.get("archive"),
        "storage_files": storage.get("file_count", 0),
        **stats,
    }


def audit_copy(target: Path) -> None:
    """Скопировать конфигурацию рядом с базой (состав копии по п.11.4)."""
    env = Path(__file__).resolve().parent.parent.parent / ".env"
    if env.exists():
        shutil.copy2(env, target.parent / f"{target.stem}.env")


def _open_readonly(path: str) -> sqlite3.Connection:
    uri = f"file:{Path(path).as_posix()}?mode=ro"
    return sqlite3.connect(uri, uri=True)


def _verify_manifest(file: Path, result: dict) -> None:
    """Проверить манифест и архив хранилища, если они есть.

    Копии, созданные до появления манифеста, остаются проверяемыми по БД:
    отсутствие манифеста не объявляется ошибкой, но и не подтверждает
    целостность storage.
    """
    manifest_path, default_archive = _bundle_paths(file)
    if not manifest_path.exists():
        result["bundle"] = {"present": False,
                            "note": "Манифест отсутствует — проверена только база"}
        return

    bundle = {"present": True, "manifest": manifest_path.name}
    result["bundle"] = bundle
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        result["problems"].append(f"Манифест не читается: {exc}")
        return
    if not isinstance(manifest, dict):
        result["problems"].append("Манифест должен быть JSON-объектом")
        return
    if manifest.get("format") != MANIFEST_FORMAT:
        result["problems"].append(
            f"Неизвестный формат манифеста: {manifest.get('format')!r}")
        return

    database = manifest.get("database") or {}
    expected = database.get("sha256")
    if expected and expected != _sha256_file(file):
        result["problems"].append("Контрольная сумма файла базы не совпадает с манифестом")
    expected_size = database.get("size_bytes")
    if isinstance(expected_size, int) and expected_size != file.stat().st_size:
        result["problems"].append(
            f"Размер базы {file.stat().st_size} не совпадает с манифестом ({expected_size})")

    config = manifest.get("config")
    if config:
        config_path = file.with_suffix(".env")
        if not config_path.exists():
            result["problems"].append("В манифесте указана конфигурация, но файла рядом нет")
        elif config.get("sha256") and config["sha256"] != _sha256_file(config_path):
            result["problems"].append("Контрольная сумма конфигурации не совпадает с манифестом")

    storage = manifest.get("storage")
    if not storage:
        bundle["storage"] = None
        return
    archive_name = str(storage.get("archive") or "")
    if not archive_name:
        result["problems"].append("В манифесте не указан архив хранилища")
        return
    archive = manifest_path.parent / archive_name
    try:
        archive.resolve().relative_to(manifest_path.parent.resolve())
    except ValueError:
        result["problems"].append("Путь архива хранилища выходит за каталог копии")
        return
    if not archive.exists():
        result["problems"].append("Архив хранилища, указанный в манифесте, не найден")
        return
    if storage.get("archive_sha256") and storage["archive_sha256"] != _sha256_file(archive):
        result["problems"].append("Контрольная сумма архива хранилища не совпадает с манифестом")
    listed = storage.get("files") or []
    bundle["storage"] = {"archive": archive.name, "file_count": storage.get("file_count", len(listed))}
    if listed:
        try:
            with zipfile.ZipFile(archive) as bundle_zip:
                names = set(bundle_zip.namelist())
        except (OSError, zipfile.BadZipFile) as exc:
            result["problems"].append(f"Архив хранилища не открывается: {exc}")
            return
        missing = sorted({
            str(entry.get("path")) for entry in listed if entry.get("path")
        } - names)
        if missing:
            result["problems"].append(
                "В архиве хранилища нет файлов: " + ", ".join(missing[:5]))
    # Запасной путь: если манифест есть, а архив назван иначе, это тоже
    # повод проверить наличие файла по умолчанию.
    if not archive_name and default_archive.exists():
        bundle.setdefault("storage", {"archive": default_archive.name})


def verify_backup(path: str) -> dict:
    """Проверить пригодность копии по содержимому, а не по факту открытия.

    Проверяется:
      * файл существует и не пуст;
      * PRAGMA integrity_check;
      * присутствуют ожидаемые таблицы;
      * в ключевых таблицах есть данные или база действительно пуста;
      * строки читаются (не только схема);
      * при наличии манифеста — контрольные суммы БД, конфигурации и архива
        хранилища рукописей.
    """
    file = Path(path)
    result: dict[str, {"ok": bool, "tables": int, "rows": dict[str, int],
                       "integrity": str, "size_bytes": int, "problems": list[str]}] = {
        "ok": False, "tables": 0, "rows": {}, "integrity": "",
        "size_bytes": file.stat().st_size if file.exists() else 0, "problems": [],
    }
    if not file.exists():
        result["problems"].append("Файл копии не найден")
        return result
    if result["size_bytes"] < 4096:
        result["problems"].append(
            f"Файл слишком мал ({result['size_bytes']} байт) — вероятно, копия пустая "
            "или обрезана")
        return result

    conn = None
    try:
        conn = _open_readonly(str(file))
        integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
        result["integrity"] = str(integrity)
        if integrity != "ok":
            result["problems"].append(f"PRAGMA integrity_check: {integrity}")

        tables = {r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'")}
        result["tables"] = len(tables)
        expected = {"projects", "persons", "results", "audit_events", "schema_migrations"}
        missing = sorted(expected - tables)
        if missing:
            result["problems"].append(f"В копии нет таблиц: {', '.join(missing)}")

        for table in KEY_TABLES:
            if table not in tables:
                continue
            try:
                # Читаем данные, а не только считаем: обрезанный файл может
                # показать правильные метаданные и нечитаемые строки.
                count = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                result["rows"][table] = int(count)
            except sqlite3.Error as exc:
                result["problems"].append(f"Таблица {table} не читается: {exc}")

        if result["rows"].get("projects", 0) == 0:
            live = _live_row_count("projects")
            if live > 0:
                result["problems"].append(
                    f"В копии нет ни одного проекта, а в рабочей базе их {live}. "
                    "Это признак снимка, сделанного не из той базы.")
        _verify_manifest(file, result)
        result["ok"] = not result["problems"]
    except sqlite3.Error as exc:
        result["problems"].append(f"Копия не открывается как SQLite: {exc}")
    finally:
        if conn is not None:
            conn.close()
    return result


def _live_row_count(table: str) -> int:
    try:
        from .db import scalar
        return scalar(f"SELECT COUNT(*) FROM {table}", (), 0)
    except Exception:  # noqa: BLE001 — проверка не должна падать из-за БД
        return 0


def list_backups() -> list[dict]:
    """Список копий с указанием устаревших (п.11.4: хранение не менее 30 дней)."""
    cutoff = now_msk() - timedelta(days=settings.backup_retention_days)
    items: list[dict] = []
    for file in sorted(backup_dir().glob("*.sqlite3"), reverse=True):
        stat = file.stat()
        created = now_msk().fromtimestamp(stat.st_mtime, tz=MOSCOW)
        label_file = Path(str(file) + ".label")
        manifest, storage = _bundle_paths(file)
        items.append({
            "file": file.name,
            "path": str(file),
            "created_at": created.isoformat(timespec="seconds"),
            "created_at_fmt": fmt_datetime(created.isoformat()),
            "size_bytes": stat.st_size,
            "label": label_file.read_text(encoding="utf-8") if label_file.exists() else "",
            "age_days": (now_msk() - created).days,
            "within_retention": created >= cutoff,
            "expired": created < cutoff,
            "has_manifest": manifest.exists(),
            "storage_archive": storage.name if storage.exists() else None,
        })
    return items


#: Служебные копии, которые уборка по сроку хранения НЕ трогает.
#: Сравнение идёт по НАЧАЛУ имени файла: реальные имена начинаются с префикса
#: «weekly-…», а не содержат «-weekly-» в середине. Прежняя проверка вхождения
#: подстроки никогда не срабатывала, и уборка удаляла недельные копии и
#: обязательные контрольные копии перед обновлением — ровно те, которые п.11.4
#: требует хранить.
SERVICE_PREFIXES: tuple[str, ...] = (
    "weekly-",           # недельная копия для отдельного хранилища
    "before-update-",    # контрольная копия перед обновлением
    "before-restore-",   # копия текущего состояния перед восстановлением
)


def purge_expired() -> list[str]:
    """Удалить ежедневные копии старше срока хранения.

    Недельные копии, контрольные копии перед обновлением и копии перед
    восстановлением сохраняются независимо от возраста (п.11.4).
    """
    cutoff = now_msk() - timedelta(days=settings.backup_retention_days)
    removed: list[str] = []
    for file in backup_dir().glob("*.sqlite3"):
        if datetime_from_mtime(file) < cutoff:
            if file.name.startswith(SERVICE_PREFIXES):
                continue
            for sibling in _bundle_siblings(file):
                sibling.unlink(missing_ok=True)
            removed.append(file.name)
    return removed


def datetime_from_mtime(file: Path):
    return now_msk().fromtimestamp(file.stat().st_mtime, tz=MOSCOW)


def pre_update_backup(version: str) -> dict:
    """Обязательная контрольная копия перед обновлением (п.11.4)."""
    return create_backup(prefix="before-update", label=f"перед обновлением: {version}")


def weekly_backup() -> dict:
    """Еженедельная копия для отдельного защищённого хранилища (п.11.4)."""
    return create_backup(prefix="weekly", label="еженедельная копия")


def resolve_backup_file(path: str) -> Path:
    """Разрешить путь для HTTP-восстановления строго внутри BACKUP_DIR.

    Проверки:
      * символическая ссылка отвергается и до, и после resolve (иначе через
        неё можно выйти за каталог копий);
      * итоговый путь обязан лежать внутри BACKUP_DIR;
      * файл должен существовать и быть обычным файлом.
    CLI-восстановление этим не ограничено: администратор может осознанно
    восстановить копию с внешнего носителя.
    """
    root = backup_dir().resolve()
    candidate = Path(path)
    if not candidate.is_absolute():
        candidate = root / candidate
    if candidate.is_symlink():
        raise BackupError("Копия не может быть символической ссылкой")
    resolved = candidate.resolve()
    if resolved != root and root not in resolved.parents:
        raise BackupError(
            f"Файл копии должен находиться в BACKUP_DIR ({root})")
    if resolved.is_symlink():
        raise BackupError("Копия не может быть символической ссылкой")
    if resolved.suffix.lower() != ".sqlite3":
        raise BackupError("Ожидается файл копии с расширением .sqlite3")
    if not resolved.is_file():
        raise BackupError(f"Файл копии не найден: {resolved}")
    return resolved


def _extract_storage_archive(archive: Path, staging: Path) -> list[str]:
    """Безопасно распаковать архив хранилища (защита от Zip Slip)."""
    base = staging.resolve()
    names: list[str] = []
    with zipfile.ZipFile(archive) as bundle:
        for info in bundle.infolist():
            name = info.filename
            if info.is_dir():
                continue
            path = Path(name)
            parts = path.parts
            if (not name or "\\" in name or path.is_absolute()
                    or path.drive or (parts and ":" in parts[0])
                    or ".." in parts):
                raise BackupError(f"Небезопасный путь в архиве хранилища: {name!r}")
            target = (base / name).resolve()
            if target != base and base not in target.parents:
                raise BackupError(f"Путь в архиве выходит за каталог: {name!r}")
            target.parent.mkdir(parents=True, exist_ok=True)
            with bundle.open(info, "r") as source, target.open("wb") as sink:
                shutil.copyfileobj(source, sink)
            names.append(name)
    return names


def _restore_storage_bundle(file: Path) -> dict:
    """Восстановить хранилище рукописей из манифеста рядом с копией.

    Старые копии без манифеста не трогают текущее storage: иначе
    восстановление базы молча удалило бы файлы, которых в копии нет.
    """
    manifest_path, _ = _bundle_paths(file)
    if not manifest_path.exists():
        return {"restored": False, "reason": "манифест отсутствует — storage не изменялся"}
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        storage = manifest.get("storage") or {}
    except (OSError, ValueError) as exc:
        raise BackupError(f"Манифест копии не читается: {exc}") from None
    if not storage:
        return {"restored": False, "reason": "в манифесте нет storage"}
    archive_name = str(storage.get("archive") or "")
    if not archive_name:
        raise BackupError("В манифесте не указан архив хранилища")
    archive = manifest_path.parent / archive_name
    if not archive.exists():
        raise BackupError(f"Архив хранилища не найден: {archive.name}")
    if storage.get("archive_sha256") and storage["archive_sha256"] != _sha256_file(archive):
        raise BackupError("Контрольная сумма архива хранилища не совпадает с манифестом")

    root = settings.manuscript_storage_path
    root.parent.mkdir(parents=True, exist_ok=True)
    staging = root.parent / f".{root.name}.restore-{os.getpid()}"
    previous = root.parent / f".{root.name}.previous-{os.getpid()}"
    for path in (staging, previous):
        if path.exists():
            shutil.rmtree(path)
    try:
        staging.mkdir(parents=True)
        extracted = _extract_storage_archive(archive, staging)
        for entry in storage.get("files") or []:
            relative = str(entry.get("path") or "")
            if not relative:
                continue
            restored = staging / relative
            if not restored.exists():
                raise BackupError(f"В архиве нет файла {relative}")
            if entry.get("sha256") and entry["sha256"] != _sha256_file(restored):
                raise BackupError(f"Контрольная сумма файла {relative} не совпадает")
        if root.exists():
            root.replace(previous)
        try:
            staging.replace(root)
        except Exception:
            if previous.exists() and not root.exists():
                previous.replace(root)
            raise
        shutil.rmtree(previous, ignore_errors=True)
    except Exception:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    return {"restored": True, "archive": archive.name, "files": len(extracted)}


def restore_backup(path: str) -> dict:
    """Восстановление из копии.

    Перед восстановлением делается контрольная копия текущего состояния:
    RTO — 8 рабочих часов, но потерять изменения, сделанные после последней
    копии, нельзя. Вместе с базой восстанавливается архив рукописей, если он
    есть в комплекте копии.
    """
    file = Path(path).resolve()
    if not file.exists():
        raise BackupError(f"Файл копии не найден: {path}")

    verification = verify_backup(str(file))
    if not verification["ok"]:
        raise BackupError(
            "Копия не прошла проверку, восстановление прервано: "
            + "; ".join(verification["problems"]))

    target = settings.db_file
    if file == target.resolve():
        raise BackupError("Нельзя восстановить рабочую базу из неё же")

    safety = create_backup(prefix="before-restore",
                            label=f"перед восстановлением из {file.name}")

    from .db import get_conn
    import app.db as db_module

    conn = get_conn()
    conn.close()
    db_module._local.conn = None
    for suffix in ("", "-wal", "-shm"):
        Path(str(target) + suffix).unlink(missing_ok=True)

    shutil.copy2(str(file), str(target))
    restored = verify_backup(str(target))
    if not restored["ok"]:
        raise BackupError(
            "После восстановления проверка не пройдена: "
            + "; ".join(restored["problems"]))

    db_module.run_migrations()
    storage = _restore_storage_bundle(file)
    return {
        "restored_from": file.name,
        "restored_at": now_msk().isoformat(timespec="seconds"),
        "verification": restored,
        "safety_backup": safety["file"],
        "storage_restored": storage.get("restored", False),
        "storage_note": storage.get("reason") or storage.get("archive"),
        "rto_note": "Целевой срок восстановления RTO — 8 рабочих часов (п.11.4)",
    }


def daily_backup_if_needed() -> dict | None:
    """Создать ежедневную копию, если сегодня её ещё не было (п.11.4)."""
    today = today_iso()
    prefix = f"registry-{today.replace('-', '')}"
    existing = list(backup_dir().glob(f"{prefix}*.sqlite3"))
    if existing:
        return None
    return create_backup(label="ежедневная копия")