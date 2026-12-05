# BL-019 — Step-флаги: продакшен-guard и тест держат независимые литералы

- **Статус:** закрыт (2026-12-05, S66: единый источник имён)
- **Дата:** 2026-11-22
- **Сессия-источник:** re-review fix-волны S14 (2026-11-22, «Ready to merge: Yes», Minor)
- **Приоритет:** P3 (косметика robustness; не блокер)
- **Зона:** S14 → S17 (шаговый контур подключит потребителя)

<!-- Шапка нормализована под шаблон S40 (2026-11-27): была в старом формате без строки «Статус:» — при закрытии make archive её бы не перенёс (латентный дефект того же класса, что BL-016). -->

## Контекст

Guard probe `_STEP_LOOP_FLAGS` (application/services/execute_sql_node.py:58-60) —
литеральный frozenset имён step-флагов; тест-кортеж `_STEP_FLAG_NAMES`
(tests/unit/test_execute_sql_node.py:29) — независимый литерал. Parity-тест
(S14, ревью Minor-1) гвардит копию В ТЕСТЕ против routing.FLAG_STEP_*: при
переименовании значения в routing dev обновит тест-кортёж, тест позеленеет,
а продакшен-frozenset молча разойдётся — probe сработает в шаговом контуре S17.

## Закрытие

S66: `execute_sql_node.STEP_FLAG_NAMES` — единственный источник имён в application,
`_STEP_LOOP_FLAGS = frozenset(STEP_FLAG_NAMES)`; тест импортирует кортёж и сверяет
его с `routing.FLAG_STEP_*` (импорт orchestration в application не добавлен —
граница слоёв, `lint-imports`: 10 kept / 0 broken). Тест узла: 21 passed.
