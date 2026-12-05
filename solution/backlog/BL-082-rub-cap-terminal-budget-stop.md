# BL-082 — Терминал при исчерпании ₽-капа внутри узла: `fail` вместо `budget_stop`

- **Статус:** закрыт (S63, 2026-12-05)
- **Дата:** 2026-12-04
- **Сессия-источник:** S57 (сборка артефакта ДЗ-06; наблюдение живого прогона)
- **Приоритет:** P2 (контракт исхода S15: `budget_stop` + `incomplete`; сейчас пользователь
  получает вводящий в заблуждение текст «переформулируйте вопрос»)
- **Назначение:** S63 (сопроводительная мини-волна, план 2026-12-05)
  с выпускной (BL-071/ADR-008 — потоковый слой не связан)

## Что обнаружено

Сценарий: цены ролей ненулевые, `BUDGET_PER_REQUEST_RUB` ниже стоимости первого вызова
(env-override, `.env` не правился). После первого LLM-вызова (clarify, 0.09 ₽) адаптер
`openai_provider._guard_budget` отказывает в следующем вызове (`llm.budget_stop`), и
`plan_joins` превращает отказ в план-ошибку: терминал прогона — `fail` с пользовательским
текстом «Не удалось построить план соединения… переформулируйте его» (см.
`hw-06/run-budget-rub-stdout.txt`, `run-budget-rub-stderr.txt`).

FSM-гвард `routing.llm_guard` проверяет `state.budget_used["rub"]`, но в state его пишут только
`interpret_result_node` и `degrade_node`; после `clarify`/`plan_joins` ключ ещё пуст —
поэтому ребро в `plan_joins` кап не видит, а ошибка адаптера доходит внутрь узла.

Канон (S15/state-agent): сработавший кап — терминал `budget_stop` с `incomplete=true`
(частичный ответ не выдаётся за полный). Проверенный контур `FSM_MAX_LLM_CALLS=1` работает
корректно: `run-budget-stdout.txt`/`run-budget-trace.txt` — `status=budget_stop`,
`incomplete=t`.

## Почему вне скоупа сессии

S57 — сессия сборки артефакта: без кода продукта (D-037). Правка требует ревью-контура и
решения о едином источнике ₽-учёта в state (писать `budget_used.rub` из каждого LLM-узла vs
поднимать `BudgetExceededError` до `diagnose_error`/`llm_guard`).

## Закрытие (заполняется при закрытии)

**Закрыт S63 (2026-12-05)** по ruling R1 ARCH-GATE S63 (architect canon-check):
вариант **A** (R6 S15) + типизированный отказ адаптера. Сделано:
- снапшот `budget_used.rub = budget_guard.spent_rub()` пишут все LLM-узлы
  (`clarify_node`, `plan_joins_node`, `generate_sql_node`, `diagnose_error_node`
  — `budget_guard` в фабриках узлов, сборка в `composition/container.py`);
- `BudgetExceededError` различается сервисами `clarify`/`plan_joins` (до
  `LLMProviderError`) → типизированный исход `BUDGET_STOP` (enum) → узел ставит
  флаг `budget_exceeded` → одна ветка `make_guarded_route` → `terminal_budget_stop`;
  отказ до вызова не засчитывается как LLM-вызов (note canon-check);
- `incomplete=true` — терминальный маркер `graph.py` (не менялся); контур
  `FSM_MAX_LLM_CALLS` не тронут;
- вариант B (исключение наверх) отклонён: ADR-002:88, `fallback_state` теряет
  частичный state;
- регрессы: сервисные (clarify: кап до вызова / между M1-попытками; plan_joins:
  между M1-попытками; негатив «M1 исчерпан без капа → по-прежнему fail») и
  graph-level (`clarify`/`plan_joins` → `budget_stop` + `incomplete`);
- попутно: docstring `ports/llm_provider.py` (BudgetExceededError → budget_stop).

Ревью-цепочка и доказательство red→green — отчёт S63.
