# Финансирование APC (M7)

Модуль встроен в текущий реестр: SQLite, FastAPI, React/Vite, systemd. Внешние LLM и автоматические платёжные действия не используются.

## Назначение

Рассчитать, чем покрывается APC журнала:

- базовый APC и его конвертация в RUB по курсу ЦБ из M6;
- waiver из claim журнала;
- transformative agreement из claim журнала;
- потолок выбранного гранта/конкурса.

`funding_max` гранта — это **потолок конкурса**, а не подтверждённый остаток бюджета. Система не утверждает оплату и не создаёт платёжных поручений.

## Правила расчёта

1. APC берётся только из применимой конвертации M6. Без курса результат `unknown`.
2. Waiver и agreement читаются только из claims с source/snapshot.
3. Поддерживаются `full`, числовой процент и dict с `percent`/`discount_percent`; текстовое «по согласованию» даёт `manual_review`.
4. `net = gross × (1 − сумма процентов)`; сумма процентов ограничена 100%.
5. Потолок гранта переводится в RUB по курсу ЦБ. Без курса или `funding_max` результат `manual_review`.
6. Решения: `covered`, `within_budget`, `over_budget`, `unknown_budget`, `unknown`, `manual_review`.

## API

`GET /api/publication-cycle/journals/{journal_id}/finance/quote?grant_id=...`

Ответ содержит gross/waiver/agreement/net, claim id, источник, дату, grant ceiling и причину решения.

## Парсер финансовых данных

`POST /api/publication-cycle/finance/import/preview` принимает CSV/JSON до 5 МБ и только показывает нормализованные строки и ошибки. Записи в БД не выполняются.

Поддерживаемые поля CSV:

- `issn`, `field` (`waiver` или `transformative_agreement`);
- waiver: `full=true` либо `percent` 0–100;
- agreement: `discount_percent` 0–100, опционально `agreement_id`, `funder`, `valid_until`;
- ISSN проверяется по контрольной сумме; ошибки строк возвращаются с номером строки.

После проверки человек создаёт claims с source/snapshot; preview сам provenance не подменяет.

## Ограничения

- Нет фактического учёта уже потраченного бюджета.
- Нет автоматического запроса waiver у издателя.
- Нет платежей, счетов и бухгалтерских проводок.
- Production не наполняется тестовыми грантами, waiver и курсами.

## Проверки

`backend/tests/test_publication_finance_m7.py`.
