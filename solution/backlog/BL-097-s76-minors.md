# BL-097 — Minor ревью S76: границы остановки пробы и дубли дефолтов

- **Статус:** открыт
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
