# S11005 — FSM solve и базовые инструменты

Этап: целевая линия, батч 2 — каркас FSM + ReAct (ветка батча `feat-101-react-core` от `milestone/target-arch`) | Владелец: агент | Зависимости: S11004 | Оценка: 2.5 | Статус: ✅ 2026-12-18
Фичи: feat-101 — Каркас FSM + ReAct: контракт solve, Tool Gateway и сквозной путь; их dependencies уже в passing
Роль по фиче: продолжает feat-101 — промежуточная, фича остаётся active

## ⚠️ Прочитай перед началом

S11004 дал типизированные контракты solve, каталог/whitelist инструментов и `ToolGateway` с правами, бюджетом, M1 и аудитом. В коде по-прежнему живёт замороженный V5 pipeline; целевой граф строится отдельно и будет подключён к runtime только в S11006.

Скоуп S11005 — первый работающий ReAct-эпизод и базовые инструменты:

1. **Макро-FSM целевого маршрута:** `resolve_access → clarify? → solve → interpret` + терминальные исходы. Переходы между макро-состояниями назначает только код; `resolve_access` переиспользует существующий сервис/узел прав и deny-by-default, `clarify` — состояние с interrupt/checkpoint-механикой (полный `ask_clarification` и resume — S11009; в этой сессии ветка присутствует и проверяется маршрутизация/пропуск).
2. **ReAct-подграф `reason ⇄ act`:** явные узлы/состояние внутри `solve`; `reason` строит сообщения из вопроса, допущений, доступных инструментов (tool specs из каталога) и накопленных структурированных наблюдений, вызывает LLM через `LLMProvider` с учётом M1/бюджета; `act` разбирает действие, исполняет инструмент **только через `ToolGateway`** и добавляет наблюдение. Рёбра (продолжить, `finish` → `interpret`, M1-повтор, `degrade`, `budget_stop`) — код по типизированному состоянию и счётчикам, не модель. Без `AGENT_MODE` и без вызова старых узлов (`plan_joins`/`build_skeleton`/`generate_sql`/`diagnose_error` и т.п.) из целевого маршрута.
3. **Базовые инструменты** (application-сервисы за `ToolGateway`, зависимости — через порты, сборка — composition):
   - `inspect_schema` — таблицы/колонки/типы/описания/DDL из текущего снимка `agent_schema_snapshot` в control-БД, только таблицы из прав пользователя (недоступное не существует в мире агента); снимок отсутствует/недоступен — fail-closed наблюдение/ошибка, не «пустая схема».
   - `search_knowledge` — поиск по знаниям через `VectorStore` с эмбеддингом через `LLMProvider.embed` и правами через `RunContext`; результаты с провенансом, `top_k` ограничен; недоступные документы/таблицы не возвращаются; ошибка хранилища — структурированное наблюдение.
   - `find_join_paths` — кандидаты путей/рёбер из графа с фильтром `allowed_tables` из прав, включая честный однотабличный вариант/«джойн не нужен»; модель не выдумывает рёбра, пути только из активного графа; полная фильтрация кандидатов и EntityResolver — S11007.
   - `validate_sql` — детерминированная AST-валидация sqlglot (deny-by-default) с каталогом/колонками мира и ACL; без исполнения; вердикт и структурированные issues возвращаются наблюдением; ACL-отказ помечается как политический (немедленный `degrade` без ретрая).
   - `execute_query` — единственный путь исполнения SQL: только через gateway, с **повторной** проверкой валидации/прав непосредственно перед исполнением; read-only `agent_ro`, `LIMIT 1000`, timeout 30 s, `SET LOCAL transaction_read_only = on`, запрет DDL/DML и `EXPLAIN ANALYZE`; возвращает компактное наблюдение (`columns`, `rows`, `row_count`, `truncated`) или структурированную ошибку; проба/финал — один инструмент, второго контура нет.
   - `finish` — типизированный финал solve с кодовым гейтом: принимается только при наличии валидированного SQL и результата исполнения (и связного плана/артефакта), иначе — наблюдение-ошибка и продолжение; не обходит валидацию, не пишет `final_answer` напрямую.
4. **Трасса ReAct-шагов:** события на каждый `reason`/`act`/вызов инструмента (`solve.step`, `solve.tool` или эквивалент — имена и payload-ключи зафиксировать константами в `application/ports/tracer.py`): номер шага, инструмент, статус, латентность, обрезка/ошибка, остаток бюджета. Без сырого SQL, строк данных, PII и секретов; запись best-effort, не ломает прогон. Обновить `docs/observability.md` тем же коммитом.
5. **Тесты на фейках и scripted-LLM:** маршрут `reason ⇄ act` по сценарию, влияние наблюдения на следующее действие, M1-повтор невалидного действия, остановка по капу/дедлайну, ACL deny → немедленный `degrade` без ретрая, гейт `finish`, права/фильтрация инструментов, трасса каждого шага/инструмента, отсутствие старых узлов и `AGENT_MODE` в целевом графе.

Сознательно НЕ делается:
- проводка CLI/API/frontend/eval на целевой граф, удаление старого runtime и полный e2e (S11006);
- `check_cost`, `ask_clarification`, ремонт SQL после ошибок, полные EntityResolver/фильтрация кандидатов и сценарные q6/q8 (батч 3: S11007–S11010);
- удаление старых V5-модулей/тестов (S11013);
- `AGENT_MODE`, fallback на старый pipeline, прямые вызовы БД/LLM из узлов/оркестрации.

### Правила для исполнителя

1. Работать только на ветке батча `feat-101-react-core`; `milestone/v5`/`milestone/mvp` не изменять. Старый pipeline пока не удалять и runtime на него не переключать (это S11006).
2. Модель не управляет рёбрами и завершением: переходы, ретраи, лимиты, финал и интерпретация — код. `finish` не является «магическим словом модели» без проверки артефакта.
3. Единственный путь исполнения SQL — `execute_query` через `ToolGateway`; внутри — повторная валидация/ACL непосредственно перед вызовом `SQLExecutor` и `RunContext` из проверенных прав (`user_id`, `scope.tables`). Нельзя доверять прошлому наблюдению `validate_sql` как разрешению на исполнение.
4. Права deny-by-default во всех инструментах: недоступная таблица не видна в `inspect_schema`, путях, знаниях и DDL; ошибки не раскрывают имена недоступных объектов/инфраструктуру.
5. Слои: инструменты и ReAct-логика — application/domain; порты — существующие (`SchemaSnapshotStore`, `VectorStore`, `SchemaGraphStore`, `SQLExecutor`, `PermissionStore`, `Tracer`); сборка — composition; orchestration только граф/рёбра/биндеры. `uv run lint-imports` обязателен.
6. Тесты — без реального LLM и без Docker (фейки/`MemorySaver`); DB-интеграция допустима отдельными тестами с явным skip без инфры. `make check` зелёный; docs синхронизировать в том же коммите.

## Предусловия

- [x] S11004 закрыта: `test -f solution/sessions/archive/S11004_session.md` → exit 0; контракт/каталог/`ToolGateway` в ветке
- [x] S11003 и S11014 закрыты; `git branch --show-current` → `feat-101-react-core`
- [x] `feat-101` в `feature_list.json` в `state=active` (заведена/активирована в S11004); других активных фич нет
- [x] `make check` зелёный (baseline)
- [x] Сессия СТАРТУЕТ: статус в шапке переведён в «◐ в работе» и ARCH-GATE резолвлен ДО кода (canon-check architect ✅ либо обоснованный N/A) — старт-гейт (`guard-subagents.sh --phase start`, D-027) проверяет только стартованные (◐) сессии; «[ ] не начата» — план, гейт её скипает

## Задачи

### Task 1: State и макро-FSM целевого маршрута

Добавить поля состояния solve (владелец — код; карта владения `AgentState`/нового state синхронизирована с контрактом) под шаги/наблюдения/артефакт финала/счётчики, не ломая существующие поля и `FSMResult`. Собрать целевой макро-граф `resolve_access → clarify? → solve → interpret` с терминалами `done`/`degrade`/`budget_stop`/`clarification`/`rejected`/`fail` (использовать существующий словарь `TerminalOutcome`, не плодить несовместимый), переходами только на коде и checkpointer для `clarify`. `resolve_access` переиспользует `ResolveAccessService`/существующий узел; `solve` — ReAct-подграф; `interpret` — целевая точка финального ответа (полная доводка терминалов/интерпретации — S11006). Целевой граф не включает старые узлы конвейера и не читает `AGENT_MODE`.

**✅ Самопроверка:**

```bash
uv run pytest -q src/tests/unit/test_react_solve_fsm.py   # passed (или имя по факту — зафиксировать)
uv run lint-imports   # exit 0
```

### Task 2: ReAct-подграф `reason ⇄ act` и трасса шагов

Реализовать `reason` и `act` с кодовыми гейтами: сборка сообщений (вопрос, допущения, tool specs каталога, структурированная история наблюдений с лимитами), вызов `LLMProvider.complete(..., tools=...)` по роли/M1-политике, запись расхода и события; `act` — разбор действия, вызов `ToolGateway`, добавление наблюдения, инкремент счётчиков. Код-маршрутизация: `finish` → `interpret`, неретраибельный отказ → `degrade`, исчерпание капа/дедлайна/₽ → `budget_stop` с `incomplete=True`, M1-повтор невалидного действия → `reason`, исчерпание M1 → `degrade`. Наблюдения недоверенные, обрезаются; ошибки инструментов — наблюдение, если это не ACL/политика. События каждого шага/инструмента — через `Tracer`, без SQL-текста/данных/секретов; обновить `docs/observability.md`.

**✅ Самопроверка:**

```bash
uv run pytest -q src/tests/unit/test_react_solve_fsm.py   # сценарий наблюдения, M1, капы, ACL, трасса
```

### Task 3: Базовые инструменты и их сборка

Реализовать обработчики `inspect_schema`, `search_knowledge`, `find_join_paths`, `validate_sql`, `execute_query`, `finish` как application-сервисы за существующими портами и зарегистрировать их в каталоге/шлюзе через composition (инъекции для тестов). Требования: снимок схемы и права для `inspect_schema`; гибридный поиск + эмбеддинг + ACL для `search_knowledge`; пути из графа только по `allowed_tables` + однотабличный вариант для `find_join_paths`; детерминированная AST-валидация + ACL для `validate_sql`; повторная валидация/права, `agent_ro`, `LIMIT 1000`, timeout 30 s, second-lock read-only и компактный результат для `execute_query`; кодовый гейт артефакта для `finish`. Ошибки хранилищ превращаются в безопасные структурированные наблюдения/отказы, без деталей DSN/стека.

**✅ Самопроверка:**

```bash
uv run pytest -q src/tests/unit/test_react_tools.py src/tests/unit/test_react_solve_fsm.py   # passed
make check   # EXIT=0
```

## Критерии приёмки

- [x] Целевой макро-граф `resolve_access → clarify? → solve → interpret` + терминалы собирается через composition; переходы — только код; старые узлы и `AGENT_MODE` в нём не участвуют.
- [x] ReAct-подграф `reason ⇄ act` исполняет шаги через `ToolGateway`; наблюдение влияет на следующее действие; M1/капы/ACL/`finish`-гейт работают и покрыты тестами.
- [x] Все шесть базовых инструментов реализованы за портами, с deny-by-default фильтрацией прав; `execute_query` перепроверяет валидацию/права и использует read-only канал с LIMIT/timeout/second-lock.
- [x] Каждый шаг и инструмент пишутся в трассу без SQL/данных/PII/секретов; `docs/observability.md` синхронизирован.
- [x] `make check` зелёный; `feat-101` остаётся `active`; продолжение зафиксировано в `progress.md` и отчёте.

## Ловушки

1. **Старый `execute_sql` и `validate_sql`:** не подключать старые узлы/сервисы как маршрут нового графа и не делать второй канал исполнения; новый `execute_query` сам валидирует перед вызовом `SQLExecutor`.
2. **Права в графе и retrieval:** недостаточно отфильтровать `inspect_schema`; `find_join_paths` должен получать `allowed_tables` из прав, а `search_knowledge` — `RunContext` с тем же `user_id`/scope, иначе ACL-leak в обход RLS.
3. **Снимок схемы:** `PgPermissionStore.columns_catalog` и `inspect_schema` читают `agent_schema_snapshot` из control-БД, а не `information_schema` business или control; отсутствие снимка — fail-closed, не пустой мир.
4. **Однотабличный путь:** не считать пустой список путей ошибкой/отказом — для вопросов без джойна код должен вернуть валидный однотабличный вариант; иначе ReAct будет выдумывать JOIN.
5. **Гейт `finish`:** модель может вызвать `finish` после `validate_sql`, но без результата исполнения или после устаревшего SQL — это наблюдение-ошибка; SQL/результат должны быть именно текущими и валидированными.
6. **Наблюдение — не инструкция:** не исполнять SQL/команды из текста наблюдения; ошибка валидатора/БД возвращается как данные для ремонта, но не меняет права и маршрут.
7. **Совместимость тестов:** старые тесты V5 не должны ломаться от добавления новых полей/модулей; целевой граф собирается отдельно до S11006.
8. **Состояние фичи:** не закрывать `feat-101` в S11005 (это S11006); на закрытии — allowlist `bash scripts/clean-state-check.sh . feat-101`.

## Гейты субагентов (заполняется по факту, до закрытия сессии)

- ARCH-GATE: [✅ canon-check architect (needs-decision → rulings приняты): R1 Q6 — типизированный JoinPlan+Skeleton в state.solve, validate_sql/execute_query зовут ValidateSqlService.validate с код-собранным планом из графа; R2 Q3 — сырые счётчики в state.solve + ReactBudget.restore; R3 Q4 — ToolContext расширен картой колонок прав; R4 Q1/Q2/Q5 — отдельный orchestration/react_graph.py + AgentState.solve + общий биндер/терминалы + solve.step факты; docs ARCHITECTURE/security/observability]
- REVIEW-GATE: [✅ Ready to merge? With fixes: ревью `02875d6..fe8756c` — No (Critical #1 — реконструкция артефакта/финала из обрезанного payload; Important #2 — solve-VO не в allowlist ValkeyCheckpointer, #3 — жадная цепочка плана ломала звёзды, #4 — битый снимок/`_columns_mapping` → пустой мир; Minor #5–#12); все находки закрыты fix-волной `aba6d5f` с регрессионными тестами (длинный SQL >4000, truncated-флаги, roundtrip `SolveState`, 3/4-табличные звёзды/переставленный порядок, fail-closed снимка/JSON, M1-эскалация, пустые resolved права, mixed-case права, read-only/budget наблюдения); диапазон `02875d6..aba6d5f`, `make check` EXIT=0 (1623 passed / 151 skipped)]

## Отчёт по сессии (заполняется по факту)

- Сделано:
  - Task 1: `domain/solve.py` — `MAX_SOLVE_HISTORY=12`, `SolveExecution`/`SolveArtifact` (инварианты: `validated_sql` требует `join_plan`; `execution.sql == validated_sql`), `SolveStatus` (FINISH/DEGRADE/BUDGET_STOP), `SolveCounters`, `SolveState` (+`with_history_item`), `ToolObservation.artifact/final` — внутренний типизированный канал `Field(exclude=True)` с `model_rebuild`; `SolveFinal._flags_consistent` (BL-103: `truncated`/`incomplete` требуют `sql`+`row_count`); `domain/entities.py` — `AgentState.solve` и карта владения; `application/ports/tracer.py` — `EVENT_SOLVE_STEP`/`PAYLOAD_ROUTE`/`PAYLOAD_M1_FAILURES`/`ROUTE_*`; `application/services/react_budget.py` — `ReactBudget.restore(...)`/`counters()`; `orchestration/lifecycle.py` — вынесены `TERMINAL_PAYLOADS`/`make_terminal`/`content_binder` из `graph.py`; `orchestration/react_graph.py` + `react_routing.py` — целевой макро-FSM (`resolve_access → clarify? → solve → interpret` + терминалы `TerminalOutcome`, clarify passthrough с checkpointer, без `AGENT_MODE`/старых узлов); `composition/react_runtime.py` — `TargetFsmRuntime`/`build_target_fsm`/`restore_budget`; `initial_target_state`. `test_react_solve_fsm.py` — 17 passed (shape/старые узлы, resolve reject, clarify skip/branch, happy path с влиянием наблюдения, M1 retry/exhaustion/эскалация/отказ эскалации, капы llm/rub/deadline, ACL deny → degrade, finish gate, nonretryable degrade, пустые resolved права, длинный SQL, truncated-флаги, `ReactBudget.restore`).
  - Task 2: `application/services/react_solve_nodes.py` — `reason` (сообщения: вопрос/допущения/таблицы/история/инструменты; `LLMProvider.complete` с tool specs, M1 mid/mid/strong с резервом 0.6 ₽, `BudgetExceededError`→budget_stop, `LLMProviderError`→degrade, parse-ошибка → синтетическое наблюдение + M1) и `act` (инструмент только через `ToolGateway`; typed `observation.artifact`/`observation.final` ДО санитизации истории `model_copy(artifact=None, final=None)`; `with_history_item`; ACL/неретраибельное → `degrade`; `budget_exhausted`/`deadline_exceeded` → `budget_stop`; `finish` ok + `SolveFinal` → FINISH → `interpret`; иначе continue/budget_stop; `solve.step` через `Tracer` best-effort, payload без SQL/данных/PII); минимальный `make_interpret_node` (final_answer из `SolveFinal`); трасса `solve.step`/`solve.tool` не содержит SQL/«orders»/«LIMIT»/ответа. Правки fix-волны: `_normalize` в `ToolGateway` на `model_copy` (сохранение внутреннего канала), удаление реконструкции из payload, `tool_context_from_resolved_permissions` для легального пустого мира, `with_history_item` в identity-ветке.
  - Task 3: `application/services/react_tool_handlers.py` — `inspect_schema` (валидация формы снимка fail-closed `schema_unavailable`/`schema_snapshot_missing`; фильтр таблиц/колонок, DDL только при `*`), `search_knowledge` (`embed` + `VectorStore` + `RunContext.scope` + пост-фильтр, `BudgetExceededError` → неретраибельный `budget_exhausted`), `find_join_paths` (граф + `allowed_tables`, однотабличный вариант, `disconnected`, безопасные ошибки, `JOIN_PATH_CANDIDATES_K=3`), `validate_sql` (`SolveSqlValidationService`: AST/аудит → precheck ACL/каталог/колонки/функции/`INTO` → код-план `JoinPlan` из активного графа (остов: путь к новой таблице от любой введённой, k=3) → `Skeleton` → `ValidateSqlService.validate`; DENIED → `policy_denied`, HALLUCINATION → ретраибельное наблюдение с issues; typed `artifact`); `execute_query` (повторный `_check_sql` непосредственно перед `SQLExecutor`, `QueryRequest(kind="sql")`, `RunContext.scope.tables`, `SQLExecutionError`: PERMISSION_DENIED → `policy_denied`, READ_ONLY → неретраибельно, typed `artifact` с execution); `finish` (гейт `SolveArtifact`: validated_sql+join_plan+execution.sql==validated_sql, сверка опционального `arguments.sql`, `SolveFinal` из execution, typed `final`); `build_base_tool_handlers` + `SolveSqlValidationService` (`application/services/solve_sql_validation.py`, `join_plan_mapping.py` вынесен из `plan_joins_service.py`). `application/ports/tool.py` — `permissions_table_map`, `normalized_permissions` (lower-case таблиц/колонок), `tool_context_from_permissions` (совместимость S11004), `tool_context_from_resolved_permissions` (включая `{}` resolved пустой мир); `application/ports/schema_graph_store.py` — `JOIN_PATH_CANDIDATES_K=3`; `PgSchemaSnapshotStore._columns_mapping` — `RightsUnavailableError` на битый JSON/не-объект. `infrastructure/cache/valkey_checkpointer.py` — allowlist solve-VO (`SolveState`/`SolveStatus`/`SolveCounters`/`SolveAction`/`ToolObservation`/`SolveFinal`/`SolveExecution`/`SolveArtifact`). `test_react_tools.py` — 38 passed (инструменты, права, план, finish, регрессы: битый снимок, embed budget, read-only, mixed-case права, SolveFinal-инварианты, 3/4-табличные звёзды/переставленный порядок/несвязность); `test_valkey_checkpointer.py` +roundtrip `SolveState` (16); `test_schema_snapshot.py` +битый JSON/non-object (9); `test_domain_entities.py` — поле `solve` в контракте; `tests/unit/react_fakes.py` — общие двойники.
  - Docs (тем же коммитом): `docs/observability.md` v1.17→v1.18 (`solve.step`, заметка embed/D-025), `docs/ARCHITECTURE.md` (факт S11005, компоненты/порты/домен), `docs/security.md` v2.12 (строка базовых инструментов), `docs/diagrams/c4-l3-agent.md` v1.13 (целевой контур); `progress.md`, `DECISIONS.md` D-064, `docs/quality-document.md`, `feature_list.json` evidence (state остаётся `active`), `solution/backlog/BL-103` закрыт (статус/закрытие + README).
  - Коммиты: `fe8756c` (реализация S11005), `aba6d5f` (fix-волна ревью); live-прогон с БД/LLM не требовался (сессия unit/фейки/MemorySaver; БД/LLM не вызываются); рабочее дерево чистое, `make check` зелёный.
  - Самопроверки: Task 1 `uv run pytest -q src/tests/unit/test_react_solve_fsm.py` → 17 passed, `uv run lint-imports` → 10 kept/0 broken; Task 2/3 `uv run pytest -q ... test_react_tools.py ...` → 38/17 passed; `make check` → EXIT=0 (1623 passed, 151 skipped, 1 warning); `ruff check`/`format --check` чисто; `scripts/clean-state-check.sh . feat-101` — см. закрытие.
- Отклонения от плана:
  - `AgentState.solve` — одно вложенное типизированное поле `SolveState` (вместо россыпи полей); `ToolObservation` получил внутренний канал `artifact`/`final` (`exclude=True`), чтобы длинный SQL (>4000 payload) не терялся при обрезке — ревью Critical #1.
  - `clarify` — passthrough-ветка с checkpointer (полный `ask_clarification`/resume — S11009), как и планировалось.
  - Права: реальная форма `AgentState.permissions` — плоская `{table: [cols]}`; нормализатор поддерживает и обёрнутую `{"tables": ...}` S11004-порта; пустой resolved `{}` трактуется как легальный пустой мир (deny-by-default), не identity-отказ; lower-case нормализация таблиц/колонок (Minor #8).
  - Код-план solve — жадный остов (k=3, путь к новой таблице от любой введённой) вместо полной фильтрации кандидатов/EntityResolver (S11007) — закрыта регрессия звёзд/переставленного порядка (Important #3).
  - `SolveFinal` инварианты — `model_validator` (BL-103 закрыт); `PgSchemaSnapshotStore`/`inspect_schema` fail-closed на битый снимок; `SearchKnowledge` budget/embed → `budget_exhausted`; `READ_ONLY` неретраибелен; `solve.step` + `solve.tool` без SQL/PII; embed не входит в `llm_calls` (задокументировано, D-025).
- Перенесено в другие сессии:
  - S11006 — проводка целевого графа в CLI/API/runtime, удаление старого pipeline, scripted e2e 2–3 вопроса, закрытие `feat-101`; S11007 — полные EntityResolver/фильтрация кандидатов/ремонт SQL; S11009 — полный `ask_clarification`/interrupt-resume.
  - S11007–S11010 (батч 3) — `check_cost`/`ask_clarification`, ремонт SQL, EntityResolver/план; S11013 — удаление старых V5-модулей/тестов.
