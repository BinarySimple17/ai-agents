# Session Progress Log

<!-- Журнал сессий агента. Обновлять Current State и Notes for Next Session в конце
     каждой сессии. Секции — только уникальные носители (D-043); заголовки не
     переименовывать — их ищут скрипты проверки. -->

## Current State

**Last Updated:** 2026-12-20

**Session ID:** S11017 (2026-12-20, батч миноров BL-109/110/112/114), ветка `harness/backlog-minors` (от `feat-104-quality`, база `c6177e7`); предыдущая — S11016; полная история — `solution/sessions.md` и `solution/sessions/archive/`.

**Active Feature:** `feat-104` — `passing` (закрыта S11016 через `make verify-feature F=feat-104`; S11017 без фичи, states не меняются; WIP=1, следующая фича не выбрана).

**Last commit:** код `eea8143` (BL-109/110/112/114) + `cdee413` (фикс ревью: docstring `AgentState`, тест-пин `rewritten_question`, безопасный `note_text`); закрытие S11017 — коммит `make close-session`. `make check` EXIT=0 на `cdee413`: **1553 passed / 16 skipped / 1 warning**; ruff/format чисто, `lint-imports` 10/10, guard self-test 89 assertions, ritual self-test 38/38, инфра поднята.

**Где мы:** S11017 закрыла четыре P3-записи беклога без изменения runtime-семантики, прав, лимитов и внешних контрактов. BL-109: общий хелпер `composition/answer_contract.note_text` печатает `text` dict-допущения в CLI (`render_answer_lines`) и `frontend_view._texts`, JSON `final_answer["assumptions"]` не изменён. BL-110: из payload `validate_sql` и `execute_query` (probe/final) убран дублирующий сырой `plan` (единственный источник плана — компактный `query_plan`), добавлены wide-rows тест `ToolObservation.truncated`/лимита `MAX_OBSERVATION_PAYLOAD_CHARS` и тест-пины `_join_hint` (LEFT JOIN, составные/несколько ON-пар), `safe_text` разделяет `45Total`/`117Orders`, сохраняя `B2B`/`KPI2024`/`events2024`. BL-112: docstring `AgentState` актуализирован под целевой `solve: SolveState` (V5-поля помечены историческими), мёртвый CSS `.chips`/`.tbl*`/`.rel-graph` удалён из `apps/frontend.py`, формула `max(m1_failures, sql_failures)` вынесена в `m1_policy.failed_attempts` и используется в `react_solve_nodes`/`run_events`. BL-114: кейс `c.* IS NOT NULL` в R2-тесте утечек ON-сообщений и `orders`/`customers` в `forbidden` теста промпта/описаний. Deprecated-поля `StepEvent.tables`/`join_edges` не удалялись (breaking-контракт) — вынесены в BL-115 до решения владельца. Ревью: см. `REVIEW-GATE` файла сессии.

## Blockers / Risks

- [ ] **Решение владельца по revisit ADR-014 §5:** target после S11016 достиг всех порогов NFR-6 (success 0.9583, accuracy 0.9167, join 0.875, health 0.0345, ACL=0), но V5 по-прежнему лучше по accuracy (1.0), стоимости (~4×) и p95 (13.4 с vs 29.8 с); нужен выбор — выпуск/PR `milestone/target-arch` → `dev`/`main` или дальнейшее развитие. Выпуск/PR — отдельное решение владельца; прямых пушей/мержей не было.
- [ ] **NFR-1 p95 latency:** 29829 мс > 20 с (улучшение против 32160 мс S11013, но порог не выполнен); headline-гейт не скрывает (health ≤5%). Остаточные quality-разрывы: q02 (done, неверный результат), q24 (budget_stop на 10 вызовах), q19 (join_ok=false при верном результате).
- [ ] **BL-113:** residual mandatory predicates × LEFT anti-join — сознательно оставлено WHERE-only; отдельный canon-check при необходимости (S11019).
- [ ] **BL-111:** синхронизация `hw-*`/`AGENTS.md` — отдельная явная сессия (D-037, S11018).
- [ ] **BL-115:** deprecated-поля `StepEvent.tables`/`join_edges` в OpenAPI/`STEP_KEYS` — удаление breaking для клиентов; нужно решение владельца (вынесено из BL-112 в S11017).
- [ ] **Внешний лимит шлюза:** 2026-12-19 дневной лимит ключа (100 ₽) остановил промежуточные прогоны; финальный clean-замер S11016 выполнен 2026-12-20 после сброса. При повторных прогонах следить за `429` и не подменять провайдера.

## Decisions Made

- **D-076** (2026-12-19, S11016 canon-check): rulings R1–R5 — уровни изменений A/B/C, R2 безопасные сообщения/события, R3 запрет dataset-литералов, R4 условия закрытия feat-104, R5 синхрон канона; пороги качества.
- **D-077** (2026-12-19, S11016/R-ON): безопасные дополнительные ON-фильтры только по квалифицированным колонкам `to_table` при точных ключевых парах/типе/порядке JOIN; ACL/`skeleton_hash`/`mandatory_predicates` без изменений; residual → BL-113.
- **D-078** (2026-12-20, S11016): финальный clean-замер на `7a3c6fa` (`git_dirty=false`) — mini 12/12; HW-06 success 0.9583/accuracy 0.9167/join 0.875/health 0.0345/avg 0.419912 ₽/p95 29829 мс/ACL-leak=0, adv 5/5 PASS; пороги feat-104 достигнуты; остаточные q02/q24/q19/p95 и revisit ADR-014 §5 — за владельцем; `feat-104` → `passing` через `make verify-feature`, ревью Critical 0/Important 3→0/Minor 3→0 (2 → BL-114).
- **D-079** (2026-12-20, S11017): закрыты BL-109/110/112/114 без изменения runtime-семантики, прав, лимитов, валидатора и JSON-контракта ответа; deprecated-поля `StepEvent.tables`/`join_edges` оставлены (breaking для клиентов) — вынесены в BL-115 до решения владельца.
- Полный сжатый журнал — [DECISIONS.md](DECISIONS.md).

## Notes for Next Session

- **Следующее:** по команде владельца: (а) выпуск/PR `milestone/target-arch` → `dev` (затем release PR → `main`), либо (б) отдельные сессии плана — `S11018` (BL-111: синк `hw-*`/`AGENTS.md`, ветка `harness/bl-111-hw-sync`) и `S11019` (BL-113: mandatory predicates × LEFT anti-join, ветка `harness/bl-113-mandatory-predicates`); `S11017` закрыта. Ветка `harness/backlog-minors` (код `eea8143` + закрытие) готова к merge в `feat-104-quality`/`milestone/target-arch` по команде владельца. Новая фича в `feature_list.json` не начата; WIP=1 свободен.
- **Запланированы follow-up-сессии (файлы и реестр готовы, статус ⬜, старт по команде владельца):** `S11018` — BL-111 синхронизация `hw-*`/`AGENTS.md`; `S11019` — BL-113 mandatory predicates × LEFT anti-join. Обе зависят от S11016; ветки — от `feat-104-quality` (после merge — от `milestone/target-arch`) с учётом закрытой S11017.
- **Куда подключать/что не сломать:** целевой ReAct-контур — единственный runtime: `composition/container.py` → `build_target_fsm`/`build_container`; `domain/sql_validation.py` + `application/services/validate_sql_service.py` — safe ON filters D-077; `application/services/react_solve_nodes.py` (`_REASON_SYSTEM_PROMPT`) и `tool_catalog.py` — промпт-правила S11016; `application/services/m1_policy.py` — общий хелпер `failed_attempts` (S11017); `composition/answer_contract.py::note_text` — рендер допущений; `ValkeyCheckpointer` allowlist включает `SqlOnFilter`; `PgTraceWriter` читает `solve.artifact`/`solve.execution`/`solve.final`.
- **Инварианты:** ACL-leak=0, AST-валидация/deny-by-default, read-only `agent_ro` (LIMIT 1000/timeout 30s), капы 10/90с/2₽, M1≤3, честный `incomplete`/`degrade`, `finish`-гейт не ослаблять; 8 инструментов без ADR не менять; eval-контур: gold вне окна, одноразовый `take`, строки не в state/трассе/отчёте; не подменять эталонные датасеты/пороги/health-гейт; `StepEvent.tables`/`join_edges` не удалять без решения владельца (BL-115).
- **Тесты/ловушки:** полный `make check` — **1553 passed / 16 skipped / 1 warning** (инфра поднята), `lint-imports` 10/10, guard 89, rituals 38/38; при недоступной инфре DB-тесты скипаются. Артефакты финального замера S11016 — `.harness/eval/ab/s11016-mini/` и `s11016-hw06/`, диагностика — `s11016-diagnostics.md` (вне git).
- **Окружение:** Windows/Git Bash, `uv run`/`make`; target-инфра (postgres/business-postgres/neo4j/valkey) поднята; `.env`/`.env.local` на месте (значения не печатать/не коммитить); ветка `harness/backlog-minors` clean и restartable через `./init.sh`.
