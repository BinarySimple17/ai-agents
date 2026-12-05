# BL-092 — Minor ревью S63: дубль текста `_BUDGET_STOP_MESSAGE` и двойной `round(spent_rub)`

- **Статус:** закрыт (2026-12-05, S66: текст вынесен в `s9_messages`, лишние round сняты)
- **Дата:** 2026-12-05
- **Сессия-источник:** S63 (ревью `code-reviewer`, диапазон 2629639..1dc73a0)
- **Приоритет:** P3 (чистота кода, поведения не меняет)

## Что обнаружено

1. `clarify_node.py:60` и `plan_joins_node.py:70` — текст `_BUDGET_STOP_MESSAGE`
   продублирован дословно в двух модулях. Текст пользовательский и фиксированный
   (S9: без имён таблиц/сырых ошибок); при правке формулировки копии разъедутся.
2. `clarify_node.py:156` / `plan_joins_node.py:177` — `round(budget_guard.spent_rub(), 6)`:
   `TokenBudgetGuard.spent_rub` уже округляет снапшот, второй `round` избыточен.

## Предлагаемое направление

Общий владелец константы — модуль application-слоя (рядом с константами узлов
бюджета или в существующем общем модуле сообщений); узлы импортируют текст
оттуда, дубль удаляется. Второй `round` снять, оставив один источник округления
в `BudgetGuard`.

## Закрытие

S66: `BUDGET_STOP_MESSAGE` — единый источник в
`application/services/s9_messages.py` (рядом с `ACL_DENIED_MESSAGE`/`NO_MATCH_MESSAGE`);
`clarify_node`/`plan_joins_node` импортируют текст, локальные копии удалены.
Внешний `round(..., 6)` снят во всех узлах — `TokenBudgetGuard.spent_rub`
(`token_budget.py:30`) уже округляет: `clarify`, `plan_joins`, `generate_sql`,
`diagnose_error`, `interpret_result` (2 места), `degrade`. Тесты узлов: 313 passed.
