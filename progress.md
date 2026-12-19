# Session Progress Log

<!-- Журнал сессий агента. Обновлять Current State и Notes for Next Session в конце
     каждой сессии. Секции — только уникальные носители (D-043); заголовки не
     переименовывать — их ищут скрипты проверки. -->

## Current State

**Last Updated:** 2026-12-19

**Session ID:** S11007 (2026-12-19, feat-102: инструменты контекста и плана), ветка `feat-102-react-tools` (ff от `milestone/target-arch` `640bc8c`); предыдущая — S11006; полная история — `solution/sessions.md` и `solution/sessions/archive/`.

**Active Feature:** `feat-102` — `active` (промежуточная S11007; закрытие/`make verify-feature` — S11010).

**Last commit:** `4db2a62` (fix-волна ревью + регресс-тесты), до него `de8478e` (реализация+тесты+docs S11007), `1d29d2f` (старт S11007, rulings D-067), база `640bc8c` (`milestone/target-arch`). Финальный `make check` EXIT=0: 1822 passed / 16 skipped / 1 warning (Docker-инфра поднята во время review-волны; DB/integration прошли); `lint-imports` 10/10; self-tests OK.

**Где мы:** S11007 закрыта (после ревью/close-session): `domain/query_plan.py` — `QueryPlan` (`join_plan: JoinPlan` + `required_tables`; `tables`/`single_table`/`graph_version` — свойства; `query_plan_matches_join_plan`); `SolveArtifact.query_plan` (legacy `join_plan` совместим), `SolveState.plan_candidates`, `ToolObservation.query_plans` (exclude-канал), `ToolContext.question`/`plan_candidates`; `application/services/plan_candidates.py` — общий детерминированный хелпер (D-054/D-055, кандидаты/EntityResolver-слияние, LEFT-ориентация/temporal ассемблер JoinPlan, `path_sort_key`), V5 `PlanJoinsService` делегирует; `inspect_schema` — `display_name`/`aliases`/описание из `table_metadata` только по разрешённым таблицам (деградация при сбое); `search_knowledge` — `doc_kinds` (NOISE запрещён схемой) + post-filter NOISE (замер не меняется); `find_join_paths` — EntityResolver + якоря глоссария `get_by_kind(GLOSSARY)` + required-фильтрация + однотабличный путь + кап 5 + `QueryPlan`-кандидаты; `validate_sql`/`execute_query`/`finish` сверяют SQL-план с кандидатами (таблицы + `graph_version`, иначе ретраибельный `sql_validation_failed`) и несут `QueryPlan`; `ValkeyCheckpointer` allowlist + roundtrip; docs security v2.13, ARCHITECTURE (факт S11007), quality-document; `test_react_planning.py` 27 tests (q6/q8/ACL/деградации/scripted ReAct/кандидаты-SQL/helper). Живой smoke/DB-интеграция — skip (Docker недоступен), LLM/реальные порты не вызывались.

## Blockers / Risks

- [x] **Живой smoke S11007:** Docker-инфра поднята во время review-волны, `make check` прошёл с DB/integration (1822 passed / 16 skipped); реальный LLM/шлюз в тестах не вызывался (правило) — при необходимости отдельный живой smoke на инфре в S11008+.
- [ ] **Поведенческая правка `validate_sql`:** общий ассемблер добавил LEFT-ориентацию/temporal-допущения в SQL-план target (D-067); S11008 продолжает SQL-контур (check_cost/ремонт/проба-финал), следить за регрессом fan-out/CASE.
- [ ] **Глоссарий target — superset:** `VectorStore.get_by_kind(GLOSSARY)` без эмбеддинга возвращает все glossary-доки, а не top-8 retrieval V5 (D-067) — учесть в A/B S11012.
- [ ] **Внутренние каналы:** `ToolObservation.query_plans`/`SolveState.plan_candidates` — exclude/prompt-очистка; не добавлять их в трассу/SSE/`final_answer`.
- [ ] **V5 жив до S11013:** `PlanJoinsService` делегирует общему хелперу; не тащить `plan_joins_service` в target; `EntityResolver` не двигать.
- [ ] **BL-011** (кап энумерации путей) открыт; целевой кап кандидатов — 5 (`MAX_PLAN_CANDIDATES`), порт `JOIN_PATH_CANDIDATES_K=3`.
- [ ] **Батч 3 далее:** `check_cost`/`ask_clarification` (S11008–S11009), `finish`/`interpret`/терминалы и метрики ADR-014 §4.7 (S11010), BL-105 (SSE ReAct-панели — S11010/после), V5 legacy `_legacy_v5.py` (S11013).
- [ ] **Legacy-том/секреты:** ключи LLM/эмбеддера — только `.env`; `.harness/` вне git; `.docs/` READ ONLY (D-011); `milestone/v5`/`milestone/mvp` не изменяются/не мержатся.

## Decisions Made

- **D-067** (2026-12-19, S11007): canon-check architect (needs-decision → rulings R1–R3): `QueryPlan` = `join_plan` + `required_tables`; кандидаты — внутренний exclude-канал `ToolObservation.query_plans` → `SolveState.plan_candidates`; SQL-план из графа сверяется с кандидатами (таблицы + `graph_version`), без кандидатов — прежнее поведение; общий хелпер `plan_candidates.py` (V5 делегирует, target не импортирует V5), единый ассемблер с LEFT-ориентацией/temporal; глоссарий target — `VectorStore.get_by_kind(GLOSSARY)` (superset vs V5 top-8); `ToolContext.question`/`plan_candidates`; `search_knowledge` — `doc_kinds`+post-filter NOISE; `inspect_schema` — метаданные каталога с деградацией; `find_join_paths` — кап 5; docs security v2.13/ARCHITECTURE; метрики §4.7 — S11010.
- **D-066** (2026-12-19): embed не входит в `llm_calls`/₽-бюджет solve (D-025); BL-100/104/106 закрыты.
- Полный сжатый журнал — [DECISIONS.md](DECISIONS.md).

## Notes for Next Session

- **Следующее:** S11008 — SQL-контур (ветка `feat-102-react-tools`; новый чат, Startup Workflow D-043): `check_cost` только `EXPLAIN` без `ANALYZE`; протокол пробы/финала `execute_query` с повторной проверкой валидации/прав/плана перед `SQLExecutor`; ошибки — наблюдение для ремонта SQL; M1/капы; ACL deny → `degrade` без ретрая; тесты fan-out/CASE/second-lock. Предусловия S11008: S11007 закрыта (эта сессия), `QueryPlan`/контекстные инструменты в ветке.
- **Куда подключать/что не сломать:** `domain/query_plan.py`, `domain/solve.py` (`SolveArtifact.query_plan` + legacy `join_plan`, `SolveState.plan_candidates`, `ToolObservation.query_plans`), `application/services/plan_candidates.py` (общие правила; `PlanJoinsService` делегирует), `application/services/react_tool_handlers.py` (inspect/search/find/validate/execute/finish; `_check_sql` передаёт `candidates=context.plan_candidates`), `solve_sql_validation.py` (ассемблер + `_match_candidate`), `react_solve_nodes.py` (act: question/plan_candidates + очистка истории), `ports/tool.py` (`ToolContext.question`/`plan_candidates`), `valkey_checkpointer.py` allowlist `QueryPlan`.
- **Инварианты и проверки:** `make check` зелёный (1822 passed / 16 skipped / 1 warning при поднятой инфре; без Docker — DB-тесты скипаются), `lint-imports` 10/10; ACL deny-by-default; `EXPLAIN ANALYZE` запрещён; золотой SQL не переисполняется; трасса без SQL/данных/PII; секреты только `.env`; `ToolContext.question` не трассируется; `find_join_paths` отдаёт только покрывающие `required_tables` кандидаты, `finish` сверяет `QueryPlan` с кандидатами и таблицами SQL.
- **Тесты/ловушки после S11007:** `test_react_planning.py` (36: QueryPlan/helper/q6/q8/ACL/деградации/scripted ReAct/кандидаты-SQL/частичная семантика/версия графа/finish-гейт/LEFT+temporal через сервис); `test_react_tools.py` payload `plans` + metadata/noise; `test_valkey_checkpointer.py` QueryPlan roundtrip; `tests/unit/react_fakes.py` `FakeVectorStore.get_by_kind` фильтрует `documents` и пишет `kind_calls`; `test_plan_joins.py` зелёный через делегирование (импорт `join_plan_mapping`); `search_knowledge` `doc_kinds` не принимает `noise`/пустой список.
- **Окружение:** Windows/Git Bash, `uv run`/`make`; Docker-инфра поднята (business-postgres/neo4j/postgres/valkey healthy) и использована в финальном `make check`; `.harness/` — вне git; при необходимости `make infra-up && make infra-migrate && make refresh-schema` для живого smoke.
