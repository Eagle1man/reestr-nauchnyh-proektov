# -*- coding: utf-8 -*-
"""M11: приёмочное усиление безопасности и эксплуатации.

Проверяется то, что раньше держалось только на соглашении:

* копия включает не только БД, но и хранилище рукописей с манифестом
  контрольных сумм;
* уборка удаляет весь комплект копии, а не только файл БД;
* HTTP-восстановление выключено по умолчанию, требует maintenance=true и
  не выпускает путь за BACKUP_DIR;
* путь к БД привязан к каталогу проекта, а не к текущему каталогу процесса;
* DOCX-часть читается с пределом распакованного объёма;
* nginx-конфигурация не содержит заведомо нерабочих директив и не дублирует
  CORS жёстким доменом.

Тесты не запускают nginx и не поднимают боевой сервер: статические проверки
конфигурации лишь фиксируют известные блокеры. Проверка `nginx -t` на целевой
версии остаётся действием человека на сервере.
"""

from __future__ import annotations

import io
import json
import os
import zipfile
from pathlib import Path

import pytest

from app import db
from app.backup import (
    BackupError, backup_dir, create_backup, purge_expired, resolve_backup_file,
    restore_backup, verify_backup,
)
from app.config import BASE_DIR, settings
from app.db import query_one

ROOT = Path(__file__).resolve().parents[2]


# ===========================================================================
#  Копия: storage + манифест
# ===========================================================================

def test_backup_includes_storage_archive_and_manifest(program):
    """П.11.4: состав копии — БД, конфигурация и файловое хранилище.

    В архиве лежит рукопись, в манифесте — её SHA-256 и сумма самого архива.
    Без этого после восстановления карточки версий ссылались бы на пустоту.
    """
    storage = settings.manuscript_storage_path
    manuscript = storage / "manuscript-1" / "v1.txt"
    manuscript.parent.mkdir(parents=True, exist_ok=True)
    manuscript.write_text("текст рукописи", encoding="utf-8")

    result = create_backup(prefix="bundle")
    assert result["ok"] is True, result["problems"]
    assert result["storage_files"] == 1

    db_file = Path(result["path"])
    manifest_path = db_file.with_suffix(".manifest.json")
    archive_path = db_file.with_suffix(".storage.zip")
    assert manifest_path.exists()
    assert archive_path.exists()

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["format"] == "registry-backup/1"
    assert manifest["database"]["sha256"] == _sha256(db_file)
    entry = manifest["storage"]["files"][0]
    assert entry["path"] == "manuscript-1/v1.txt"
    assert entry["sha256"] == _sha256(manuscript)
    assert manifest["storage"]["archive_sha256"] == _sha256(archive_path)

    with zipfile.ZipFile(archive_path) as archive:
        assert archive.read("manuscript-1/v1.txt").decode("utf-8") == "текст рукописи"


def _sha256(path: Path) -> str:
    import hashlib
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def test_verify_rejects_tampered_storage_archive(program):
    """Проверка копии видит подмену архива хранилища, а не только БД."""
    storage = settings.manuscript_storage_path
    storage.mkdir(parents=True, exist_ok=True)
    (storage / "doc.txt").write_text("рукопись", encoding="utf-8")
    result = create_backup(prefix="tamper")
    archive = Path(result["path"]).with_suffix(".storage.zip")
    archive.write_bytes(b"this is not a zip archive")

    check = verify_backup(result["path"])
    assert check["ok"] is False
    assert any("архив" in problem.lower() for problem in check["problems"])


def test_purge_removes_manifest_and_storage_siblings(program):
    """Уборка не оставляет сирот: манифест и архив удаляются вместе с БД."""
    result = create_backup(prefix="registry")
    old = backup_dir() / "registry-20200101-000000.sqlite3"
    old.write_bytes(Path(result["path"]).read_bytes())
    old_manifest = old.with_suffix(".manifest.json")
    old_archive = old.with_suffix(".storage.zip")
    old_manifest.write_text("{}", encoding="utf-8")
    old_archive.write_bytes(b"old archive")
    stale = 1_600_000_000
    for path in (old, old_manifest, old_archive):
        os.utime(path, (stale, stale))

    removed = purge_expired()
    assert old.name in removed
    assert not old.exists()
    assert not old_manifest.exists()
    assert not old_archive.exists()


def test_restore_returns_storage_files_from_archive(program):
    """Восстановление возвращает и файлы рукописей, а не только строки БД."""
    storage = settings.manuscript_storage_path
    original = storage / "manuscript-2" / "v1.txt"
    original.parent.mkdir(parents=True, exist_ok=True)
    original.write_text("исходная версия", encoding="utf-8")
    snapshot = create_backup(prefix="storage-restore")

    original.write_text("испорченная версия", encoding="utf-8")
    extra = storage / "manuscript-2" / "v2.txt"
    extra.write_text("лишний файл", encoding="utf-8")

    restored = restore_backup(snapshot["path"])
    assert restored["storage_restored"] is True
    assert original.read_text(encoding="utf-8") == "исходная версия"
    assert not extra.exists()


# ===========================================================================
#  HTTP-восстановление: путь, ссылки, режим обслуживания
# ===========================================================================

def test_resolve_backup_file_accepts_only_backup_dir(program):
    result = create_backup(prefix="safe")
    resolved = resolve_backup_file(result["file"])
    assert resolved.parent == backup_dir().resolve()
    assert resolved.name == result["file"]


def test_resolve_backup_file_rejects_outside_path(tmp_path):
    outside = tmp_path / "outside.sqlite3"
    outside.write_bytes(b"not a backup")
    with pytest.raises(BackupError) as error:
        resolve_backup_file(str(outside))
    assert "BACKUP_DIR" in str(error.value)


def test_resolve_backup_file_rejects_symlink(program):
    result = create_backup(prefix="link-source")
    link = backup_dir() / "link.sqlite3"
    try:
        link.symlink_to(Path(result["path"]))
    except (OSError, NotImplementedError):
        pytest.skip("символические ссылки недоступны в этом окружении")
    with pytest.raises(BackupError) as error:
        resolve_backup_file(str(link))
    assert "ссылк" in str(error.value).lower()


def test_http_restore_is_disabled_by_default(api, users, program):
    result = create_backup(prefix="http-disabled")
    response = api.post(
        "/api/admin/backup/restore",
        params={"path": result["file"], "confirm": True, "maintenance": True},
        login="admin")
    assert response.status_code == 403
    assert "ALLOW_HTTP_RESTORE" in response.json()["detail"]
    event = query_one(
        "SELECT outcome, basis FROM audit_events"
        " WHERE action = 'Резервное восстановление' ORDER BY happened_at DESC")
    assert event is not None
    assert event["outcome"] == "error"
    assert "ALLOW_HTTP_RESTORE=false" in event["basis"]


def test_http_restore_requires_maintenance_flag(api, users, program):
    result = create_backup(prefix="http-maintenance")
    previous = settings.allow_http_restore
    object.__setattr__(settings, "allow_http_restore", True)
    try:
        response = api.post(
            "/api/admin/backup/restore",
            params={"path": result["file"], "confirm": True},
            login="admin")
    finally:
        object.__setattr__(settings, "allow_http_restore", previous)
    assert response.status_code == 409
    assert "maintenance=true" in response.json()["detail"]


def test_http_restore_rejects_path_outside_backup_dir(api, users, program, tmp_path):
    outside = tmp_path / "outside.sqlite3"
    outside.write_bytes(b"not a backup")
    previous = settings.allow_http_restore
    object.__setattr__(settings, "allow_http_restore", True)
    try:
        response = api.post(
            "/api/admin/backup/restore",
            params={"path": str(outside), "confirm": True, "maintenance": True},
            login="admin")
    finally:
        object.__setattr__(settings, "allow_http_restore", previous)
    assert response.status_code == 400
    assert "BACKUP_DIR" in response.json()["detail"]


# ===========================================================================
#  Путь к базе не зависит от CWD
# ===========================================================================

def test_db_file_is_absolute_and_anchored_to_project_dir():
    previous = settings.database_path
    object.__setattr__(settings, "database_path", "backend/data/__m11_probe__.db")
    try:
        assert settings.db_file == BASE_DIR / "backend/data/__m11_probe__.db"
        assert settings.db_file.is_absolute()
    finally:
        object.__setattr__(settings, "database_path", previous)


def test_relative_database_path_survives_foreign_cwd(tmp_path, monkeypatch):
    """Запуск из другого каталога не создаёт вторую пустую базу.

    Раньше app.db открывал settings.database_path как путь относительно CWD,
    а settings.db_file — относительно каталога проекта. Два разных файла:
    приложение выглядело рабочим, но данных в нём не было.
    """
    target = tmp_path / "cwd-independent.db"
    relative = os.path.relpath(target, BASE_DIR)
    previous = settings.database_path
    object.__setattr__(settings, "database_path", relative)
    db.close_thread_conn()
    try:
        other = tmp_path / "other-cwd"
        other.mkdir()
        monkeypatch.chdir(other)
        connection = db.get_conn()
        actual = Path(connection.execute("PRAGMA database_list").fetchone()[2]).resolve()
        assert actual == target.resolve()
    finally:
        db.close_thread_conn()
        object.__setattr__(settings, "database_path", previous)


# ===========================================================================
#  DOCX: предел распаковки
# ===========================================================================

def test_docx_xml_is_read_with_a_hard_limit(monkeypatch):
    """Часть DOCX читается не больше предела, даже если заголовок ZIP врёт."""
    from app.services import publication_lifecycle as lifecycle

    monkeypatch.setattr(lifecycle, "DOCX_MAX_XML_BYTES", 1024)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("word/document.xml", b"<root>" + b"x" * 2048 + b"</root>")

    with pytest.raises(lifecycle.LifecycleError) as error:
        lifecycle._extract_docx_visible(buffer.getvalue())
    assert error.value.status_code == 413


# ===========================================================================
#  nginx: статические инварианты
# ===========================================================================

def _clean_conf(text: str) -> str:
    return "\n".join(line.split("#", 1)[0] for line in text.splitlines())


def _assert_locations_inside_server(text: str) -> None:
    depth = 0
    for number, line in enumerate(text.splitlines(), start=1):
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith("location"):
            assert depth >= 1, f"location вне server{{}} на строке {number}"
        depth += stripped.count("{") - stripped.count("}")
        assert depth >= 0, f"лишняя закрывающая скобка на строке {number}"
    assert depth == 0, "не сбалансированы фигурные скобки"


def test_registry_nginx_config_has_no_known_blockers():
    text = _clean_conf((ROOT / "deploy/nginx/registry.conf").read_text(encoding="utf-8"))
    assert "http2 on" not in text
    assert "listen 443 ssl http2;" in text
    assert "snippets/registry-proxy.conf" not in text
    assert "snippets/proxy-common.conf" in text
    assert "snippets/security-headers.conf" in text
    assert "Access-Control-Allow-Origin" not in text
    _assert_locations_inside_server(text)


def test_local_nginx_config_is_self_contained_and_valid():
    text = _clean_conf((ROOT / "deploy/nginx/registry-local.conf").read_text(encoding="utf-8"))
    assert "include" not in text
    assert "http2 on" not in text
    assert "Access-Control-Allow-Origin" not in text
    _assert_locations_inside_server(text)


def test_security_headers_snippet_covers_same_headers_in_child_blocks():
    text = (ROOT / "deploy/nginx/security-headers.conf").read_text(encoding="utf-8")
    for header in ("Strict-Transport-Security", "X-Content-Type-Options",
                   "X-Frame-Options", "Referrer-Policy", "Content-Security-Policy"):
        assert header in text
    registry = (ROOT / "deploy/nginx/registry.conf").read_text(encoding="utf-8")
    # /assets/ объявляет свой add_header и обязан вернуть заголовки явно.
    assets = registry.split("location /assets/", 1)[1].split("location / {", 1)[0]
    assert "security-headers.conf" in assets
