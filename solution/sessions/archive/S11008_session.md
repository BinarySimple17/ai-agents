# S11008 — SQL-контур: validate, check_cost, execute, ремонт

Этап: целевая линия, батч 3 — инструменты, ремонт, уточнение (ветка батча `feat-102-react-tools` от `milestone/target-arch`) | Владелец: агент | Зависимости: S11007 | Оценка: 2.0 | Статус: ✅ 2026-12-19
Фичи: feat-102 — Инструменты ReAct: контекст и план, SQL-ремонт и уточнение; их dependencies уже в passing
Роль по фиче: продолжает feat-102 — промежуточная, фича остаётся active

## ⚠️ Прочитай перед началом

S11007 дал полные контекстные/плановые инструменты, `EntityResolver`, фильтрацию кандидатов и типизированный `QueryPlan`. В базовом SQL-контуре уже есть `validate_sql` и `execute_query` (повторная проверка валидации/прав, `agent_ro`, LIMIT 1000/timeout 30 s/second-lock), но нет `check_cost`, нет явного контура пробы/финала и ремонта после ошибок валидатора/исполнителя, а покрытие fan-out/CASE/second-lock размазано по V5/legacy-тестам.

Скоуп S11008 — SQL-контур ReAct:

1. **`check_cost` через `EXPLAIN` (без `ANALYZE`):** добавить инструмент в каталог/whitelist (седьмой базовый инструмент) и схему аргументов (`sql` — только SELECT). Перед EXPLAIN — та же проверка валидации/ACL/прав, что у `validate_sql`; выполнение — под read-only каналом (`agent_ro`), с timeout/second-lock, только `EXPLAIN` (без `ANALYZE`, без исполнения пользовательского запроса). Возвращать компактную оценку/сводку плана (узлы/оценка строк/стоимость), ограниченную по размеру; ошибки — безопасное структурированное наблюдение. Вводить отдельный порт/адаптер, не ломая существующие `SQLExecutor`-фейки; тесты должны утверждать, что наружу уходит только EXPLAIN и никогда ANALYZE.
2. **`execute_query`: проба и финал:** зафиксировать контракт пробы и финального исполнения (аргумент/режим или эквивалент; совместимость с существующими вызовами сохранить). Обе ветки — только через `ToolGateway`, с **повторной** проверкой валидации/прав/плана непосредственно перед `SQLExecutor` (не доверять прошлому наблюдению `validate_sql`), под `agent_ro`, `LIMIT 1000`, timeout 30 s, `SET LOCAL transaction_read_only = on`; DDL/DML и `EXPLAIN ANALYZE` запрещены. Результат пробы — компактное наблюдение (колонки/строки/`row_count`/`truncated`); финальный результат привязан к валидированному SQL/`QueryPlan` для `finish`. Любая ошибка исполнения — типизированное наблюдение для ремонта, кроме ACL/`PERMISSION_DENIED`/`READ_ONLY`-политики — немедленный `degrade` без ретрая.
3. **Ремонт SQL как наблюдение + M1/капы:** ошибка валидатора (hallucination/issues) и ошибка исполнения (syntax/semantics/timeout и т.п.) возвращаются модели как наблюдение; следующий `reason` может исправить SQL. Ввести код-счётчик последовательных неудачных SQL-попыток/цикла ремонта: эскалация роли по M1 (`m1_policy`, 3-я попытка — роль вверх с резервом), при исчерпании — `degrade` (или `budget_stop` при исчерпании общего капа) с безопасным текстом; успешные валидация/исполнение сбрасывают счётчик. ACL-отказ не ретраится и не тратит попытки ремонта. Старые счётчики M1/капы/бюджет не ломать.
4. **Тесты и миграция покрытия:**
   - unit: `check_cost` (валидирует/ACL, только EXPLAIN, нет ANALYZE, safe errors, bounded payload), `execute_query` probe/final, повторная проверка (нельзя обойти валидацию/ACL), stale-результат после ремонта, fan-out guard и `CASE`-кейсы (правила `domain/sql_validation.py`/`test_fanout_guard.py` не ослаблять), ACL deny → немедленный `degrade` без ретрая.
   - scripted LLM: ошибка валидатора → наблюдение → изменённый SQL → успешное исполнение; ошибка исполнения → ремонт; исчерпание попыток → деградация; fan-out/CASE сценарий.
   - second-lock: интеграционный тест целевого исполнения (или адаптация существующего `test_execute_sql`-сценария) при дрейфе `default_transaction_read_only=off` — `current_setting('transaction_read_only') = on`; если Docker/инфра недоступны — явный skip с причиной.
   - перенести/адаптировать полезные V5-сценарии ремонта из `tests/integration/_legacy_v5.py`/`test_retry_cycle.py` на целевой runtime; не удалять legacy-файл целиком до S11013, если на него ещё ссылаются тесты, но новое покрытие — на целевом маршруте.

Сознательно НЕ делается:
- `ask_clarification`/interrupt-resume (S11009);
- финальная доводка `finish`/`interpret`/SSE-панелей (S11010);
- новый T2-порог/декомпозиция `feat-012`/`feat-017` и MVP-обвес; удаление V5-кода (S11013);
- второй контур исполнения SQL или прямой доступ к БД/DSN из инструментов мимо gateway/портов.

### Правила для исполнителя

1. Работать только на ветке `feat-102-react-tools`; `milestone/v5`/`milestone/mvp` не изменять. Runtime-путь — только целевой ReAct; не возвращать `AGENT_MODE`/старые узлы.
2. Единственный путь исполнения SQL — `execute_query` через `ToolGateway`; `check_cost` тоже проходит валидацию/ACL и read-only канал. Модель не может подменить SQL на DDL/DML/EXPLAIN ANALYZE.
3. Не доверять прошлому наблюдению `validate_sql`: `execute_query` (проба и финал) повторно проверяет валидацию/права/план перед вызовом `SQLExecutor`; результат прошлого SQL после ремонта становится stale и не принимается `finish`.
4. Права deny-by-default; ACL/политический отказ — неретраибельное наблюдение → немедленный `degrade` с безопасным текстом, без ретрая/эскалации. Ошибки БД/валидатора — observation для ремонта, без утечки DDL/DSN/стека/SQL-текста в трассу.
5. Числа/лимиты/пороги — именованные константы/`Settings` с комментарием; тесты на фейках и без реального LLM; реальный SQL-интеграционный тест — с явным skip без инфры. `uv run lint-imports` и `make check` зелёные.
6. При изменении контрактов инструментов/событий — синхронные docs и тесты каталога; не ломать существующие целевые e2e/капы.

## Предусловия

- [x] S11007 закрыта: `test -f solution/sessions/archive/S11007_session.md` → exit 0; `QueryPlan`/полные контекстные инструменты в ветке
- [x] `git branch --show-current` → `feat-102-react-tools`; S11006/S11007 в истории
- [x] `feat-102` в `feature_list.json` в `state=active`; других активных фич нет
- [x] `make check` зелёный (baseline): `./init.sh` EXIT=0 (1822 passed / 16 skipped / 1 warning); `docker compose ps` → business-postgres/neo4j/postgres/valkey healthy
- [x] Сессия СТАРТУЕТ: статус в шапке переведён в «◐ в работе» и ARCH-GATE резолвлен ДО кода (canon-check architect ✅ либо обоснованный N/A) — старт-гейт (`guard-subagents.sh --phase start`, D-027) проверяет только стартованные (◐) сессии; «[ ] не начата» — план, гейт её скипает

## Задачи

### Task 1: `check_cost` — только EXPLAIN

Добавить `check_cost` в каталог/whitelist и схему аргументов (SQL только SELECT); реализовать порт/адаптер оценки стоимости через `EXPLAIN` под read-only каналом после валидации/ACL/прав (`agent_ro`, timeout, second-lock). Никакого `EXPLAIN ANALYZE` и исполнения пользовательского запроса; запрет ANALYZE проверить на уровне формирования запроса и тестом. Компактный безопасный результат (оценка/сводка плана, ограничение размера), ошибки — наблюдение; обновить docs/observability при новых событиях.

**✅ Самопроверка:**

```bash
uv run pytest -q src/tests/unit/test_react_tools.py src/tests/unit/test_tool_catalog.py   # passed (включая check_cost)
uv run lint-imports   # exit 0
```

### Task 2: `execute_query` проба/финал и повторная проверка

Зафиксировать протокол пробы и финального исполнения в схеме/обработчике `execute_query` (совместимо с существующими вызовами): обе ветки проходят через `ToolGateway`, валидируются и проверяют ACL/план непосредственно перед `SQLExecutor`, сохраняют read-only/LIMIT/timeout/second-lock; проба даёт компактный результат, финал привязан к актуальному `QueryPlan`/SQL; ошибка — структурированное наблюдение для ремонта; ACL/PERMISSION_DENIED/READ_ONLY → неретраибельный policy deny → `degrade` без ретрая. Проверить, что прошлый результат после нового SQL/валидации не принимается как финальный.

**✅ Самопроверка:**

```bash
uv run pytest -q src/tests/unit/test_react_tools.py src/tests/unit/test_react_sql_contour.py   # passed
```

### Task 3: Ремонт SQL, M1/капы и сценарии fan-out/CASE/second-lock

Реализовать код-контур ремонта: ошибки `validate_sql`/`execute_query` (кроме ACL/политики) возвращаются наблюдением, следующее действие `reason` может исправить SQL; счётчик последовательных неудачных SQL-попыток с M1-эскалацией роли и пределом `MAX_ATTEMPTS` из `m1_policy`; исчерпание → `degrade` (или `budget_stop` при исчерпании капа) с безопасным текстом; успех сбрасывает счётчик; ACL-отказ не ретраится. Покрыть тестами: валидатор error → ремонт → done; execution error → ремонт → done; исчерпание попыток → degrade; ACL deny → немедленный degrade без ретрая; fan-out/CASE SQL (guard не ослаблен); second-lock на live-инфре (или явный skip). Адаптировать релевантные V5-сценарии ремонта на целевой runtime.

**✅ Самопроверка:**

```bash
uv run pytest -q src/tests/unit/test_react_sql_contour.py src/tests/unit/test_fanout_guard.py src/tests/unit/test_validate_sql.py   # passed
uv run pytest -q src/tests/integration/test_react_sql_contour.py   # passed или skipped без инфры
make check   # EXIT=0
```

## Критерии приёмки

- [x] `check_cost` в каталоге/whitelist; работает только через валидированный `EXPLAIN` без `ANALYZE`, read-only/timeout/second-lock, безопасные ошибки/лимиты; тесты доказывают отсутствие ANALYZE/исполнения.
- [x] `execute_query` поддерживает пробу и финал, повторно проверяет валидацию/права/план перед исполнением; ошибки — наблюдение для ремонта, ACL/политика — немедленный `degrade` без ретрая; stale-результат не проходит.
- [x] Ремонт SQL ограничен M1/капами: успешный ремонт, исчерпание попыток, эскалация роли/бюджетный резерв и сброс счётчика покрыты тестами; капы не сломаны.
- [x] Fan-out/CASE инварианты и second-lock проверены (live или явный skip с причиной); V5-покрытие ремонта перенесено/сохранено без ослабления.
- [x] `make check` зелёный; `feat-102` остаётся `active`; продолжение зафиксировано в `progress.md` и отчёте.

## Ловушки

1. **EXPLAIN ANALYZE:** `EXPLAIN ANALYZE` исполняет запрос — запрещён на уровне адаптера и проверки аргумента (`sql` — только SELECT; EXPLAIN добавляет адаптер, ANALYZE не добавляется никогда). Не принимать от модели готовый `EXPLAIN ...` как аргумент.
2. **Доверие валидации:** прошлый зелёный `validate_sql` не является разрешением на исполнение; `execute_query` повторно проверяет SQL/права/план перед `SQLExecutor`, а после ремонта старый результат/артефакт инвалидируется.
3. **ACL vs ремонт:** `PERMISSION_DENIED`/policy deny — не ошибка для «починки»; не ретраить и не эскалировать, сразу `degrade` с безопасным текстом (без имён таблиц).
4. **Счётчики M1:** не смешивать M1-невалидное действие и неудачную SQL-попытку так, чтобы старые тесты/капы сломались; оба счётчика должны быть код-владельцем, сериализоваться в state/checkpoint и сбрасываться по своим правилам; не превышать общий `fsm_max_llm_calls`.
5. **Second-lock:** не полагаться только на `default_transaction_read_only` роли; `executor`/адаптер EXPLAIN обязан сохранять `SET LOCAL transaction_read_only = on`; не открывать новое соединение мимо read-only DSN.
6. **Fan-out/CASE:** не ослаблять существующий валидатор и не обходить его в solve; ошибка guard — наблюдение с issues для ремонта, а не «пропустить и выполнить».
7. **Утечки:** SQL-текст/строки/DSN/stack не писать в `solve.step`/`solve.tool` и пользовательские терминалы; безопасные классы/сводки.
8. **Состояние фичи:** не закрывать `feat-102` в S11008; на закрытии — allowlist `bash scripts/clean-state-check.sh . feat-102`.

## Гейты субагентов (заполняется по факту, до закрытия сессии)

- ARCH-GATE: [✅ canon-check architect (needs-decision → rulings R1–R5 приняты, новый ADR не нужен): R1 — отдельный порт `QueryCostEstimator` (`application/ports/query_cost.py`: `estimate(sql, *, ctx) -> QueryCostEstimate` с компактными агрегатами `total_cost`/`estimated_rows`/`node_count`/`node_types`/`warnings_count`; ошибки — существующие `SQLExecutionError`/`SQLFailureClass`) + адаптер `PostgresQueryCostEstimator` на том же `AGENT_RO_DSN` с общей преамбулой second-lock/timeout/GUC/`prepare=True`, только `EXPLAIN (FORMAT JSON)` без `ANALYZE`, сырой план/строки не покидают адаптер; `SQLExecutor` не расширять, `InstrumentedSQLExecutor` не применять; `check_cost` идёт через существующий `_check_sql` (SELECT-only AST, ACL, candidates), инъекция опционального `cost_estimator` в `build_container`/`build_target_fsm`/`build_base_tool_handlers`; при `None` — `handler_unavailable`; R2 — `execute_query.mode: Literal["probe","final"]="final"` (дефолт сохраняет текущее поведение): `probe` — тот же payload с сэмплом строк ≤ именованной константы и validation-only артефакт (`with_validation`, не finishable), `final` — как сейчас (`with_execution`); `SQL_TOOLS` (validate/check_cost/execute) — любой неуспех SQL-инструмента инвалидирует `artifact=None`, успех validate/check_cost/probe даёт validation-only, только final добавляет execution; R3 — отдельные счётчики: `ReactBudget.sql_failures` + `SolveCounters.sql_failures` (default 0, ge 0, сериализация/restore/снапшот, old checkpoints → 0), не смешивать с накопительным `m1_failures`; +1 на SQL-инструменте с `not ok and retryable` (кроме policy_denied/бюджетных), сброс — `ok` любого SQL-инструмента; решение `decide_invalid_action(attempt=record_sql_failure(), budget_exhausted=not can_start_step())` (приоритет budget_stop > degrade technical), роль в reason — `max(m1_failures, sql_failures)+1` через `_role_for_attempt` (3-я попытка — роль вверх при резерве, иначе `escalation_denied`), число чисел — из `m1_policy`; R4 — новых событий Tracer нет, ключ `sql_failures` в `solve.step` (рядом с `m1_failures`), `git`/docs observability строкой; R5 — синхрон docs тем же коммитом: security.md (`SQLExecutor` единственный клиент data plane → SQLExecutor + read-only QueryCostEstimator, канал/инструменты/таблица), ADR-014 §4.4 поправкой о порте, ARCHITECTURE.md (шесть → семь инструментов), observability.md, quality-document.md; новый ADR не нужен (check_cost уже в ADR-014 §4.3). Evidence: план `solution/sessions/S11008_session.md` против ADR-014 §4.3–4.5/security/observability, отчёт canon-check 2026-12-19; D-068]
- REVIEW-GATE: [✅ Ready to merge? Yes — 327a59d..e8c0bc6: Critical 0, Important-1 закрыт fix-волнами abb766f (scripted handler_unavailable/tool_error + ERROR_UNKNOWN_TOOL + act-регресс unknown_tool) и e8c0bc6; Minor-2..5 закрыты, Minor-1 → BL-107; make check 1861 passed / 16 skipped / 1 warning, Contracts 10/10]

## Отчёт по сессии (заполняется по факту)

- Сделано:
  - **Task 1 (check_cost, коммит `7d27cd5`):** порт `application/ports/query_cost.py` (`QueryCostEstimator`, компактный `QueryCostEstimate` с капом типов узлов) и адаптер `infrastructure/persistence/postgres_query_cost.py` (`PostgresQueryCostEstimator`, только `EXPLAIN (FORMAT JSON)` над обёрнутым SELECT, парсер агрегатов `total_cost`/`estimated_rows`/`node_count`/`node_types`/`warnings_count`, fail-closed на битом плане, psycopg-ошибки → `SQLExecutionError`); общая read-only преамбула `_pg_readonly.py` (second-lock/GUC/timeout/`prepare=True`) для `PostgresExecutor` и адаптера; `CHECK_COST`/`CheckCostArgs` в каталоге (7 инструментов), обработчик `make_check_cost_handler` через существующий `_check_sql` (SELECT-only AST/ACL/кандидаты), опциональная инъекция `cost_estimator` (`None` → инструмент без обработчика → `handler_unavailable`), `test_query_cost.py` (6 тестов: только EXPLAIN без ANALYZE/`prepare=True`, парсер/капы/битый формат, DSN/ошибки без утечек) и `TestCheckCost` в `test_react_tools.py` (валидация/ACL/ошибки/safe payload).
  - **Task 2 (probe/final, `7d27cd5`):** `ExecuteQueryArgs.mode: Literal["probe","final"] = "final"`; `PROBE_SAMPLE_ROWS = 5`; probe отдаёт сэмпл строк и validation-only артефакт (не finishable), final — полный результат и execution-артефакт; `execute_query` обеих веток проходит `_check_sql` непосредственно перед `SQLExecutor` (повторная валидация/ACL/`QueryPlan`), любой неуспех SQL-инструмента инвалидирует артефакт, успех `validate_sql`/`check_cost`/`probe` даёт validation-only, stale execution после ремонта не проходит `finish`; `TestExecuteQueryProbeFinal` в `test_react_tools.py` + scripted probe/final сценарий.
  - **Task 3 (ремонт SQL, `7d27cd5`):** `ReactBudget.sql_failures` + `SolveCounters.sql_failures` (сериализация/restore/снапшот; старые снимки → 0), отдельно от `m1_failures`; +1 на ретраибельную SQL-неудачу, сброс успехом SQL-инструмента; ACL/`READ_ONLY` и шлюзовые `invalid_arguments`/`handler_unavailable`/`tool_error` не считаются; M1-решение `decide_invalid_action(attempt=sql_failures, budget_exhausted=not can_start_step())` с приоритетом `budget_stop`; роль reason — `max(m1_failures, sql_failures)+1` (3-я попытка — вверх при резерве > 0.6 ₽, иначе `escalation_denied`); `solve.step` несёт `sql_failures` (новых событий нет); scripted `test_react_sql_contour.py` (14 сценариев: validate-ремонт, execution-ремонт с эскалацией/сбросом, исчерпание → degrade/budget_stop, отказ резерва, ACL deny без ретрая/счётчика, probe→finish gate→final, check_cost без исполнения, fan-out/CASE safe repair, ошибка check_cost/сброс, stale execution после check_cost, handler_unavailable/tool_error/unknown_tool без SQL-попытки); `test_react_budget.py` (отдельный счётчик/restore/reset/legacy), `test_tool_catalog.py` (7 инструментов/схемы mode/doc_kinds), `test_react_solve_fsm.py` (7 specs), live integration `src/tests/integration/test_react_sql_contour.py` (дрейф `default_transaction_read_only=off` → `current_setting('transaction_read_only') = on` для `PostgresExecutor` и явной `readonly_transaction`, EXPLAIN-оценка под тем же DSN) — выполнен на поднятой инфре (1 passed).
  - **Docs/верификация (`7d27cd5`):** синхронно обновлены `docs/security.md` v2.14, ADR-014 §4.4, `docs/ARCHITECTURE.md` (факт S11008, 7 инструментов, порты/адаптеры/composition), `docs/observability.md` v1.21 (`solve.step.sql_failures`), `docs/quality-document.md`; `make check` EXIT=0: 1861 passed / 16 skipped / 1 warning, `ruff` зелёный, `lint-imports` 10/10, self-tests guard 89/ritual 38 OK. `feat-102` остаётся `active` (`make verify-feature` не запускался — закрытие S11010).
  - **Ревью/фиксы (`327a59d..e8c0bc6`):** code-reviewer — Critical 0; Important-1 (регресс на не-счёт шлюзовых SQL-ошибок) закрыт `abb766f` (scripted `handler_unavailable`/`tool_error`, `ERROR_UNKNOWN_TOOL`, тесты ошибки/инвалидации `check_cost`, why-комментарии констант, чистка реэкспортов `PostgresExecutor`, явный second-lock интеграции); повторное ревью `7d27cd5..abb766f` → `e8c0bc6` (act-регресс `unknown_tool`, строка `BL-107` в реестре, точный пин сброса `check_cost`); Minor-2..5 закрыты, Minor-1 → `solution/backlog/BL-107-sql-unknown-connection-retry-classes.md`.
- Отклонения от плана:
  - Добавлены пустые пакетные файлы `src/tests/unit/__init__.py` и `src/tests/integration/__init__.py`: pytest в prepend-режиме падал на совпадении basename `test_react_sql_contour.py` (unit/integration); оба требуемых пути и тесты сохранены без изменения конфигурации pytest.
  - Live-интеграционный тест использует фактические колонки business-схемы (`orders.order_id`, а не `id`) — проверено прямым запросом к БД; сам тест скипается без `AGENT_RO_DSN`/инфры.
  - Новый ADR не создавался (R5): порт/адаптер и probe/final укладываются в ADR-014 §4.3–4.4; изменения зафиксированы в D-068 и синхронных docs.
- Перенесено в другие сессии:
  - S11009 — `ask_clarification`/interrupt/checkpoint/resume (вне скоупа S11008).
  - S11010 — закрытие `feat-102` (`make verify-feature F=feat-102`), финальная доводка `finish`/`interpret`/SSE и метрики ADR-014 §4.7; `feat-102` остаётся `active`.
  - S11013 — удаление V5 legacy-кода (`_legacy_v5.py` и старые сервисы); V5-сценарии ремонта перенесены на целевой runtime тестами S11008 без удаления legacy-файла.
