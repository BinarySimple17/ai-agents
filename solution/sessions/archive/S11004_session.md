# S11004 — Контракт solve, Tool Gateway, бюджеты

Этап: целевая линия, батч 2 — каркас FSM + ReAct (ветка батча `feat-101-react-core` от `milestone/target-arch`) | Владелец: агент | Зависимости: S11003, S11014 | Оценка: 1.5 | Статус: ✅ 2026-12-18
Фичи: feat-101 — Каркас FSM + ReAct: контракт solve, Tool Gateway и сквозной путь; их dependencies уже в passing
Роль по фиче: продолжает feat-101 — промежуточная, фича остаётся active

## ⚠️ Прочитай перед началом

После батча 1 (S11001–S11003, S11014) целевая линия живёт в split-топологии: control PostgreSQL (права, знания, снимок схемы, трейс) и business PostgreSQL под `agent_ro`; актуальный снимок схемы лежит в `agent_schema_snapshot` (`make refresh-schema`). В коде ещё работает замороженный V5 pipeline; ReAct-ядро строится рядом и в S11006 станет единственным runtime-путём.

S11004 закладывает **контракт и шлюз** ReAct, ещё без подключения к FSM и без реальных LLM-вызовов в тестах:

1. **Типизированные контракты solve** (`domain/` + `application/services/`): действие модели (`reason` + инструмент + аргументы), наблюдение инструмента (успех/ошибка, компактный payload, усечение, класс ошибки, признак retryable/политического отказа) и типизированный финал solve. Свободный текст модели не управляет маршрутом; парсинг и валидация — код. Домен остаётся без IO/LLM/конфига.
2. **Каталог инструментов и whitelist**: единый реестр именованных инструментов solve с описанием схемы аргументов и правил доступа; неизвестный инструмент, дубликат или невалидные аргументы — отказ. Базовый набор батча 2: `inspect_schema`, `search_knowledge`, `find_join_paths`, `validate_sql`, `execute_query`, `finish`. `check_cost` и `ask_clarification` приходят отдельными сессиями батча 3 через тот же каталог, а не «тулом в промпте».
3. **`ToolGateway`** — единая точка исполнения инструмента: whitelist, проверка схемы аргументов, контекст прав (deny-by-default; без resolved identity/прав — отказ), проверка бюджета и дедлайна, аудит каждого вызова, возврат типизированного наблюдения. Ошибка инструмента — наблюдение, а не падение прогона; ACL/политический отказ помечается неретраибельным (сигнал немедленного `degrade` без ретрая). Модель не вызывает БД, граф или LLM напрямую.
4. **Счётчики и лимиты**: шаги/итерации ReAct, LLM-вызовы, инструменты, дедлайн и стоимость — принадлежат коду; значения капов берутся из `Settings`/`BudgetGuard` (базово: ≤ 10 LLM-вызовов, ≤ 90 s, ≤ 2 ₽). Итерация ReAct = один LLM-вызов `reason`, поэтому её потолок — остаток `fsm_max_llm_calls`; отдельные счётчики ведутся для трассы и раннего стопа. Политика M1 (≤ 3 попытки, `m1_policy`) применяется к невалидному/отсутствующему действию; исчерпание — терминальный сигнал `degrade`/`budget_stop`.
5. **Тесты на фейках**: контракты и парсинг, каталог/whitelist, шлюз (права, схема, бюджет, аудит, ошибка tool not found), счётчики и M1. Без БД и без реального LLM.

Сознательно НЕ делается:
- подключение solve к LangGraph FSM, реальные обработчики инструментов, БД-запросы и ReAct-промпты (S11005);
- проводка CLI/API, scripted e2e, интеграция `interpret`/`degrade`/`budget_stop` (S11006);
- `check_cost`, `ask_clarification`, ремонт SQL, полноценные EntityResolver/план (батч 3);
- `AGENT_MODE=pipeline|react`, старый pipeline как fallback, прямые OpenAI-тулы вне `ToolGateway`;
- новые БД-миграции и перенос MVP-обвеса.

### Rulings canon-check (закрывают findings W1–W4 и notes до первого кода)

1. **R1 (W1, модули):** каталог/шлюз/парсер — `application/ports/tool.py`, `application/services/{solve_action_parser,tool_catalog,tool_gateway,react_budget}.py`; VO контрактов solve — `domain/solve.py`. Новый подпакет application не заводится; пустой `infrastructure/tools/` (вне git) удалён как мусор.
2. **R2 (W2, аудит):** единственный канал — порт `Tracer`; событие `solve.tool` и payload-ключи — константы в `application/ports/tracer.py`. Отказ ACL/политики (`policy_denied=True` в наблюдении/событии) попадает в существующий `agent_audit` через `PgTraceWriter` (сбор refusals по событию) — второй канал аудита не заводится.
3. **R3 (W3, docs):** `docs/ARCHITECTURE.md`, `docs/observability.md`, `docs/security.md` синхронизируются в том же коммите с кодом (безусловно).
4. **R4 (W4, счётчики):** `ToolGateway` — stateless; счётчики/лимиты — per-run VO `ReactBudget` (передаётся в шлюз на вызов, живёт в state прогона); ₽ — только через `BudgetGuard`; лимиты LLM/дедлайна — `fsm_max_llm_calls`/`fsm_deadline_s` из `Settings` (composition); M1 — `m1_policy.MAX_ATTEMPTS` без дублей.
5. **R5 (ошибки):** типизированные `ToolError`/`ToolPolicyDeniedError` в `domain/solve.py`, маппинг по типу; неизвестное исключение → ретраибельное наблюдение без деталей/сырого текста.
6. **R6 (права):** вторая модель прав не заводится: `RunContext` + `permissions` (`{tables: {table: [columns]}}` из state); шлюз проверяет наличие resolved identity/контекста прав до вызова, ACL-фильтрация таблиц — в инструментах.
7. **R7 (схемы):** `jsonschema` не добавляется: схемы аргументов — pydantic-модели с `extra="forbid"`, OpenAI-tool-specs — из `model_json_schema()` каталога.

### Правила для исполнителя

1. Работать только на ветке батча `feat-101-react-core` (от `milestone/target-arch`); `milestone/v5` и `milestone/mvp` не изменять и не мержить.
2. Границы слоёв по AGENTS.md: доменные типы — без IO/LLM/конфига; `ToolGateway` и каталог — application-слой; инфраструктура/адаптеры — только за портами; сборка — только в composition; `uv run lint-imports` обязателен. Новый подпакет application не заводить без обновления контрактов import-linter.
3. Единственный путь исполнения инструмента — `ToolGateway`; второй контур исполнения SQL не создавать. Модель не управляет переходами, ретраями, бюджетом и финалом — только возвращает действие.
4. Наблюдения и аргументы — недоверенные данные: ограничивать размер, обрезать с флагом `truncated`, не логировать сырой SQL/строки/секреты/PII; ошибки наружу — без деталей инфраструктуры.
5. Числа и пороги — именованные константы/`Settings` с комментарием «почему», без магических литералов; тесты только на фейках, реальный LLM-шлюз не вызывается.
6. Если меняются публичные контракты/события наблюдаемости — обновить затронутые docs (`docs/observability.md`, `docs/ARCHITECTURE.md`) в том же коммите; `make check` зелёный на каждом шаге.

## Предусловия

- [x] S11003 и S11014 закрыты: `test -f solution/sessions/archive/S11003_session.md && test -f solution/sessions/archive/S11014_session.md` → exit 0; батч 1 смержен в `milestone/target-arch`
- [x] `git branch --show-current` → `feat-101-react-core`, HEAD содержит `milestone/target-arch` с ADR-014 и планом батчей
- [x] `make check` зелёный (baseline);
- [ ] `feat-101` в `feature_list.json` есть; при старте сессии перевести `not_started` → `active` (фича остаётся `active` до S11006; WIP=1 — других активных фич нет)
- [x] Сессия СТАРТУЕТ: статус в шапке переведён в «◐ в работе» и ARCH-GATE резолвлен ДО кода (canon-check architect ✅ либо обоснованный N/A) — старт-гейт (`guard-subagents.sh --phase start`, D-027) проверяет только стартованные (◐) сессии; «[ ] не начата» — план, гейт её скипает

## Задачи

### Task 1: Типизированные контракты solve

Ввести в доменном/application-слое типизированные VO/модели:
- действие solve: краткий `reason` (непустой, ограниченной длины), имя инструмента, аргументы; разбор ответа LLM (`LLMResponse.tool_calls`) в действие с явными ошибками парсинга (нет tool call, невалидный JSON, лишние/неизвестные поля);
- наблюдение инструмента: `ok`, инструмент, компактный payload/сводка, класс/сообщение ошибки, признаки `retryable` и политического отказа, `truncated`; безопасный лимит размера наблюдения и обрезка без разрыва структуры;
- типизированный финал solve (артефакт завершения и/или исход solve), отделённый от наблюдения и от `final_answer` интерпретатора.

Парсер/валидатор действий — отдельная application-функция/сервис с unit-тестами; domain не импортирует application/infrastructure/config и не знает про LangGraph. Тесты: `src/tests/unit/test_react_contract.py`.

**✅ Самопроверка:**

```bash
uv run pytest -q src/tests/unit/test_react_contract.py   # passed
uv run lint-imports   # exit 0
```

### Task 2: Каталог инструментов и whitelist

Реализовать каталог инструментов solve:
- `application/ports/tool.py` (или аналог в существующем портовом слое): DTO/Protocol инструмента — имя, описание, JSON-схема аргументов для LLM, контракт обработчика/контекста вызова;
- `application/services/` — реестр/каталог с точным whitelist базовых имён (`inspect_schema`, `search_knowledge`, `find_join_paths`, `validate_sql`, `execute_query`, `finish`), запретом дубликатов и неизвестных имён;
- генерация OpenAI-совместимых tool specs для `reason` строго из каталога;
- схемы аргументов базовых инструментов описаны и валидируются (включая `finish`); реализация обработчиков — S11005.

Тесты: `src/tests/unit/test_react_contract.py` (или отдельный `test_tool_catalog.py` — имя файла зафиксировать в отчёте): unknown/duplicate инструмент отклоняется, схема не принимает лишние/недостающие аргументы, каталог не расширяется «на лету».

**✅ Самопроверка:**

```bash
uv run pytest -q src/tests/unit/test_react_contract.py src/tests/unit/test_tool_catalog.py   # passed
```

### Task 3: `ToolGateway`, счётчики и политика M1

Реализовать `ToolGateway` (application-слой) — единственную точку вызова инструментов solve:
- до вызова: инструмент есть в whitelist, аргументы проходят схему, есть валидный контекст прав/identity (иначе отказ до обработчика), не исчерпаны шаги/LLM-вызовы/дедлайн/₽;
- во время/после: вызов обработчика, перехват ошибок в наблюдение, инкремент счётчиков, аудит-событие (имя инструмента, шаг, статус, латентность, остаток бюджета — без сырых аргументов/SQL/PII/секретов);
- ACL/политический отказ — неретраибельное наблюдение (сигнал немедленного `degrade` без ретрая); невалидное действие/неизвестный инструмент/невалидные аргументы — ретраибельное наблюдение для M1;
- счётчики шагов/итераций/LLM/инструментов и проверка капов — код-владелец; значения из `Settings`/`BudgetGuard`, порог M1 — из `m1_policy`; итерация ограничена остатком общего капа;
- чистая функция/правило решения «повтор по M1 или терминал» с тестами на исчерпание попыток и бюджета; никакого контроля модели над ретраями.

Тесты на фейках: `src/tests/unit/test_tool_gateway.py` — успешный вызов, unknown tool, invalid args, отсутствие/deny прав (обработчик не вызван), ошибка обработчика → retryable, policy deny → non-retryable, исчерпание бюджета/дедлайна до вызова, обрезка наблюдения, аудит без секретов/сырых данных, M1-исчерпание.

**✅ Самопроверка:**

```bash
uv run pytest -q src/tests/unit/test_tool_gateway.py src/tests/unit/test_react_budget.py   # passed
make check   # EXIT=0
```

## Критерии приёмки

- [x] Действие/наблюдение/финал solve типизированы и валидируются кодом; модель не выбирает переходы, ретраи и бюджет.
- [x] Каталог с whitelist базовых инструментов и схемами аргументов; неизвестный инструмент/невалидные аргументы отклоняются до обработчика.
- [x] `ToolGateway` проверяет схему, права/identity, бюджет/дедлайн и пишет аудит каждого вызова; ACL-отказ неретраибелен, ошибка инструмента — наблюдение.
- [x] Счётчики шагов/итераций/LLM-вызовов и политика M1 — на коде, значения из `Settings`/`m1_policy`; тесты на фейках проходят без Docker и без реального LLM.
- [x] `make check` зелёный; фича `feat-101` остаётся `active`; продолжение зафиксировано в `progress.md` и отчёте сессии.

## Ловушки

1. **Второй контур исполнения:** не давать solve/инструментам вызывать `SQLExecutor`, граф или LLM напрямую мимо `ToolGateway` — иначе аудит и права обходятся.
2. **Модель управляет ретраями:** не парсить «попробуй ещё» из текста; только код по счётчику M1 и типу наблюдения решает, продолжать или переходить в терминал.
3. **Утечки в аудит/наблюдения:** сырой SQL, строки результата, DSN и токены не пишутся в события; лимит наблюдения обязателен, payload модели считается недоверенным.
4. **Слойность:** `ToolGateway`/каталог — application; `Settings` в application не читается (капы прокидывает composition); domain не знает про LLM/LangGraph. Новый подпакет application без правки import-linter контрактов запрещён.
5. **Права:** пустой `permissions` — это deny-by-default, а не «всё разрешено»; отсутствие identity/контекста прав — отказ до вызова инструмента.
6. **Магические числа:** лимит длины наблюдения, число попыток, таймауты и капы — именованные константы/Settings с комментарием; не дублировать значения `m1_policy`.
7. **Состояние фичи:** активировать `feat-101` на старте S11004; на закрытии промежуточной сессии `bash scripts/clean-state-check.sh . feat-101` — фича сознательно остаётся `active` до S11006.

## Гейты субагентов (заполняется по факту, до закрытия сессии)

- ARCH-GATE: [✅ compliant-with-rulings (canon-check architect, needs-decision → W1–W4 закрыты R1–R7 в файле сессии): слои/контракты соответствуют ADR-014 §4.3–4.6 и import-linter; модули application/ports/tool.py + application/services/{solve_action_parser,tool_catalog,tool_gateway,react_budget}.py, VO domain/solve.py; аудит только через Tracer (EVENT_SOLVE_TOOL); счётчики — per-run VO, шлюз stateless; схемы — pydantic extra=forbid; docs sync тем же коммитом]
- REVIEW-GATE: [✅ Ready to merge? With fixes: 3 Important закрыты efb0f88 (счётчики/итерация, bare-имя таблицы, truncated сообщения), 5 Minor закрыты (согласованность флагов SolveFinal → BL-103); ревью диапазона 2a92835..599c51b, фиксы efb0f88]

## Отчёт по сессии (заполняется по факту)

- Сделано:
  - Task 1: `domain/solve.py` — `SolveAction` (reason ≤500, tool ≤64), `ToolObservation` (ok/tool/payload/error_class/message/retryable/policy_denied/truncated; payload ≤4000 символов рекурсивно без разрыва JSON, message ≤300 выставляет truncated), `SolveFinal` (summary ≤1000, sql ≤20 000, row_count/флаги), `ToolError`/`ToolPolicyDeniedError`; `application/services/solve_action_parser.py` — разбор ровно одного tool call (коды no_tool_call/multiple_tool_calls/invalid_json/unknown_tool/invalid_fields); `test_react_contract.py` — 42 passed.
  - Task 2: `application/ports/tool.py` (`ToolDefinition`/`ToolHandler`/`ToolContext` + `tool_context_from_permissions`: `RunContext` + `AgentState.permissions`, пустые права — deny-by-default); `application/services/tool_catalog.py` — whitelist 6 базовых имён, pydantic-схемы `extra="forbid"` (bare-идентификатор таблицы), запрет дубликатов/неизвестных/зарезервированного `reason`, OpenAI tool specs с `reason` и `additionalProperties=false`; `test_tool_catalog.py` — 49 passed.
  - Task 3: `application/services/tool_gateway.py` — stateless шлюз (whitelist → resolved identity/права → бюджет/дедлайн → схема аргументов → обработчик); ошибки → типизированные наблюдения; ACL/политический отказ неретраибелен; аудит `solve.tool` через порт `Tracer` без сырых аргументов/SQL/секретов, best-effort. `application/services/react_budget.py` — per-run `ReactBudget` (steps/llm/tool_calls, дедлайн, `BudgetGuard`, `exhausted_reason` для новой итерации, `tool_block_reason` для act текущей итерации) и `decide_invalid_action` (M1 ≤ `m1_policy.MAX_ATTEMPTS`, `budget_stop` приоритетнее). `composition/react_runtime.py` — `build_react_runtime`/`new_budget` с капами `fsm_max_llm_calls`/`fsm_deadline_s`. `application/ports/tracer.py` — `EVENT_SOLVE_TOOL` и ключи payload; `pg_trace_writer.py` — `policy_denied` → `agent_audit` (`acl_denied`). `test_tool_gateway.py` — 22 passed; `test_react_budget.py` — 14 passed; `test_pg_trace_writer.py` — 18 passed (+1).
  - Docs (тем же коммитом, R3): `docs/ARCHITECTURE.md` (компоненты/факт S11004), `docs/observability.md` v1.16 (`solve.tool`), `docs/security.md` v2.11 (строка Tool Gateway).
  - Коммиты: `599c51b` (реализация), `efb0f88` (замечания ревью); live-прогон не требовался (сессия unit/фейки, БД/LLM не вызываются).
  - Самопроверки: Task 1 `uv run pytest -q src/tests/unit/test_react_contract.py` → 42 passed, `uv run lint-imports` → EXIT=0 (10 kept, 0 broken); Task 2 `... test_react_contract.py test_tool_catalog.py` → 91 passed; Task 3 `... test_tool_gateway.py test_react_budget.py` → 36 passed; `make check` → EXIT=0 (1565 passed, 151 skipped, 1 warning).
- Отклонения от плана:
  - Схемы аргументов — pydantic `extra="forbid"` + `model_json_schema()` вместо `jsonschema` (ruling R7, architect note); bare-имя таблицы ограничено pattern-ом.
  - Аудит — только порт `Tracer` (`EVENT_SOLVE_TOOL`), ACL-отказ → `agent_audit` через `PgTraceWriter` (ruling R2, W2).
  - Счётчики — per-run VO `ReactBudget` в state, шлюз stateless; кап итерации не блокирует act уже начатой итерации (`tool_block_reason`, ревью Important-1) (ruling R4, W4).
  - Удалён пустой каталог `infrastructure/tools/` (вне git, ruling R1).
  - `FinishArgs.sql` — опциональная строка (default `""`) без `anyOf` в схеме; S11005 трактует пустую строку как отсутствие.
  - Дополнительно: `tool_context_from_permissions` в порту инструмента (единый маппинг прав, без второй модели — R6); согласованность флагов `SolveFinal` — BL-103 (S11005).
- Перенесено в другие сессии:
  - S11005 — подключение ReAct-подграфа/FSM (`reason ⇄ act`), реализация шести обработчиков инструментов, трасса `solve.step`, кодовый гейт `finish`, проводка composition; S11006 — CLI/API/scripted e2e и терминалы.
  - Батч 3 (S11007–S11010) — `check_cost`/`ask_clarification` через тот же каталог, ремонт SQL, EntityResolver/план.
  - BL-103 (`solution/backlog/`) — согласованность `SolveFinal.incomplete/truncated` с `row_count`/`sql` уточнить в S11005.
