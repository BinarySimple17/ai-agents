# Session Progress Log

<!-- Журнал сессий агента. Обновлять Current State и Notes for Next Session в конце
     каждой сессии. Секции — только уникальные носители (D-043); заголовки не
     переименовывать — их ищут скрипты проверки. -->

## Current State

**Last Updated:** 2026-12-19

**Session ID:** S11009 (2026-12-19, feat-102: ask_clarification и target clarify interrupt/resume), ветка `feat-102-react-tools` (от `milestone/target-arch`); предыдущая — S11008; полная история — `solution/sessions.md` и `solution/sessions/archive/`.

**Active Feature:** `feat-102` — `active` (промежуточная S11009; закрытие/`make verify-feature` — S11010).

**Last commit:** `2e86daf` (fix-волна ревью S11009: assumptions validation + Minors), до него `0978429` (реализация/тесты/docs S11009), `335017d` (старт S11009, rulings D-069), `78354b9` (закрытие S11008). `make check` EXIT=0: 1888 passed / 16 skipped / 1 warning (Docker-инфра поднята, live Valkey integration прошла); `lint-imports` 10/10; self-tests guard/ritual OK.

**Где мы:** S11009 — `ask_clarification` восьмой инструмент solve и полноценный target clarify interrupt/resume. `domain/solve.py`: константы лимитов, VO `ClarifyRequest(question, assumptions)` и exclude-канал `ToolObservation.clarify_request`, `SolveStatus.CLARIFY`; `tool_catalog.py`: `ASK_CLARIFICATION` в whitelist/схеме `ClarifyArgs` (`question` ≤500, ≤5 допущений ≤300); `react_tool_handlers.py`: `make_ask_clarification_handler` с бизнес-валидацией (`clarify_text_guard`/`world_identifiers`) и общим `safe_text` (пустой/схемный/внутренний текст → `retryable=True`, `policy_denied=False`), успех отдаёт `ClarifyRequest`; `react_solve_nodes.act`: успешный `ask_clarification` → `SolveStatus.CLARIFY`, `solve.step route=clarify`, в state только `clarify_question`; `react_clarify_node.py`: target-узел через `InterruptGate`/`LangGraphInterruptGate` (composition), resume добавляет санитизированный/ограниченный `Assumption(user_answer)`, `clarify_rounds+1`, `rewritten_question`, сбрасывает вопрос/флаг/`error`/`solve.status=None` с сохранением `SolveState`, лимит `MAX_CLARIFY_ROUNDS=2`, терминалы `clarify_rounds_exhausted`/`clarify_empty_answer`/`clarify_session_expired` + `fail`/`resume_without_interrupt`; `clarify_contract.py` — единый контракт (V5 реэкспортирует); `react_graph.py`/`react_routing.py`: реальный clarify-узел и ветка `solve→clarify`, `route_target_clarify` только по флагу; `tracer.py`: `ROUTE_CLARIFY`; docs security v2.15/observability v1.22/ARCHITECTURE/state-agent/quality/ADR-014 синхронизированы. Тесты: `test_react_clarify.py` (8, включая invalid assumptions flow), integration `test_react_clarify_resume.py` (5, живой Valkey: пауза/резюм, TTL, неизвестный thread, run без `thread_id`, 2 раунда), обновления catalog/tools/fsm/e2e/budget; V5 legacy-покрытие сохранено.

## Blockers / Risks

- [x] **Target clarify S11009:** `ask_clarification`/interrupt/checkpoint/resume реализованы; live Valkey integration и весь `make check` зелёные (1888 passed / 16 skipped); `feat-102` остаётся `active` до S11010. Ревью S11009: Critical 0, Important-1 закрыт `2e86daf` (assumptions validation tests/flow), Minors закрыты/осознаны.
- [ ] **BL-107 (review Minor-1 S11008):** `SQLFailureClass.UNKNOWN`/`CONNECTION` в SQL-канале остаются `retryable=True` и учитываются как SQL-попытка ремонта (поведение S11005/D-068 сохранено; решение — отдельно); **BL-108** — остаточные Minor S11009 (TTL-тест на `sleep`/приватном `_client`, ассерт `solve.status is None` в раундовом терминале).
- [ ] **Счётчики ремонта:** `sql_failures` и `m1_failures` раздельны (D-068 R3), суммарно возможны до ~6 неудачных шагов до общего `fsm_max_llm_calls`/`budget_stop` — следить в S11010.
- [ ] **Глоссарий target — superset:** `VectorStore.get_by_kind(GLOSSARY)` без эмбеддинга возвращает все glossary-доки, а не top-8 retrieval V5 (D-067) — учесть в A/B S11012.
- [ ] **Внутренние каналы:** `ToolObservation.query_plans`/`clarify_request`/`SolveState.plan_candidates`/`artifact` — exclude/prompt-очистка; не добавлять их в трассу/SSE/`final_answer`; ответ пользователя в трассу не пишется.
- [ ] **V5 жив до S11013:** `PlanJoinsService` делегирует общему хелперу; не тащить `plan_joins_service` в target; `EntityResolver` не двигать; `_legacy_v5.py` и V5-сервисы удаляются S11013.
- [ ] **Батч 3 далее:** S11010 — `finish`/`interpret`/SSE-панели и метрики ADR-014 §4.7, закрытие `feat-102` (`make verify-feature`), BL-105; clarify-метрики/доводка — S11010.
- [ ] **Legacy-том/секреты:** ключи LLM/эмбеддера — только `.env`; `.harness/` вне git; `.docs/` READ ONLY (D-011); `milestone/v5`/`milestone/mvp` не изменяются/не мержатся.

## Decisions Made

- **D-069** (2026-12-19, S11009): canon-check architect (rulings R1–R12): `ask_clarification` — восьмой инструмент; typed exclude-канал `ToolObservation.clarify_request` + `ClarifyRequest`, в state только `clarify_question`; `SolveStatus.CLARIFY`/маршрут `solve→clarify`; target clarify-узел через `InterruptGate`/`LangGraphInterruptGate` в composition, `Assumption(user_answer)` + лимит 2 раундов/D-049, `route_target_clarify` только по флагу; `clarify_session_expired` для TTL/неизвестного thread, `resume_without_interrupt` для повторного resume; единый `clarify_contract`, общий `safe_text`, новых событий нет (`ROUTE_CLARIFY` в `solve.step`) — docs синхронно, новый ADR не нужен.
- **D-068** (2026-12-19, S11008): порт/адаптер `QueryCostEstimator`/`PostgresQueryCostEstimator` (только `EXPLAIN (FORMAT JSON)` без `ANALYZE`/строк, общая read-only преамбула); `execute_query.mode=probe|final`; `SQL_TOOLS` инвалидируют артефакт при неуспехе; отдельный `sql_failures` + M1/капы; `solve.step.sql_failures`.
- **BL-107** (2026-12-19, S11008 review): `UNKNOWN`/`CONNECTION` SQL-канала остаются ретраибельными по действующему контракту; пересмотр класса — отдельное решение.
- Полный сжатый журнал — [DECISIONS.md](DECISIONS.md).

## Notes for Next Session

- **Следующее:** S11010 — закрытие `feat-102` (финальная сессия: `finish`/`interpret`/SSE-панели и метрики ADR-014 §4.7, `make verify-feature F=feat-102`), ветка `feat-102-react-tools`, новый чат (Startup Workflow D-043). `feat-102` пока `active`.
- **Куда подключать/что не сломать:** `application/services/clarify_contract.py` (единые константы/классы), `safe_text.py` (санитайзер/маркеры), `react_clarify_node.py` (target interrupt/resume через `InterruptGate`), `tool_catalog.py` (8 инструментов + `ASK_CLARIFICATION`), `react_tool_handlers.py` (`make_ask_clarification_handler`), `react_solve_nodes.py` (`act`: `CLARIFY`/`clarify_question`), `react_budget.py`/`domain/solve.py` (`ClarifyRequest`, `sql_failures`), `composition/react_runtime.py` (`LangGraphInterruptGate`), docs security v2.15/observability v1.22/ARCHITECTURE/state-agent; V5 `clarify_node.py`/`runner.py` реэкспортируют контракт.
- **Инварианты и проверки:** `make check` зелёный (1888 passed / 16 skipped / 1 warning при поднятой инфре; без Docker DB-тесты скипаются), `lint-imports` 10/10; `MAX_CLARIFY_ROUNDS=2` (третий вопрос → `clarify_rounds_exhausted`), пустой ответ → `clarify_empty_answer`, TTL/чужой/неизвестный thread → `clarify_session_expired`, повторный resume → `fail`/`resume_without_interrupt`; resume сохраняет `SolveState`/историю/артефакт/счётчики/бюджет и не вызывает LLM до ответа; `clarify_request`/ответ не уходят в трассу; ACL/`READ_ONLY` без ретрая; секреты только `.env`.
- **Тесты/ловушки после S11009:** `test_react_clarify.py` (8: pause/resume сохраняет состояние, 2 раунда/терминал, пустой ответ, invalid question/assumption retryable, unknown/owner/repeated resume, sanitize/truncate, route flags-only), integration `test_react_clarify_resume.py` (5 на живом Valkey: физические ключи `ckptr:{thread}:*`, same-thread resume/повторный resume, TTL, неизвестный thread + исходная сессия жива, run без `thread_id`, 2 раунда), обновления `test_tool_catalog.py`/`test_react_tools.py`/`test_react_solve_fsm.py`/`test_react_solve_e2e.py`/`test_react_budget.py`; `test_clarify_resume.py` V5 не трогали; `BL-107` открыт.
- **Окружение:** Windows/Git Bash, `uv run`/`make`; Docker-инфра поднята (business-postgres/neo4j/postgres/valkey healthy) и использована в финальном `make check`; `.harness/` — вне git; при необходимости `make infra-up && make infra-migrate && make refresh-schema` для живого smoke.
