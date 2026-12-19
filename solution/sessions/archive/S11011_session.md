# S11011 — Eval-адаптер и baseline target

Этап: целевая линия, батч 4 — eval, A/B, доводка (ветка батча `feat-103-eval-ab` от `milestone/target-arch`) | Владелец: агент | Зависимости: S11010 | Оценка: 1.5 | Статус: ✅ 2026-12-19
Фичи: feat-103 — Eval, A/B и доводка целевой ReAct-архитектуры; feat-102 — passing (батч 3 и follow-up S11015 закрыты)
Роль по фиче: продолжает feat-103 — промежуточная, фича остаётся active

## ⚠️ Прочитай перед началом

К батчу 4 целевой ReAct-маршрут — единственный runtime. `feat-102` (S11007–S11010) и follow-up S11015 уже дали `QueryPlan`/`JoinPlan`, `check_cost` только `EXPLAIN`, `execute_query` probe/final с ремонтом, `ask_clarification` с interrupt/resume, `finish`-гейт и компактную интерпретацию. Но eval-контур (`src/apps/eval_run.py`, `eval_report.py`, `eval_verifier.py`, `mini_eval.py`) исторически заточен под top-level поля V5-state: `_run_once` читает `state["sql"]`, `_plan_fields` — `state["join_plan"]`, строки — `state["rows"]`, флаг — `state["truncated"]`.

В целевом ядре финальный `done` пишет `final_answer` и top-level `sql`/`row_count`/`truncated`, но план лежит в `solve.artifact.query_plan` (`QueryPlan.join_plan`), счётчики — в `solve.counters`, а сырые строки результата намеренно не хранятся в state/чекпоинте/трассе: `SolveExecution.compact` без `sample` (D-070, ADR-014). Поэтому `state["rows"]` пуст, `state["join_plan"]` отсутствует, и текущий раннер занизит/сломает accuracy и join-correctness. Адаптер обязан читать целевые поля и дать eval-контуру безопасный доступ к фактически исполненным строкам агента без повторного исполнения его SQL и без утечек.

Скоуп S11011:

1. **Адаптер раннера к целевому состоянию:** исследовать фактическое финальное состояние после `answer_question.run`/`resume` для `done`, `degrade`, `budget_stop`, `clarification` и терминалов. Перевести `_run_once`/`_plan_fields`/`_Run` на целевые поля без возврата V5-полей в production-state:
   - SQL — из `solve.artifact.validated_sql`/`SolveExecution.sql` или `final_answer["sql"]`; проверять согласованность с фактическим исполнением;
   - план/рёбра — из `solve.artifact.query_plan` (`QueryPlan`/`JoinPlan`, включая валидный однотабличный zero-edge план); не путать отсутствие плана с пустым планом;
   - флаги `row_count`/`truncated`/`incomplete` — из `SolveFinal`/`SolveExecution`/`final_answer`, а не из ожиданий;
   - счётчики ReAct (`steps`, `llm_calls`, `tool_calls`, `m1_failures`, `sql_failures`, `clarify_rounds`) — из `solve.counters`/state;
   - `clarify`-паузы: сценарные `clarify_answers` резюмируют тот же `thread_id`; пауза без ответа остаётся `clarification` (не `done`).
   Для верификатора обеспечить минимальный типизированный eval-only доступ к строкам фактического исполнения агента: например, in-memory recorder/декоратор `SQLExecutor` в eval-сборке (`composition.runtime.build_eval_process`/eval-контейнер), привязанный к прогону/`trace_id` и берущий результат именно того исполнения, которое привязано к актуальному артефакту (`execution.sql`), с освобождением после прогона. Строки не пишутся в state, чекпоинт, трассу, SSE, `final_answer`, отчёт или логи; SQL агента не переисполняется; gold SQL по-прежнему исполняется верификатором один раз под `agent_ro`/правами identity (ADR-005/D-055/S55-рулинг). Прошлый/stale результат после ремонта или `clarify` не должен попадать в проверку.
2. **Отчёт и ReAct-метрики:** адаптировать `eval_report.py`/`eval_run.py`, сохранив существующие ключи, health-гейт (`≤5%` без ответа), diff-baseline, пороги prd §6/NFR и `ACL_LEAK_HARD_GATE=0`. Добавить отдельный блок ReAct-метрик (per-case и summary): шаги `reason/act`, вызовы инструментов, LLM-вызовы, стоимость, SQL-ремонты/`sql_failures`, M1, `clarify_rounds`, `degrade`/`budget_stop`, `incomplete`/`truncated`; источники — `solve.counters`/`final_answer`/`query_trace` (latency/TTFT/стоимость). В отчёт не попадают SQL, сырые строки, вопросы, PII и секреты. Проверить `mini_eval.py` на фактическом формате stdout CLI целевого runtime (поля `Исход`/`Маршрут`/`Ответ`/`SQL`/`Допущение`/`Флаги`/`Стоимость`). Обновить unit-тесты `test_eval_run.py`, `test_eval_report.py`, `test_mini_eval.py` и при необходимости `test_eval_verifier.py`.
3. **Baseline target на живом шлюзе:** при доступных split-инфре и `.env` выполнить `make infra-up && make infra-migrate && make refresh-schema`, затем прогнать на целевом ядре 12-вопросный `hw-05/mini-eval.json` и 29-вопросный `src/tests/eval/datasets/hw06/evaluation.json` (один набор моделей/окружения, температура 0, те же права/сиды/капы). Отчёты/логи/JSON сохранять только в `.harness/eval/...` (вне git); зафиксировать в отчёте сессии ревизию git, модели/провайдера, команды, итоговые метрики и ACL-leak=0; ключи/DSN не печатать. Если шлюз/инфра недоступны — явный skip с причиной, не подменять baseline фиктивными цифрами.
4. **Проверки:** unit-тесты адаптера/отчёта/верификатора зелёные без реального LLM/Docker; интеграционные DB-тесты eval — при инфре или с явным skip; `make check` зелёный; `.harness/` не коммитить; `feat-103` остаётся `active` до S11013.

Сознательно НЕ делается:
- прогон A/B против V5/MVP и правки промптов/инструментов по findings (S11012);
- удаление старого V5-кода/legacy-тестов (S11013);
- изменение датасетов/порогов качества ради «красивого» baseline, возврат `AGENT_MODE`/старого pipeline;
- коммит живых отчётов/логов/секретов в git; хранение сырых строк в state/трассе/SSE/логах.

### Правила для исполнителя

1. Работать только на ветке `feat-103-eval-ab`; `milestone/v5`/`milestone/mvp` не изменять и не мержить. База ветки — `milestone/target-arch` с закрытым батчем 3 (feat-102 passing, S11015 закрыта).
2. Eval-верификатор детерминированный и без LLM: gold SQL исполняется под `agent_ro`/правами identity, SQL агента не переисполняется; не ослаблять ACL-leak/health/diff-гейты и не подменять метрики ожиданиями.
3. Любой новый eval-доступ к строкам/артефакту — типизирован, ограничен, существует только в eval-контуре и не попадает в `final_answer`/SSE/трассу/логи/state; существующие контракты ответа и `answer_contract` не ломать без синхронных docs/тестов.
4. Секреты/PII: ключи/DSN/сырые строки/вопросы не печатать и не писать в отчёт; артефакты — только `.harness/eval/` (gitignored). В тестах реальный шлюз не вызывается.
5. Числа/лимиты — именованные константы/`Settings`; при изменении публичных полей отчёта/контракта — docs и тесты тем же коммитом. `make check` зелёный; ветки/замороженные baseline не тронуты.

## Предусловия

- [x] S11010 и S11015 закрыты: `test -f solution/sessions/archive/S11010_session.md` и `test -f solution/sessions/archive/S11015_session.md` → exit 0; `feat-102` в `state=passing`
- [x] `git branch --show-current` → `feat-103-eval-ab`; HEAD содержит целевой runtime, `QueryPlan`, `check_cost`, `ask_clarification`, `finish`-гейт и `_NON_REPAIRABLE_SQL_FAILURE_CLASSES`
- [x] `feat-103` есть в `feature_list.json`; при старте сессии перевести `not_started` → `active` (WIP=1 — других активных фич нет)
- [x] `make check` зелёный (baseline: `./init.sh` EXIT=0, 1919 passed / 16 skipped / 1 warning, self-tests 89+38); Docker split-инфра поднята, `.env`/`.env.local` на месте (живой baseline — Task 3)
- [x] Сессия СТАРТУЕТ: статус в шапке переведён в «◐ в работе» и ARCH-GATE резолвлен ДО кода (canon-check architect ✅ либо обоснованный N/A) — старт-гейт (`guard-subagents.sh --phase start`, D-027) проверяет только стартованные (◐) сессии; «[ ] не начата» — план, гейт её скипает

## Задачи

### Task 1: Eval-адаптер целевого состояния

Провести инвентаризацию финального `state`/`FSMResult.answer` после `run`/`resume` и перевести `eval_run._run_once`/`_plan_fields`/`_Run` на целевые поля (`solve`/артефакт/`SolveExecution`/`QueryPlan`/`JoinPlan`/`final_answer`/`SolveFinal`/`clarify_question`, счётчики/история). Обеспечить eval-only доступ к фактическим строкам исполнения агента без повторного исполнения его SQL и без утечки строк в state/трассу/SSE/логи/отчёт; stale-результат после ремонта/`clarify` не использовать. Учесть паузы `clarify` с `clarify_answers` (тот же thread_id). Добавить/обновить unit-тесты адаптера на фейковом `FSMResult` с целевым state (позитив/негатив/clarify/truncated/fatal/degrade/budget_stop) и проверить интеграционный `test_eval_set.py`.

**✅ Самопроверка:**

```bash
uv run pytest -q src/tests/unit/test_eval_run.py src/tests/unit/test_eval_dataset.py src/tests/unit/test_eval_verifier.py   # passed
uv run pytest -q src/tests/integration/test_eval_set.py   # passed или skipped без инфры
uv run lint-imports   # exit 0
```

### Task 2: ReAct-метрики в отчёте и CLI/mini-eval

Расширить/адаптировать `eval_report.py`/`eval_run.py` для целевого контура: per-case и summary-факты по ReAct (шаги, инструменты, LLM-вызовы/стоимость, ремонты/`sql_failures`, M1, `clarify_rounds`, `degrade`/`budget_stop`, `incomplete`/`truncated`) без изменения существующих ключей/health/diff/порогов и без SQL/строк/PII/секретов в отчёте. Проверить `mini_eval.py` на фактическом формате stdout CLI целевого runtime и обновить `test_eval_report.py`/`test_eval_run.py`/`test_mini_eval.py`; при изменении публичной формы отчёта — синхронные docs.

**✅ Самопроверка:**

```bash
uv run pytest -q src/tests/unit/test_eval_report.py src/tests/unit/test_eval_run.py src/tests/unit/test_mini_eval.py   # passed
make check   # EXIT=0
```

### Task 3: Baseline target на живом шлюзе

При доступных инфре/`.env`: поднять split-инфру, применить миграции, обновить снимок знаний/графа (`make refresh-schema`), прогнать mini-eval (12) и HW-06 eval (29) на целевом ядре с одним набором моделей/окружением; сохранить отчёты/логи в `.harness/eval/` вне git, зафиксировать в отчёте сессии ревизию, модели, команды, метрики (качество, стоимость, латентность, шаги/инструменты, ремонт/clarify/degrade, ACL-leak=0). Проверить, что `git status` не содержит артефактов `.harness/`. Если живой шлюз/инфра недоступны — явный skip с причиной и фиксация, какие проверки не выполнены.

**✅ Самопроверка:**

```bash
make infra-up && make infra-migrate && make refresh-schema   # если инфра доступна
uv run --env-file .env python -m apps.mini_eval   # живой прогон 12; отчёты в .harness/eval/
uv run --env-file .env python -m apps.eval_run --dataset src/tests/eval/datasets/hw06/evaluation.json --out .harness/eval/batch4/target-hw06
make check   # EXIT=0
```

## Критерии приёмки

- [x] Eval-раннер/верификатор читают целевое состояние `solve` и артефакт корректно; gold SQL не переисполняет SQL агента; eval-only строки не попадают в state/трассу/SSE/логи/отчёт; существующие health/diff/пороги и ACL-leak-гейт сохранены. (Evidence: `c7c630e`; `test_eval_run.py` 18, `test_eval_verifier.py` 18, `test_recording_executor.py` 9, `test_eval_report.py` 7, `test_mini_eval.py` 11, `test_eval_dataset.py` 10; integration `test_eval_set.py` 5 passed; `lint-imports` 10/10; живой HW-06 indeterminate=0, ACL-leak=0.)
- [x] Отчёт содержит ReAct-метрики (шаги/инструменты/стоимость/ремонт/M1/clarify/degrade/incomplete) и совместим с прежними ключами; unit-тесты зелёные. (Evidence: `cases[i].react`/`summary.react` в `target-hw06/report.json` из живого прогона; `test_eval_report.py`; markdown без SQL/строк.)
- [x] Живой baseline target на mini-eval (12) и HW-06 eval (29) выполнен (или явный skip с причиной); отчёты в `.harness/eval/` вне git, секреты/строки не утекли. (Evidence: mini 1/12, 7.7051 ₽, 394.9 с; HW-06 success 0.75/accuracy 0.4583/join 0.625/ACL-leak 0/health 0.2069; `.harness/eval/batch4/` gitignored; `git status` clean.)
- [x] `make check` зелёный; `feat-103` остаётся `active`; baseline-данные готовы для A/B S11012; продолжение зафиксировано в `progress.md` и отчёте. (Evidence: `./init.sh` EXIT=0, 1949 passed / 16 skipped / 1 warning; `feature_list.json` feat-103=`active`; `progress.md` и отчёт заполнены; `./init.sh` после изменений — зелёный.)

## Ловушки

1. **V5-поля state:** не возвращать top-level `sql`/`rows`/`join_plan` в production-state ради eval; адаптер должен читать целевой артефакт/состояние, иначе появится второй контракт.
2. **Строки результата:** `SolveExecution.compact` хранит только агрегаты/флаги без `sample` (D-070), а `state["rows"]` в целевом финале отсутствует; не тащить сырые строки в state/чекпоинт/трассу/SSE/логи/отчёт и не подменять accuracy сравнением компакта. Eval-only захват строк — только для фактического исполнения, не для повторного запуска SQL агента.
3. **Stale-результат:** после ремонта SQL или `clarify` прошлое исполнение инвалидируется; верификатор должен сопоставлять строки с актуальным `execution.sql`/артефактом, иначе возможна проверка не того прогона.
4. **Clarify в eval:** пауза без ответа — не `done`; сценарные `clarify_answers` должны резюмировать тот же thread_id, не новый запуск; проверить лимит раундов/пустой ответ.
5. **Живой baseline:** не запускать с другим набором моделей/температурой/правами — иначе S11012 A/B некорректен; температура 0 и конфигурация фиксируются в `agent_info`; артефакты `.harness/` не коммитить.
6. **Skip ≠ pass:** если шлюз/инфра недоступны, явно зафиксировать skip и не выдавать baseline за выполненный; gate батча 4 потом потребует реальные данные.
7. **Состояние фичи:** активировать `feat-103` на старте; не закрывать её в S11011; на закрытии — `bash scripts/clean-state-check.sh . feat-103`.

## Гейты субагентов (заполняется по факту, до закрытия сессии)

- ARCH-GATE: ✅ canon-check architect (needs-decision → rulings R1–R6, 2026-12-19; D-072): R1 — порт+DTO `application/ports/eval_rows.py` (`CapturedRows(rows=field(repr=False), row_count, truncated)`; `EvalRowRecorder` Protocol: `capture(trace_id=None)` context-manager, `take(trace_id, sql)` одноразовый, `clear()`), декоратор `infrastructure/observability/recording_executor.py` рядом с `InstrumentedSQLExecutor` (`__getattr__` делегирует `ping`), сборка ТОЛЬКО в `composition/runtime.py::build_eval_process` через `build_container(executor=recorder)`, ссылка в `EvalEnvironment` (не в `Container`), не оборачивать `container.executor` после сборки; `apps` класс не импортирует; R2 — gold идёт через ту же цепочку `container.executor` с тем же trace_id, рекордер вооружается только вокруг run/resume в `_run_once` (gold не записывается), `take()` одноразовый, `clear()` в `finally` с `container.close()`, строки не держать в `_Run` (handle trace_id+sql); R3 — ключ `(trace_id, artifact.execution.sql)` + сверка `row_count`/`truncated` с `SolveExecution`, `QueryRequest` не расширять, брать последнее исполнение того же SQL, промах/рассогласование → `indeterminate` (не ложный pass/fail); `verify_agent_rows`/`verify_gold_against_state` берут `CapturedRows | None`; R4 — истина `state["solve"]` как `SolveState`, SQL = `execution.sql == final_answer["sql"] == state["sql"]`, план из `artifact.query_plan.join_plan` (zero-edge ≠ отсутствие плана), exception-fallback degrade/budget_stop → счётчики `None` (n/a), не 0; R5 — отчёт: только аддитивные `cases[i].react`/`summary.react` из `solve.counters`/`clarify_rounds`/outcome/флагов, `history`/payload не сериализовать; существующие ключи, health 0.05, ACL_LEAK_HARD_GATE=0, пороги и diff не менять; latency/TTFT/cost по-прежнему из `v_eval_runs`; R6 — тесты `test_eval_run`/`test_eval_verifier`/`test_eval_report` + новый `test_recording_executor`, integration `test_eval_set`; docs тем же коммитом: `docs/prd.md`, `docs/security.md`, `docs/observability.md`, `docs/ARCHITECTURE.md`, ADR-014 §4.7 fact-строка, докстроки `eval_verifier.py`/`container.py`/`runtime.py`, DECISIONS D-072; `mini_eval` не трогать (идёт через CLI); evidence: `solution/sessions/S11011_session.md`, `DECISIONS.md` D-072
- REVIEW-GATE: ✅ code-reviewer (Ready to merge? Yes; Critical/Important/Minor — 0 после fix-wave 1673e06): диапазон `7e3cb40..1673e06`; первое ревью `7e3cb40..706b118` — Important-1 (pristine `SolveState` exception-fallback → счётчики n/a и `incomplete`) + 3 Minor (recorder.clear в finally, docstring, захват только dict-строк) → fix-wave `1673e06` с регрессионным тестом `test_exception_fallback_budget_stop_keeps_incomplete_and_na_counters`, ре-ревью `706b118..1673e06` — находок нет, Ready to merge? Yes; `make check`: 1950 passed / 16 skipped, lint-imports 10/10

## Отчёт по сессии (заполняется по факту)

- Сделано:
  - **Task 1 — eval-адаптер целевого состояния:** порт+DTO `application/ports/eval_rows.py` (`CapturedRows(rows=field(repr=False), row_count, truncated)`, `EvalRowRecorder.capture/take/clear`), декоратор `infrastructure/observability/recording_executor.py` (`RecordingSQLExecutor`), сборка только в `composition/runtime.py::build_eval_process` через `build_container(executor=...)` + ссылка в `EvalEnvironment` (pin-тест `test_build_eval_process_wires_recording_executor_from_agent_ro`); `apps/eval_run.py` читает `state["solve"]` (`SolveArtifact`/`QueryPlan`/`SolveFinal`/`SolveCounters`/`final_answer`), SQL/план/флаги/счётчики/`clarify_rounds`, capture только вокруг run/resume по `(trace_id, execution.sql)`, одноразовый `take`, `clear` в `finally` с `container.close()`, промах/рассогласование → `indeterminate`; `apps/eval_verifier.py` — `CapturedRows | None`, `None` → `indeterminate`; строки не в `_Run`/state/чекпоинте/трассе/логе/отчёте. Коммиты `15adef5` (старт, ARCH-GATE/D-072), `c7c630e` (код+docs), `706b118` (отчёт/доки), `1673e06` (fix-wave ревью); тесты: `test_eval_run.py` 18, `test_eval_verifier.py` 18, `test_recording_executor.py` 9, `test_eval_report.py` 7, `test_mini_eval.py` 11, `test_eval_dataset.py` 10, integration `test_eval_set.py` 5 passed, `test_container_wiring.py`/`test_react_solve_e2e.py` 23 passed; `lint-imports` 10/10.
  - **Task 2 — ReAct-метрики и mini_eval/CLI:** `apps/eval_report.py` — `ReactMetrics`, `aggregate_react`, аддитивные `cases[i].react`/`summary.react` (steps/llm_calls/tool_calls/m1_failures/sql_failures/clarify_rounds/row_count/truncated/incomplete, `cases_with_sql_repair`, degrade/budget_stop, cost из `v_eval_runs`), null=n/a для fallback, существующие ключи/health 0.05/пороги/diff/ACL_LEAK_HARD_GATE=0 не тронуты; `mini_eval.py` совместим с фактическим stdout целевого CLI (Маршрут/Исход/Ответ/SQL/Допущение/Флаги/Стоимость) — код не менялся, добавлены тесты формата (`test_mini_eval.py`); markdown `## ReAct-метрики` без SQL/строк.
  - **Task 3 — живой baseline target:** ревизия `c7c630e` (clean), provider `openai-compatible`, модели cheap `qwen/qwen4-35b-a3b`, mid/strong `deepseek/deepseek-v4.1-flash-1214`, temperature 0; `make infra-migrate && make refresh-schema` (7 таблиц/5 рёбер, graph_version=178). Команды: `uv run --env-file .env python -m apps.mini_eval --out-json .harness/eval/batch4/target-mini-eval.json --out-md .harness/eval/batch4/target-mini-eval.md --raw-dir .harness/eval/batch4/target-mini-eval-raw` и `uv run --env-file .env python -m apps.eval_run --dataset src/tests/eval/datasets/hw06/evaluation.json --out .harness/eval/batch4/target-hw06`. **Mini-eval 12:** 1/12 (8.3%), 7.7051 ₽, 394.9 с; исходы done=6 (pass q3), budget_stop=5, degrade=1. **HW-06 eval 29:** success=0.75, accuracy=0.4583, join=0.625, ACL-leak=0, health=0.2069 (headline скрыт, I-7), p95 latency=63706 мс, avg cost=0.546828 ₽ (сумма cost трейсов 13.6707 ₽), trace_missing=4 (ожидаемые clarification-паузы), indeterminate=0; ReAct: steps_total=201 (avg 6.931/max 10), llm_calls=201, tool_calls=199, m1_failures=3, sql_failures=14 (5 кейсов с ремонтом), clarify_rounds=1, degrade=4, budget_stop=2, incomplete=6, truncated=0; отчёты/логи только в `.harness/eval/batch4/` (вне git), секреты/DSN/строки в отчёт не печатались.
  - **Docs/инвентарь:** docs/prd v1.17, security v2.18, observability v1.25, ARCHITECTURE (Факт S11011 + apps/ports/infra), ADR-014 §4.7 fact-строка, quality-document, DECISIONS D-072, `progress.md`; `feat-103` остаётся `active`; BL-109 заведён по фактическому выводу CLI (`Допущение: {'source': ...}`).
- Ревью: первое `7e3cb40..706b118` — Important-1 + 3 Minor; закрыто в `1673e06` (pristine `SolveState` из `initial_state` → `None`, n/a и `incomplete` сохранены; регрессионный тест; `recorder.clear()` в `try/finally`; docstring; запись только dict-строк) и подтверждено ре-ревью `706b118..1673e06` — находок нет.
- Отклонения от плана:
  - Захват вооружается `capture(trace_id=None)` (wildcard), а не предварительно известным `trace_id`: `AnswerQuestion.run` генерирует `trace_id` внутри раннера, ключ и `take(trace_id, sql)` остаются точными `(trace_id, execution.sql)`; gold вне окна — R2/D-072 соблюдён. В `CapturedRows` добавлен `row_count` для сверки R3 с `SolveExecution`; `mini_eval.py` не менялся (парсер уже совместим с целевым stdout — подтверждено тестами и живым прогоном); живой baseline показал низкое качество target — осознанно не чинил в S11011 (предмет S11012 по плану), зафиксировано в отчёте/`progress.md`.
- Перенесено в другие сессии:
  - **S11012:** A/B target vs `milestone/v5`/`milestone/mvp` на одном окружении и доводка по findings baseline (interpret-fallback без скалярного значения, частые `budget_stop`/`degrade` на капе 10 шагов, расхождения колонок/fan-out/лишняя строка, `done` на injection adv04, clarify-вопросы мини q11), BL-109 (CLI dict-repr допущений) — по плану батча 4; `feat-103` остаётся `active` до S11013 (cleanup/docs/финальный review и `make verify-feature`).
