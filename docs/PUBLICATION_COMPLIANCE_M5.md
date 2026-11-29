# Compliance публикаций (M5)

Модуль встроен в текущий реестр: SQLite, FastAPI, React/Vite и systemd. Требования журналов — версионированные данные YAML/JSON, связанные с provenance claim/snapshot. Внешние LLM не используются.

## Возможности

- 37 детерминированных типов правил: объём, аннотация, ключевые слова, язык, ссылки, DOI, ORCID, funding/conflict/data/ethics, анонимизация, рисунки/таблицы, формат, лицензия, APC, ВАК, индексация, стиль ссылок, IMRaD, УДК/JEL и др.
- Парсеры DOCX, PDF, TXT и TEX.
- Проверка DOI через официальный Crossref REST API с retry/rate limit и provenance-снапшотами.
- Заглушка Антиплагиата.ВУЗ: возвращает `manual`, не выдумывает процент сходства.
- Отчёт `blocker/warning/info/manual` с evidence, fix_hint, источником, датой и claim/snapshot.
- Разные наборы требований дают разные отчёты для одной версии рукописи.

## Требования журнала

В карточке журнала раздел **«Требования журнала»**:

1. выбрать source claim журнала;
2. указать версию и название;
3. вставить JSON-массив или YAML с `rules`;
4. создать черновик;
5. проверить и опубликовать.

Пример JSON:

```json
[
  {"id":"words","type":"word_count_min","params":{"min":5000},"source_quote":"Verified minimum word count"},
  {"id":"keywords","type":"keywords_min","params":{"min":5},"source_quote":"Verified keyword count"},
  {"id":"doi","type":"doi_valid","params":{"max_dois":20},"source_quote":"References must contain valid DOIs"},
  {"id":"conflict","type":"conflict_required","source_quote":"Conflict declaration required"}
]
```

Пример YAML:

```yaml
rules:
  - id: words
    type: word_count_min
    params: {min: 5000}
    source_quote: "Объём статьи не менее 5000 слов"
```

`source_quote` сохраняется в каждом срабатывании. Общий source URL/claim/snapshot наследуется от выбранного claim.

## Запуск проверки

В карточке рукописи раздел **Compliance**:

- выбрать версию;
- выбрать опубликованный набор требований текущего журнала;
- запустить проверку;
- открыть текущий или предыдущий отчёт.

`passed=false`, если есть хотя бы один blocker `fail`. `manual_review` означает отсутствие blocker-ошибок, но наличие проверок, требующих человека/внешнего адаптера.

## API

- `GET /api/publication-cycle/compliance/rule-types`
- `POST/GET /api/publication-cycle/compliance/journals/{journal_id}/requirements`
- `GET /api/publication-cycle/compliance/requirements/{set_id}`
- `POST /api/publication-cycle/compliance/requirements/{set_id}/publish`
- `POST/GET /api/publication-cycle/compliance/manuscripts/{id}/compliance`
- `GET /api/publication-cycle/compliance/reports/{report_id}`

Просмотр отчётов доступен создателю, соавторам, руководящим ролям и пользователям с доступом к связанному проекту. Управление наборами — секретарь, проректор, ректор, совет или администратор.

## Provenance

Каждая проверка хранит:

- `requirement_set_id` и версию;
- `source_claim_id`, `source_snapshot_id`, URL и название источника;
- `rule_source_quote`;
- evidence и fix_hint;
- время проверки.

DOI-проверка создаёт отдельный Crossref snapshot/claim `doi_validation`. HTTP 404 считается невалидным DOI; сетевая ошибка даёт `manual`, а не ложный blocker.

## PDF

Если установлен `pypdf`, используется он. Без пакета работает минимальный fail-closed парсер текстовых PDF (потоки Tj). Сканированные/зашифрованные/сложные PDF без извлекаемого текста возвращают понятную ошибку и требуют OCR или текстовую версию.

## Ограничения

- Антиплагиат.ВУЗ не подключён: адаптер заглушка.
- Нет внешнего LLM и отправки рукописей наружу.
- Production не наполняется тестовыми наборами требований или отчётами.
