# Источники публикационного цикла (M2)

Модуль встроен в текущий реестр: SQLite, FastAPI, React/Vite и systemd. Новых PostgreSQL, Celery, Redis или MinIO нет.

## Назначение

- получать метаданные только из официальных API;
- принимать лицензионные и закрытые перечни только как проверенные файлы;
- сохранять каждое значение как `claim` со ссылкой на immutable-снапшот;
- показывать свежесть, ошибки, конфликты и журнал запусков;
- не создавать дубли при повторном запуске или повторной загрузке файла.

## Разделы интерфейса

Прямой маршрут `/publication-sources`, не выводится в основном меню по первоначальному ТЗ. Страница доступна всем авторизованным пользователям для просмотра состояния. Запуск коннекторов и загрузка файлов доступны ролям `secretary`, `prorector`, `sysadmin`.

Экраны:

- **Свежесть** — источник, последний успех, лаг, HTTP-статус, ошибки, открытые конфликты и `paused` для незавершённого курсора;
- **Запуски** — запросы, снапшоты, claims, диффы и результат;
- **Файловые импорты** — строки, принятые/отклонённые записи и причины ошибок.

## API

| Метод и путь | Назначение |
|---|---|
| `GET /api/publication-cycle/source-health` | Health-отчёт по всем источникам |
| `POST /api/publication-cycle/connectors/{source_id}/run` | Ручной запуск API-коннектора |
| `POST /api/publication-cycle/imports/{source_id}` | `multipart/form-data` импорт официального файла |
| `GET /api/publication-cycle/runs` | Последние запуски |
| `GET /api/publication-cycle/imports` | История файловых импортов |
| `GET /api/publication-cycle/snapshots/{snapshot_id}/diff` | Дифф снапшота |

Тело запуска коннектора поддерживает `doi`, `issn`, `orcid`, `query`, `currency_codes`, `max_pages`. Набор полей зависит от источника.

## API-коннекторы

| Источник | Параметры запуска | Ограничения |
|---|---|---|
| Crossref | `doi` | Polite pool; `CROSSREF_MAILTO` желателен |
| OpenAlex | `doi`, `issn` или `query` | Для страниц после первой нужен бесплатный `OPENALEX_API_KEY` |
| DOAJ v3 | `issn` или `query` | Ограничение частоты и `Retry-After` соблюдаются |
| Unpaywall | `doi` | Обязателен `UNPAYWALL_EMAIL` |
| ORCID Public API | `orcid` | Публичные записи; курсор страниц |
| ROR v2 | `query` | Курсор страниц |
| ЦБ РФ | `currency_codes` | Ежедневный XML; пусто — все валюты |

Общие параметры:

```dotenv
PUBLICATION_USER_AGENT=reestr-science/1.0
CROSSREF_MAILTO=
OPENALEX_MAILTO=
OPENALEX_API_KEY=
UNPAYWALL_EMAIL=
PUBLICATION_HTTP_TIMEOUT_SECONDS=20
PUBLICATION_HTTP_RETRIES=3
```

HTTP-клиент соблюдает:

- один одновременный запрос на источник;
- `rate_limit_per_sec` из реестра источников;
- retry с экспоненциальным backoff для 408/425/429/5xx;
- `Retry-After`;
- `ETag` и `If-Modified-Since`;
- ответ `304` без создания нового снапшота;
- максимальное число страниц.

Курсор сохраняется вместе с каноническим запросом и продолжается при следующем запуске. Если лимит страниц исчерпан, OpenAlex ждёт ключ или OpenAlex/DOAJ/ORCID/ROR вернули следующую страницу, запуск получает статус `paused`, а `last_success_at` не обновляется. ETag/Last-Modified хранятся отдельно для каждого конкретного URL с параметрами и обновляются даже на 200 с тем же телом и на 304, поэтому валидатор последней cursor-страницы не отправляется на первую.

API-ключи, institutional email, `mailto`, userinfo, fragment и общие параметры `*_token`/`auth_code`/`access_key` удаляются из URL перед сохранением в снапшот, claim, health-отчёт или аудит.

## Официальные файлы

Импорт требует:

1. файл допустимого расширения;
2. официальный URL;
3. примечание о лицензии/условиях использования;
4. дату версии файла;
5. явное подтверждение человеком, что файл и лицензия проверены.

| Источник | Формат | Основные столбцы |
|---|---|---|
| ВАК | XLSX | название журнала, ISSN, группа К1/К2/К3, шифры специальностей |
| Scopus source/discontinued | CSV | название, ISSN, статус, годы покрытия |
| SJR | CSV | название, ISSN, год, SJR, квартиль, предметная область |
| Белый список/РЦСИ | CSV/XLSX | название, ISSN, уровень 1–4 |
| Hijacked-сигналы | CSV/JSON/XLSX | название, ISSN, домен, подлинный домен, URL доказательства |
| WoS/MJL | CSV/XLSX | название, ISSN, статус, индекс/коллекция |

Контрольные суммы ISSN проверяются. Некорректные строки не создают claims, но остаются в отчёте импорта. Сигнал hijacked сохраняется как доказательственный сигнал с пометкой о необходимости ручной проверки, а не как бинарный ярлык.

### CLI

```powershell
python backend/scripts/publication_sync.py --source crossref --doi 10.1234/example
python backend/scripts/publication_sync.py --source openalex --issn 2219-0279
python backend/scripts/publication_sync.py --source cbr --currency USD --currency EUR
python backend/scripts/publication_sync.py --source vak-list --file VAK.xlsx `
  --source-url https://vak.minobrnauki.gov.ru/... --release-date 2026-11-28 `
  --license-note "Официальный файл; внутреннее использование" --verified
```

`--release-date` обязателен: система не подставляет текущую дату вместо даты официальной версии. CLI проверяет размер файла до чтения.

## Недельная проверка discontinued/hijacked

Юниты:

- `deploy/systemd/publication-sources-weekly.service`
- `deploy/systemd/publication-sources-weekly.timer`

Таймер запускает `publication_sync.py --weekly-files`. Скрипт **не скачивает сайты**. Он импортирует только заранее проверенные файлы, перечисленные в `.env`, и только при `PUBLICATION_WEEKLY_FILES_VERIFIED=true`.

```dotenv
PUBLICATION_WEEKLY_FILES_VERIFIED=false
SCOPUS_DISCONTINUED_FILE=
SCOPUS_SOURCE_URL=
SCOPUS_SOURCE_LICENSE=
SCOPUS_SOURCE_RELEASE_DATE=
HIJACKED_SIGNALS_FILE=
HIJACKED_SIGNALS_URL=
HIJACKED_SIGNALS_LICENSE=
HIJACKED_SIGNALS_RELEASE_DATE=
```

Если файл или разрешение не заданы, создаётся `skipped`-запуск с понятной причиной. Production-claims не синтезируются.

## Идемпотентность и provenance

- Повтор последнего наблюдения с тем же `(source_id, request_url, content_hash)` является no-op.
- Снапшот является наблюдением, а не уникальным хешем: последовательность A→B→A создаёт третье наблюдение и снова активирует A, сохраняя историю B.
- Claim уникален по `(entity_type, entity_id, field, source_id, snapshot_id)`.
- При новом значении прежний claim того же источника помечается `superseded`, но не удаляется.
- Для проверенного полного ответа API или файлового перечня без ошибок исчезнувшие поля/журналы тоже помечаются `superseded`; частичный файл, отдельная cursor-страница и ответ без ожидаемого идентификатора не снимают активные claims.
- Разные источники создают видимый конфликт; resolver M1 не «заглаживает» его. Ручной override действует только пока его claim активен; после его замены конфликт открывается снова.
- Дифф хранит добавленные, удалённые и изменённые пути; полное тело остаётся в снапшотах.
- Повтор последнего файла не создаёт новую запись импорта, снапшот или claims.
- Снапшот, дифф и claims одной страницы/файла сохраняются одной SQLite-транзакцией.
- Даты получения нормализуются в UTC; будущие даты отклоняются, а «последний» снапшот определяется по реальному моменту времени, не по тексту часового пояса.

## Миграция и резервное копирование

Перед выкладкой примените `011_publication_source_etl.sql` штатным механизмом `run_migrations()` и создайте резервную копию SQLite. DDL и запись `schema_migrations` выполняются одной транзакцией: сбой откатывает и перестройку таблицы снапшотов, и marker. После выкладки проверьте:

```bash
curl -fsS http://127.0.0.1:8083/api/health
systemctl is-active registry8083
systemctl list-timers publication-sources-weekly.timer
```

В production не загружайте тестовые файлы и не создавайте тестовые claims. Реальные пользователи, ключи и официальные файлы добавляются отдельно владельцем.
