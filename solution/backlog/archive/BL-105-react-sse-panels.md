# BL-105 — ReAct-панели в SSE-проекции (`run_events`)

- **Статус:** закрыт 2026-12-19 (S11010/R7, D-070)
- **Дата:** 2026-12-18
- **Сессия-источник:** S11006 (canon-check architect R8; D-065)
- **Приоритет:** P3

## Что обнаружено

`src/text_to_sql_agent/composition/run_events.py` (`_VERDICT_NODES`) проецирует в
SSE-кадр `step` только V5-вердикты (`plan_joins`, `validate_sql`, `generate_sql`,
`diagnose_error`, `execute_sql`). С S11006 runtime исполняет целевой ReAct-маршрут:
события `solve.step`/`solve.tool` в SSE не проецируются, шаги/инструменты solve
невидимы во frontend-панелях. Контракт `StepEvent` не нарушен (`node: string`,
SSE-события прежние), но наблюдаемость ReAct-панелей отсутствует.

## Почему вне скоупа S11006

R8 canon-check S11006: изменение белого списка SSE — осознанное расширение
контракта/панелей, не побочный эффект проводки runtime; acceptance S11006 его
не требует (трасса solve.step/solve.tool есть в JSONL/трейсе).

## Критерий закрытия

Явная проекция `solve.step`/`solve.tool` в `build_step_event` (белый список полей
из `docs/observability.md`, без SQL/аргументов/данных/PII), синхронные тесты
`run_events`/`test_agent_api` и обновление openapi/доков панелей.
