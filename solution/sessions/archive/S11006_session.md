# S11006 — Сквозной прогон и терминальность

Этап: целевая линия, батч 2 — каркас FSM + ReAct (ветка батча `feat-101-react-core` от `milestone/target-arch`) | Владелец: агент | Зависимости: S11005 | Оценка: 1.5 | Статус: ✅ 2026-12-18
Фичи: feat-101 — Каркас FSM + ReAct: контракт solve, Tool Gateway и сквозной путь; их dependencies уже в passing
Роль по фиче: закрывает feat-101 — финальная сессия, через make verify-feature

## ⚠️ Прочитай перед началом

S11004–S11005 построили контракт/шлюз, макро-граф, ReAct-подграф и базовые инструменты. Runtime (`build_container` → `answer_question`, CLI, `agent-api`, frontend, eval) всё ещё может использовать старый pipeline; в этой сессии целевой маршрут становится **единственным**.

Скоуп S11006:
1. **Проводка runtime на целевой маршрут:** `composition` собирает целевой ReAct-граф/раннер и оборачивает его в существующую цепочку `SchemaFreshnessRunner → GraphSyncRunner → TraceFinalizerRunner` (порядок и fail-closed freshness сохраняются). `answer_question.run/resume` у CLI/API/frontend/eval идёт только через `solve`; старые pipeline-узлы/`node_overrides` не собираются на исполняемом пути, `AGENT_MODE`/фолбэка нет. Старый код можно оставить мёртвым до S11013, но из runtime он недоступен.
2. **Терминальность и `interpret`:** кодовый переход в `interpret` только после валидного `finish` (план/валидированный SQL/результат); бизнес-интерпретация строится из компактного результата, без утечки внутренних имён/секретов; `degrade` — безопасный отказ (ACL/политика — без ретрая, исчерпание M1/инструментов — деградация), `budget_stop` — при исчерпании LLM-вызовов/итераций/дедлайна/₽ с `incomplete=True`; неполное не выдаётся за полное; `final_answer`/`FSMResult`/HTTP-SSE/`answer_contract` сохраняют внешний контракт.
3. **Scripted e2e и инварианты:** скриптованный LLM (фейк/инъекция, без реального шлюза) проводит 2–3 вопроса от входа до ответа через `solve`; каждый шаг и инструмент видны в трассе; наблюдение меняет следующее действие; капы и терминальные исходы проверены; ACL-отказ → немедленный `degrade` без ретрая; `budget_stop` → `incomplete=True`; старый маршрут не выбирается/недоступен из runtime. Обновить/починить затронутые тесты, не ослабляя инварианты.
4. **Ручной smoke и закрытие:** один ручной прогон на живом шлюзе (`.env` с ключом, split-инфра + `make refresh-schema`) с фиксацией маршрута/исхода/трассы без ключей; обновить затронутые docs; прогнать `make verify-feature F=feat-101` (закрывает фичу), отчёт и гейты ревью; зафиксировать evidence gate батча 2 (2–3 скриптованных вопроса через `solve`, трасса, капы/терминалы, зелёный `make check`).

Сознательно НЕ делается:
- `check_cost`, `ask_clarification`/полный interrupt-resume, ремонт SQL, q6/q8-сценарии (батч 3);
- удаление старых V5-модулей/тестов и финальная синхронизация всего канона (S11013);
- возврат `AGENT_MODE`, pipeline по умолчанию или параллельного маршрута;
- новый eval-сет/A-B-прогон (батч 4).

### Правила для исполнителя

1. Работать только на ветке `feat-101-react-core`; `milestone/v5`/`milestone/mvp` не изменять. Ветка после закрытия сессии готова к gate и merge в `milestone/target-arch` (merge — по команде владельца/плану).
2. Runtime-путь один: `answer_question` → freshness → graph sync → целевой ReAct-раннер → финализатор. Не оставлять скрытый выбор старого графа по флагу/окружению; `AGENT_MODE` не вводить.
3. Не ослаблять существующие инварианты и тесты ради зелёного `make check`: права deny-by-default, AST-валидация до исполнения, повторная проверка в `execute_query`, read-only `agent_ro`, LIMIT 1000/timeout 30 s/second-lock, запрет DDL/DML/`EXPLAIN ANALYZE`, ACL-leak=0.
4. Внешние контракты (`FSMResult.outcome/paused/clarify_question`, `final_answer`, SSE-события, `/livez`/`/readyz`) сохранить; тесты старых узлов, ставшие неактуальными для runtime, либо переводить на целевой маршрут, либо явно отделять как юнит старого графа — без потери покрытия инвариантов.
5. Секреты/PII не печатать и не логировать; ручной smoke использует `.env` (gitignored), ключи не попадают в отчёт/трассу. В тестах реальный LLM-шлюз не вызывается.
6. `make check` зелёный до ревью; закрытие фичи — только через `make verify-feature F=feat-101`; docs синхронизировать в тех же коммитах; отчёт/`progress.md` — по AGENTS.md.

## Предусловия

- [x] S11005 закрыта: `test -f solution/sessions/archive/S11005_session.md` → exit 0; целевой граф и инструменты в ветке
- [x] `git branch --show-current` → `feat-101-react-core`; S11004/S11005 в истории
- [x] `feat-101` в `feature_list.json` в `state=active` (или активировать `not_started → active` до `verify-feature`, если ещё нет; WIP=1)
- [x] `make check` зелёный (baseline)
- [x] Для ручного smoke: Docker-split-инфра доступна, `.env` содержит валидные настройки шлюза; `make infra-up && make infra-migrate && make refresh-schema` выполняются (иначе зафиксировать явный skip и причины)
- [x] Сессия СТАРТУЕТ: статус в шапке переведён в «◐ в работе» и ARCH-GATE резолвлен ДО кода (canon-check architect ✅ либо обоснованный N/A) — старт-гейт (`guard-subagents.sh --phase start`, D-027) проверяет только стартованные (◐) сессии; «[ ] не начата» — план, гейт её скипает

## Задачи

### Task 1: Проводка CLI/API/контейнера на целевой маршрут

В composition перевести сборку `answer_question`/`fsm_runner` на целевой ReAct-раннер; сохранить обёртки `SchemaFreshnessRunner → GraphSyncRunner → TraceFinalizerRunner` и fail-closed freshness. Убедиться, что CLI (`make dev`/`apps.cli`), `agent-api` (SSE/`/livez`/`/readyz`), frontend и eval используют один и тот же целевой путь; старые pipeline-узлы не инстанцируются в runtime-маршруте, старый граф не выбирается ни по какому флагу. Обновить `test_container_wiring` и затронутые runtime-тесты; старые модульные тесты старого графа не должны маскировать нерабочий целевой путь.

**✅ Самопроверка:**

```bash
uv run pytest -q src/tests/unit/test_container_wiring.py src/tests/unit/test_agent_api_unit.py   # passed
uv run lint-imports   # exit 0
```

### Task 2: `interpret`, `degrade`, `budget_stop` и incomplete

Довести терминальные исходы целевого графа: `interpret` получает только валидный `finish`-артефакт и строит бизнес-интерпретацию из компактного результата; `degrade` — безопасный текст причины без деталей инфраструктуры, ACL/политический отказ не ретраится; `budget_stop` — при исчерпании любого капа (LLM-вызовы/итерации/дедлайн/₽) с `incomplete=True` и без выдачи частичного результата за полный. Проверить, что `final_answer` и `FSMResult` соответствуют существующему контракту CLI/API; `clarification`-ветка не ломается (полный `ask_clarification` — S11009). Покрыть тестами `incomplete`, запрет `interpret` без `finish`, безопасные тексты и отсутствие ретрая после ACL-отказа.

**✅ Самопроверка:**

```bash
uv run pytest -q src/tests/unit/test_react_solve_e2e.py src/tests/unit/test_interpret.py   # passed
```

### Task 3: Scripted e2e, инварианты и трасса

Добавить `src/tests/unit/test_react_solve_e2e.py` (или зафиксированное имя): скриптованный LLM через runtime-вход проводит 2–3 вопроса (например, простой однотабличный; многошаговый с выбором инструмента по наблюдению; путь с ошибкой/деградацией) до терминального ответа через `solve`. Проверить: каждый шаг и инструмент в трассе; наблюдение меняет следующее действие; лимиты/капы и `budget_stop`/`degrade` работают; ACL-отказ → немедленный `degrade` без ретрая; `finish`-гейт не обходится; старый маршрут/узлы не вызываются. Обновить существующие тесты, которые опирались на старый runtime-маршрут, сохранив покрытие `clarify`/прав/капов.

**✅ Самопроверка:**

```bash
uv run pytest -q src/tests/unit/test_react_solve_e2e.py   # passed
make check   # EXIT=0
```

### Task 4: Ручной smoke, docs, закрытие фичи и gate батча

При доступной инфре и настроенном `.env` поднять split-инфру, обновить снимок и выполнить один ручной smoke через CLI на живом шлюзе; зафиксировать вопрос, маршрут/исход, наличие шагов `solve` и инструментов в трассе, отсутствие секретов в выводе. Если живой шлюз/инфра недоступны — явно зафиксировать skip и причину (не выдавать за пройденный smoke). Синхронизировать затронутые docs (ARCHITECTURE/диаграмма маршрута при необходимости, observability, security при изменениях); убедиться, что старый маршрут не является runtime-путём. Затем закрыть фичу: `make verify-feature F=feat-101`; заполнить отчёт, `progress.md`, гейты; при закрытии сессии — code-reviewer по диапазону и `make close-session`.

**✅ Самопроверка:**

```bash
make infra-up && make infra-migrate && make refresh-schema   # если инфра доступна
make dev Q="Сколько заказов было в 2025 году?"   # живой smoke (или явный skip с причиной)
make verify-feature F=feat-101   # feat-101 → passing, evidence записан
make check   # EXIT=0
```

## Критерии приёмки

- [ ] CLI/API/frontend/eval исполняют вопрос через целевой `resolve_access → clarify? → solve → interpret`; старый pipeline недоступен из runtime и не выбирается флагом/настройкой.
- [ ] Скриптованный LLM проводит 2–3 вопроса до ответа через `solve`; каждый шаг и инструмент присутствуют в трассе; наблюдение влияет на следующее действие; тесты проходят без реального LLM/Docker.
- [ ] `interpret` разрешён только после валидного `finish`; ACL/политика → немедленный `degrade` без ретрая; `budget_stop` несёт `incomplete=True`; неполный ответ не выдаётся за полный.
- [ ] Cap/инварианты (LLM-вызовы/итерации/дедлайн/₽, AST-валидация, повторная проверка в `execute_query`, read-only/LIMIT/timeout/second-lock, ACL-leak=0) проверены тестами и соблюдены.
- [ ] Ручной smoke выполнен на живом шлюзе (или явно зафиксирован skip с причиной); затронутые docs синхронизированы.
- [ ] `make verify-feature F=feat-101` перевёл фичу в `passing` с evidence; `make check` зелёный; отчёт/гейты/`progress.md` заполнены; gate батча 2 зафиксирован.

## Ловушки

1. **Двойной runtime:** нельзя оставлять `build_fsm_app` старым путём по умолчанию или переключать графы настройкой; старый маршрут может оставаться мёртвым кодом/юнит-тестами до S11013, но не на пути `answer_question`.
2. **Старые тесты через `build_container`:** часть интеграционных тестов V5 собирает контейнер и ожидает старые узлы/сервисы; после переключения runtime их нужно перевести на целевой scripted-сценарий или явно отделить старый граф, не удаляя проверки прав/капов/уточнений.
3. **`interpret` без `finish`:** успешный `execute_query` сам по себе не является разрешением на ответ; только кодовый гейт `finish` с валидированным SQL и результатом переводит в `interpret`.
4. **`incomplete` на всех путях бюджета:** исключение `BudgetExceededError` в use case/адаптере тоже должно давать `budget_stop` с `incomplete=True`, как и гвард на ребре; не терять флаг на fallback-пути.
5. **ACL-отказ не ретраится:** ошибка `PERMISSION_DENIED`/политический deny — сразу `degrade`; не пытаться «починить» SQL ретраем, это утечка попыток и нарушение ADR-005.
6. **Совместимость ответа:** не менять без необходимости формат `final_answer`/SSE/`answer_contract`; CLI/API/frontend/eval должны продолжить читать ответ. Изменения контракта — только осознанно с синхронными docs/тестами.
7. **Живой smoke:** не печатать `.env`/ключи/DSN и не коммитить трассовые артефакты; если шлюз/инфра недоступны — явный skip, не фальшивый success.
8. **Гейты и фича:** без `state=active` `verify-feature` вернёт `BLOCKED`; финальная сессия закрывает фичу только после зелёного `make check` и code-review; не забыть `REVIEW-GATE` с диапазоном и `progress.md`.

## Гейты субагентов (заполняется по факту, до закрытия сессии)

- ARCH-GATE: [✅ canon-check architect (needs-decision → rulings R1–R11 приняты, ADR не нужен): R1 — `LangGraphRunner(target.app)` собирается в `composition/container.py`, без селектора графа/второго раннера; R2 — тот же checkpointer (Valkey/инъекция) в `build_target_fsm`; R3 — детерминированный `interpret` из санитизированного `finish.summary`/компакта, без LLM вне `ReactBudget` (LLM-интерпретация — отдельное решение/ADR); R4 — один писатель `budget_used` в solve-узлах (`llm_calls` + `BudgetGuard.spent_rub`), тест с ненулевым spent; R5 — безопасные тексты/`cause` для `degrade`/`budget_stop` пишет application-код при `status=DEGRADE|BUDGET_STOP`, `make_terminal`/`TERMINAL_PAYLOADS` не трогать; R6 — `recursion_limit` → `fail` оставить, кап итераций → `budget_stop`+`incomplete` pin-тестом; R7 — `clarify`/interrupt недостижим до S11009 (осознанная регрессия, тест resume); R8 — ReAct-панели SSE → BL-105; R9 — одна фабрика стартового state (`initial_state`), `initial_target_state` удалить; R10 — container строит целевой runtime + только сервисы с живыми не-runtime потребителями (`plan_joins_demo`/`eval_run`), pin-тест; R11 — ARCHITECTURE/state-agent/security синхронизировать тем же коммитом; D-065]
- REVIEW-GATE: [✅ Ready to merge? Yes — первичное ревью `0260ece..cb2df68`: With fixes (Important — санитизация `finish.summary` от ANSI/Cc/Cf и внутренних маркеров + fallback; Minor — `BUDGET_STOP_CAUSE`, сверка row_count/truncated/incomplete в гейте `interpret`, API-сценарий `/ask` на целевом runtime); все находки закрыты fix-волной `b610b6c` с регрессионными тестами (`test_interpret.py`, `test_react_solve_e2e.py`); повторное ревью `cb2df68..b610b6c`: Ready to merge? Yes, новых Critical/Important нет, 4 Minor → BL-106; `make check` EXIT=0 (1774 passed / 16 skipped / 1 warning, инфра поднята), `lint-imports` 10/10]

## Отчёт по сессии (заполняется по факту)

- Сделано:
  - Task 1: `composition/container.py` собирает только целевой runtime — `build_target_fsm` (с тем же Valkey/инъекционным checkpointer, R2) + `LangGraphRunner(target.app)` в прежней цепочке `SchemaFreshnessRunner → GraphSyncRunner → TraceFinalizerRunner`; CLI/API/frontend/eval работают через `answer_question` только в `solve`, старые V5-узлы/`node_overrides`/`AGENT_MODE` не собираются и не выбираются; `initial_state` — единая фабрика с `solve` (`initial_target_state` удалён, R9); контейнер инстанцирует только сервисы с живыми не-runtime потребителями (`plan_joins_service` — демо, `resolve_access_service` — eval, R10); добавлены инъекции `llm`/`vector_store`/`graph_store`/`budget_guard` для scripted e2e. `test_container_wiring.py` переписан (15 passed): pin целевого графа/отсутствия V5-узлов и старых сервисов, тот же `BudgetGuard`, freshness/sync цепочка, happy/ACL/budget_stop/unknown-user через `answer_question`. Integration `test_resolve_access` переведён на целевой маршрут; V5-механики (clarify interrupt/resume, цикл ремонта, V5-колонки trace) явно отделены в `src/tests/integration/_legacy_v5.py` (правило 4, R7).
  - Task 2: `application/services/react_solve_nodes.py` — `_stored` стал единым писателем `budget_used` (`llm_calls` + `BudgetGuard.spent_rub`) и формирует безопасные `final_answer`/`cause` терминалов (R4/R5): `degrade` (`rights`/`technical`, фиксированные тексты, SQL=None), `budget_stop` (`incomplete=True`, `cause=BUDGET_STOP_CAUSE`, текст без деталей); `make_interpret_node` — детерминированный гейт после валидного `finish` (`final`/`artifact`: validated_sql+join_plan+execution, совпадение sql/row_count/truncated/incomplete), без LLM вне `ReactBudget` (R3); санитизация `finish.summary` (ANSI/`Cc`/`Cf` через `_sanitize_summary`, fallback `INTERPRET_FALLBACK_TEXT_TEMPLATE` при внутренних маркерах — Important ревью); `route_target_interpret` уводит без `final_answer` в `terminal_fail`; `composition/react_runtime.py` прокидывает `spent_rub` из `BudgetGuard`. Тесты: `test_interpret.py` + целевые классы `TestTargetInterpret`/`TestTargetTerminals` (гейт finish/stale SQL/mismatch фактов, санитизация/fallback, cost writer с ненулевым spent, безопасные тексты degrade/budget_stop).
  - Task 3: `src/tests/unit/test_react_solve_e2e.py` (7 passed) — скриптованный LLM через runtime-вход `container.answer_question`: (1) однотабличный вопрос → `done`; (2) многошаговый с выбором инструмента по наблюдению (schema → join paths → validate/execute JOIN → finish); (3) ACL-отказ → немедленный `degrade` без ретрая с безопасным текстом; кап итераций → `budget_stop`+`incomplete` (не `fail`, R6); M1-исчерпание → безопасный `degrade`; resume без interrupt → валидный `clarification` (R7); отдельный HTTP-сценарий `/ask` через `AppRuntime`/SSE на целевом runtime (Minor ревью). Проверены трасса `solve.step`/`solve.tool` (8/4 и 10/5 событий), отсутствие SQL/данных/старых узлов/`AGENT_MODE`, `budget_used`/`cost_rub` из `BudgetGuard`.
  - Task 4: живой smoke: `make infra-up` (split control/business + Valkey + Neo4j Healthy), `make infra-migrate` (обе истории Alembic), `make refresh-schema` (снимок 7 таблиц/31 колонка, 324 документа, граф 7/5, hash `ed2de14c…6b22`); `make dev TOKEN=dev-analyst-token Q="Сколько заказов было в 2025 году?"` → EXIT=0, маршрут `resolve_access -> clarify -> (reason -> act)×8 -> interpret`, исход `done`, в трассе `solve.step`/`solve.tool`/`sql.query`, SQL `SELECT EXTRACT(YEAR FROM order_date) ... LIMIT 1000`, ответ по данным (за 2025 — 0 строк, 400 заказов в 2026), стоимость 0.4326 ₽; секреты/DSN не печатались. Docs синхронизированы: `ARCHITECTURE.md` (факт S11006/компоненты), `state-agent.md` (пометка runtime — целевой граф, V5 заморожен до S11013), `security.md` v2.12 (терминалы solve, бюджет/интерпретация без LLM, PII-граница solve), `observability.md` v1.19; BL-105 (ReAct SSE-панели) в `solution/backlog/`. Коммиты: `cb2df68` (реализация+docs), `b610b6c` (fix-волна ревью).
  - Самопроверки: `uv run pytest -q src/tests/unit/test_container_wiring.py` → 15 passed; `test_react_solve_fsm.py`+`test_react_tools.py` → 55 passed; `test_interpret.py`+`test_react_solve_e2e.py`+`test_react_solve_fsm.py`+`test_container_wiring.py` → 127 passed; `uv run lint-imports` → 10 kept/0 broken; integration на поднятой инфре → 197 passed / 16 skipped; `make check` (инфра поднята) → EXIT=0, 1774 passed / 16 skipped / 1 warning; scripted gate батча 2: 3 вопроса + терминалы/капы/трасса, старый маршрут недоступен.
- Отклонения от плана:
  - `interpret` — детерминированный из санитизированного `finish.summary`/компакта без LLM-вызова (ruling R3 canon-check D-065; LLM-интерпретация вне `ReactBudget` потребовала бы правки ADR-014/резерва — отдельное решение).
  - Integration-тесты V5-механик (clarify interrupt/resume, цикл ремонта, V5-колонки `query_trace`) явно вынесены на `tests/integration/_legacy_v5.py` (копия старой сборки в tests, production-код не импортирует) до переноса механик в target (S11008–S11010) — без потери покрытия инвариантов.
  - До S11009 `clarify` — passthrough (R7): `resume` неизвестного/непрерванного thread даёт валидный `clarification` (`clarify_session_expired`), это осознанная регрессия относительно V5 interrupt до S11009; тест добавлен.
  - В fix-волне `b610b6c` дополнительно усилены гейт `interpret` (сверка row_count/truncated/incomplete) и санитизация summary (ANSI/Cc/Cf + внутренние маркеры → fallback) по Important/Minor ревью.
- Перенесено в другие сессии:
  - S11007–S11010 (батч 3 по плану): полные `search_knowledge`/`inspect_schema`/`find_join_paths`/EntityResolver, `check_cost` и ремонт SQL (S11008), `ask_clarification`+interrupt/resume (S11009), финальная доводка finish/interpret/терминалов при необходимости LLM-интерпретации (S11010).
  - S11011–S11013 (батч 4): eval-адаптер/A-B, cleanup и удаление мёртвого V5-кода/`_legacy_v5.py` (S11013).
  - Беклог: BL-105 (ReAct-панели SSE `run_events`), BL-104 остаётся открытым; в `progress.md` — риски/хвосты.
