# BL-101 — DDL-комментарии business-baseline не переносятся в снимок схемы

- **Статус:** открыт
- **Дата:** 2026-12-18
- **Сессия-источник:** S11003 (ARCH-GATE R7)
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

## Критерий закрытия

Вариант (a): аддитивная business-ревизия с `COMMENT ON TABLE/COLUMN` для демо-таблиц
(ingest уже читает `col_description` в `columns`/`ddl`/хэш); либо (b) решение
владельца принять потерю с записью в канон.
