# Session Progress Log

<!-- Журнал сессий агента. Обновлять Current State и Notes for Next Session в конце
     каждой сессии. Секции — только уникальные носители (D-043); заголовки не
     переименовывать — их ищут скрипты проверки. -->

## Current State

**Last Updated:** 2026-12-20

**Session ID:** S11019 (2026-12-20, BL-113: `mandatory_predicates` × LEFT anti-join — canon-check R1–R7/D-079, код/тесты/канон), ветка `harness/bl-113-mandatory-predicates` (от `feat-104-quality`, база `c6177e7`); предыдущая — S11016; полная история — `solution/sessions.md` и `solution/sessions/archive/`.

**Active Feature:** `feat-104` — `passing` (закрыта S11016 через `make verify-feature F=feat-104`; S11019 без фичи, states не меняются; WIP=1, следующая фича не выбрана).

**Last commit:** S11019 — якоря nullable-стороны left-ребра (`Skeleton.on_predicates`), `SqlOnFilter.text`/`_check_on_anchors`, `on_predicates` в `find_join_paths`/промпте, ревизии ADR-005 v1.13 / ADR-006 v1.17 / ADR-014 v1.4, новый `test_skeleton.py`; закрытие S11019 — коммит `make close-session`. `make check` EXIT=0: **1566 passed / 16 skipped / 1 warning**; ruff/format чисто, `lint-imports` 10/10, guard self-test 89 assertions, ritual self-test 38/38, инфра поднята.

**Где мы:** S11019 закрыла BL-113 (P3) по ruling R1–R7 (D-079, вариант b без изменения `skeleton_hash`). Якоря `mandatory_predicates` таблицы, введённой ребром `left`, размещает код в ON своего JOIN (`Skeleton.on_predicates`; в WHERE не требуются), остальные якоря (сохранённая сторона, обе стороны `inner`) — в WHERE как раньше; неквалифицированный ключ расщепляется по таблицам; `JoinPlan`/ER не менялись, `skeleton_hash` не изменён (дайджест над key-only `join_sections` + полным списком якорей), `Skeleton.on_predicates` аддитивен (дефолт пустой, старые чекпойнты совместимы); `build_skeleton` fail-closed проверяет порядок `plan.tables` = порядок ввода рёбер (ревью). Валидатор: `SqlOnFilter.text` — нормализованный текст с резолвнутыми алиасами; ON-якорь обязан войти в `on_filters` своего джойна; копия не-IS-NULL ON-якоря в WHERE при anti-join-маркере `T.<to_key> IS NULL` — hallucination («уберите копию из WHERE»), вне anti-join копия в WHERE разрешена (R1). `find_join_paths` отдаёт аддитивный `on_predicates` на ребре left (payload `mandatory_predicates` не изменён); описание инструмента и промпт `reason` явно требуют класть `on_predicates` только в ON того же JOIN без копии в WHERE. ACL/deny-list/read-only/лимиты не ослаблены; BL-113 закрыт; канон синхронизирован (ADR-005/006/014, security, prd, model-card, ARCHITECTURE, arch-package, quality). **Clean mini-eval 12 на финальном коммите `94a7d0e` (`git_dirty=false`):** 12/12 (100%), 5.0131 ₽, 279.5 с (q1–q10/q12 `done`, q11 `clarification`; артефакты `.harness/eval/ab/s11019-mini/`, вне git); ревью — см. `REVIEW-GATE` S11019.

## Blockers / Risks

- [ ] **Решение владельца по revisit ADR-014 §5:** target после S11016 достиг всех порогов NFR-6 (success 0.9583, accuracy 0.9167, join 0.875, health 0.0345, ACL=0), но V5 по-прежнему лучше по accuracy (1.0), стоимости (~4×) и p95 (13.4 с vs 29.8 с); нужен выбор — выпуск/PR `milestone/target-arch` → `dev`/`main` или дальнейшее развитие. Выпуск/PR — отдельное решение владельца; прямых пушей/мержей не было.
- [ ] **NFR-1 p95 latency:** 29829 мс > 20 с (S11016, порог не выполнен). Остаточные quality-разрывы S11016: q02 (done, неверный результат), q24 (budget_stop на 10 вызовах), q19 (join_ok=false при верном результате).
- [ ] **BL-114:** R2-гигиена тестов S11016 (ветка `has_star` в тесте утечек ON-сообщений; имена таблиц фикстуры в `forbidden` теста промпта/описаний) — тестовая правка без изменения runtime (S11017).
- [ ] **BL-111 / BL-112:** синхронизация `hw-*`/`AGENTS.md` (S11018/D-037) и косметические Minor S11013 (S11017) — отдельные ветки, не смержены в этот checkout; в этом дереве беклог ещё держит их открытыми до merge.
- [ ] **Внешний лимит шлюза:** 2026-12-19 дневной лимит ключа (100 ₽) остановил промежуточные прогоны; при повторных прогонах следить за `429` и не подменять провайдера.

## Decisions Made

- **D-076** (2026-12-19, S11016 canon-check): rulings R1–R5 — уровни изменений A/B/C, R2 безопасные сообщения/события, R3 запрет dataset-литералов, R4 условия закрытия feat-104, R5 синхрон канона; пороги качества.
- **D-077** (2026-12-19, S11016/R-ON): безопасные дополнительные ON-фильтры только по квалифицированным колонкам `to_table` при точных ключевых парах/типе/порядке JOIN; ACL/`skeleton_hash`/`mandatory_predicates` без изменений; residual → BL-113.
- **D-078** (2026-12-20, S11016): финальный clean-замер на `7a3c6fa` (`git_dirty=false`) — mini 12/12; HW-06 success 0.9583/accuracy 0.9167/join 0.875/health 0.0345/avg 0.419912 ₽/p95 29829 мс/ACL-leak=0, adv 5/5 PASS; пороги feat-104 достигнуты; остаточные q02/q24/q19/p95 и revisit ADR-014 §5 — за владельцем; `feat-104` → `passing` через `make verify-feature`, ревью Critical 0/Important 3→0/Minor 3→0 (2 → BL-114).
- **D-079** (2026-12-20, S11019 canon-check/R1–R7): `Skeleton.on_predicates` — якоря nullable-стороны left-ребра в ON своего JOIN, остальные — в WHERE; `skeleton_hash` не изменён; `SqlOnFilter.text`/проверка ON-якорей и anti-join-дубля в WHERE; `on_predicates` в `find_join_paths`/промпте; ревизии ADR-005 v1.13 / ADR-006 v1.17 / ADR-014 v1.4; промпт меняется → clean mini-eval 12.
- Полный сжатый журнал — [DECISIONS.md](DECISIONS.md).

## Notes for Next Session

- **Следующее:** по команде владельца: merge веток (`harness/bl-113-mandatory-predicates`, `harness/backlog-minors`, `harness/bl-111-hw-sync`) → `feat-104-quality`/`milestone/target-arch` и/или выпуск/PR `milestone/target-arch` → `dev`. Новая фича в `feature_list.json` не начата; WIP=1 свободен.
- **Запланированы/ведутся follow-up-сессии (в этом checkout до merge):** `S11017` — BL-109/110/112/114 (`harness/backlog-minors`); `S11018` — BL-111 (`harness/bl-111-hw-sync`); `S11019` — закрыта здесь (`harness/bl-113-mandatory-predicates`).
- **Куда подключать/что не сломать:** целевой ReAct-контур — единственный runtime: `composition/container.py` → `build_target_fsm`/`build_container`; `domain/skeleton.py` (`build_skeleton`/`Skeleton.on_predicates`/`render_plan_on_predicates`/`skeleton_digest`) + `domain/sql_validation.py` (`_check_skeleton`/`_check_on_anchors`/`_check_on_filter`) + `application/services/validate_sql_service.py` (`_on_filter` → `SqlOnFilter.text`) — S11019/BL-113; `react_tool_handlers._query_plan_payload` — `on_predicates`; `ValkeyCheckpointer` allowlist включает `SqlOnFilter`/`Skeleton`; `PgTraceWriter` читает `solve.artifact`/`solve.execution`/`solve.final`.
- **Инварианты:** ACL-leak=0, AST-валидация/deny-by-default, read-only `agent_ro` (LIMIT 1000/timeout 30s), капы 10/90с/2₽, M1≤3, честный `incomplete`/`degrade`, `finish`-гейт не ослаблять; 8 инструментов без ADR не менять; eval-контур: gold вне окна, одноразовый `take`, строки не в state/трассе/отчёте; не подменять эталонные датасеты/пороги/health-гейт.
- **Тесты/ловушки:** полный `make check` — **1566 passed / 16 skipped / 1 warning** (инфра поднята), `lint-imports` 10/10, guard 89, rituals 38/38; при недоступной инфре DB-тесты скипаются. Новый `test_skeleton.py` (золотые `skeleton_hash` inner/left/zero-edge, раскладка WHERE/ON, `assemble_sql`, fail-closed порядок `tables`, цепочка LEFT→LEFT).
- **Окружение:** Windows/Git Bash, `uv run`/`make`; target-инфра (postgres/business-postgres/neo4j/valkey) поднята; `.env`/`.env.local` на месте (значения не печатать/не коммитить); ветка `harness/bl-113-mandatory-predicates` clean и restartable через `./init.sh`.
