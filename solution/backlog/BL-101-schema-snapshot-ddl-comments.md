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

Осознанное отклонение (снимок-DDL-fidelity вне минимального контура, R7): DDL-доки
строятся из снимка, регрессионный тест подтверждает корректную сборку без
комментариев. Возврат описаний — отдельной ревизией.

## Критерий закрытия

Вариант (a): аддитивная business-ревизия с `COMMENT ON TABLE/COLUMN` и ingest
читает `obj_description`/`col_description` в `columns`/`ddl`; либо (b) решение
владельца принять потерю с записью в канон.
