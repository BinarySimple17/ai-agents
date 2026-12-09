# BL-100 — Точность DDL-текста: typmod, identity и CHECK-предикаты в снимке

- **Статус:** закрыт 2026-12-09 (S89: снимок v2 — typmod/identity/CHECK, интроспекция и рендер)
- **Дата:** 2026-12-07
- **Сессия-источник:** S80 (ARCH-GATE canon-check, R1 — «отложено в backlog»)
- **Приоритет:** P3
- **Назначение:** следующая ревизия снимка/интроспекции (волна 3+ или при внешнем источнике)

## Что обнаружено

Снимок `agent_source_columns` хранит `information_schema.columns.data_type` без
typmod (`numeric`, а не `numeric(12,2)`; `character varying` без длины), не хранит
identity и `pg_get_constraintdef` для CHECK. Поэтому DDL-доки S80 честно теряют:
точность типов, `GENERATED ALWAYS AS IDENTITY`, предикаты CHECK (допустимые
значения). Не-скалярные типы деградируют до `ARRAY`/`USER-DEFINED` (на демо-схеме
не проявляется, на внешнем источнике — да). Потери компенсированы сидом `agent_source_descriptions`
(`ctrl_0006_desc_seed`) и явно зафиксированы тестом, но для внешнего источника
кураторский сид недоступен.

## Предлагаемое решение

1. Интроспекция: `format_type(a.atttypid, a.atttypmod)`, `a.attidentity`,
   `pg_get_constraintdef(con.oid)` для `contype='c'` — в новую ревизию снимка
   (новая control-миграция, `revision_prefix` fingerprint поднять).
2. Рендер: тип из нового поля; identity — суффикс в колонке; CHECK — только
   после проверки ACL (предикат может упоминать другие колонки своей таблицы —
   guard должен остаться по таблицам, не по колонкам).
3. Расширить frozen-оракул теста S80: потери уменьшаются, список обновить.

## Почему вне скоупа S80

R1 ARCH-GATE S80: схему снимка не расширяем (D-028), волна 2 закрывает переход
DDL-доков на снимок; точность — отдельная ревизия с миграцией и каноном.

## Затронутые файлы

`source_introspector.py`, `source_snapshot_writer.py`, `ctrl_0003/ctrl_0004`
(новая ревизия), `knowledge_sources.snapshot_ddl_documents`, ER/ADR-013.
