# BL-097 — Minor ревью S76: границы остановки пробы и дубли дефолтов

- **Статус:** закрыт (2026-12-09, S87: bound stop() из Settings, statement_timeout реестра, пины дефолтов, порядок close(), JSON-лог сентинел)
- **Дата:** 2026-12-06
- **Сессия-источник:** S76 (code-reviewer, «With fixes» 0C/2I/11M; Important закрыты фикс-волной)
- **Приоритет:** P3
- **Назначение:** при следующей правке capability-check / persistence-адаптеров

## Что обнаружено

1. **`_SHUTDOWN_JOIN_TIMEOUT_S = 40.0` — деградационный порог, не гарантия.**
   Комментарий исправлен, но bound не выводится из Settings: при
   `CAPABILITY_CHECK_TIMEOUT_S=30` поток может пережить `close()` (7 SELECT'ов ×
   statement bound + connect). Поток daemon — процесс завершится, но тест на
   порядок «stop до telemetry.shutdown» отсутствует.
2. **Периодическая загрузка allowlist без `statement_timeout`.**
   `PgPermissionStore.data_catalog()` открывает planner-соединение только с
   `connect_timeout`; зависший запрос реестра блокирует поток пробы и join в
   `close()`. Дать session `statement_timeout` (тем же
   `capability_check_timeout_s`) или bounded-хелпер.
3. **Дубли дефолтов:** `_DEFAULT_PROBE_TIMEOUT_S = 5.0` в адаптере и
   `capability_check_timeout_s = 5.0` в Settings; `interval_s = 60.0` в мониторе
   и `capability_check_interval_s = 60`; `le=30` в Settings дублирует
   `STATEMENT_TIMEOUT_S`. Свести к одному источнику или закрепить тестом равенства.
4. **Нет регрессионного теста порядка `AppRuntime.close()`:** проверено, что
   `monitor.stop()` останавливает поток, но не что runtime останавливает монитор
   до `telemetry.shutdown()` (R2).
5. **Сентинел секретов:** `/readyz` и события покрыты, JSON-лог (`JsonLogTracer`)
   отдельной проверкой не покрыт — литерал R8 просил и его.

## Почему вне скоупа S76

Пункты 1–3 — границы/дефолты без изменения поведения на стенде; 4–5 — усиление
регрессионной сетки. Important-находки (тихий `capability.unavailable`,
RLS-дрейф вне `overall`) закрыты в S76 с тестами; здесь — только полировка.

## Затронутые файлы

`src/text_to_sql_agent/composition/capability.py`,
`src/text_to_sql_agent/infrastructure/persistence/pg_permission_store.py`,
`src/text_to_sql_agent/config/settings.py`, `src/tests/`.

## Закрытие

1. `_SHUTDOWN_JOIN_TIMEOUT_S=40` заменён выводом из Settings:
   `shutdown_join_bound_s(capability_check_timeout_s)` = `CONNECT_TIMEOUT_S`
   (10) + 7 проверок пробы (`_PROBE_STATEMENTS`) × bound; composition передаёт
   значение явно, дефолт монитора — тот же вывод от 5 s (только тестовая
   сборка). При `CAPABILITY_CHECK_TIMEOUT_S=30` поток больше не переживает
   `close()` без ожидания.
2. `PgPermissionStore._connection()` ставит `SET LOCAL statement_timeout`
   канона канала (`STATEMENT_TIMEOUT_S`) на все четыре planner-чтения
   (`settings_versions`, `fetch_rights`, `data_sources`, `data_catalog`) —
   зависший SELECT реестра не держит поток пробы и `close()`.
3. Дубы дефолтов запинены unit-тестом `test_capability_defaults.py`: дефолт
   адаптера пробы = Settings = дефолт композита (5.0), `interval_s` монитора =
   `capability_check_interval_s` (1800), `le=30` Settings = `STATEMENT_TIMEOUT_S`
   (вынесено в `CAPABILITY_TIMEOUT_MAX_S` с комментарием о копии — config не
   импортирует application).
4. Регресс порядка `AppRuntime.close()`: `test_runtime_close_stops_monitors_before_telemetry`
   (оба монитора до `telemetry.flush/shutdown`).
5. Сентинел в JSON-логе: `test_failed_probe_does_not_leak_dsn_sentinel` теперь
   идёт через `TeeTracer` с реальным `JsonLogTracer` — сентинел не попадает ни
   в события, ни в JSON-строку, ни в `/readyz`.

Проверки: `test_capability_defaults.py` 4 passed; `test_capability_check.py`
5 passed; unit-корпус capability/json/settings/agent_api 128 passed;
`ruff check` + `lint-imports` (10 contracts) чистые.
