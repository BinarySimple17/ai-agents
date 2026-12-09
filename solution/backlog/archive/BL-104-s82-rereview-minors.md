# BL-104 — Minor re-review S82: throttle /readyz-пробы, алерт UNKNOWN, payload ingest-логов

- **Статус:** закрыт (2026-12-09, S87: throttle /readyz и гейта, отдельное событие probe_error, console-payload)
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

## Закрытие

1. `/readyz` при блокирующем вердикте больше не делает полную пробу на каждый
   запрос: `SourceFreshnessMonitor.refresh_throttled()` — не чаще
   `PROBE_THROTTLE_S` (10 s, именованная константа с обоснованием); в окне
   отдаётся последний вердикт. Первый вызов после старта пробу выполняет.
2. `snapshot_blocked()` перепроверяет блокирующий вердикт тем же throttle —
   после внешнего `make ingest-source-catalog` прогон разблокируется без
   перезапуска `agent-api` и без пробы на каждый `/ask` (runbook §5 обновлён).
3. Fail-open UNKNOWN живой пробы — отдельное событие
   `source_catalog.probe_error` (порт: `EVENT_SOURCE_CATALOG_PROBE_ERROR`,
   WARNING): алерт `AgentSourceCatalogNotReady` ловит только блокирующие
   `stale|incomplete|unavailable|refused`, сбой пробы при работающих прогонах
   его больше не поднимает (комментарий в `alerts.yml`).
4. Console-формат печатает payload события: `ConsoleFormatter` дописывает
   `record.fields` (`status`, `reason`, `classes`, …) к строке — observability
   §2.2 обещала payload, стоковый `Formatter` его терял.

Проверки: `test_source_freshness.py` 15 passed (включая throttle и событие),
`test_json_logging.py` 8 passed (console-payload), `test_agent_api_unit.py`
42 passed, freshness-интеграция 4 passed, compose/alerts-тесты 37 passed;
`docs/observability.md` v1.22 + `onboarding-kit.md` §5.
