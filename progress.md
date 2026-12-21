# Session Progress Log

<!-- Журнал сессий агента. Обновлять Current State и Notes for Next Session в конце
     каждой сессии. Секции — только уникальные носители (D-043); заголовки не
     переименовывать — их ищут скрипты проверки. -->

## Current State

**Last Updated:** 2026-12-21

**Session ID:** S11020 в работе на `harness/target-tails` от `milestone/target-arch` @ `28c59b7` (merge `feat-104-quality` → `milestone/target-arch`: S11016 + follow-up S11017–S11019); рабочий конфиг — all-cheap dev-конфиг (D-082); полная история — `solution/sessions.md` и `solution/sessions/archive/`.

**Active Feature:** `feat-104` — `passing` (закрыта S11016 через `make verify-feature F=feat-104`; S11017–S11019 без фичи, states не меняются; WIP=1, следующая фича не выбрана).

**Last commit:** `28c59b7` — merge `feat-104-quality` → `milestone/target-arch` (S11016 + follow-up S11017–S11019). `make check` EXIT=0 после merge: **1578 passed / 16 skipped / 1 warning**; ruff/format чисто, `lint-imports` 10/10, guard self-test 89 assertions, ritual self-test 38/38, инфра поднята.

**Где мы:** хвостовой батч S11020–S11024 стартовал:
- **S11020 (в работе, 2026-12-21):** ветка `harness/target-tails` от `milestone/target-arch` @ `28c59b7`; переход на рабочий **all-cheap dev-конфиг** (`qwen/qwen4-35b-a3b` для всех ролей, 3,62/21 ₽; D-082, ADR-007 v1.7, model-card v1.12 — dev-конфиг, не release-эталон); сохранён baseline `.harness/eval/cheap-baseline/` (2026-12-20, `28c59b7`, вне git): mini standalone 9/12 — q2/q6/q8; HW-06 demo mini 10/12 — q2/q8; live `ok` — `clarification` вместо `done`; guard-acl/лимиты/валидатор PASS. Идёт диагностика и точечные улучшения cheap-контура (общие, без dataset-литералов и правки eval).

Закрыты все три follow-up-сессии S11016:
- **S11017 (BL-109/110/112/114, D-079):** `composition/answer_contract.note_text` печатает `text` dict-допущения в CLI/`frontend_view._texts` без изменения JSON-контракта (BL-109); из payload `validate_sql`/`execute_query` убран дублирующий сырой `plan` — единственный источник `query_plan`, добавлены wide-rows тест `ToolObservation.truncated`/лимита, пины `_join_hint` LEFT JOIN/составных ON, `safe_text` делит `45Total`/`117Orders`, сохраняя `B2B`/`KPI2024`/`events2024` (BL-110); docstring `AgentState` под `solve: SolveState`, удалён мёртвый CSS `.chips`/`.tbl*`/`.rel-graph`, `max(m1_failures, sql_failures)` → `m1_policy.failed_attempts` (BL-112); R2-тест `c.* IS NOT NULL` и `orders`/`customers` в `forbidden` (BL-114). Deprecated-поля `StepEvent.tables`/`join_edges` не удалялись (breaking) — BL-115, решение владельца.
- **S11018 (BL-111, D-080):** `AGENTS.md` синхронизирован с целевым контуром/каноном — пакет v1.17 / 14 ADR (`ADR-001…014`), актуальные слои `domain`/`ports`/`services`/`infrastructure`/`orchestration`, `src/apps`/`src/tests`/split-миграции; решение владельца: `hw-*` не трогаем — остаются как есть, `.docs/` не изменялся (D-011).
- **S11019 (BL-113, D-081/R1–R7):** якоря `mandatory_predicates` таблицы, введённой ребром `left`, код размещает в ON своего JOIN (`Skeleton.on_predicates`, в WHERE не требуются), остальные — в WHERE как раньше; неквалифицированный ключ расщепляется по таблицам; `JoinPlan`/ER и `skeleton_hash` не изменены (`Skeleton.on_predicates` аддитивен, дефолт пустой), `build_skeleton` fail-closed проверяет порядок `plan.tables` = порядок ввода рёбер. Валидатор: `SqlOnFilter.text` — нормализованный текст с резолвнутыми алиасами; ON-якорь обязан войти в `on_filters` своего джойна; копия не-IS-NULL ON-якоря в WHERE при anti-join-маркере `T.<to_key> IS NULL` — hallucination, вне anti-join копия в WHERE разрешена (R1). `find_join_paths` отдаёт аддитивный `on_predicates` на ребре left (payload `mandatory_predicates` не изменён); описание/промпт `reason` требуют `on_predicates` только в ON того же JOIN без копии в WHERE. Clean mini-eval 12 на `94a7d0e` (`git_dirty=false`): 12/12 (100%), 5.0131 ₽, 279.5 с; ACL/deny-list/read-only/лимиты не ослаблены; канон синхронизирован (ADR-005 v1.13, ADR-006 v1.17, ADR-014 v1.4, security v2.24, prd v1.20, model-card v1.11, ARCHITECTURE, arch-package v1.18, quality).
- **Ревью:** S11017 — Critical 0 / Important 1 / Minor 1 → закрыты `cdee413`, re-review Ready: Yes; S11018 — Critical 0 / Important 4 / Minor 2 → закрыты `a551131`, re-review Ready: Yes; S11019 — Critical 0 / Important 3 / Minor 4 → закрыты `94a7d0e` + R7 mini-eval, финальный verdict Ready: Yes (детали — `REVIEW-GATE` в `solution/sessions/archive/S1101{7,8,9}_session.md`).

## Blockers / Risks

- [ ] **Решение владельца по revisit ADR-014 §5:** target после S11016 достиг всех порогов NFR-6 (success 0.9583, accuracy 0.9167, join 0.875, health 0.0345, ACL=0), но V5 по-прежнему лучше по accuracy (1.0), стоимости (~4×) и p95 (13.4 с vs 29.8 с); нужен выбор — выпуск/PR `milestone/target-arch` → `dev`/`main` или дальнейшее развитие. Выпуск/PR — отдельное решение владельца.
- [ ] **NFR-1 p95 latency:** 29829 мс > 20 с (S11016, порог не выполнен). Остаточные quality-разрывы S11016: q02 (done, неверный результат), q24 (budget_stop на 10 вызовах), q19 (join_ok=false при верном результате).
- [ ] **BL-115:** deprecated-поля `StepEvent.tables`/`join_edges` в OpenAPI/`STEP_KEYS` — удаление breaking для клиентов; нужно решение владельца (вынесено из BL-112 в S11017).
- [ ] **Внешний лимит шлюза:** 2026-12-19 дневной лимит ключа (100 ₽) остановил промежуточные прогоны; при повторных прогонах следить за `429` и не подменять провайдера.

## Decisions Made

- **D-076** (2026-12-19, S11016 canon-check): rulings R1–R5 — уровни изменений A/B/C, R2 безопасные сообщения/события, R3 запрет dataset-литералов, R4 условия закрытия feat-104, R5 синхрон канона; пороги качества.
- **D-077** (2026-12-19, S11016/R-ON): безопасные дополнительные ON-фильтры только по квалифицированным колонкам `to_table` при точных ключевых парах/типе/порядке JOIN; ACL/`skeleton_hash`/`mandatory_predicates` без изменений; residual → BL-113.
- **D-078** (2026-12-20, S11016): финальный clean-замер на `7a3c6fa` — mini 12/12; HW-06 success 0.9583/accuracy 0.9167/join 0.875/health 0.0345/avg 0.419912 ₽/p95 29829 мс/ACL-leak=0, adv 5/5 PASS; пороги feat-104 достигнуты; `feat-104` → `passing`.
- **D-079** (2026-12-20, S11017): закрыты BL-109/110/112/114 без изменения runtime-семантики, прав, лимитов, валидатора и JSON-контракта ответа; deprecated-поля `StepEvent.tables`/`join_edges` оставлены (breaking) — BL-115.
- **D-080** (2026-12-20, S11018): `hw-*` не трогаем — остаются как есть (решение владельца); `AGENTS.md` синхронизирован (v1.17, 14 ADR, целевой контур); BL-111 закрыт.
- **D-081** (2026-12-20, S11019 canon-check/R1–R7): `Skeleton.on_predicates` — якоря nullable-стороны left-ребра в ON своего JOIN, остальные — в WHERE; `skeleton_hash` не изменён; `SqlOnFilter.text`/проверка ON-якорей и anti-join-дубля в WHERE; `on_predicates` в `find_join_paths`/промпте; ревизии ADR-005 v1.13 / ADR-006 v1.17 / ADR-014 v1.4; clean mini-eval 12 — 12/12.
- Полный сжатый журнал — [DECISIONS.md](DECISIONS.md).

## Notes for Next Session

- **Активно (2026-12-21):** S11020 на `harness/target-tails` (от `milestone/target-arch` @ `28c59b7`) — cheap-качество: диагностика и общие улучшения мини-eval/live `ok`; all-cheap = dev-конфиг (D-082), baseline `.harness/eval/cheap-baseline/`; новые замеры — `.harness/eval/cheap-runs/s11020/`. Следом S11021 → S11022 → S11023 → S11024* (план — `docs/plans/2026-12-21-target-tails-batch.md`).
- **Следующее:** по решению владельца: merge `feat-104-quality` → `milestone/target-arch` выполнен следом за этим слиянием; далее — выпуск/PR `milestone/target-arch` → `dev` (затем release PR → `main`) или отдельная волна по остаточным q02/q24/q19/p95 / BL-115. Новая фича в `feature_list.json` не начата; WIP=1 свободен.
- **Состояние веток:** `harness/backlog-minors` (S11017), `harness/bl-111-hw-sync` (S11018), `harness/bl-113-mandatory-predicates` (S11019) влиты в `feat-104-quality`; закрытые сессии — в `solution/sessions/archive/`, BL-109/110/111/112/113/114 — в `solution/backlog/archive/`, BL-115 открыт. Нумерация решений в merge: D-079 (S11017), D-080 (S11018), D-081 (S11019 — переименован из D-079 при слиянии, т.к. обе ветки независимо заняли номер).
- **Куда подключать/что не сломать:** целевой ReAct-контур — единственный runtime: `composition/container.py` → `build_target_fsm`/`build_container`; `domain/skeleton.py` (`Skeleton.on_predicates`, `render_plan_on_predicates`, `skeleton_digest`) + `domain/sql_validation.py` (`_check_skeleton`, `_check_on_anchors`, `_check_on_filter`) + `application/services/validate_sql_service.py` (`_on_filter` → `SqlOnFilter.text`) — S11019/BL-113; `react_tool_handlers._query_plan_payload` — `query_plan` без сырого `plan` и аддитивный `on_predicates`; `application/services/m1_policy.py::failed_attempts` — попытки M1 (S11017); `composition/answer_contract.py::note_text` — рендер допущений; `ValkeyCheckpointer` allowlist включает `Skeleton`/`SqlOnFilter`; `PgTraceWriter` читает `solve.artifact`/`solve.execution`/`solve.final`.
- **Инварианты:** ACL-leak=0, AST-валидация/deny-by-default, read-only `agent_ro` (LIMIT 1000/timeout 30s), капы 10/90с/2₽, M1≤3, честный `incomplete`/`degrade`, `finish`-гейт не ослаблять; 8 инструментов без ADR не менять; eval-контур: gold вне окна, одноразовый `take`, строки не в state/трассе/отчёте; не подменять эталонные датасеты/пороги/health-гейт; `StepEvent.tables`/`join_edges` не удалять без решения владельца (BL-115); `AGENTS.md` — не переписывать `hw-*` (D-080).
- **Тесты/ловушки:** полный `make check` после merge — зелёный (ruff/format, `lint-imports` 10/10, guard 89, rituals 38/38; числа — в отчётах сессий); при недоступной инфре DB-тесты скипаются. Артефакты замеров: S11016 — `.harness/eval/ab/s11016-mini/` и `s11016-hw06/`; S11019 — `.harness/eval/ab/s11019-mini/` (12/12, 5.0131 ₽, 279.5 с, коммит `94a7d0e`, вне git).
- **Окружение:** Windows/Git Bash, `uv run`/`make`; target-инфра (postgres/business-postgres/neo4j/valkey) поднята; `.env`/`.env.local` на месте (значения не печатать/не коммитить); ветка `feat-104-quality` clean и restartable через `./init.sh`.
