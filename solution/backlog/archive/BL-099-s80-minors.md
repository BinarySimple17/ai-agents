# BL-099 — Minor ревью S80: второй reader реестра и инвариант source_ref

- **Статус:** закрыт (2026-12-09, S87: второй reader удалён, инвариант source_ref задокументирован, п.3 → BL-101)
- **Дата:** 2026-12-07
- **Сессия-источник:** S80 (code-reviewer, «With fixes» 0C/2I/7M; Important 1–2 закрыты фикс-волной)
- **Приоритет:** P3
- **Назначение:** при следующей правке индексатора/реестра источников

## Что обнаружено

1. **Второй читатель реестра в production-модуле.** После S80
   `business_tables_from_catalog(dsn)` (`infrastructure/memory/knowledge_sources.py`)
   не вызывается production-кодом: composition использует `declared_scopes`.
   Функция осталась ради `tests/integration/test_vector_memory.py` — это второй
   способ читать `agent_data_sources` (R5 плана: «третьего читателя нет»).
   Решение: перевести тест на `declared_scopes`/скоуп и удалить функцию, либо
   явно пометить её тест-хелпером (перенос в тестовый модуль).
2. **`source_ref = ddl:{table}` без схемы.** При нескольких схемах с одноимёнными
   таблицами upsert по `source_ref` молча перезапишет один документ другим.
   Инвариант «одна схема источника» зафиксирован в ADR-013 §4a.6 R1 до
   multi-source routing (R9, ADR-011 §4.5); при вводе `ds_id`/схемы в адресацию
   документов — ревизия формата `source_ref` (влияет на bench/тесты/фильтры).
3. **Guard по `\b`-именам таблиц.** Колонка, чьё имя совпадает с другой таблицей
   реестра (например, колонка `orders` в чужой таблице), уронит индексацию —
   унаследованная fail-closed семантика C1, не регрессия S80. Пересмотреть вместе
   с BL-101 (политика подавления текста).

## Почему вне скоупа S80

Пункты не меняют поведение S80: инвариант одной схемы действует до multi-source,
второй reader — тестовый долг, guard-семантика унаследована с S06/S26.

## Затронутые файлы

`knowledge_sources.py`, `tests/integration/test_vector_memory.py`,
`ADR-013 §4a.6 R1`, `pgvector_store` (формат `source_ref`) — при ревизии.

## Закрытие

1. Второй reader удалён: `business_tables_from_catalog` больше нет;
   `test_vector_memory::test_real_corpus_leaks_no_tables_outside_rights` читает
   каталог тем же путём, что production, — `PgPermissionStore.data_catalog()`
   (allowlist_provider композита). Третьего способа читать `agent_data_sources`
   нет.
2. Инвариант «одна схема источника» (ADR-013 §4a.6 R1) зафиксирован
   комментарием у `source_ref=f"ddl:{table_name}"`: при вводе `ds_id`/схемы
   формат получает ревизию, иначе upsert молча перезапишет одноимённую таблицу.
3. Guard по `\b`-именам пересматривается вместе с BL-101 (S90) — запись
   дополнена ссылкой, чтобы политика подавления не ослабила fail-closed.

Проверки: targeted `test_vector_memory` + `test_knowledge_sources` — 16 passed;
`ruff check` чистый.
