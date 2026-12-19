# S11010 — finish, interpret, терминалы

Этап: целевая линия, батч 3 — инструменты, ремонт, уточнение (ветка батча `feat-102-react-tools` от `milestone/target-arch`) | Владелец: агент | Зависимости: S11009 | Оценка: 1.5 | Статус: ✅ 2026-12-19
Фичи: feat-102 — Инструменты ReAct: контекст и план, SQL-ремонт и уточнение; их dependencies уже в passing
Роль по фиче: закрывает feat-102 — финальная сессия, через make verify-feature

## ⚠️ Прочитай перед началом

После S11007–S11009 целевое ядро умеет планировать (q6/q8), чинить SQL, считать стоимость через EXPLAIN и уточнять через `ask_clarification` с interrupt/resume. Осталось довести финальный контур: `finish`-гейт с типизированным планом (`QueryPlan`/`JoinPlan`), бизнес-интерпретацию из компактного результата (без утечек и без обхода бюджета), согласованные терминальные исходы/`incomplete`, а также наблюдаемость ReAct-шагов (включая SSE-панели — BL-105) и закрыть фичу/батч 3.

Скоуп S11010:

1. **Кодовый `finish`-гейт (план + валидированный SQL + результат):** `finish` принимается только при актуальном `QueryPlan`/`JoinPlan` (включая валидный однотабличный zero-edge), валидированном SQL, привязанном к этому плану, и успешном исполнении именно этого SQL (`execution.sql == validated_sql`, факты `row_count`/`truncated`/`incomplete` согласованы). Устаревший/чужой/неполный артефакт, SQL без плана/исполнения, вызов `finish` после ремонта/смены SQL — отклоняется наблюдением (не обходит валидацию/права); модель не пишет `final_answer` напрямую. Использовать/развить типизированный `SolveFinal`/`SolveArtifact`.
2. **Бизнес-интерпретация из компактного результата:** `interpret` получает только валидный finish-артефакт и фактический компакт результата (`ResultCompact`/`compact_rows` из домена, `row_count`/сэмпл/агрегаты/флаги; сырые строки не раздувают state/трассу/промпт) + санитизированный `finish.summary`/допущения. Текст для пользователя — на языке бизнеса, без имён инструментов/служебных маркеров/утечек схемы/DSN/PII; числа и флаги согласованы с компактом. Оставаться в детерминированном контуре без LLM (решение S11006/R3/D-065) или, если canon-check обоснует LLM-интерпретацию, — только внутри `ReactBudget` с обновлением ADR-014/резерва; не выходить за бюджет. Учесть релевантные Minor из BL-106 (подстрочный маркер `finish`, OSC-остатки санитайзера) и закрыть их, если правится санитизация.
3. **Терминалы и честность неполного:** привести `degrade`, `budget_stop`, `clarification`, `answer` (`done`) к единому контракту `final_answer`/`FSMResult`/`answer_contract`: безопасные тексты/cause, `sql=None` при отказе по правам, `cost_rub` из `BudgetGuard`, `assumptions`; `budget_stop` всегда `incomplete=True`; `truncated`/`incomplete`/частичный результат не выдаются за полный ответ; `clarification` не теряет вопрос/допущения; `interpret` без валидного `finish` уводит в `fail`, а не `done`. Проверить все пути, включая fallback-исключения в `AnswerQuestion`/раннере.
4. **События и метрики ReAct-шагов:** дополнить/проверить события `solve.step`/`solve.tool` фактами, нужными для метрик (шаги, LLM/инструменты, M1/ремонт, `clarify`, отказы/деградации, остаток бюджета), без SQL/аргументов/строк/PII/секретов; синхронизировать `docs/observability.md` (и при изменении контракта — `openapi`/`run_events`). Реализовать BL-105: спроецировать `solve.step`/`solve.tool` в SSE-кадр `step` (`composition/run_events.py`) по белому списку полей, безопасно для фронтенд-панелей, с тестами `run_events`/`agent_api`; `StepEvent`/SSE-контракт не ломать.
5. **Финальные сценарные тесты батча 3 и живой smoke:** прогнать/добавить целевые сценарии: q6 (фильтр/товары/якорь orders), q8 (single-table/fan-out), ошибка валидатора → ремонт → ответ, ACL deny → немедленный degrade без ретрая, `ask_clarification` → interrupt/resume → тот же solve/2 раунда, `check_cost` только EXPLAIN, `finish`-гейт с планом+SQL+результатом, «неполное не выдаётся за полное» на всех терминалах. При доступной инфре/`.env` — один ручной smoke на живом шлюзе (вопрос, маршрут, трасса, отсутствие секретов); иначе явный skip. Убедиться, что `make check` зелёный; заполнить отчёт/`progress.md`, пройти code-reviewer, закрыть `feat-102` через `make verify-feature F=feat-102` (verification `./init.sh`), зафиксировать gate батча 3; merge в `milestone/target-arch` — после закрытия/по команде владельца.

Сознательно НЕ делается:
- новый eval/A-B-прогон и правка 12-вопросного датасета (батч 4);
- удаление всего мёртвого V5-кода/`_legacy_v5.py` и финальная синхронизация канона (S11013);
- возврат V5 pipeline/`AGENT_MODE`, изменение топологии БД/прав, новая LLM-интерпретация без решения/ADR;
- вывод сырых строк/SQL/аргументов в SSE/трассу/пользовательский текст.

### Правила для исполнителя

1. Работать только на ветке `feat-102-react-tools`; `milestone/v5`/`milestone/mvp` не изменять. Runtime-путь — единый целевой ReAct; `AGENT_MODE`/старые узлы не возвращать.
2. Единственный путь получения SQL/результата — `ToolGateway`/`execute_query`; `finish` не обходит валидацию/права, `interpret` не выдаёт ответ без валидного finish. Права deny-by-default, ACL-leak=0 в текстах/событиях/SSE.
3. Неполное ≠ полное: `budget_stop`/`incomplete`/`truncated`/частичные данные явно маркируются и не маскируются; fallback-ветки use case/раннера обязаны сохранять флаги/безопасные тексты.
4. События/SSE — по белому списку полей; без сырого SQL/аргументов/строк/ответов пользователя/PII/секретов. `docs/observability.md` и контрактные тесты синхронизировать с кодом; `StepEvent` менять только осознанно.
5. Числа/лимиты — именованные константы/`Settings`; тесты без реального LLM и без обязательного Docker; инфра-тесты с явным skip. `make check` зелёный до ревью; фича закрывается только через `make verify-feature F=feat-102`.
6. Соблюсти End of Session: `progress.md`, `quality-document.md`, отчёт/гейты, code-reviewer, `make close-session`; gate батча 3 — evidence в отчёте/`progress.md`.

## Предусловия

- [x] S11009 закрыта: `test -f solution/sessions/archive/S11009_session.md` → exit 0; `ask_clarification`/interrupt/resume в ветке
- [x] `git branch --show-current` → `feat-102-react-tools`; S11007–S11009 в истории
- [x] `feat-102` в `feature_list.json` в `state=active` (или активировать `not_started → active`, если ещё нет; WIP=1)
- [x] `make check` зелёный (baseline); для живого smoke при возможности Docker-split-инфра и `.env` с шлюзом готовы (иначе явный skip)
- [x] Сессия СТАРТУЕТ: статус в шапке переведён в «◐ в работе» и ARCH-GATE резолвлен ДО кода (canon-check architect ✅ либо обоснованный N/A) — старт-гейт (`guard-subagents.sh --phase start`, D-027) проверяет только стартованные (◐) сессии; «[ ] не начата» — план, гейт её скипает

## Задачи

### Task 1: Кодовый `finish`-гейт и артефакт с `QueryPlan`

Усилить `finish`-гейт: требовать согласованный `QueryPlan`/`JoinPlan` (включая валидный однотабличный zero-edge), валидированный SQL и исполнение именно этого SQL с согласованными `row_count`/`truncated`/`incomplete`; отклонять устаревший/чужой/неполный артефакт и SQL после ремонта как наблюдение (не обходить валидацию/права); модель не пишет `final_answer` напрямую. Обновить `domain/solve.py`/`react_tool_handlers.py`/`react_solve_nodes.py` и тесты `finish`-гейта/`test_interpret.py`.

**✅ Самопроверка:**

```bash
uv run pytest -q src/tests/unit/test_react_tools.py src/tests/unit/test_interpret.py   # passed
```

### Task 2: Бизнес-интерпретация из компактного результата

Перевести `interpret` на компакт фактического исполнения (`ResultCompact`/`compact_rows`) + санитизированный `finish.summary`/допущения: бизнес-текст без внутренних маркеров/схемы/DSN/PII, факты и флаги (`row_count`/`truncated`/`incomplete`) согласованы с компактом; сырые строки не попадают в state/трассу/промпт; бюджет не превышается (при детерминированном контуре LLM не вызывается; при ином решении — только через `ReactBudget`/ADR). Закрыть релевантные Minor BL-106 (маркер `finish`, OSC-санитайзер), если затрагивается санитизация; синхронизировать тесты.

**✅ Самопроверка:**

```bash
uv run pytest -q src/tests/unit/test_interpret.py src/tests/unit/test_domain_entities.py   # passed
```

### Task 3: Терминалы и честность неполного

Проверить/довести все терминалы целевого ядра (`done`, `degrade`, `budget_stop`, `clarification`, `fail`): безопасные тексты/cause, `sql=None` при отказе по правам, `cost_rub` из `BudgetGuard`, `assumptions`; `budget_stop` — `incomplete=True`; `truncated`/`incomplete`/частичный результат не выдаются за полный; `interpret` без `finish` → `fail`; `clarification` сохраняет вопрос/контекст. Покрыть тестами все пути, включая fallback-исключения `AnswerQuestion`/раннера; тесты «неполное не выдаётся за полное».

**✅ Самопроверка:**

```bash
uv run pytest -q src/tests/unit/test_react_terminals.py src/tests/unit/test_interpret.py src/tests/unit/test_react_solve_e2e.py   # passed
```

### Task 4: События/метрики ReAct и BL-105 SSE

Проверить полноту событий `solve.step`/`solve.tool` (шаги, LLM/инструменты, M1/ремонт, clarify, отказы, остаток бюджета) без сырых SQL/аргументов/строк/PII; обновить `docs/observability.md`. Реализовать BL-105: проекция `solve.step`/`solve.tool` в SSE-кадр `step` (`composition/run_events.py`) по белому списку, синхронные тесты `test_run_events.py`/`test_agent_api*.py`, обновить контрактные docs (при необходимости openapi); не ломать существующие SSE-поля.

**✅ Самопроверка:**

```bash
uv run pytest -q src/tests/unit/test_run_events.py src/tests/unit/test_agent_api_unit.py src/tests/unit/test_react_terminals.py   # passed
make check   # EXIT=0
```

### Task 5: Сценарный прогон gate батча 3, smoke и закрытие feat-102

Прогнать целевые сценарии батча 3 (q6, q8, ремонт, ACL deny, clarify interrupt/resume, `check_cost` EXPLAIN-only, `finish`-гейт, incomplete). При доступных инфре/`.env` — один ручной smoke на живом шлюзе с фиксацией маршрута/трассы/отсутствия секретов; иначе явный skip с причиной. Обновить затронутые docs, заполнить отчёт/`progress.md`, пройти code-reviewer, выполнить `make verify-feature F=feat-102`, зафиксировать evidence gate батча 3; ветка готова к merge в `milestone/target-arch` (merge — по команде владельца/плану).

**✅ Самопроверка:**

```bash
make check   # EXIT=0
make verify-feature F=feat-102   # feat-102 → passing, evidence записан
# при доступной инфре/ключе: make dev Q="..." — живой smoke (или явный skip)
```

## Критерии приёмки

- [ ] `finish`-гейт требует согласованный `QueryPlan`/`JoinPlan` + валидированный SQL + исполнение того же SQL; устаревший/чужой/неполный артефакт отклоняется, модель не обходит валидацию/права.
- [ ] `interpret` строит бизнес-ответ из компактного результата и санитизированного summary/допущений, согласован по фактам/флагам с компактом, без утечек и вне-бюджетных LLM-вызовов.
- [ ] Все терминалы безопасны и согласованы; `budget_stop` несёт `incomplete=True`, `truncated`/`incomplete` не маскируются, `interpret` без `finish` → `fail`, `clarification` сохраняет контекст.
- [ ] События `solve.step`/`solve.tool` дают метрики ReAct без сырых данных; BL-105 SSE-проекция реализована и покрыта тестами; docs синхронизированы.
- [ ] Сценарии q6/q8/ремонт/ACL/clarify/`check_cost`/incomplete проходят на целевом ядре; `make check` зелёный; живой smoke выполнен или явно зафиксирован skip.
- [ ] `make verify-feature F=feat-102` перевёл фичу в `passing` с evidence; отчёт/гейты/`progress.md` заполнены; gate батча 3 зафиксирован.

## Ловушки

1. **`finish` без плана/результата:** не принимать `finish` только по наличию `validated_sql` или успешного `execute_query` в истории; нужен актуальный `QueryPlan`/`JoinPlan` + исполнение того же SQL, иначе наблюдение-ошибка/повтор.
2. **Старый артефакт после ремонта:** новая валидация/SQL обязана инвалидировать прошлое исполнение/финал; сверять sql/row_count/truncated/incomplete, не доверять полям модели.
3. **Компакт и сырые строки:** не тащить сырые строки/SQL в `state`, трассу или SSE; `ResultCompact` — единственный компакт для интерпретации; при `truncated`/`incomplete` текст не должен звучать как полный ответ.
4. **LLM-интерпретация вне бюджета:** не добавлять скрытый LLM-вызов в `interpret` мимо `ReactBudget`/ADR-014; при детерминированном контуре вызовов нет; при ином решении — резерв/учёт/ADR.
5. **Терминальные fallback-пути:** исключения `BudgetExceededError`/`LLMProviderError` в `AnswerQuestion`/раннере должны сохранять `incomplete=True`/безопасный текст/`sql=None`; не терять флаги на bypass-пути.
6. **SSE/события:** проекция по белому списку, без SQL/аргументов/строк/имён таблиц вне прав/PII; `solve.step`/`solve.tool` не должны ломать существующий `StepEvent`/фронтенд-панели.
7. **BL-106/104:** не забыть релевантные Minor при правке sanitizer/маркеров; общие разборы/тесты не размножать; если пункт вне задачи — явно оставить открытым с причиной.
8. **Закрытие:** без `state=active` `verify-feature` вернёт `BLOCKED`; закрывать фичу только после зелёного `make check` и ревью; не забыть gate батча 3 и `progress.md`.

## Гейты субагентов (заполняется по факту, до закрытия сессии)

- ARCH-GATE: [✅ canon-check architect (needs-decision → rulings R1–R10 приняты, блокеров нет, новый ADR не нужен; D-070): R1 — типизированный `SolveExecution.compact: ResultCompact` без `sample` (row_count/truncated/агрегаты; в `_CHECKPOINT_MSGPACK_TYPES` добавить `ColumnAggregate`, round-trip-тест); `interpret` читает типизированные `solve.final`/`solve.artifact` (не `payload["final"]` из истории), сырые строки/сэмпл не в state/чекпоинте; R2 — LLM в `interpret` не возвращать (D-065 R3), детерминированный текст из санитизированного summary/допущений + код-дисклеймер при truncated/incomplete, guard схемы/DSN/маркеров, кодовые числа (row_count) синхронны с компактом; R3a — при `SolveStatus.CLARIFY` сбрасывается только `artifact.execution` (валидированные SQL/план сохраняются), `finish` требует свежего `execute_query` после уточнения (уточнение D-069 R5 в D-070); R4 — `degrade(technical)` от исчерпания M1/ремонта/резерва → `incomplete=True` и `state.incomplete`, права/неретраибельный политический отказ → `False`; R5 — `finish_gate_failed` учитывается в `m1_failures` через `decide_invalid_action` (retry → degrade на пределе M1), перекрёстная сверка `observation_final` с артефактом в `act`; R6 — метрики ReAct в `OtelTelemetry` (steps{node,route}, tool_calls{tool,status}, failures{class}, acl_denied, clarify{outcome}, remaining_rub histogram на finish; низкая кардинальность, без user_id/PII); R7 — SSE: проецировать только `solve.step` (solve.tool остаётся трассой/метриками), кадр-факт без phase: node, verdict←route, duration_ms, tool, step, error_class, remaining_llm_calls, remaining_rub; `StepEvent`/openapi 1.4.0 аддитивно (`STEP_KEYS`), подписи reason/act во frontend, без role/policy_denied/счётчиков; R8 — контракт `AnswerQuestion`/раннера по форме не менять (fallback без final_answer: outcome + error.class + state.incomplete; фикс-безопасные тексты ошибок без сырого исключения), pin-тесты обоих исключений; R9 — `final_answer` для clarification/fail/rejected не заводить, пауза сохраняет `clarify_question`+`assumptions` (тест); R10 — evidence включает `./init.sh` с поднятой инфрой (иначе Valkey/SQL-тесты скипаются), живой smoke — при доступности, иначе явный skip в «Отклонения»/`progress.md`; BL-106 закрыт (регресс-тесты санитайзера сохранить), `test_react_terminals.py` создать; Evidence: план `solution/sessions/S11010_session.md` против ADR-014 §4.1–4.7/security/observability/otel/run_events/openapi, отчёт canon-check 2026-12-19; D-070]
- REVIEW-GATE: [✅ Ready to merge? Yes — code-reviewer (2026-12-19): Critical 0 / Important 0 / Minor 0; первичное ревью 6ac5364..4521930 → fix-волна 8505412, повторное ревью 4521930..8505412 — находок нет]

## Отчёт по сессии (заполняется по факту)

- Сделано:
  - **Task 1 — `finish`-гейт и `QueryPlan`:** `SolveExecution.compact: ResultCompact | None` без `sample`, валидатор согласованности `compact.row_count/truncated` (без падения на расхождении `rows`/`row_count`), `final_matches_artifact()` (SQL исполнения = валидированный SQL = SQL финала, `row_count`/`truncated`/`incomplete`, компакт), `SolveArtifact.without_execution()`, cross-check `SolveFinal` ↔ артефакт в `act`, `finish` без плана/валидированного SQL/исполнения/компакта отклоняется наблюдением; `finish_gate_failed` учитывается в `m1_failures` через `decide_invalid_action`; `ColumnAggregate` в `_CHECKPOINT_MSGPACK_TYPES`, round-trip тест Valkey; коммиты `4521930`, `8505412`.
  - **Task 2 — компактная интерпретация:** финальный `execute_query` кладёт в state/промпт `ResultCompact` (без `rows`/`sample`), `interpret` строит детерминированный текст на языке бизнеса из типизированных `solve.final`/`solve.artifact` (не из history payload), санитизирует `summary`/допущения, guard схемы/DSN/внутренних маркеров, кодовый дисклеймер `INTERPRET_INCOMPLETE_NOTE` при `truncated`/`incomplete`, числа/флаги согласованы с компактом, LLM не вызывается (R2); `safe_text` отклоняет DSN-подобные строки; `test_interpret.py` +6, `test_react_tools.py` +3.
  - **Task 3 — терминалы и честность неполного:** `degrade(technical)` исчерпания M1/ремонта/резерва → `incomplete=True` и `state.incomplete`, права/политика → `False`; `budget_stop` всегда `incomplete=True`; `interpret` без валидного `finish` → `terminal_fail`; `ask_clarification` при `CLARIFY` сбрасывает только `artifact.execution` (свежий `execute_query` после уточнения), пауза сохраняет вопрос/допущения; fallback-исключения `AnswerQuestion`/раннера — фиксированные безопасные тексты без сырого исключения, форма контракта прежняя; `test_react_terminals.py` (5), FSM/e2e/clarify/SQL-контур/`test_graph.py` обновлены.
  - **Task 4 — события/метрики и BL-105:** `OtelTelemetry` — `agent_react_steps_total{node,route}`, `agent_react_tool_calls_total{tool,status}`, `agent_react_errors_total{class}`, `agent_acl_denied_total{tool}`, `agent_clarify_total{outcome}`, `agent_react_remaining_rub` (низкая кардинальность, без PII/SQL); `run_events` проецирует только `solve.step` в SSE-кадр `step` (белый список: `node`, `duration_ms`, `verdict`, `tool`, `step`, `error_class`, `remaining_llm_calls`, `remaining_rub`, без `phase`), `solve.tool` не проецируется; openapi 1.4.0 аддитивно, `frontend_view` — подписи `reason`/`act`; тесты `test_run_events.py` (+3), `test_otel_tracer.py` (+1), `test_agent_api_unit.py` (+1); BL-105 закрыт; docs observability v1.23/security v2.16/ADR-014/ARCHITECTURE/state-agent синхронизированы.
  - **Task 5 — сценарный прогон и закрытие:** сценарные тесты батча 3 покрывают q6/q8, ремонт SQL, ACL deny → немедленный degrade, clarify interrupt/resume и 2 раунда, `check_cost` EXPLAIN-only, finish-гейт, incomplete-честность; `make check` EXIT=0 — `1911 passed, 16 skipped, 1 warning`, `lint-imports` 10/10, self-test ритуалов 38/38; живой smoke на `.env`-шлюзе (вопрос «Сколько заказов было в 2025 году?», `resolve_access → clarify → reason⇄act` ×9, `budget_stop`/`incomplete`, безопасный текст, `0.5361 ₽`, без секретов); ревью: первичное `6ac5364..4521930` — Critical 0, Important 2, Minor 3; fix-волна `8505412` закрыла все находки (тесты резерва/finish-budget, `DEGRADE_MESSAGE`/`BUDGET_STOP_MESSAGE`, `INTERPRET_INCOMPLETE_NOTE`, `compact.row_count = result.row_count`); повторное ревью `4521930..8505412` — Critical 0 / Important 0 / Minor 0, Ready to merge? Yes; `make verify-feature F=feat-102` → `passing` (evidence в `feature_list.json`); `progress.md`/`docs/quality-document.md` обновлены; `make close-session S=S11010` выполнен.
- Отклонения от плана:
  - **R1/R2 (canon-check):** `SolveExecution.compact` не хранит `sample`; `interpret` остался детерминированным без LLM (D-065 R3/D-070 R2) — обосновано отсутствием необходимости LLM и бюджетной безопасностью.
  - **R3a:** при уточнении сбрасывается только `artifact.execution` (валидированный SQL/план сохраняются), но `finish` требует свежего исполнения — уточнение D-069 R5 в D-070.
  - **R8:** форма fallback-контракта `AnswerQuestion`/раннера не менялась; тексты ошибок стали фиксированными безопасными (сырое исключение не выводится).
  - **Живой smoke:** завершился честным `budget_stop`/`incomplete` на 9-й итерации (не `done`) — маршрутизация/исход на живой модели относится к батчу 4/eval; секретов в тексте/трассе нет, результат зафиксирован как валидный терминал.
  - **Merge:** ветка `feat-102-react-tools` готова к merge в `milestone/target-arch`, но сам merge не выполнялся — только по команде владельца/плану.
- Перенесено в другие сессии:
  - **Батч 4:** новый eval/A-B-прогон и правка 12-вопросного датасета (вне скоупа S11010).
  - **S11013:** удаление мёртвого V5-кода/`_legacy_v5.py` и финальная синхронизация канона.
  - **BL-107:** классы SQL-канала `UNKNOWN`/`CONNECTION` остаются `retryable=True` (отдельное решение по классам ошибок SQL-канала) — открыт в `solution/backlog/`.
  - **BL-108:** остаточные Minor S11009 (TTL-тест на `sleep`/приватном `_client`, ассерт `solve.status is None` в сценарии исчерпания раундов) — открыт в `solution/backlog/`.
