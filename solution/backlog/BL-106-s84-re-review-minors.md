# BL-106 — Minor S84: overload-устойчивость проверки `proconfig`, сужение `except` пробы свежести

- **Статус:** открыт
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
