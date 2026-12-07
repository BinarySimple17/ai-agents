# BL-104 — Minor re-review S82: throttle /readyz-пробы, алерт UNKNOWN, payload ingest-логов

- **Статус:** открыт
- **Дата:** 2026-12-08
- **Сессия-источник:** S82 (code-reviewer, re-review фикс-волны `d9e4a52..c96106d`: Yes 0C/0I/5M)
- **Приоритет:** P3
- **Назначение:** при следующей правке `SourceFreshnessMonitor`/observability

## Что обнаружено

1. **`/readyz` при блокирующем вердикте делает полную пробу на каждый запрос.**
   `composition/runtime.py:276` — два соединения + интроспекция без минимального
   интервала; конкурентные опросы стоят в очереди `_refresh_lock`. Сделать throttle
   (не чаще N секунд) или single-flight с возвратом последнего отчёта.
2. **`snapshot_blocked()` не перепроверяет вердикт.** После ingest `/ask`
   разблокируется, только когда кто-то опросит `/readyz` (обновляет общий latest) или
   истечёт цикл 30 мин; runbook onboarding §5 это фиксирует. Вариант: тот же throttled
   re-check в `snapshot_blocked()` или фоновая инвалидация после ingest (внешний
   процесс → сигнала нет).
3. **Алерт `AgentSourceCatalogNotReady` ловит fail-open `UNKNOWN`.**
   `source_catalog.unavailable` теперь эмитится и при `probe_error`, когда `/readyz`
   = 200 и прогоны идут. Либо отдельное событие `source_catalog.probe_error`, либо
   исключить fail-open из «не готов»-алерта (и оставить отдельный сигнал).
4. **Ingest-логи в console-формате не печатают payload.** `JsonLogTracer` пишет через
   plain `logging.Formatter`, `extra fields` (`verdict/classes`) не рендерятся —
   observability §2.2 обещает payload. Либо JSON по умолчанию для ingest, либо
   formatter с полями.
