# S11009 — ask_clarification и resume

Этап: целевая линия, батч 3 — инструменты, ремонт, уточнение (ветка батча `feat-102-react-tools` от `milestone/target-arch`) | Владелец: агент | Зависимости: S11008 | Оценка: 1.5 | Статус: ✅ 2026-12-19
Фичи: feat-102 — Инструменты ReAct: контекст и план, SQL-ремонт и уточнение; их dependencies уже в passing
Роль по фиче: продолжает feat-102 — промежуточная, фича остаётся active

## ⚠️ Прочитай перед началом

После S11008 SQL-контур, ремонт и `check_cost` работают в целевом ReAct-ядре. Ветка `clarify` в `orchestration/react_graph.py` пока `_clarify_passthrough`, а инструмент `ask_clarification` отсутствует (S11006/R7 — осознанная регрессия до этой сессии). V5-механика interrupt/resume и тесты `test_clarify_resume.py`/`_legacy_v5.py` сохранены во внешнем legacy-контуре и не подключены к target.

Скоуп S11009 — уточнение как инструмент ReAct и полноценный interrupt/resume:

1. **`ask_clarification` в каталоге/whitelist (восьмой базовый инструмент):** структурированная схема запроса — один бизнес-вопрос + допущения/сущности (ограниченные по длине/числу), без имён таблиц/колонок и внутренних идентификаторов (использовать/повторить guard `clarify_text_guard`/проверку schema-mentions). Невалидные/пустые аргументы или вопрос с внутренней схемой — ретраибельное наблюдение, а не interrupt. Инструмент не исполняет SQL и не вызывает LLM; он только фиксирует запрос на уточнение код-контрактом.
2. **Переход FSM в `clarify` через interrupt/checkpoint:** `act` при успешном `ask_clarification` ставит кодовое состояние запроса уточнения (типизированное поле/статус solve) и маршрут **solve → clarify** (не `terminal_clarification`); `clarify`-узел вызывает существующий `InterruptGate` (`LangGraphInterruptGate`/порт) с вопросом и той же checkpointer-сессией (`ValkeyCheckpointer`/инъекция `MemorySaver`), прогон ставится на паузу (`FSMResult.paused == True`, `outcome=None`, `clarify_question` заполнен; событие `clarify.interrupt`/раннер — как в V5). Модель не управляет переходом — маршрут только по кодовому состоянию.
3. **Resume в тот же `solve`:** ответ пользователя (тем же `thread_id`) добавляется в состояние как `Assumption(source="user_answer", text=...)` (плюс извлечённые/переданные сущности, если контракт предусматривает), инкрементируется `clarify_rounds`, вопрос/флаг очищаются, и код возвращает прогон в тот же `solve` — с сохранёнными историей наблюдений, артефактом/планом, счётчиками и бюджетом (без перезапуска эпизода, без повторного вызова `ask_clarification`/LLM до resume). `reason` видит ответ в допущениях/вопросе; `solve` продолжает с места остановки (следующий `reason`).
4. **Лимит раундов и терминалы:** не более 2 завершённых раундов уточнения (`MAX_CLARIFY_ROUNDS`/D-049, переиспользовать константу): при попытке третьего вопроса — терминал `clarification` с классом `clarify_rounds_exhausted` и безопасным текстом; пустой/whitespace ответ — fail-closed `clarification` (`clarify_empty_answer`); истёкший TTL сессии/неизвестный thread — `clarification` (`clarify_session_expired`), а повторный/непрерванный resume существующей сессии без паузы — валидный `fail` (`resume_without_interrupt`, контракт раннера V5, R1); чужой thread не резюмируется (механика `session_owner`). Вопрос и ответ не раскрывают внутреннюю схему/DSN.
   - unit (MemorySaver, fake LLM): `ask_clarification` → пауза с вопросом → resume ответом → продолжение того же solve (счётчики/история/бюджет сохранены) → `done`; ответ влияет на следующее действие; 2 раунда → терминал `clarification`; пустой ответ; невалидные аргументы/вопрос со схемой не прерывают; повторный resume — валидный `fail` (`resume_without_interrupt`), неизвестный thread — `clarify_session_expired`.
   - integration с живым Valkey/checkpointer через `container.answer_question`: сессия паузы физически в checkpointer, тот же `thread_id` продолжает тот же прогон; TTL-истёкший resume; чужой thread; run без `thread_id` возвращает возобновляемый id. Перенести/адаптировать V5-сценарии `test_clarify_resume.py` на целевой runtime; legacy-файл не удалять целиком до S11013, если на него ещё есть ссылки.
   - трасса: событие паузы/шага clarify, отсутствие сырых ответов/внутренних имён в событиях; `make check` зелёный.

Сознательно НЕ делается:
- старый `ClarifyService`-классификатор V5 как обязательный pre-solve шаг; `AGENT_MODE`/возврат V5 pipeline;
- финальная доводка `finish`/`interpret`/SSE-панелей (S11010);
- удаление V5-кода/всех legacy-тестов (S11013); изменение прав/checkpointer-контракта без необходимости.

### Правила для исполнителя

1. Работать только на ветке `feat-102-react-tools`; `milestone/v5`/`milestone/mvp` не изменять. Runtime-путь — единый целевой граф; не возвращать `AGENT_MODE`/старые узлы.
2. Переход в `clarify` и обратно — только код по типизированному состоянию; модель лишь вызывает `ask_clarification` с валидными бизнес-аргументами. Вопрос пользователю — бизнес-уровня, без имён таблиц/колонок/DSN/служебных маркеров.
3. `interrupt()` — только в оркестрации/через существующий порт `InterruptGate` (граница движка LangGraph — как в V5); application не импортирует LangGraph. Checkpointer — тот же экземпляр, что передаётся графу; `MemorySaver` в unit, Valkey в integration.
4. Resume не сбрасывает счётчики/бюджет/историю/артефакт и не вызывает LLM повторно до ответа; ответ — недоверенные данные: ограничить длину, добавить как `Assumption`, не менять права/системные инструкции.
5. Секреты/PII/ответы пользователя не логировать в события; сообщения терминалов — безопасные кодовые тексты. `make check` зелёный; docs (state diagram/observability/security при изменениях) синхронно.
6. Не ослаблять существующие тесты V5/core; legacy-покрытие переносить на целевой runtime, а не удалять без замены.

## Предусловия

- [x] S11008 закрыта: `test -f solution/sessions/archive/S11008_session.md` → exit 0; SQL-контур/`check_cost`/ремонт в ветке
- [x] `git branch --show-current` → `feat-102-react-tools`; S11007–S11008 в истории
- [x] `feat-102` в `feature_list.json` в `state=active`; других активных фич нет
- [x] `make check` зелёный (baseline): `./init.sh` EXIT=0 (1861 passed / 16 skipped / 1 warning; `lint-imports` 10/10); Docker-инфра поднята, integration прошла
- [x] Сессия СТАРТУЕТ: статус в шапке переведён в «◐ в работе» и ARCH-GATE резолвлен ДО кода (canon-check architect ✅ либо обоснованный N/A) — старт-гейт (`guard-subagents.sh --phase start`, D-027) проверяет только стартованные (◐) сессии; «[ ] не начата» — план, гейт её скипает

## Задачи

### Task 1: `ask_clarification` в каталоге и типизированный запрос

Добавить `ask_clarification` в каталог/whitelist (обновить схемы/спеки/тесты каталога), валидировать один бизнес-вопрос и допущения/сущности с лимитами; отклонить пустой вопрос/имена схемы/служебные маркеры как ретраибельное наблюдение (без interrupt). Инструмент не исполняет SQL/LLM и возвращает код-сигнал запроса уточнения (типизированное состояние/артефакт). Обновить `solve_action_parser`/`act`-маршрутизацию так, чтобы успешный вызов переводил solve в состояние ожидания уточнения, а не в `terminal_clarification`.

**✅ Самопроверка:**

```bash
uv run pytest -q src/tests/unit/test_tool_catalog.py src/tests/unit/test_react_clarify.py   # passed
```

### Task 2: Clarify-узел, interrupt и resume в тот же solve

Заменить `_clarify_passthrough` на реальный clarify-узел с `InterruptGate`/checkpointer: пауза по вопросу, resume ответом, добавление `Assumption(user_answer)`, инкремент `clarify_rounds`, возврат в тот же `solve` с сохранением истории/артефакта/счётчиков/бюджета без повторного LLM/инструмента до resume. Добавить код-переходы `solve → clarify → solve` в `react_graph.py`/`react_routing.py`; модель не управляет переходами. Проверить `FSMResult.paused`/`clarify_question`/`thread_id`, событие паузы (раннер/`clarify.interrupt`), safe-тексты.

**✅ Самопроверка:**

```bash
uv run pytest -q src/tests/unit/test_react_clarify.py src/tests/unit/test_react_solve_fsm.py   # passed
```

### Task 3: Лимиты, терминалы и интеграция interrupt/resume

Реализовать лимит 2 раундов (`MAX_CLARIFY_ROUNDS`, `clarify_rounds_exhausted`), пустой ответ (`clarify_empty_answer`), TTL/неизвестный thread/чужой thread (`clarify_session_expired`, ownership) как валидные `clarification`-терминалы с безопасными текстами. Добавить unit-тесты с `MemorySaver` и интеграционные тесты с Valkey через целевой `container.answer_question` (перенести/адаптировать V5-сценарии). Проверить, что ответ пользователя видим следующему `reason`, а бюджет/шаги не сбрасываются и не дублируются.

**✅ Самопроверка:**

```bash
uv run pytest -q src/tests/unit/test_react_clarify.py src/tests/integration/test_react_clarify_resume.py   # passed (integration — при инфре)
make check   # EXIT=0
```

## Критерии приёмки

- [x] `ask_clarification` в каталоге/whitelist со структурированной схемой и бизнес-валидацией; невалидный/схемный вопрос → ретраибельное наблюдение без паузы.
- [x] Успешный `ask_clarification` переводит FSM в `clarify` через interrupt/checkpoint; `FSMResult` возвращает паузу с вопросом/`thread_id`; resume тем же thread добавляет ответ-допущение и возвращает в тот же `solve` без потери истории/бюджета и без повторных вызовов.
- [x] Лимит 2 раундов, пустой ответ, TTL и чужой/неизвестный thread дают валидные безопасные исходы (`clarification`/`fail` по R1); ACL/права/секреты не раскрываются.
- [x] Unit + интеграционные (Valkey, с явным skip без инфры) тесты покрывают interrupt/resume/лимиты; V5-покрытие сохранено/перенесено; `make check` зелёный.
- [x] `feat-102` остаётся `active`; продолжение зафиксировано в `progress.md` и отчёте.

## Ловушки

1. **Пауза из `act`:** не вызывать `interrupt()` внутри application-узла напрямую; interrupt — через порт `InterruptGate` в clarify-узле оркестрации; LangGraph не импортируется в application.
2. **Сброс прогона на resume:** не пересоздавать solve/бюджет/историю при resume; checkpointer должен сохранить `solve` (включая счётчики), `clarify_rounds`, `assumptions`; новый LLM-вызов до ответа пользователя — ошибка.
3. **Раунды и повторное исполнение узла:** resume ре-исполняет clarify-узел с начала; не инкрементировать `clarify_rounds`/не задавать вопрос повторно до получения ответа; guard лимита — до нового вопроса, после 2 завершённых раундов — терминал.
4. **Пустой/враждебный ответ:** пустой/whitespace ответ — fail-closed `clarification`; длинный/инъекционный ответ обрезать/экранировать как недоверенные данные и добавить в допущения, не меняя системные инструкции/права/маршрут.
5. **Схемные вопросы:** вопрос пользователю не должен содержать имён таблиц/колонок/внутренних терминов; использовать существующий guard/санитайзер, а не свободный текст модели.
6. **Legacy-тесты:** V5 `test_clarify_resume.py` может продолжать тестировать старый путь через `_legacy_v5`; не удалять его до S11013, но новые проверки обязаны идти через целевой `container.answer_question`, иначе регрессия target останется незамеченной.
7. **События/утечки:** не писать текст вопроса/ответа/историю в события сверх разрешённых полей; событие `clarify.interrupt` — как в V5 (один факт паузы).
8. **Состояние фичи:** не закрывать `feat-102` в S11009; на закрытии — `bash scripts/clean-state-check.sh . feat-102`.

## Гейты субагентов (заполняется по факту, до закрытия сессии)

- ARCH-GATE: [✅ canon-check architect (needs-decision → rulings R1–R12 приняты, новый ADR не нужен): R1 — неизвестный/TTL-истёкший thread → `clarification`/`clarify_session_expired`, существующая сессия без паузы (повторный resume) → `fail`/`resume_without_interrupt` (контракт раннера V5 не менять); R2 — `route_target_solve` маппит `clarify` + ребро в `react_graph` тем же коммитом; R3 — `SolveStatus.CLARIFY` ставит `act`, `route solve→clarify`, новых полей `SolveState` нет; R4 — typed exclude-канал `ToolObservation.clarify_request` (VO `ClarifyRequest`: question+assumptions с лимитами), в state только `AgentState.clarify_question`, allowlist `ValkeyCheckpointer` не трогать; R5 — clarify-узел на resume пишет `assumptions`/`Assumption(user_answer)`/`clarify_rounds+1`/`rewritten_question`/`clarify_question=None`/флаг False/`error=None` и сбрасывает `solve.status=None` (SolveState сохраняется), следующий вход solve START→reason; R6 — `route_target_clarify` только по `FLAG_CLARIFICATION_NEEDED`; R7 — бизнес-невалидный `ask_clarification` retryable=True policy_denied=False; R8 — гвард `find_schema_mentions(world_identifiers(context.permissions))` для вопроса/допущений + общий санитайзер/маркеры (вынести из react_solve_nodes); R9 — clarify-фабрика в `application/services` через `InterruptGate`, `react_graph` — только рёбра, `clarify_node` обязателен, `LangGraphInterruptGate` в `composition`; R10 — единый `clarify_contract` (`MAX_CLARIFY_ROUNDS=2`, классы/тексты) с реэкспортом V5 `clarify_node`, `Assumption.source` не расширять; R11 — лимит/санитизация ответа в target clarify-узле; R12 — новых событий нет, `clarify.interrupt` пишет runner, ответ в события не пишется, добавить `ROUTE_CLARIFY` в `solve.step` и docs; формулировки плана R1 исправлены; Evidence: план `solution/sessions/S11009_session.md` против ADR-014 §4.1–4.5/security/observability, отчёт canon-check 2026-12-19; D-069]
- REVIEW-GATE: [✅ Ready to merge? Yes — Critical 0, Important-1 закрыт fix-волной `2e86daf` (assumptions validation tests/flow), re-review `0978429..2e86daf` Ready to merge? Yes; остаточные 2 Minor → `BL-108`; 335017d..2e86daf]

## Отчёт по сессии (заполняется по факту)

- Сделано:
  - Task 1: добавлен восьмой инструмент `ask_clarification` в каталог/whitelist и схему `ClarifyArgs` (`question` ≤500, ≤5 допущений ≤300); бизнес-валидация через `clarify_text_guard`/`world_identifiers` и общий `safe_text`; невалидный/схемный/внутренний текст — ретраибельное наблюдение (`retryable=True`, `policy_denied=False`), не пауза; успех возвращает `ClarifyRequest` внутренним exclude-каналом `ToolObservation.clarify_request`; `act` пишет `SolveStatus.CLARIFY`, `clarify_question` и `solve.step route=clarify`.
  - Task 2: `react_clarify_node.make_target_clarify_node(InterruptGate)` + `LangGraphInterruptGate` в composition; реальный clarify-узел и ребро `solve → clarify` в `react_graph.py`/`react_routing.py`; пауза через тот же checkpointer/TTL, `clarify.interrupt` пишет раннер; resume добавляет санитизированный/ограниченный `Assumption(user_answer)`, `clarify_rounds+1`, `rewritten_question`, очищает вопрос/флаг/`error`, сбрасывает `solve.status=None`, сохраняя `SolveState`/историю/артефакт/счётчики/бюджет; ответ влияет на следующий `reason`.
  - Task 3: единый `clarify_contract.py` (`MAX_CLARIFY_ROUNDS=2`, классы/тексты; V5 реэкспортирует), терминалы `clarify_rounds_exhausted`, `clarify_empty_answer`, `clarify_session_expired`, `fail`/`resume_without_interrupt`; unit `test_react_clarify.py` — 8 тестов (пауза/resume с сохранением состояния, 2 раунда/терминал, пустой ответ, invalid question/assumption retryable, unknown/owner/repeated resume, sanitize/truncate, route flags-only) + обновления `test_tool_catalog.py`, `test_react_tools.py`, `test_react_solve_fsm.py`, `test_react_solve_e2e.py`, `test_react_budget.py`; integration `test_react_clarify_resume.py` — 5 сцен на живом Valkey (физические ключи `ckptr:{thread}:*`, same-thread resume/повторный resume, TTL, неизвестный thread + сохранность исходной сессии, run без `thread_id`, 2 раунда); V5 legacy-тесты сохранены.
  - Docs/verification: security v2.15, observability v1.22, ARCHITECTURE (факт S11009/компоненты), state-agent (target-заметка), ADR-014 §4.1 (факт реализации), quality-document (строки 38/39), комментарии `entities.py`/docstrings; коммиты `0978429` (реализация/тесты/docs) и `2e86daf` (fix-волна ревью); `make check` EXIT=0 — 1888 passed / 16 skipped / 1 warning, `lint-imports` 10/10; Docker-инфра поднята, live Valkey integration прошла.
  - Review: `code-reviewer` по `335017d..0978429` — Critical 0, Important-1 (непокрытая тестами бизнес-валидация `assumptions` в `ask_clarification`) закрыт fix-коммитом `2e86daf` (3 параметризованных unit-кейса + flow-тест через `container.answer_question`); Minors закрыты (docstring clarify-узла, сброс `solve.status` в терминальных ветках, константа `INVALID_CLARIFICATION_REQUEST_CLASS`, комментарий про сырой лимит схемы, уточнение security про `query_trace.assumptions`, переименование integration-теста неизвестного thread + `session_owner`, контрактные константы в unit); остаточные 2 Minor → `BL-108`; re-review `0978429..2e86daf` — Ready to merge? Yes, новых Critical/Important нет.
- Отклонения от плана:
  - Формулировки п. 3/4 и критерии уточнены по ruling R1: неизвестный/TTL-истёкший thread → `clarification`/`clarify_session_expired`; существующая сессия без паузы (повторный resume) → `fail`/`resume_without_interrupt` (контракт раннера V5 не менялся).
  - По R4/R10 typed-канал и константы вынесены в `domain/solve.py` (`ClarifyRequest`) / `clarify_contract.py`, общий санитайзер — в `safe_text.py` (без дублей маркеров); `ClarifyRequest` не сериализуется в state, поэтому allowlist `ValkeyCheckpointer` не менялся.
  - Осознанные ограничения D-069: поля `entities` в `ask_clarification` нет; сохранение бюджета — через `SolveCounters`/`budget_used` и `restore_budget` (₽-гвард in-memory); метрики clarify — S11010; `clarify.verdict` в target не эмитится.
- Перенесено в другие сессии:
  - S11010 — `finish`/`interpret`/SSE-панели и метрики ADR-014 §4.7, метрики clarify, финальное закрытие `feat-102` (`make verify-feature F=feat-102`); BL-105.
  - S11013 — удаление V5-кода и legacy-тестов (`_legacy_v5.py`, `test_clarify_resume.py` и др.) после переноса/замены покрытия.
  - BL-107 — пересмотр класса `SQLFailureClass.UNKNOWN`/`CONNECTION` в SQL-ремонте (решение отдельно); BL-108 — остаточные Minor S11009 (TTL-тест на `sleep`/приватном `_client`, ассерт `solve.status is None` в раундовом терминале).
