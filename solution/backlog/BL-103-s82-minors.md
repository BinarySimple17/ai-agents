# BL-103 — Minor ревью S82: изоляция freshness-тестов и мёртвый заголовок снимка

- **Статус:** закрыт (2026-12-09, S87: fixture восстановления снимка, мёртвый заголовок удалён; п.3 — по условию внешнего источника)
- **Дата:** 2026-12-08
- **Сессия-источник:** S82 (code-reviewer, фикс-волна d9e4a52..c96106d: 0C/0I после фиксов; Minor)
- **Приоритет:** P3
- **Назначение:** при следующей правке `source_snapshot_reader`/`snapshot_columns_catalog`

## Что обнаружено

1. **Freshness-интеграционные тесты пишут в `DEFAULT_DS_ID`.** `PgSnapshotCatalogReader`
   намеренно принимает только `DEFAULT_DS_ID` (`require_default_ds_id`), поэтому тесты
   `test_stale_gate_*` используют боевой ds_id и оставляют complete-снимки/строки в
   dev-БД (S82-регресс C1 чистит свои `incomplete`-строки в `finally`). Варианты: тестовая
   фикстура «снимок dev-БД до/после» с восстановлением, либо параметр `ds_id` в reader
   с явным allowlist только для тестов.
2. **Мёртвый дубль заголовка снимка.** `SourceSnapshotReader.read_current_header`
   и `SourceSnapshotHeader` не вызываются: тот же SQL живёт в
   `snapshot_columns_catalog._SNAPSHOT_STATE_SQL`. `SnapshotWriteResult.reconciliation_payload`
   тоже не вызывается. Удалить или свести к одному месту (single-source-of-truth).
3. **Таймаут живой пробы = `capability_check_timeout_s` (5 с).** Для внешнего источника
   ADR-011 интроспекция может регулярно не укладываться → fail-open `unknown` на каждом
   цикле. При подключении SAP-источника — отдельный порог (Settings) и решение по
   бюджету пробы.

## Закрытие

1. Freshness-тесты больше не оставляют следов в боевом `DEFAULT_DS_ID`: фикстура
   `default_snapshot_preserved` (`test_source_catalog.py`) запоминает снимки и
   флаги `is_current` до теста, после — удаляет только созданные тестом строки
   (дочерние уходят каскадом) и возвращает прежние флаги. Применена к четырём
   тестам, писавшим боевой ds_id (три `test_stale_gate_*` и
   `test_incomplete_snapshot_resolves_after_successful_ingest`).
2. Мёртвый дубль заголовка удалён: `SourceSnapshotHeader`, `read_current_header`,
   `_CURRENT_HEADER_SQL`, `_json_object` (тот же SQL живёт в
   `snapshot_columns_catalog._SNAPSHOT_STATE_SQL`) и
   `SnapshotWriteResult.reconciliation_payload` — у каждого не было вызовов.
3. Таймаут живой пробы = `capability_check_timeout_s` (5 s) остаётся: отдельный
   порог нужен при подключении внешнего источника (ADR-011), тогда же — решение
   по бюджету пробы. Сейчас внешнего источника нет, вводить настройку без
   потребителя — преждевременно.

Проверки: 4 freshness-теста passed; `test_source_snapshot.py` 24 passed;
`ruff check`/`format` чистые.
