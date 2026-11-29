# Runbook эксплуатации (реестр научных проектов)

Практические действия администратора. Установка и требования ТЗ —
в [ИНСТРУКЦИЯ-РАЗВЁРТЫВАНИЯ.md](ИНСТРУКЦИЯ-РАЗВЁРТЫВАНИЯ.md). Границы
приёмки M11 — в [ПРИЁМКА-M11.md](ПРИЁМКА-M11.md).

Все команды выполняются из `/opt/registry` под пользователем `registry`
(кроме `systemctl`).

---

## 1. Ежедневно

```bash
systemctl status registry
curl -fsS http://127.0.0.1:8000/api/health
systemctl list-timers 'registry-*'
journalctl -u registry-backup --since 'yesterday'
```

Ожидается: служба `active (running)`, `/api/health` отвечает, таймеры
`registry-backup`, `registry-backup-weekly`, `registry-backup-purge`
запланированы.

Проверить последнюю копию:

```bash
.venv/bin/python backend/scripts/backup.py --list
.venv/bin/python backend/scripts/backup.py --verify /opt/registry/backups/<файл>.sqlite3
```

Копия состоит из четырёх файлов с общим префиксом:

| Файл | Что внутри |
|---|---|
| `*.sqlite3` | база (снимок через `sqlite3.Connection.backup`) |
| `*.env` | конфигурация на момент копии |
| `*.storage.zip` | хранилище рукописей |
| `*.manifest.json` | SHA-256 БД, `.env`, архива и каждого файла storage |

Переносить на внешний носитель нужно **весь комплект**, иначе проверка
контрольных сумм и восстановление рукописей не сработают.

---

## 2. Резервное копирование

```bash
# Ежедневная копия, если сегодня ещё нет
.venv/bin/python backend/scripts/backup.py

# Еженедельная копия для отдельного хранилища
.venv/bin/python backend/scripts/backup.py --weekly

# Копия перед обновлением (обязательна)
.venv/bin/python backend/scripts/backup.py --before-update "<версия>"
```

Расписание:

| Таймер | Когда | Что делает |
|---|---|---|
| `registry-backup.timer` | ежедневно 03:17 | ежедневная копия, если её ещё нет |
| `registry-backup-weekly.timer` | воскресенье 04:23 | недельная копия |
| `registry-backup-purge.timer` | ежедневно 04:47 | удаляет ежедневные копии старше `BACKUP_RETENTION_DAYS` (30) |

Недельные (`weekly-*`), предобновленческие (`before-update-*`) и копии перед
восстановлением (`before-restore-*`) уборка не трогает.

Вынос за пределы сервера (выполняет администратор, каталог согласуется):

```bash
rsync -a /opt/registry/backups/weekly-* /mnt/registry-offsite/registry/
```

---

## 3. Восстановление

### 3.1. Штатный путь (рекомендуется)

```bash
systemctl stop registry
.venv/bin/python backend/scripts/backup.py --verify /opt/registry/backups/<копия>.sqlite3
.venv/bin/python backend/scripts/backup.py --restore /opt/registry/backups/<копия>.sqlite3 --confirm
systemctl start registry
curl -fsS http://127.0.0.1:8000/api/health
```

Скрипт сам создаёт `before-restore-*` — копию текущего состояния. Вместе с
базой восстанавливается `*.storage.zip`, если он есть в комплекте.

После восстановления проверить вручную: число проектов и результатов, связи,
статусы, журнал действий (раздел 6.2 инструкции).

### 3.2. Через HTTP (только в обслуживание)

По умолчанию **запрещено**. Включать только на время работ:

```bash
# в .env
ALLOW_HTTP_RESTORE=true
systemctl restart registry
```

Запрос (администратор), путь — только внутри `BACKUP_DIR`:

```http
POST /api/admin/backup/restore?path=<имя-файла>&confirm=true&maintenance=true
```

После работ вернуть `ALLOW_HTTP_RESTORE=false` и перезапустить службу.
Символические ссылки и пути вне `BACKUP_DIR` отвергаются; попытки пишутся в
журнал действий. При отказе без флага — 403, без `maintenance=true` — 409.

### 3.3. Откат версии

```bash
cd /opt/registry
git checkout <предыдущий-коммит>
.venv/bin/python backend/scripts/backup.py \
  --restore /opt/registry/backups/before-update-*.sqlite3 --confirm
systemctl restart registry
```

Префикс именно `before-update-*` (без `registry-`).

---

## 4. Путь к базе

`DATABASE_PATH` может быть относительным: он считается от каталога проекта
(рядом с `.env`), а не от текущего каталога запуска. Абсолютный путь
используется как есть.

При старте приложение печатает:

```
[registry] база данных: /opt/registry/backend/data/registry.db
```

Если строка указывает не туда — остановить службу и исправить `.env`.
Приложение не должно создавать «вторую пустую базу» в каталоге запуска.

---

## 5. Изменение nginx

```bash
sudo cp deploy/nginx/registry.conf /etc/nginx/sites-available/
sudo cp deploy/nginx/proxy-common.conf deploy/nginx/security-headers.conf /etc/nginx/snippets/
sudo nginx -t && sudo systemctl reload nginx
```

Если `nginx -t` не проходит — сайт не перезагружать; вернуть предыдущий файл
из резервной копии. Конфигурация рассчитана на nginx 1.18+: HTTP/2 включён
через `listen ... http2`, директива `http2 on` не используется.

CORS настраивается **только** в `.env` (`CORS_ORIGINS`,
`PUBLIC_ALLOWED_ORIGINS`) и выдаётся приложением. В nginx домены не
прописывать.

---

## 6. Загрузка рукописей

Предел размера — `UPLOAD_MAX_BYTES` (20 МБ по умолчанию). Для DOCX
дополнительно ограничен объём распакованной XML-части (20 МБ на часть,
50 МБ суммарно). При превышении API отвечает 413, файл не сохраняется.

Хранилище — `MANUSCRIPT_STORAGE_DIR` (`storage/manuscripts`). Каталог не
должен быть доступен из веб-корня; nginx закрывает `/storage/` отдельным
правилом. Права — только пользователю службы.

---

## 7. Что делать при инциденте

| Симптом | Действие |
|---|---|
| `/api/health` не отвечает | `systemctl status registry`, `journalctl -u registry -n 100` |
| Копия не проходит проверку | не восстанавливать; создать новую, проверить место и права; разобрать `problems` |
| После восстановления пусто | остановиться, проверить `[registry] база данных:` и `BACKUP_DIR`; использовать `before-restore-*` |
| `nginx -t` падает после обновления | вернуть предыдущий `registry.conf`, не перезагружать nginx |
| Кончилось место | проверить `backup.py --list`, срок хранения; вынести недельные копии; не удалять `before-update-*` вручную без решения |
