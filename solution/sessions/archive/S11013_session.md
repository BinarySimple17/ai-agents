# S11013 — Cleanup, канон, наблюдаемость, review

Этап: целевая линия, батч 4 — eval, A/B, доводка (ветка батча `feat-103-eval-ab` от `milestone/target-arch`) | Владелец: агент | Зависимости: S11012 | Оценка: 1.5 | Статус: ✅ 2026-12-19
Фичи: feat-103 — Eval, A/B и доводка целевой ReAct-архитектуры; feat-102 — passing (батч 3 и follow-up S11015 закрыты)
Роль по фиче: закрывает feat-103 — финальная сессия, через make verify-feature

## ⚠️ Прочитай перед началом

S11011–S11012 адаптировали eval/A-B и зафиксировали метрики target против замороженных V5/MVP. В репозитории ещё остаётся мёртвый старый V5 pipeline/legacy-код/тесты (`orchestration/graph.py`, `routing.py`, V5-сервисные узлы `generate_sql_node`/`generate_sql_service`, `plan_joins_node`/`plan_joins_service`, `execute_sql_node`, `interpret_result_node`/`interpret_result_service`, `diagnose_error_node`/`diagnose_error_service`, `clarify_node`/`clarify_service`, `degrade_node`/`degrade_service`, `build_skeleton_node`, `compact_result_node` и т.п.; `src/tests/integration/_legacy_v5.py` и завязанные на него legacy-тесты — что именно живо, проверить инвентаризацией), а канон-доки/диаграммы/наблюдаемость могут содержать следы старого маршрута или неполные факты батча 4. Финальная сессия приводит дерево и канон в чистое, проверяемое состояние.

Скоуп S11013:

1. **Удаление мёртвого старого маршрута/кода:** инвентаризировать, что из V5-pipeline (старые узлы/`stub_nodes`, `build_fsm_app`, старые сервисы/порты, `node_overrides`, legacy-тесты/`_legacy_v5.py`, устаревшие `xfail`/skip-обвязки) больше не используется runtime, инструментами, eval, demo, CLI/API или полезными тестами. Удалить только мёртвое; сохранить/перенести используемые примитивы (`domain/sql_validation`, `JoinPlan`, `EntityResolver`, общие planning-хелперы, `clarify_contract`, `safe_text` и т.п.), обновить импорты/`lint-imports`/конфиги/CI (`pyproject.toml`). Проверить, что целевой ReAct-маршрут остаётся единственным, тесты покрывают инварианты, а не удалённые заглушки.
2. **Синхронизация канона и документации:** привести к фактическому целевому состоянию: `docs/ARCHITECTURE.md` (as-is target), C4/диаграммы (`docs/diagrams/c4-*`, `state-agent.md`), `docs/prd.md` (статус FR/NFR/трассировка), `docs/security.md` (рубежи/права/терминалы/наблюдения), `docs/observability.md` (события/метрики ReAct, SSE/панели), `docs/RISKS.md` (закрытые/остаточные), `docs/quality-document.md` (оценки/evidence модулей), `DECISIONS.md` (сжатые решения D-* батчей 3–4), `progress.md`, `feature_list.json`, `solution/sessions.md`, план батчей и страницы `hw-*`/отчёты, на которые ссылается канон — без stale-ссылок и противоречий. Исторические ADR не переписывать; новые факты/отклонения — в план/ADR-014/новый ADR при необходимости. Зафиксировать факт батча 4 (метрики/A-B/cleanup) в плане и отчёте; отразить закрытие BL-107/108 (S11015) и факт отсутствия старого маршрута.
3. **Финальные проверки и gate батча 4:** прогнать `make check` (с инфрой и/или без — зафиксировать число passed/skipped и причину skip), `uv run lint-imports`, ритуальные self-tests; проверить чистый checkout/restartable `./init.sh`; убедиться, что `.harness/`/временные артефакты/debug-файлы не в git; зафиксировать evidence gate батча 4: mini-eval 12 и HW-06 eval на target, A/B-таблица против V5/MVP, ACL-leak=0, старый маршрут удалён/недоступен. При доступных инфре/`.env` — финальный живой smoke/выборка; иначе явный skip.
4. **Ревью и закрытие:** после зелёного `make check` — `code-reviewer` по диапазону `BASE..HEAD` (с учётом изменений батча 4/cleanup); Critical/Important закрыть (регрессионные тесты), Minor — в `solution/backlog/` или обоснованный ruling. Выполнить `make verify-feature F=feat-103` (verification `./init.sh`), заполнить отчёт/`progress.md`/гейты, закрыть сессию `make close-session`. Решение о выпуске/мерже `milestone/target-arch` в `dev`/`main` (PR) — за владельцем; без явной команды не пушить/не мержить в `dev`/`main`.

Сознательно НЕ делается:
- новые фичи/расширение датасета/CI-гейт N4/BL-025 сверх батча (решение владельца);
- переписывание исторических ADR/закрытых сессий и перенос изменений в `milestone/v5`/`milestone/mvp`;
- ослабление прав/валидации/лимитов/честности `incomplete` ради «чистоты» или метрик;
- автоматический release/merge в `dev`/`main`.

### Правила для исполнителя

1. Работать только на ветке `feat-103-eval-ab`; `milestone/v5`/`milestone/mvp` не изменять. Удалять только доказуемо мёртвый код: перед удалением — поиск использований по `src/`, `scripts/`, `Makefile`, CI, тестам; при сомнении оставлять/оформлять беклог, не ломать demo/eval/API.
2. Слои/контракты после cleanup сохраняются: `uv run lint-imports` зелёный; production не импортирует tests/legacy; целевой runtime — единственный путь; `AGENT_MODE`/старый pipeline не возвращаются.
3. Канон синхронизируется по факту, без выдуманных цифр: метрики/A-B берутся из артефактов S11011–S11012/отчётов; ссылки/пути/команды проверяются; исторические ADR — только дополнение/трассировка, не переписывание.
4. Секреты/PII/сырые строки/SQL не попадают в docs/отчёты/логи; `.harness/` не коммитить; ключи — только `.env`.
5. Финальные проверки: `make check` exit 0 до ревью; после ревью-фиксов — снова зелёный; `feat-103` закрывается только через `make verify-feature F=feat-103`; clean-state/ритуалы — по AGENTS.md.
6. Не удалять файлы, если на них есть ссылки в замороженных ветках/артефактах, требующих сохранности; для них — минимальная совместимость или отдельный беклог с обоснованием.

## Предусловия

- [x] S11012 закрыта: `test -f solution/sessions/archive/S11012_session.md` → exit 0; A/B-результаты/решения зафиксированы
- [x] `git branch --show-current` → `feat-103-eval-ab`; `feat-102` в `state=passing`, `feat-103` в `state=active` (WIP=1)
- [x] `make check` зелёный (baseline); для финального живого smoke/интеграции — инфра/`.env` доступны (иначе явный skip)
- [x] Рабочее дерево чистое перед финальным закрытием; замороженные ветки не изменены
- [x] Сессия СТАРТУЕТ: статус в шапке переведён в «◐ в работе» и ARCH-GATE резолвлен ДО кода (canon-check architect ✅ либо обоснованный N/A) — старт-гейт (`guard-subagents.sh --phase start`, D-027) проверяет только стартованные (◐) сессии; «[ ] не начата» — план, гейт её скипает

## Задачи

### Task 1: Инвентаризация и удаление мёртвого V5-кода

Составить список модулей/узлов/сервисов/тестов старого pipeline и их фактических потребителей (grep по `src/`, `scripts/`, `Makefile`, CI, тестам); удалить только неиспользуемые старые узлы/заглушки/`node_overrides`/legacy-тесты/`_legacy_v5.py` (если покрытие перенесено в S11007–S11012), обновить импорты и `pyproject.toml`/import-linter/CI при необходимости. Сохранить/вынести общие примитивы, используемые tools/eval/demo; проверить, что целевой runtime/тесты не зависят от удалённого. Прогнать `uv run lint-imports` и unit-тесты.

**✅ Самопроверка:**

```bash
uv run lint-imports   # exit 0
uv run pytest -q src/tests/unit src/tests/integration   # passed (integration — с инфрой или явный skip)
```

### Task 2: Синхронизация канона, docs и отчётности

Обновить `docs/ARCHITECTURE.md`, диаграммы (`c4-*`, `state-agent`), `prd.md`, `security.md`, `observability.md`, `RISKS.md`, `quality-document.md`, `DECISIONS.md`, `progress.md`, `feature_list.json`, `solution/sessions.md` и план батчей: факты целевого runtime, удалённого legacy, метрики baseline/A-B, оставшиеся риски/беклог, команды/пути. Проверить перекрёстные ссылки и отсутствие stale-упоминаний старого маршрута как действующего; исторические ADR не переписывать.

**✅ Самопроверка:**

```bash
# проверка ссылок/упоминаний и diff docs
git diff --check
make check   # EXIT=0
```

### Task 3: Финальные проверки, gate батча 4 и ревью

Прогнать полный `make check` в доступном контуре, `./init.sh` на чистом состоянии, проверить `.harness/`/временные/debug-артефакты вне git; зафиксировать evidence gate батча 4 (mini-eval 12, HW-06 eval 29, A/B-таблица, ACL-leak=0, старый маршрут недоступен). При доступных инфре/`.env` — финальный живой smoke; иначе явный skip. После зелёного `make check` — `code-reviewer` по диапазону `BASE..HEAD`, закрыть Critical/Important регрессионными тестами, Minor — в беклог/ruling. Заполнить отчёт/REVIEW-GATE/`progress.md`, `make verify-feature F=feat-103`, затем `make close-session`; решение о выпуске/PR `milestone/target-arch` → `dev`/`main` оставить владельцу.

**✅ Самопроверка:**

```bash
make check   # EXIT=0
make verify-feature F=feat-103   # feat-103 → passing, evidence записан
# при доступе: make dev TOKEN=... Q="..."  (финальный smoke)
# code-reviewer по BASE..HEAD → отчёт/REVIEW-GATE
```

## Критерии приёмки

- [x] Мёртвый V5 pipeline/legacy-код и тесты удалены без потери используемых инструментов/примитивов/eval/demo; целевой ReAct — единственный runtime; `lint-imports` и тесты зелёные.
- [x] Канон-доки/диаграммы/prd/security/observability/RISKS/quality/DECISIONS/feature_list/sessions синхронизированы с фактами батча 4; исторические ADR не переписаны; stale-ссылок нет.
- [x] Evidence gate батча 4 зафиксирован: mini-eval 12 и HW-06 eval на target, A/B против V5/MVP, ACL-leak=0, старый маршрут недоступен; живые артефакты не в git, секреты не утекли.
- [x] `make check` зелёный (с явной фиксацией skip при отсутствии инфры), репозиторий restartable с `./init.sh`; `code-reviewer` пройден (Critical/Important закрыты, Minor оформлены).
- [x] `make verify-feature F=feat-103` → `passing` с evidence; отчёт/гейты/`progress.md` заполнены; решение о выпуске/PR оставлено владельцу.

## Ловушки

1. **Слишком широкое удаление:** старые доменные/портовые примитивы могут использоваться target/eval/demo; удалять только после инвентаризации потребителей, иначе сломаются контракты/тесты/скрипты. Лучше оставить/перенести, чем молча удалить.
2. **Импорт legacy в production:** после переноса тестов убедиться, что `_legacy_v5.py`/старые сервисы не импортируются production-кодом; `lint-imports` и grep помогут, но проверять явно.
3. **Переписывание истории:** закрытые сессии/замороженные ветки/старые ADR не переписывать; факты — в текущие доки/новый раздел трассировки/ADR.
4. **Docs-дрейф:** после удаления кода обновить все ссылки/диаграммы/команды; stale-упоминание старого маршрута или удалённого файла — дефект синхронизации.
5. **Финальный gate без данных:** не подменять реальные mini-eval/HW-06/A-B цифры ожиданиями; если шлюз/инфра недоступны в этой сессии, использовать зафиксированные артефакты S11011–S11012 с явной ссылкой/оговоркой и не выдавать skip за прогон.
6. **Ритуал закрытия:** `verify-feature` требует `state=active`, зелёный `make check` и заполненные гейты; `close-session` проверяет чистоту дерева вне allowlist/отчёт. Не забыть `REVIEW-GATE` с BASE..HEAD и `progress.md`; `milestone/target-arch` merge/PR — только по решению владельца.
7. **Секреты/артефакты:** `.env`, токены, сырые строки/логи не в docs/отчёте/коммите; `.harness/` gitignored; проверить `git status` перед закрытием.

## Гейты субагентов (заполняется по факту, до закрытия сессии)

- ARCH-GATE: ✅ needs-decision→rulings (architect canon-check 2026-12-19 по S11013_session.md): R1–R8 применены — `hw-*` вне скоупа (D-037, BL-111); общие примитивы сохранены (`routing`-флаги перенесены в target, `plan_joins_service` — демо, `initial_state` — отдельный модуль, `validate_sql_service`, `m1_policy`, `join_plan_mapping`, `clarify_*`, `safe_text`, `plan_candidates`, `domain/sql_validation`); legacy-тесты живых поверхностей мигрированы на target (`test_agent_api`, `test_auth_service`, `test_query_trace_writer`), чисто V5-механики удалены; docs-список дополнен (`arch-package.md`, `adr/README.md`, `sequence-query.md`, `model-card.md`); V5-события `tracer.py` удалены после проверки observability/openapi; `feat-103` → `passing` только после полного HW-06 29 на финальном коммите (R7); удаление кода и затронутых доков — одним коммитом (R8). Слои/контракты безопасности не меняются, новый ADR не требуется, merge/PR — за владельцем.
- REVIEW-GATE: ✅ Ready to merge? Yes — Critical 0 / Important 0 (первый проход `c3d28df..f4bcf0b`: Critical 0 / Important 9 закрыты `7b46a83`; re-review `c3d28df..7b46a83`: Critical 0 / Important 1 закрыт `1030a60`; проверка fix-коммита `7b46a83..1030a60`: Critical 0 / Important 0, оставшиеся Minor → BL-112) + `c3d28df..1030a60`; док-синк `21e278d`/BL-112/примеры openapi — без изменения runtime.

## Отчёт по сессии (заполняется по факту)

- Сделано:
  - **Task 1 (cleanup, `f4bcf0b`):** инвентаризация и удаление мёртвого V5 pipeline/узлов/сервисов/legacy-тестов (`orchestration/graph.py`, `routing.py`, V5 node/service-модули, `domain/degradation.py`, `test_graph`/`test_generate_sql`/`test_validate_sql_node`/`test_execute_sql_node`/`test_diagnose`/`test_clarify`/`test_retry_cycle`/`test_clarify_resume`, `_legacy_v5.py`); общие примитивы сохранены (`validate_sql_service`, `join_plan_mapping`, `plan_candidates`, `entity_resolver`, `plan_joins_service` для демо, `resolve_access_*`, `clarify_contract`/`clarify_text_guard`, `safe_text`, `m1_policy`, `initial_state`); живые integration API/auth/trace переведены на target `build_container`; `lint-imports` 10/10, тесты зелёные.
  - **Task 2 (канон, `f4bcf0b` + `7b46a83` + `1030a60`):** синхронизированы ARCHITECTURE, диаграммы (`state-agent`, `c4-l3-agent`, `sequence-query`, `er-data-model`), prd, security, observability (openapi 1.4.1, `attempt`, deprecated `tables`/`join_edges`), RISKS, quality-document, DECISIONS (D-074), arch-package/ADR index/model-card, план батчей, progress; `PgTraceWriter` читает целевой `solve.artifact`/`solve.execution`/`solve.final`; frontend: удалены мёртвые панели «Таблицы»/«Связи», счётчик повторов ReAct/M1 из `attempt`; исторические ADR не переписаны; `hw-*`/`AGENTS.md` → BL-111.
  - **Task 3 (финал/ревью):** `make check` EXIT=0 — **1525 passed / 16 skipped / 1 warning**, ruff/format чисто, `lint-imports` 10/10, guard self-test 89 assertions, ritual self-test 38/38; `./init.sh` restartable; `.harness/`/артефакты вне git, секреты/DSN/строки не утекли. Финальный clean-замер (`1030a60`, `git_dirty=false`, артефакты `.harness/eval/ab/final-mini-r7/` и `final-hw06-r7/`): mini 11/12 (4.6525 ₽, 246.5 с; q8 fail — числа заказов 175/155/70 vs эталон 117/105/45); HW-06 29 raw success 0.875 (21/24)/accuracy 0.7917 (19/24)/join 0.6875 (11/16)/avg cost 0.462742 ₽/p95 32160 мс/ACL-leak=0/trace_missing=5/indeterminate=0, шаги 162 (avg 5.586/max 10), m1 3, sql_failures 9 (3 кейса с ремонтом), degrade 3/budget_stop 0/incomplete 3; health 0.1034 (3/29 > 5% — headline скрыт гейтом I-7; FAIL q06/q09/q15/q16/q23; 5 состязательных clarification PASS). A/B против V5 (`e41a0fe`)/MVP (`a542cd8`) зафиксирован в ARCHITECTURE/RISKS/quality/плане; revisit ADR-014 §5 активен — решение владельца.
  - **Ревью:** code-reviewer #1 `c3d28df..f4bcf0b` — Critical 0 / Important 9 / Minor; все Important закрыты `7b46a83` с регрессионными тестами (`test_pg_trace_writer`, `test_run_events`, `test_frontend`, `test_console_tracer`). Re-review `c3d28df..7b46a83` — Critical 0 / Important 1 (OpenAPI `attempt`) / Minor 5; Important + часть Minor закрыты `1030a60`, остаточные Minor → BL-112; проверка fix-коммита `7b46a83..1030a60` — Critical 0 / Important 0.
  - **Закрытие:** `make verify-feature F=feat-103` (verification `./init.sh`) → `passing`, evidence в `feature_list.json`; `make close-session S=S11013 MSG=...`; решение о выпуске/PR `milestone/target-arch` → `dev`/`main` оставлено владельцу.
- Отклонения от плана:
  - Финальный HW-06 29 переснят на чистом `1030a60` (`git_dirty=false`) после review-фиксов; предыдущий замер `7b46a83`/грязное дерево оставлен в `.harness/eval/ab/final-hw06/` как история, каноническое evidence — `final-hw06-r7`. На clean-прогоне health 0.1034 (3 degrade > 5%) — headline скрыт гейтом I-7; raw-метрики и FAIL зафиксированы честно, пороги/инварианты не подгонялись.
  - `hw-*`/`AGENTS.md` и косметические Minor не правились — вынесены в BL-111/BL-112 (R1/D-037, объём).
- Перенесено в другие сессии:
  - BL-111 (`solution/backlog/BL-111-hw-artifacts-stale-after-target.md`) — синхронизация `hw-*` и `AGENTS.md` со stale-фактами батча 4 (отдельная явная сессия, D-037/R1).
  - BL-112 (`solution/backlog/BL-112-s11013-review-residual-minors.md`) — docstring `AgentState`, мёртвые CSS-классы, deprecated-поля `StepEvent.tables`/`join_edges`.
