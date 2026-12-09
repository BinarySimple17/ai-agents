# BL-106 — Minor S84: overload-устойчивость проверки `proconfig`, сужение `except` пробы свежести

- **Статус:** закрыт (2026-12-09, S87: ключ proconfig — сигнатура; except пробы сужен до ожидаемых сбоев)
- **Дата:** 2026-12-09
- **Сессия-источник:** S84 (scoped re-review `ec9b3b3..8cb601a`, 0C/0I/3M)
- **Приоритет:** P3
- **Назначение:** при следующей правке CI-гейта/активации или тестов рёбер (не блокирует закрытие feat-038)

## Что обнаружено

1. `src/tests/integration/test_edge_ci_gate.py::test_activation_function_privileges`
   собирает `proconfig` в `dict` по `proname`: при будущем overload функции
   (`agent_activate_edge(other_signature)`) строки свернутся и проверка станет
   неполной. Надёжнее ключ `regprocedure`/`oid` вместо `proname`.
2. `composition/edge_ci.py::EdgeActivator.activate` ловит `Exception` от пробы
   свежести (зеркалит `_freshness_check` гейта): программная ошибка (например,
   `AttributeError` после правки порта) превращается в `freshness_unavailable`,
   маскируя дефект. При расширении пробы — сузить до
   `(psycopg.Error, OSError, RightsUnavailableError)` либо логировать тип.
3. Неточность формулировки комментария о `ROLLBACK`/temp-таблицах в регрессе
   temp-shadow — исправлена в S84 (коммит `8cb601a`); запись оставлена для истории
   триажа.

## Закрытие (заполняется при закрытии)

[что решили и куда: реализовано / отказано: причина / перенесено]

## Закрытие

1. `test_activation_function_privileges` группирует `proconfig` по сигнатуре
   (`proname(identity_args)`), а не по `proname`: перегрузка функции даёт
   отдельный ключ, и проверка не сворачивается. Добавлены assert на три ключа
   и на одинаковый `search_path=pg_catalog`.
2. `EdgeActivator.activate` и `_freshness_check` ловят только ожидаемые сбои
   пробы — `_FRESHNESS_PROBE_ERRORS = (psycopg.Error, OSError,
   RightsUnavailableError, SourceSnapshotReadError)`. Прочие исключения
   (например, `AttributeError` после переименования метода порта) падают громко,
   а не маскируются под `freshness_unavailable`; регресс
   `test_programming_error_in_probe_propagates` (событие refused не пишется).
   `ExplodingFreshness` в тесте теперь бросает `SourceSnapshotReadError` —
   ожидаемый класс, а не голый `RuntimeError`.
3. Формулировка комментария о `ROLLBACK`/temp-таблицах исправлена ещё в S84
   (`8cb601a`) — в этой сессии ничего не требовалось.

Проверки: edge-unit 69 passed; `test_activation_function_privileges` passed;
`ruff check`/`format` чистые.
