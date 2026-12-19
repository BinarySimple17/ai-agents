# Session Progress Log

<!-- Журнал сессий агента. Обновлять Current State и Notes for Next Session в конце
     каждой сессии. Секции — только уникальные носители (D-043); заголовки не
     переименовывать — их ищут скрипты проверки. -->

## Current State

**Last Updated:** 2026-12-19

**Session ID:** S11008 (2026-12-19, feat-102: SQL-контур solve — check_cost, probe/final, ремонт), ветка `feat-102-react-tools` (от `milestone/target-arch`); предыдущая — S11007; полная история — `solution/sessions.md` и `solution/sessions/archive/`.

**Active Feature:** `feat-102` — `active` (промежуточная S11008; закрытие/`make verify-feature` — S11010).

**Last commit:** `e8c0bc6` (регресс-тест `unknown_tool` + строка BL-107 в реестре), до него `abb766f` (fix-волна ревью + регресс-тесты), `7d27cd5` (реализация/тесты/docs S11008), `327a59d` (старт S11008, rulings D-068), база `33483a1` (закрытие S11007). Финальный `make check` EXIT=0: 1861 passed / 16 skipped / 1 warning (Docker-инфра поднята, live integration second-lock прошёл); `lint-imports` 10/10; self-tests guard 89/ritual 38 OK.

**Где мы:** S11008 закрыта (после ревью/close-session): целевой SQL-контур solve доведён до семи инструментов. `application/ports/query_cost.py` — `QueryCostEstimator`/`QueryCostEstimate`; `infrastructure/persistence/postgres_query_cost.py` — `PostgresQueryCostEstimator` (только `EXPLAIN (FORMAT JSON)` без `ANALYZE`/строк, компактные агрегаты, fail-closed парсер); `_pg_readonly.py` — общая read-only преамбула second-lock/timeout/GUC/`prepare=True` для `PostgresExecutor` и EXPLAIN-канала; `CHECK_COST`/`CheckCostArgs` в каталоге (7 инструментов), `make_check_cost_handler` через `_check_sql` (AST/ACL/кандидаты), опциональный `cost_estimator` в composition (`None` → `handler_unavailable`). `execute_query.mode: "probe"|"final"` (дефолт final): probe — сэмпл ≤ `PROBE_SAMPLE_ROWS=5` и validation-only артефакт, final — execution-артефакт; любая SQL-неудача инвалидирует артефакт, успех `validate_sql`/`check_cost`/`probe` даёт validation-only, stale execution не проходит `finish`. Ремонт SQL: отдельные `ReactBudget.sql_failures`/`SolveCounters.sql_failures` (serialize/restore/snapshot, старые → 0), +1 на ретраибельную SQL-неудачу кроме policy/`READ_ONLY` и шлюзовых `invalid_arguments`/`handler_unavailable`/`tool_error`/`unknown_tool`, сброс успехом SQL-инструмента; `decide_invalid_action(attempt=sql_failures, budget_exhausted=not can_start_step())`, роль reason `max(m1_failures, sql_failures)+1`; `solve.step` несёт `sql_failures`. Тесты: `test_query_cost.py` (6), `test_react_sql_contour.py` (14 scripted), `test_react_tools.py` (check_cost/probe-final), `test_react_budget.py`/`test_tool_catalog.py`/`test_react_solve_fsm.py`, integration `test_react_sql_contour.py` (дрейф `default_transaction_read_only=off` → `transaction_read_only=on` для executor и EXPLAIN-канала); docs security v2.14, ADR-014 §4.4, ARCHITECTURE (S11008), observability v1.21, quality-document.

## Blockers / Risks

- [x] **SQL-контур S11008:** `check_cost`/`probe`/`final`/ремонт реализованы и проверены, live second-lock интеграция прошла на поднятой инфре; `feat-102` остаётся `active` до S11010.
- [ ] **BL-107 (review Minor-1):** `SQLFailureClass.UNKNOWN`/`CONNECTION` в SQL-канале остаются `retryable=True` и учитываются как SQL-попытка ремонта (поведение S11005/D-068 сохранено; решение — отдельно).
- [ ] **Счётчики ремонта:** `sql_failures` и `m1_failures` раздельны (D-068 R3), суммарно возможны до ~6 неудачных шагов до общего `fsm_max_llm_calls`/`budget_stop` — следить в S11009/S11010.
- [ ] **Глоссарий target — superset:** `VectorStore.get_by_kind(GLOSSARY)` без эмбеддинга возвращает все glossary-доки, а не top-8 retrieval V5 (D-067) — учесть в A/B S11012.
- [ ] **Внутренние каналы:** `ToolObservation.query_plans`/`SolveState.plan_candidates`/`artifact` — exclude/prompt-очистка; не добавлять их в трассу/SSE/`final_answer`.
- [ ] **V5 жив до S11013:** `PlanJoinsService` делегирует общему хелперу; не тащить `plan_joins_service` в target; `EntityResolver` не двигать; `_legacy_v5.py` и V5-сервисы удаляются S11013.
- [ ] **Батч 3 далее:** `ask_clarification`/interrupt/checkpoint/resume (S11009), `finish`/`interpret`/SSE-панели и метрики ADR-014 §4.7/закрытие `feat-102` (S11010), BL-105 (SSE ReAct-панели — S11010/после).
- [ ] **Legacy-том/секреты:** ключи LLM/эмбеддера — только `.env`; `.harness/` вне git; `.docs/` READ ONLY (D-011); `milestone/v5`/`milestone/mvp` не изменяются/не мержатся.

## Decisions Made

- **D-068** (2026-12-19, S11008): canon-check architect (needs-decision → rulings R1–R5): отдельный порт/адаптер `QueryCostEstimator`/`PostgresQueryCostEstimator` (только `EXPLAIN (FORMAT JSON)`, без `ANALYZE`/строк, общая read-only преамбула); `execute_query.mode=probe|final` и validation-only/execution артефакты; `SQL_TOOLS` инвалидируют артефакт при неуспехе; отдельный `sql_failures` + M1/капы (`max(m1_failures, sql_failures)+1`); `solve.step.sql_failures`, новых событий нет; docs синхронно, новый ADR не нужен.
- **BL-107** (2026-12-19, S11008 review): `UNKNOWN`/`CONNECTION` SQL-канала остаются ретраибельными по действующему контракту; пересмотр класса — отдельное решение.
- **D-067** (2026-12-19, S11007): `QueryPlan`/кандидаты/общий ассемблер/контекстные инструменты.
- Полный сжатый журнал — [DECISIONS.md](DECISIONS.md).

## Notes for Next Session

- **Следующее:** S11009 — `ask_clarification`/interrupt/checkpoint/resume в целевом ReAct-контуре (ветка `feat-102-react-tools`, новый чат, Startup Workflow D-043): структурированный инструмент и терминал `clarify`, лимит раундов 2, resume дополняет вопрос/допущения и возвращает в тот же `solve`; `feat-102` остаётся `active`. После S11009 — S11010 (закрытие `feat-102`, `finish`/`interpret`/SSE-панели и метрики).
- **Куда подключать/что не сломать:** `application/ports/query_cost.py`, `infrastructure/persistence/postgres_query_cost.py` + `_pg_readonly.py` (общая преамбула `PostgresExecutor`/EXPLAIN), `application/services/tool_catalog.py` (`CHECK_COST`, `SQL_TOOLS`, `ExecuteQueryArgs.mode`), `react_tool_handlers.py` (`make_check_cost_handler`, probe/final, повторный `_check_sql`, инвалидация артефакта), `react_solve_nodes.py` (`sql_failures`, `_NON_SQL_ATTEMPT_ERRORS`, M1-ремонт), `react_budget.py`/`domain/solve.py` (`sql_failures`), `composition/container.py`/`react_runtime.py` (инъекция `cost_estimator`), docs security v2.14/observability v1.21.
- **Инварианты и проверки:** `make check` зелёный (1861 passed / 16 skipped / 1 warning при поднятой инфре; без Docker DB-тесты скипаются), `lint-imports` 10/10, self-tests OK; `check_cost` — только `EXPLAIN (FORMAT JSON)` без `ANALYZE`/исполнения; `execute_query` повторно валидирует SQL/ACL/`QueryPlan` перед `SQLExecutor`, `probe` не finishable, stale execution после ремонта/новой валидации не проходит `finish`; ACL/`READ_ONLY` → немедленный `degrade` без ретрая/счётчика; трасса без SQL/данных/PII; секреты только `.env`.
- **Тесты/ловушки после S11008:** `test_query_cost.py` (6), `test_react_sql_contour.py` (14 scripted: ремонт validate/execute/check_cost, эскалация/сброс, degrade/budget_stop/резерв, ACL deny, probe/final/stale, fan-out/CASE, handler_unavailable/tool_error/unknown_tool), `test_react_tools.py` (check_cost/probe-final/estimator optional), `test_postgres_executor.py` импортирует хелперы из `_pg_readonly` (реэкспорты из `PostgresExecutor` удалены), integration `test_react_sql_contour.py` (live second-lock при дрейфе role-дефолта); `BL-107` открыт.
- **Окружение:** Windows/Git Bash, `uv run`/`make`; Docker-инфра поднята (business-postgres/neo4j/postgres/valkey healthy) и использована в финальном `make check`; `.harness/` — вне git; при необходимости `make infra-up && make infra-migrate && make refresh-schema` для живого smoke.
