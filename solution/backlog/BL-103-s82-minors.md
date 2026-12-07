# BL-103 — Minor ревью S82: изоляция freshness-тестов и мёртвый заголовок снимка

- **Статус:** открыт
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
