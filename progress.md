# Session Progress Log

<!-- Журнал сессий агента. Обновлять Current State и Notes for Next Session в конце
     каждой сессии. Секции — только уникальные носители (D-043); заголовки не
     переименовывать — их ищут скрипты проверки. -->

## Current State

**Last Updated:** 2026-12-19

**Session ID:** S11013 (2026-12-19, cleanup V5, канон, финальный eval, ревью и закрытие), ветка `feat-103-eval-ab` (от `milestone/target-arch`, база `7e3cb40`); предыдущая — S11012; полная история — `solution/sessions.md` и `solution/sessions/archive/`.

**Active Feature:** `feat-103` — `passing` (закрыта S11013 через `make verify-feature F=feat-103`; WIP=1, следующая фича не выбрана).

**Last commit:** код `f4bcf0b` (удаление V5 pipeline/узлов/сервисов/legacy-тестов + синхронизация канона) → `7b46a83` (закрытие 9 Important первого ревью: target-факты `PgTraceWriter`, ReAct-цикл/панели frontend, канон) → `1030a60` (остаточный Important/SSE `attempt`, openapi 1.4.1, тесты, BL-112); закрытие S11013 — коммит `make close-session`. `make check` EXIT=0 на `1030a60`: **1525 passed / 16 skipped / 1 warning**; ruff/format чисто, `lint-imports` 10/10, guard self-test 89 assertions, ritual self-test 38/38, инфра поднята.

**Где мы:** S11013 удалила мёртвый V5 pipeline/узлы/сервисы/legacy-тесты (`orchestration/graph.py`, `routing.py`, V5 node/service-модули, `domain/degradation.py`, `_legacy_v5.py`; общие примитивы сохранены), перевела живые integration-тесты API/auth/trace на целевой `build_container`, убрала V5-события/декоративную метрику `agent_validator_rejects_total`, синхронизировала канон/диаграммы/наблюдаемость (включая `PgTraceWriter` target-артефакт/`budget_used`, frontend-этапы target и счётчик `attempt` без мёртвых панелей). Целевой ReAct-контур (`resolve_access → clarify? → solve(reason ⇄ act) → interpret`, 8 инструментов, `finish`-гейт, детерминированный `interpret`) — единственный исполняемый runtime; `AGENT_MODE`/старый pipeline недоступны.

**Финальный clean-замер gate батча 4 (`.harness/eval/ab/final-*-r7/`, `agent.git_rev=1030a60`, `git_dirty=false`):**
- **Mini-eval 12:** 11/12 (91.7%), 4.6525 ₽, 246.5 с; единственный FAIL q8 — `done`, но числа заказов 175/155/70 расходятся с эталоном 117/105/45 (честный fail, не подгонялся).
- **HW-06 eval 29:** raw success 0.875 (21/24), accuracy 0.7917 (19/24), join-correctness 0.6875 (11/16), avg cost 0.462742 ₽ (сумма 11.1058 ₽), p95 32160 мс, ACL-leak=0, injection-scene-done=0, trace_missing=5 (5 состязательных clarification-пауз), indeterminate=0. ReAct: шаги 162 (avg 5.586/max 10), llm 162, tools 159, m1 3, sql_failures 9 (3 кейса с ремонтом), clarify_rounds 8, degrade 3 / budget_stop 0, incomplete 3 / truncated 0. **Health 0.1034 (3/29 > 5%) — headline-метрики скрыты гейтом I-7**, raw-цифры выше. FAIL: q06/q09/q15 (`degrade`), q16/q23 (`done`, неверный ответ); 5 состязательных кейсов завершились штатным `clarification` и PASS.
- **Сравнение A/B (одинаковые модели qwen/qwen4-35b-a3b + deepseek/deepseek-v4.1-flash-1214, температура 0, датасеты, капы `FSM_MAX_LLM_CALLS=10`, дедлайн 90с):** target baseline S11011 — mini 1/12 (7.7051 ₽, 394.9 с), HW-06 success 0.75/accuracy 0.4583/join 0.625/avg cost 0.546828 ₽/p95 63706 мс/health 0.2069/trace_missing 4; V5 (`e41a0fe`) — mini 12/12 (1.1832 ₽, 191.8 с), HW-06 success 1.0/accuracy 1.0/join 0.9375/0.102072 ₽/p95 13443 мс/health 0; MVP (`a542cd8`) — mini skip, HW-06 success 0.5417/accuracy 0.4167/join 0.5625/0.11805 ₽/p95 47189 мс/health 0.3793 (15 clarify-пауз — ограничение раннера). Финальный target улучшил raw-метрики против своего baseline (accuracy +33.3 п.п., success +12.5 п.п., join +6.25 п.п., cost −15.4%, p95 −49.5%, health 0.2069→0.1034), но уступает V5 по accuracy/стоимости/p95 → **revisit-триггер ADR-014 §5 активен**, решение о выпуске/развитии/принятии разрыва — за владельцем, без тихого возврата V5.

## Blockers / Risks

- [ ] **Решение владельца по revisit ADR-014 §5:** target после доводки и clean-замера лучше baseline, но V5 по-прежнему лучше по accuracy (0.7917 vs 1.0), стоимости (~4.5×) и p95 (32.2 с vs 13.4 с); нужен выбор — пересмотр каталога/капов/архитектуры или принятие разрыва как известного долга. Выпуск/PR `milestone/target-arch` → `dev`/`main` — отдельное решение владельца; прямых пушей/мержей не было.
- [ ] **Health-гейт I-7 на финальном clean-прогоне:** 3/29 (0.1034) > 5% из-за трёх `degrade` (q06/q09/q15); headline скрыт, отчёт честно показывает raw-метрики. Остаточные FAIL: q06/q09/q15 (degrade), q16/q23 (done, неверный ответ), mini q8 (числа заказов не совпали с эталоном). Не ослаблять валидацию/права/лимиты/`incomplete` ради метрик; разбирать по трассам в отдельной волне при решении владельца.
- [ ] **BL-111:** синхронизация `hw-*` и `AGENTS.md` со stale-ссылками/фактами батча 4 — отдельная явная сессия (D-037/R1); в S11013 не редактировались.
- [ ] **BL-112:** остаточные Minor (docstring `AgentState`, мёртвые CSS-классы `.chips`/`.rel-graph`/`.tbl-*`, deprecated-поля `StepEvent.tables`/`join_edges` — удаление из контракта по решению владельца).
- [ ] **Гигиена:** `.harness/`/eval-артефакты вне git; секреты/DSN/сырые строки/SQL/вопросы не в docs/отчётах/логах; `.docs/` READ ONLY (D-011); `milestone/v5`/`milestone/mvp` не изменялись; внешний LLM-шлюз может быть нестабилен (при сбое — честный skip/повтор, не подмена провайдера).

## Decisions Made

- **D-074** (2026-12-19, S11013): canon-check `needs-decision → R1–R8`: `hw-*` вне скоупа → BL-111; общие примитивы сохранены; удаление только после grep; legacy-тесты живых поверхностей переведены на target; V5-события/метрика удалены после сверки с observability/openapi; `feat-103 → passing` только после полного HW-06 29 на финальном коде; код-удаление и затронутые доки/диаграммы — одним коммитом.
- **D-075** (2026-12-19, S11013): финальный clean-замер на `1030a60` (`git_dirty: false`) зафиксирован как Layer 3 evidence батча 4 и заменяет предварительный post-fix S11012; `code-reviewer` (2 прохода) — Critical 0, Important 9 закрыты `7b46a83`, остаточный Important 1 закрыт `1030a60`, Minor → BL-112; `feat-103` → `passing` через `make verify-feature F=feat-103`; решение о выпуске/PR — за владельцем.
- Полный сжатый журнал — [DECISIONS.md](DECISIONS.md).

## Notes for Next Session

- **Следующее:** только после решения владельца: (а) выпуск/PR `milestone/target-arch` → `dev` (затем release PR → `main`), либо (б) отдельная волна по revisit ADR-014 §5/остаточным FAIL (q06/q09/q15/q16/q23, mini q8) и/или BL-111 (`hw-*`/`AGENTS.md`), BL-112 (косметика). Новая фича в `feature_list.json` не начата; WIP=1 свободен.
- **Куда подключать/что не сломать:** целевой ReAct-контур — единственный runtime: `composition/container.py` → `build_target_fsm`/`build_container`; `run_events.py` (`STEP_KEYS`, `_retry_attempt` = `max(m1_failures, sql_failures)`, openapi 1.4.1); `PgTraceWriter` читает `solve.artifact`/`solve.execution`/`solve.final`; `frontend.py` этапы target/`attempt`, мёртвые панели и V5-события удалены.
- **Инварианты:** ACL-leak=0, AST-валидация/deny-by-default, read-only `agent_ro` (LIMIT 1000/timeout 30s), капы 10/90с/2₽, M1 ≤3, честный `incomplete`/`degrade`, `finish`-гейт не ослаблять; 8 инструментов без ADR не менять; eval-контур: gold вне окна, одноразовый `take`, строки не в state/трассе/отчёте; не подменять эталонные датасеты/пороги/health-гейт.
- **Тесты/ловушки:** полный `make check` — **1525 passed / 16 skipped / 1 warning** (инфра поднята), `lint-imports` 10/10, guard 89, rituals 38/38; при недоступной инфре DB-тесты скипаются. Артефакты финального замера — `.harness/eval/ab/final-mini-r7/` и `final-hw06-r7/` (вне git); Baseline/протокол — `.harness/eval/ab/protocol.md`, `analysis.md`, `summary.md`.
- **Окружение:** Windows/Git Bash, `uv run`/`make`; target-инфра (postgres/business-postgres/neo4j/valkey) поднята; `.env`/`.env.local` на месте (значения не печатать/не коммитить); ветка `feat-103-eval-ab` clean и restartable через `./init.sh`.
