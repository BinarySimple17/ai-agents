# BL-101 — DDL-комментарии business-baseline не переносятся в снимок схемы

- **Статус:** **закрыт 2026-12-18 (S11014)**
- **Дата:** 2026-12-18
- **Сессия-источник:** S11003 (ARCH-GATE R7)
- **Сессия-закрытие:** S11014
- **Приоритет:** P2

## Что обнаружено

`make ingest-schema` строит `agent_schema_snapshot.ddl` из `information_schema.columns`
под `agent_ro` (рендер без FK); inline-комментарии `-- …` из
`src/migrations/business/versions/20261218_0001_business_baseline.py` в БД не
хранятся как SQL-комментарии и в снимок не попадают. DDL-документы знаний после
S11003 теряют пояснения (`orders.campaign_id — вне кампаний`, `employees.salary —
PII-колонка` и т.п.).

## Решение S11003

Осознанное отклонение (снимок-DDL-fidelity вне минимального контура, R7): inline-комментарии
`--` из миграционного файла в БД как SQL-комментарии не хранятся и теряются; DDL-доки
строятся из снимка. Уточнение после ревью S11003 (R8): `col_description` из
`COMMENT ON` читается ingest-ом, попадает в `columns`/`ddl` и входит в `revision_hash`,
поэтому добавление `COMMENT ON` в business-ревизию уже даст описания в снимке без
правки ingest-а; регрессионный тест `test_comment_drift_changes_revision_and_is_ingested`
это фиксирует. Возврат комментариев baseline — отдельной ревизией.

## Решение S11014

Выбран вариант (a): business-ревизия `src/migrations/business/versions/20261218_0002_business_comments.py`
(`biz_0002_comments`, down `biz_0001_baseline`) задаёт `COMMENT ON TABLE` для 7 демо-таблиц и
`COMMENT ON COLUMN` для `orders.campaign_id` и `employees.salary`; downgrade — явный `IS NULL`.
Ingest читает `obj_description` и `col_description`, описания входят в `columns`/`ddl`/`revision_hash`;
`ddl_documents` выводит табличное описание в заголовке `[таблица: T] <описание>` (ACL-guard проверяет
и его); comment-only дрейф покрыт unit/integration-тестами. Inline-комментарии `--` из baseline
в БД не хранятся — их смысл перенесён в `COMMENT ON`.

## Критерий закрытия (выполнен)

Вариант (a) реализован; проверка — `test_split_migrations.py` (upgrade → downgrade -1 → upgrade),
`test_schema_ingest.py`, `test_schema_ingest_db.py`, `test_knowledge_sources.py`.
