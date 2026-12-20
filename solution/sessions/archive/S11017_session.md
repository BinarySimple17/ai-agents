# S11017 — Миноры беклога: BL-109/110/112/114

Этап: целевая линия, follow-up S11016 — быстрый батч миноров (ветка `harness/backlog-minors` от `feat-104-quality` с S11016; после merge S11016 — от `milestone/target-arch`) | Владелец: агент | Зависимости: S11016 | Оценка: 1.0 | Статус: ✅ 2026-12-20
Фичи: — (сессия без фичи, states не меняются)
Роль по фиче: — (сессия без фичи, states не меняются)

## ⚠️ Прочитай перед началом

S11016 закрыла `feat-104` и оставила в беклоге четыре P3-записи, которые можно
закрыть одним коротким батчем без изменения runtime-семантики, прав и лимитов:

- **BL-109:** `composition/answer_contract.py::render_answer_lines` печатает
  элемент `assumptions` через `str(note)`, поэтому CLI показывает
  `Допущение: {'source': ..., 'text': ...}` вместо текста допущения. JSON-контракт
  `final_answer["assumptions"]` менять не нужно; нужен человекочитаемый рендер
  dict-элемента (с сохранением совместимости со строками) и тест CLI/JSON.
- **BL-110:** Minor-долг ревью S11012 — дубль `plan`/`query_plan` в payload
  `execute_query(mode=probe)` (риск обрезки по `MAX_OBSERVATION_PAYLOAD_CHARS`),
  нет тест-пинов wide-rows/`truncated`, LEFT JOIN и составных ON для `_join_hint`;
  `safe_text._GLUED_TEXT_RE` не разделяет английские склеенные токены вида
  `45Total`/`117Orders` (нужно сохранить `B2B`/`KPI2024`).
- **BL-112:** остаточные следы V5 после S11013 — docstring `AgentState` в
  `domain/entities.py`, мёртвые CSS-блоки `.chips`/`.rel-graph`/`.tbl-*` в
  `apps/frontend.py`, дубль формулы `max(m1_failures, sql_failures)` между
  `composition/run_events.py` и `application/services/react_solve_nodes.py`
  (вынести общий хелпер/константу в `m1_policy.py` с тестами). Удаление
  deprecated-полей `StepEvent.tables`/`join_edges` из OpenAPI/`STEP_KEYS` —
  breaking-изменение контракта: только при явном решении владельца; без него
  поля остаются deprecated, решение фиксируется в отчёте/беклоге.
- **BL-114:** R2-гигиена тестов S11016 — добавить кейс `c.* IS NOT NULL` в тест
  утечек сообщений `_check_on_filter` и имена таблиц фикстуры (`orders`,
  `customers`) в `forbidden` теста промпта/описаний.

Скоуп:
1. Закрыть BL-109, BL-110, BL-112 (в согласованном объёме) и BL-114 минимальными
   правками с регрессионными тестами; сохранить JSON-контракты, права, ACL,
   лимиты, валидатор и поведение eval-контура.
2. Синхронизировать `solution/backlog/` (статусы/реестр/архив), `progress.md`,
   `docs/quality-document.md`, при необходимости `DECISIONS.md`; прогнать
   `make check`, ревью `code-reviewer`, закрыть сессию.

Сознательно НЕ делается:
- BL-111 (`hw-*`/`AGENTS.md`) и BL-113 (`mandatory_predicates` × LEFT anti-join) —
  отдельные сессии S11018/S11019;
- изменение runtime-семантики ReAct/FSM, инструментов, капов, ACL, eval-датасетов
  и порогов; удаление deprecated-полей SSE без решения владельца;
- переписывание исторических `hw-*`, `.docs/` (READ ONLY, D-011), V5-кода.

### Правила для исполнителя

1. Работать на ветке `harness/backlog-minors` (от `feat-104-quality` с S11016;
   после merge S11016 — от `milestone/target-arch`); `milestone/v5`/`milestone/mvp`
   не изменять; runtime-путь — целевой ReAct.
2. BL-109 не меняет JSON-контракт `assumptions`; BL-110 сохраняет полезный payload
   probe и лимит наблюдения, не ослабляет `safe_text`-защиту; BL-112 не трогает
   breaking-поля OpenAPI без явного решения владельца.
3. BL-114 — только тесты; dataset-литералы и имена запрещённых таблиц не
   добавлять в runtime-код/промпт (R3 D-076).
4. Секреты/DSN не печатать; тесты без реального LLM; `make check` зелёный до
   ревью; доки/беклог/отчёт — в тех же коммитах/сессии, что и код.

## Предусловия

- [x] S11016 закрыта: `test -f solution/sessions/archive/S11016_session.md` → exit 0
- [x] Рабочая ветка батча: `git branch --show-current` → `harness/backlog-minors` (база содержит S11016/`feat-104-quality`)
- [x] BL-109, BL-110, BL-112, BL-114 открыты в `solution/backlog/README.md` и файлах; критерии закрытия прочитаны
- [x] `make check` зелёный (baseline репозитория; EXIT=0, guard/rituals self-test)
- [x] Сессия СТАРТУЕТ: статус в шапке переведён в «◐ в работе» и ARCH-GATE резолвлен ДО кода (canon-check architect ✅ либо обоснованный N/A); при затрагивании границ/контрактов — canon-check

## Задачи

### Task 1: BL-109 — человекочитаемый рендер assumptions в CLI

В `composition/answer_contract.py::render_answer_lines` (и при необходимости в
общем хелпере) печатать для dict-элемента `{"source", "text"}` его `text`, сохраняя
поддержку обычных строк; проверить frontend/SSE-рендер assumptions на отсутствие
dict-repr; JSON-контракт `final_answer["assumptions"]` не менять. Добавить/обновить
unit-тесты CLI/контракта (dict и str, отсутствие `{'source'` в stdout, JSON без
изменений), проверить `mini_eval`-парсер строк «Допущение:» не затронут.

**✅ Самопроверка:**

```bash
uv run pytest -q src/tests/unit/test_interpret.py src/tests/unit/test_mini_eval.py src/tests/unit/test_agent_api_unit.py   # passed
uv run pytest -q -k "answer_contract or assumption or render_answer" src/tests   # passed
```

### Task 2: BL-110 — probe payload, тесты _join_hint и safe_text

Разобрать `application/services/react_tool_handlers.py` (`execute_query(mode=probe)`
и `validate_sql` payload): убрать или ограничить дубль `plan`/`query_plan`, сохранив
нужную модели информацию и не ослабив `MAX_OBSERVATION_PAYLOAD_CHARS`; добавить
wide-rows тест на `ToolObservation.truncated`. Добавить тест-пины `_join_hint` для
LEFT JOIN и составных/нескольких пар ON (`domain/sql_validation.py`). Расширить
`safe_text._GLUED_TEXT_RE` для английских склеенных токенов (`45Total → 45 Total`),
сохранив `B2B`/`KPI2024`; добавить тест в `test_safe_text.py`.

**✅ Самопроверка:**

```bash
uv run pytest -q src/tests/unit/test_react_tools.py src/tests/unit/test_validate_sql.py src/tests/unit/test_safe_text.py   # passed
```

### Task 3: BL-112 — docstring, мёртвый CSS, общий хелпер attempt и решение по SSE

Актуализировать docstring `domain/entities.py::AgentState` (убрать/пометить
историческими V5-поля и узлы, оставить целевой `solve: SolveState` и актуальные
поля). Удалить неиспользуемые CSS-блоки `.chips`/`.rel-graph`/`.tbl-*` из
`apps/frontend.py`, проверив, что селекторы не используются в разметке/JS. Вынести
общую формулу `max(m1_failures, sql_failures)` в `application/services/m1_policy.py`
(именованный хелпер) и использовать её в `composition/run_events.py` и
`application/services/react_solve_nodes.py`, добавить/обновить тесты. По
`StepEvent.tables`/`join_edges`: при явном решении владельца удалить синхронно из
OpenAPI/`STEP_KEYS`/доков; без решения оставить deprecated и зафиксировать это в
отчёте/беклоге (breaking-контракт не менять молча).

**✅ Самопроверка:**

```bash
uv run pytest -q src/tests/unit/test_domain_entities.py src/tests/unit/test_agent_api_unit.py src/tests/unit/test_react_solve_e2e.py   # passed
grep -R "\.chips\|\.rel-graph\|\.tbl-" -n src/apps/frontend.py   # только используемые селекторы или пусто
```

### Task 4: BL-114 — R2-тесты и закрытие сессии

Добавить в `src/tests/unit/test_validate_sql.py::test_on_filter_issues_do_not_leak_schema_or_infra`
кейс с `c.* IS NOT NULL` в ON (ветка `has_star`, сообщение без утечек), а в
`src/tests/unit/test_react_solve_e2e.py` — имена таблиц фикстуры (`orders`,
`customers`) в `forbidden` проверки промпта/описаний. Закрыть BL-109/110/112/114
в `solution/backlog/` (статус/реестр; архивирование — `make archive` при
закрытии сессии), обновить `progress.md`, `docs/quality-document.md`, при
необходимости `DECISIONS.md`; прогнать `make check`, `code-reviewer`, заполнить
гейты/отчёт, выполнить `make close-session S=S11017`.

**✅ Самопроверка:**

```bash
make check   # EXIT=0; guard/rituals self-test зелёные
grep -n "BL-109\|BL-110\|BL-112\|BL-114" solution/backlog/README.md   # строки закрыты/архивированы по правилам
git diff --check   # чисто
```

## Критерии приёмки

- [x] BL-109: CLI печатает текст допущения без dict-repr; JSON-контракт не изменён; тесты CLI/JSON зелёные.
- [x] BL-110: probe payload без лишнего дубля/в пределах лимита, wide-rows тест, тесты `_join_hint` LEFT JOIN/составных ON и `safe_text` для английских склеенных токенов добавлены; `B2B`/`KPI2024` сохранены.
- [x] BL-112: docstring `AgentState` актуален, мёртвый CSS удалён, формула attempt вынесена в `m1_policy.py` с тестами; по SSE-полям зафиксировано явное решение (оставлены deprecated, вынесены в BL-115 до решения владельца).
- [x] BL-114: R2-тесты покрывают ветку `has_star` и имена таблиц фикстуры; все четыре BL закрыты и архивированы по правилам беклога.
- [x] `make check` зелёный; `code-reviewer` пройден (REVIEW-GATE), отчёт заполнен; `make close-session S=S11017` выполнен/готов; merge — по команде владельца.

## Ловушки

1. **BL-109/контракт:** не заменять dict-элементы в `final_answer` на строки — это сломает API/тесты; рендерить `text` только в человекочитаемом слое, plain str оставить совместимым.
2. **BL-110/probe payload:** не удалять поля, на которые опираются существующие тесты/промпт без проверки; лимит наблюдения не увеличивать; `safe_text` regex не должен ломать `events2024`/`B2B`/`KPI2024`.
3. **BL-112/SSE:** `tables`/`join_edges` — deprecated-поля OpenAPI; удаление breaking для клиентов, без явного решения владельца не трогать; CSS удалять только после grep по разметке/JS.
4. **BL-114/R3:** имена таблиц фикстуры допустимы только в тестах/фикстурах, не в runtime-промпте/коде; не добавлять dataset-литералы в дифф.
5. **Гейты:** сессия без фичи — `clean-state` не требует allowlist; ARCH-GATE до кода, REVIEW-GATE до закрытия; BL-файлы архивируются `make archive` в close-session, ссылки реестра — на `archive/`.

## Гейты субагентов (заполняется по факту, до закрытия сессии)

- ARCH-GATE: N/A — границы модулей, зависимости, схема/ER и внешние контракты (OpenAPI/JSON `final_answer`) не затрагиваются: BL-109 меняет только человекочитаемый рендер в `composition/answer_contract.py`; BL-110 — payload наблюдения тула, тесты `_join_hint` и `safe_text` в application/domain; BL-112 — docstring/CSS и вынос формулы `max(m1_failures, sql_failures)` в существующий `application/services/m1_policy.py` (composition → application разрешено), deprecated SSE-поля остаются без breaking-изменения до решения владельца.
- REVIEW-GATE: ✅ code-reviewer: первый проход `c6177e7..eea8143` — Critical 0 / Important 1 (docstring `AgentState`: `rewritten_question` — живое поле целевого clarify/act) / Minor 1 (`note_text` для dict без `text`); исправлено `cdee413` (docstring, тест-пины `rewritten_question`/act, пустой `text`); re-review `eea8143..cdee413` — Critical 0 / Important 0 / Minor 0, Ready to merge: Yes; общий диапазон `c6177e7..cdee413`.

## Отчёт по сессии (заполняется по факту)

- Сделано:
  - Task 1: BL-109 — общий хелпер `composition/answer_contract.note_text` печатает `text` dict-элемента `{"source","text"}` и сохраняет строки; используется в CLI (`render_answer_lines`) и `frontend_view._texts`; JSON-контракт `final_answer["assumptions"]` не изменён. Тесты: `test_cli_renders_dict_assumption_text_and_json_contract_unchanged`, `test_answer_blocks_render_dict_assumptions_as_text`; `test_mini_eval`/`test_interpret`/`test_agent_api_unit` зелёные.
  - Task 2: BL-110 — из payload `validate_sql` и `execute_query` (probe/final) убран дублирующий сырой `plan` (единственный источник — компактный `query_plan`); wide-rows тест `test_probe_wide_rows_marks_observation_truncated_within_limit` пинует `ToolObservation.truncated` и предел `MAX_OBSERVATION_PAYLOAD_CHARS`; тест-пины `_join_hint` для LEFT JOIN и составных/нескольких ON-пар; `safe_text._GLUED_TEXT_RE` делит `45Total`/`117Orders`, сохраняя `B2B`/`KPI2024`/`events2024`; тесты `test_react_tools`/`test_react_planning` переведены на `query_plan`.
  - Task 3: BL-112 — docstring `AgentState` актуализирован (целевой `solve: SolveState`, `rewritten_question` — активное поле clarify/act, `clarify_question`/`retry_count` уточнены, V5-поля помечены историческими); удалён мёртвый CSS `.chips`/`.tbl*`/`.rel-graph` из `apps/frontend.py`; формула `max(m1_failures, sql_failures)` вынесена в `m1_policy.failed_attempts` и используется в `react_solve_nodes`/`run_events` + параметризованный тест; deprecated `StepEvent.tables`/`join_edges` оставлены (breaking) → BL-115.
  - Task 4: BL-114 — кейс `c.* IS NOT NULL` в `test_on_filter_issues_do_not_leak_schema_or_infra` (ветка `has_star`), `orders`/`customers` в `forbidden` теста промпта/описаний; беклог синхронизирован (BL-109/110/112/114 закрыты, BL-115 создан), обновлены `progress.md`, `DECISIONS.md` (D-079), `docs/quality-document.md`, отчёт/гейты; `make check` — 1553 passed / 16 skipped / 1 warning, `lint-imports` 10/10, guard 89, rituals 38/38; ревью 1 Important + 1 Minor закрыты `cdee413`, re-review Ready to merge: Yes; `make close-session S=S11017` выполнен.
- Отклонения от плана:
  - `plan` убран не только из probe, но и из `validate_sql` и final `execute_query` — единый источник плана `query_plan` во всём payload (BL-110); поля `fanout_guard`/`fanout_one_side` остаются в типизированном `QueryPlan`/артефакте и не нужны model-visible payload (принято ревью).
  - По ревью уточнён docstring `AgentState` (`rewritten_question` — живое поле целевого clarify/act) и `note_text` для dict без строкового `text` возвращает пустую строку (CLI пропускает); добавлены регрессионные тест-пины (`test_act_uses_rewritten_question_for_tool_context`, уточнён тест clarify-узла).
- Перенесено в другие сессии:
  - BL-115 (`solution/backlog/BL-115-step-event-deprecated-fields.md`) — удаление deprecated `StepEvent.tables`/`join_edges` из OpenAPI/`STEP_KEYS`/observability — breaking-контракт, только по явному решению владельца.
  - Merge `harness/backlog-minors` → `feat-104-quality`/`milestone/target-arch` и S11018/S11019 — по команде владельца.
