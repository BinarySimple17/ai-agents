# Session Progress Log

<!-- Журнал сессий агента. Обновлять Current State и Notes for Next Session в конце
     каждой сессии. Секции — только уникальные носители (D-043); заголовки не
     переименовывать — их ищут скрипты проверки. -->

## Current State

**Last Updated:** 2026-12-18

**Session ID:** S11006 (2026-12-18, feat-101: сквозной прогон и терминальность), ветка `feat-101-react-core` (наследует `feat-101`, батч 2); предыдущая — S11005; полная история — `solution/sessions.md` и `solution/sessions/archive/`.

**Active Feature:** нет — `feat-101` закрыта (`passing`, `make verify-feature F=feat-101`), других активных фич нет; следующий шаг — gate батча 2 пройден, ветка `feat-101-react-core` готова к merge в `milestone/target-arch` по команде владельца; батч 3 стартует отдельной веткой `feat-102-react-tools` (S11007).

**Last commit:** `b610b6c` (fix-волна ревью S11006), `cb2df68` (реализация+docs S11006), до него `0260ece` (BL-104), `fd87986` (закрытие S11005). `milestone/target-arch` — `354e5d8`. `make check` (инфра поднята): EXIT=0 — 1774 passed / 16 skipped / 1 warning; `lint-imports` 10/10; integration на живой инфре: 197 passed / 16 skipped.

**Где мы:** S11006 закрыта; целевой ReAct-маршрут — **единственный исполняемый runtime**. `composition.container` собирает `build_target_fsm` (тот же checkpointer, R2) + `LangGraphRunner(target.app)` в цепочке `SchemaFreshnessRunner → GraphSyncRunner → TraceFinalizerRunner`; CLI/API/frontend/eval идут через `answer_question` только в `solve`; V5-узлы/`node_overrides`/`AGENT_MODE` не собираются/не выбираются; Container инстанцирует только сервисы с живыми не-runtime потребителями (`plan_joins_service` — демо, `resolve_access_service` — eval, R10); `initial_state` — единая фабрика с `solve` (R9). `interpret` — детерминированный гейт после валидного `finish` (validated SQL+plan+execution, сверка sql/row_count/truncated/incomplete; санитизация `finish.summary` ANSI/`Cc`/`Cf` + fallback при внутренних маркерах; R3); `degrade`/`budget_stop` несут безопасные кодовые тексты/`cause` (`budget_stop` — `incomplete=True`), `budget_used`/`cost_rub` — единый писатель из `BudgetGuard` (R4/R5). Scripted e2e: `test_react_solve_e2e.py` (7, включая HTTP `/ask` через `AppRuntime`), `test_interpret.py` + целевые TestTargetInterpret/TestTargetTerminals, `test_container_wiring.py` 15. V5-интеграционные механики (clarify interrupt/resume, цикл ремонта, V5-колонки trace) явно отделены в `tests/integration/_legacy_v5.py` до S11008–S11010; `test_resolve_access` переведён на целевой маршрут. Живой smoke: `make infra-up`/`infra-migrate`/`refresh-schema` ok; `make dev TOKEN=dev-analyst-token Q="Сколько заказов было в 2025 году?"` → `resolve_access → clarify → (reason⇄act)×8 → interpret`, `done`, `solve.step`/`solve.tool` в трассе, SQL с `LIMIT 1000`, стоимость 0.4326 ₽, секретов в выводе нет. Docs: ARCHITECTURE (факт S11006), `state-agent.md` (пометка runtime), security (терминалы/бюджет/PII-граница solve), observability v1.19; BL-105 заведён. Ревью `0260ece..cb2df68` → With fixes (Important — санитизация summary; Minor — константа/гейт фактов/API-сценарий) → fix-волна `b610b6c`; повторное ревью fix-волны — см. файл сессии.

## Blockers / Risks

- [ ] **Clarify/interrupt/resume в целевом графе — S11009 (осознанная регрессия R7 D-065):** `clarify` пока passthrough; `resume` неизвестного/непрерванного thread даёт валидный `clarification` (`clarify_session_expired`), полный `ask_clarification`/interrupt — S11009; V5-тесты interrupt/resume сохранены в `_legacy_v5.py` до переноса.
- [ ] **V5-код и `_legacy_v5.py`:** старый pipeline мёртв (не собирается из runtime), но файлы/сервисы и тестовый helper живут до S11013 (cleanup); не возвращать `AGENT_MODE`/fallback/старые сервисы в `build_container`.
- [ ] **ReAct-панели SSE — BL-105:** `run_events._VERDICT_NODES` пока проецирует только V5-вердикты; `solve.step`/`solve.tool` в JSONL/трейсе есть, во frontend-панелях — нет; контракт `StepEvent` не ломался.
- [ ] **LLM-интерпретация solve:** отложена решением R3 (детерминированный `interpret` без LLM); если владелец выберет LLM-объяснение — правка ADR-014 §4.1 + резерв 0,6 ₽ + учёт в `ReactBudget`.
- [ ] **Остаточные ограничения S11005:** payload наблюдения ≤4000 (полный SQL/план — внутренний канал `artifact/final`), `search_knowledge.embed` не входит в `llm_calls` (D-025, BL-104), код-план solve — жадный остов k=3 без EntityResolver (S11007), CTE/подзапросы/нестандартные join-формы (S11008+).
- [ ] **Открытый беклог:** BL-104 (5 Minor повторного ревью S11005), BL-105 (SSE ReAct-панели); BL-101/102/103 закрыты; хвосты замороженной V5 (BL-049 шаг 2, BL-062, BL-096, BL-097) — не чинить в target без решения.
- [ ] **Legacy-том и ключи:** `scripts/migrate.sh` fail-closed на legacy-томе; ключи LLM/эмбеддера — только `.env`; ручной smoke использует `.env`, секреты в отчёт/трассу не попадают.
- [ ] `.docs/` — READ ONLY (D-011); `.docs/arch/` заморожен (D-007); ветки `milestone/v5` и `milestone/mvp` не изменяются и не мержатся в target.

## Decisions Made

- **D-065** (2026-12-18, S11006): canon-check architect (needs-decision → rulings R1–R11): единый runtime через `build_target_fsm` + `LangGraphRunner(target.app)` (без селектора графа/`AGENT_MODE`), тот же checkpointer, цепочка freshness→sync→finalizer; детерминированный `interpret` из санитизированного `finish.summary` (без LLM вне `ReactBudget`); единый писатель `budget_used`/`cost_rub` из `BudgetGuard`; безопасные кодовые тексты/`cause` `degrade`/`budget_stop`; единая фабрика `initial_state`; container инстанцирует только сервисы с живыми потребителями; clarify/interrupt — S11009; ReAct SSE-панели — BL-105; ARCHITECTURE/state-agent/security/observability синхронизированы.
- **ADR-014** (2026-12-18): FSM + ReAct — один основной путь; факт S11006: целевой маршрут — единственный в runtime, старый V5 pipeline не собирается; старый код — до S11013.
- **ADR-013 v2** (2026-12-18): split-топология; D-058–D-064 (батчи 1–2) — см. `DECISIONS.md`.
- Полный сжатый журнал — [DECISIONS.md](DECISIONS.md).

## Notes for Next Session

- **Следующее:** gate батча 2 пройден (3 scripted вопроса через `solve`, трасса, капы/терминалы, `make check` зелёный, старый маршрут недоступен); перед стартом батча 3 — merge `feat-101-react-core` в `milestone/target-arch` по команде владельца; S11007 — ветка `feat-102-react-tools` от `milestone/target-arch` (полные `search_knowledge`/`inspect_schema`/`find_join_paths`, EntityResolver, типизированные QueryPlan/JoinPlan, сценарные q6/q8).
- **Куда подключать/что не сломать:** `container.build_container` — единственная production-сборка, только `build_target_fsm`; не добавлять селектор графа/`AGENT_MODE`/`node_overrides`; `initial_state` — единая фабрика; `react_solve_nodes._stored` — единый писатель `budget_used` и безопасных терминалов; `interpret`-гейт проверяет validated SQL+plan+execution и факты row_count/truncated/incomplete; `finish.summary` санитизируется (`_sanitize_summary` + fallback `INTERPRET_FALLBACK_TEXT_TEMPLATE`); callbacks `spent_rub` из `BudgetGuard`; `_legacy_v5.py` — только tests, удалить при переносе механик/S11013.
- **Инварианты и проверки:** `make check` зелёный (1774 passed / 16 skipped / 1 warning с инфрой; без инфры интеграционные скипаются), `uv run lint-imports` 10/10; права deny-by-default, AST-валидация до исполнения, повторная проверка в `execute_query`, read-only `agent_ro`/LIMIT 1000/timeout 30 s/second-lock, ACL-leak=0; ключи не печатать; live smoke — `make infra-up && make infra-migrate && make refresh-schema && make dev TOKEN=dev-analyst-token Q="..."`.
- **Тесты/ловушки после S11006:** `test_react_solve_e2e.py` (7), `test_interpret.py` (старые 100 + целевые 11), `test_container_wiring.py` (15), `test_react_solve_fsm.py` (17), `test_react_tools.py` (38), `test_tool_gateway.py` (22), `test_react_contract.py` (42); scripted-двойники — `tests/unit/react_fakes.py`; legacy V5 integration — `tests/integration/_legacy_v5.py`; BL-104 (Minor S11005) и BL-105 (SSE ReAct) — учесть при следующей правке solve/observability.
- **Окружение:** Windows/Git Bash, команды через `uv run`/`make`; split-инфра (control 5432 / business 5433 / Valkey / Neo4j) поднята для smoke; локальный `.env` — облачный шлюз routerai.ru для ручных проб; без Docker БД-тесты скипаются.
