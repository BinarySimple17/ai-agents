# State Diagram — агент Text-to-SQL (FSM)

- **Статус:** каноническая схема v1.11 (2026-12-14 — S99039/S99040/D-049–D-051/D-053: потолок раундов уточнения — 2, второй повод ребра `clarify → clarification` (гвард на входе interrupt-ветки до вопроса); глобальный кап LLM-вызовов 8→10, остаток капа ограничивает все пять LLM-узлов (`generate_sql`/`interpret_result` — до 3/2 на успешном пути, `clarify`/`plan_joins`/`diagnose_error` — в M1-ретраях) — факт ≤ кап; ответ на уточнение входит в `rewritten_question` планера; закрывает остаток D-050/BL-093). v1.10 (2026-12-05 — S62/BL-086: исчерпание fuse генератора в цикле validate→diagnose→retry даёт degrade с cause `generator` («переформулируйте», не «техническая неполадка»; раньше маркировалось `technical`); аннотация ребра `diagnose_error → degrade`). v1.9 (2026-11-28 — S34: ребро `diagnose_error → [гейт retry_plan_joins] plan_joins` — перепланирование после ошибки: генератор исчерпал fuse, а отсутствующий объект семантики есть в мире пользователя, но вне таблиц плана — план не может дать нужное; флаг ставит только КОД (правило v1, детерминированный контур `semantics` — LLM-вердикт не перепланирует, ADR-002 v1.8); fuse перепланирований — ≤ 3 исполнений планёра по `visited_nodes`, исчерпание — degrade `plan_exhausted` («переформулируйте», не «техническая неполадка»); повтор провалившегося rel_id-набора → `plan_joins_repeat` → degrade). v1.8 — 2026-11-22 — ruling R3 ARCH-GATE S14/BL-016: ребро `generate_sql → generate_sql` (гейт retry_generate_sql) — generation-fail на FSM-ретрай-визите (битый выход модели) при незатраченном fuse → визит 3 — эскалация strong с бюджет-проверкой в сервисе; детур через diagnose_error отвергнут — битый выход генератора самодиагностируем; определение «попытки узла» — ruling R6, раздел «Ретраи»; подключение execute_sql + probe COUNT (код визита, не узел) и diagnose_error — feat-014). v1.7 — ruling R2 ARCH-GATE S10: два ребра отказа генерирующей цепочки — `plan_joins → degrade` («нет активного пути» + заявка владельцу — behavior feat-009, hw-01 §3.1; в v1.6 не рисовалось, диаграмма против канона) и `generate_sql → degrade` (исчерпание M1/бюджет/дефект скелета — носитель отказа генератора — degrade, state-agent: «лимит попыток / бюджет / дедлайн»; терминал `fail` исходит только из plan_joins); подключение plan_joins/build_skeleton/generate_sql — feat-010. **Механика M1 на петлях** (ревью S10 I7): попытки 1–2/3 исполняются ВНУТРИ узлов-сервисов (plan_joins/generate_sql — ruling R7 S10, счётчик не расходует FSM-рёбра); FSM-петли `retry_*` — каркас ретраев ВАЛИДАТОРА и ИСПОЛНЕНИЯ (validate_sql → diagnose_error → generate_sql — S11, execute_sql — S14): реальный узел plan_joins флаг `plan_joins_invalid` не пишет. v1.6 — FIX-009/ruling R1 ARCH-GATE S08: ребро `plan_joins → clarify` (равные кандидаты пути — hw-01 §4.2; в v1.5 ребро не рисовалось, канон-текст против диаграммы); clarify-механика interrupt: само-ребро `clarify → clarify` (вопрос сформулирован → пауза), `clarify → clarification` — отказ при несформулированном вопросе, TTL-истёк — clarification исходом от раннера. v1.5 — FIX-008: входящие рёбра overflow/short_circuit, цикл merge_results → generate_step_sql; v1.4 — 2026-11-18: ретрай шага декомпозиции — явное ребро `diagnose_error → generate_step_sql` (ретраится упавший шаг, не весь план); T2: approximate/matview — через `compact_result → interpret_result` с флагом `approximate`, async/отказ — терминал. v1.3 — состав 15 узлов = hw-01 §2.1, M1, recursion_limit, T2 → degraded_out; v1.2 — валидация JoinPlan; v1.1 — ревизия 02)
- **Требования prd.md:** FR-1…FR-14; переходы контролирует код — модель не может перепрыгнуть валидацию или уйти из цикла (ADR-002)
- **Связанные:** ADR-002 (recursion_limit — второй предохранитель), ADR-004 (ветка декомпозиции, T2-исходы), ADR-005 (degrade vs diagnose), ADR-006 (JoinPlan по `edge_id`), ADR-007 (политика ретраев M1), ADR-009 (кэш); c4-l3-agent.md (компоненты узлов), sequence-query.md (интерактивный путь целиком)

```mermaid
stateDiagram-v2
    [*] --> resolve_access: вопрос + identity из проверенного токена
    resolve_access --> clarify: права + graph_version в state (scope)
    resolve_access --> rejected: identity не проверена — fail-closed

    clarify --> clarify: неоднозначный вердикт (qwen/cheap) → РОВНО ОДИН уточняющий вопрос → interrupt() (сессия в checkpointer, TTL 10 мин); ответ пользователя резюмирует тот же прогон; не более двух раундов на прогон (D-049)
    clarify --> clarification: вопрос сформулировать не удалось (сбой классификации) ИЛИ исчерпан потолок раундов (2, D-049) — честный отказ (S00-8)
    clarification --> [*]: валидный результат (TTL сессии истёк — тот же исход синтезирует раннер, ruling R3 S08)
    clarify --> plan_joins: допущения зафиксированы (вердикт классификатора + ответ пользователя)

    plan_joins --> clarify: равные кандидаты пути → уточняющий вопрос (ребро FIX-009; активирует S10)
    plan_joins --> build_skeleton: k взвешенных путей (intent/temporal/длина; сущности — EntityResolver/required_tables) + ранжирование топ-5 → JoinPlan (edge_id рёбер)
    plan_joins --> plan_query: T1 (≥ 4 таблиц или ≥ 3 хопов)
    plan_joins --> degrade: нет активного пути → отказ + заявка agent_edge_proposals (S10, R2; отказ формулирует S15)
    plan_joins --> plan_joins: план невалиден, попытка 2 — та же модель + текст ошибки (M1)
    plan_joins --> plan_joins: попытка 3 — уровень вверх, если остаток бюджета с резервом 0,6 ₽ позволяет
    plan_joins --> fail: попытки исчерпаны

    build_skeleton --> generate_sql: JOIN-скелет от кода (ключи, тип, mandatory_predicates) + skeleton_hash
    build_skeleton --> plan_query: T1 — декомпозиция
    build_skeleton --> degrade: скелет не собран (дефект каркаса) — генерация невозможна (S10, R2)
    plan_query --> generate_step_sql: QueryPlan валиден (инварианты — код)
    plan_query --> generate_sql: план невалиден после retry по M1 → откат к одиночному SQL

    generate_sql --> validate_sql: наполнение скелета (тул 5 полей: SELECT/WHERE/GROUP BY/HAVING/ORDER BY — SQL собирает код, R1 + S99041)
    generate_sql --> generate_sql: generation-fail на FSM-ретрай-визите (BL-016, R3 S14) при незатраченном fuse — через гейт retry_generate_sql → попытка 3 — эскалация strong с бюджет-проверкой; первый визит — внутренние M1, исчерпание fuse — degrade
    generate_sql --> degrade: исчерпание M1 / бюджет — носитель отказа генератора (S10, R2)
    generate_step_sql --> validate_sql: наполнение шага скелетом

    validate_sql --> diagnose_error: галлюцинация (таблицы/связи нет) — retry
    validate_sql --> degrade: вне прав пользователя — без retry
    validate_sql --> check_cost: ok (скелет не изменён, mandatory_predicates на месте)

    check_cost --> execute_sql: cost в норме
    check_cost --> degraded_out: T2 тяжёлый одиночный план → async / отказ с рекомендацией (терминал)
    check_cost --> compact_result: T2 → approximate / matview - расчёт с флагом approximate идёт в объяснение
    check_cost --> budget_stop: накопленная стоимость превысила кап 2 ₽

    execute_sql --> diagnose_error: SQL-ошибка
    execute_sql --> probe: 0 строк
    execute_sql --> short_circuit: шаг вернул пустой key-set — «данных нет» (hw-01 §3.5.4)
    execute_sql --> overflow: key-set шага > капа 50 000 — остановка + уточняющий вопрос
    execute_sql --> merge_results: шаг декомпозиции готов, есть ещё шаги → следующий generate_step_sql
    execute_sql --> merge_results: все шаги готовы
    execute_sql --> compact_result: одиночный запрос, успех

    probe --> compact_result: реально пусто — валидный пустой ответ
    probe --> diagnose_error: подозрение на потерянный джойн

    merge_results --> generate_step_sql: есть ещё шаги → следующий шаг цикла (hw-01 §3.5.4, FIX-008)
    merge_results --> compact_result: слияние шагов кодом — все шаги готовы
    compact_result --> interpret_result: row_count + ≤ 20 строк + агрегаты
    diagnose_error --> generate_sql: попытка 2 — та же модель + текст ошибки
    diagnose_error --> generate_sql: попытка 3 — эскалация (после проверки бюджета)
    diagnose_error --> generate_step_sql: ошибка на шаге декомпозиции — ретраится шаг, не весь план (ADR-004)
    diagnose_error --> plan_joins: перепланирование (S34, ADR-002 v1.8) — генератор исчерпал fuse, а объект семантики есть в мире пользователя, но вне таблиц плана — через гейт retry_plan_joins; fuse ≤ 3 исполнений планёра (visited_nodes)
    diagnose_error --> degrade: лимит попыток / бюджет / дедлайн 90 s; fuse перепланирований исчерпан — причина plan_exhausted (S34); fuse генератора исчерпан в цикле validate→diagnose→retry — причина generator (S62): «переформулируйте», не «техническая неполадка»

    interpret_result --> done: ответ: текст + SQL + meaning рёбер + допущения + флаги + стоимость
    degrade --> done: деградация: отказ/доступный вариант (схема скрыта)
    short_circuit --> done: «данных нет» (зависимые шаги не выполнялись)
    budget_stop --> [*]: остановка — частичный ответ (incomplete-флаг) или отказ
    overflow --> [*]: кап кардинальности 50 000 превышен → async / уточняющий вопрос / approximate
    fail --> [*]: отказ + уточняющий вопрос
    rejected --> [*]: отказ без вызова LLM
    degraded_out --> [*]: async / отказ с рекомендацией — неполное не выдаётся за полное

    done --> [*]
```

## Чтение схемы

> **S11006:** исполняемый runtime-маршрут — целевой граф FSM + ReAct
> (`orchestration/react_graph.py`: `resolve_access → clarify? → solve(reason ⇄ act) →
> interpret` + терминалы `TerminalOutcome`, ADR-014). Изображённый ниже V5-граф
> (15 узлов) — замороженная линия, в runtime не собирается; полная перерисовка
> диаграммы — S11013. Полный разбор маршрута — `docs/ARCHITECTURE.md` (факт S11006).
>
> **S11009:** целевая ветка `clarify` реализована: `ask_clarification` →
> `SolveStatus.CLARIFY` → ребро `solve → clarify` → `InterruptGate` (тот же
> checkpointer/TTL, событие `clarify.interrupt` пишет раннер) → пауза
> `FSMResult.paused`/`clarify_question`; resume тем же `thread_id`/владельцем
> добавляет `Assumption(user_answer)` (ответ санитизируется/ограничивается),
> `clarify_rounds+1`, возвращает в тот же `solve` с сохранением истории/артефакта/
> счётчиков/бюджета. Терминалы: `clarify_rounds_exhausted` (2 раунда),
> `clarify_empty_answer`, `clarify_session_expired` (TTL/неизвестный thread),
> `fail`/`resume_without_interrupt` (повторный resume без паузы). Ниже — V5-схема
> для исторического контекста (D-069; полная диаграмма — S11013).
>
> **S11010:** `finish`-гейт сверяет типизированный `SolveFinal` с артефактом
> (`QueryPlan`/`JoinPlan` + SQL + исполнение + `ResultCompact` без `sample`);
> `interpret` строит детерминированный бизнес-ответ из компакта и
> санитизированного summary/допущений, маркирует `truncated`/`incomplete`;
> уточнение сбрасывает `artifact.execution` (нужен свежий `execute_query`);
> `degrade` исчерпания M1/ремонта несёт `incomplete=True`; SSE-кадр `step`
> получает проекцию `solve.step` по белому списку (openapi 1.4.0).

- **Входящие рёбра терминалов `overflow`/`short_circuit` и шаговый цикл — FIX-008 (v1.5):**
  оба терминала живут в шаговом цикле декомпозиции (`execute_sql` шагового контура,
  hw-01 §3.5.4): пустой key-set → `short_circuit` («данных нет», зависимые шаги не
  выполняются); key-set > капа 50 000 → `overflow` (молча обрезать нельзя). Цикл шагов:
  `execute_sql → merge_results` — шаг готов; `merge_results → generate_step_sql` — есть
  ещё шаги (флаг steps_pending), `merge_results → compact_result` — все шаги готовы.
  В каркасе S04 (feat-004) рёбра заложены, флаги шагового контура активирует S14/S17.
- **Состав узлов — 15, идентичен hw-01 §2.1:** `resolve_access`, `clarify`,
  `plan_joins`, `build_skeleton`, `plan_query`, `generate_sql`,
  `generate_step_sql` (переименован из `generate_step`), `validate_sql`,
  `check_cost`, `execute_sql`, `merge_results`, `compact_result`,
  `diagnose_error`, `interpret_result`, `degrade`. Код-probe `COUNT` — ребро
  после `execute_sql` при 0 строк (не отдельный узел); `validate_step` /
  `execute_step` в декомпозиции — те же `validate_sql`/`execute_sql` над шагом.
- **Терминальные исходы (все — валидные `done`-состояния, не ошибки протокола):**
  `clarification` (уточняющий вопрос через `interrupt()`), `done` после
  `interpret_result` (полный ответ), `degrade` (отказ/вариант по правам),
  `short_circuit` («данных нет»), `overflow` (кап кардинальности), `fail` и
  `degraded_out` (уточняющий вопрос / T2-исход), `rejected` (identity),
  `budget_stop` (кап 2 ₽).
- **Clarify — `interrupt()` + checkpointer (TTL 10 мин, v1.6):** неоднозначный
  вердикт классификатора (qwen/cheap) или равные кандидаты планера → РОВНО ОДИН
  уточняющий вопрос фиксируется в state (`clarify_question`) → само-ребро
  `clarify → clarify` → ре-вход узла вызывает `interrupt()` — пауза; сессия живёт
  в checkpointer (Valkey, TTL 10 мин), ответ пользователя резюмирует ТОТ ЖЕ прогон
  (тот же thread; капы персистятся, дедлайн обработки перевзводится — ruling R6
  S08) и становится допущением `user_answer`; он же входит в `rewritten_question`
  планера (`{вопрос}; уточнение: {ответ}`, накопление по раундам — D-051), при этом
  `generate_sql`/`interpret_result` отвечают на исходный вопрос. TTL истёк — прогон
  завершается `clarification`-исходом (синтез раннера, ruling R3 S08), не исключением.
  Ребро `plan_joins → clarify` — равные кандидаты пути (FIX-009; активирует S10).
  Узел не смог сформулировать вопрос (LLM/retrieval сбой) — `clarification`-терминал
  честным отказом (флаг без вопроса, S00-8). Потолок раундов (D-049): после двух
  отвеченных раундов гвард узла не задаёт третий вопрос — флаг без вопроса ведёт в
  тот же терминал (`error.class=clarify_rounds_exhausted`).
- **Контракт `budget_stop` — неполное не выдаётся за полное.** Гвард капов
  проверяется на входе в LLM-узел (ребро `llm_guard`); пять LLM-узлов
  дополнительно ограничивают вызовы визита остатком капа (D-050/D-053). В диаграмме
  показана плановая точка (`check_cost`). При срабатывании: без `interpret_result`
  над неполными агрегатами — флагман «уверенно объяснил бы» неполные цифры как
  полные (тот же класс, что R-Q2). Частичный результат — только с явным
  `incomplete = true` в payload и в ответе (трейс: `query_trace.incomplete`).
- **Кэш** (ADR-009) на схеме не рисуется как состояние: lookup — **после `clarify`,
  до `plan_joins`** (допущения для сверки п. 6 к этому моменту уже зафиксированы).
  Ключ — `rights_hash + graph_version + assumptions`; кэшируется SQL, не результат;
  на хите SQL всё равно проходит `validate_sql` + ACL + `EXPLAIN` — кэш не обходит
  гейт (S7). Hit при совпадении допущений → короткий путь: одиночный SQL →
  `validate_sql`; декомпозированный → цикл шагов минуя `plan_query`/
  `generate_step_sql`. Miss → полный цикл; `put` — оркестратор по факту
  успешного прогона.
- **Два уровня предохранителей (оба — код, ADR-002):** счётчики попыток **на узел**
  (≤ 3, политика M1) и **`recursion_limit` на весь граф** — страховка от комбинаций
  ветвлений, которые наузловые лимиты не покрывают. Плюс глобальные капы на прогон:
  ≤ 10 LLM-вызовов (D-050), ≤ 90 s, ≤ 2 ₽. Все пять LLM-узлов с внутренним M1-циклом
  ограничивают вызовы остатком капа (`m1_policy.attempts_within_cap`, D-053): у `generate_sql` и
  `interpret_result` несколько вызовов уже на успешном пути (до 3 и до 2), у
  `clarify`/`plan_joins`/`diagnose_error` — только в M1-ретраях (до 3) — факт
  прогона не превышает кап; срез попытки виден в тексте исчерпания («N из 3 —
  остаток глобального капа»). Модель не переопределяет лимиты.
- **Ретраи — политика M1 (D-016, ADR-007 §4.1):** попытка 1 — базовая модель узла;
  попытка 2 — **та же модель + текст ошибки**; попытка 3 — **уровень вверх**,
  только если остатка бюджета хватает (проверка с резервом 0,6 ₽ под
  `interpret_result`). `diagnose_error → generate_sql` несёт эти ветки; назад —
  не откат, а разбор ошибки. Эскалацию назначает код (`retry_count`).
  **Определение «попытки узла» (ruling R6 ARCH-GATE S14, BL-016 смежное):**
  попытка M1 = шаг политики ролей (1/2/3); на первом визите шаги крутит
  внутренний цикл сервиса (≤ 3 вызовов LLM), на FSM-ретрай-визитах — ровно одна
  попытка (гейт считает визиты, fuse ≤ 3 визитов); потолок генератора — 5
  LLM-вызовов на прогон, абсолютный рубеж — гвард капов ≤ 10 (llm_guard), а внутри
  многопопыточных узлов — остаток капа (D-050/D-053).
  **Generation-fail на FSM-ретрай-визите (R3/BL-016)** — ретрай оправдан:
  ребро `generate_sql → retry_generate_sql` (гейт) → визит 3 — эскалация strong;
  шлюз/retrieval/бюджет — degrade без ретрая (R2 в своей зоне). Детур через
  diagnose_error отвергнут: битый выход генератора самодиагностируем (текст
  ошибки парсинга уже в retry-контексте сервиса, D-016).
  **Перепланирование (S34, ADR-002 v1.8)** — ребро `diagnose_error → plan_joins`
  (гейт `retry_plan_joins`): генератор исчерпал fuse, а отсутствующий объект
  семантики (парсер по `error["detail"]`/нарушениям валидатора — код, не LLM)
  не существует ни в одной таблице плана, но существует в мире пользователя —
  план не может дать нужное. Объект в таблицах плана — ошибка генератора
  (перепланирование не назначается: попытки исчерпаны, исход прежний);
  объекта нет нигде в мире — галлюцинация, как прежде. Флаг ставит
  только код в детерминированном контуре `semantics`. Fuse перепланирований —
  ≤ 3 исполнений планёра по `visited_nodes` (счётчик `retry_count` цели
  «plan_joins» переплетение циклов генератора обнуляет — маршрут считает
  исполнения, ruling R3 ARCH-GATE S34); исчерпание — degrade `plan_exhausted`.
  Повторный вход планёра получает retry-контекст (провалившийся план + подсказка);
  повтор непосредственно провалившегося rel_id-набора (сравнение с последним планом,
  история опробованных наборов не хранится) → `plan_joins_repeat` → degrade; полный
  ограничитель цикла перепланирования — fuse ≤ 3 исполнений планёра + кап LLM
  (пинг-понг наборов A→B→A ограничивает fuse, не анти-повтор).
- **Ветка `degrade` vs `diagnose_error` — различение причин** (ADR-005): «таблица не
  существует» — галлюцинация, retry оправдан; «существует, но вне прав» — сигнал
  безопасности, retry не оправдан (модель не должна «уговорить» валидатор) — деградация:
  код фиксирует, чего не хватает, LLM формулирует отказ/вариант бизнес-понятиями,
  без подтверждения существования данных (S9).
- **Ветка декомпозиции** (ADR-004 v1.3): T1 (≥ 4 таблиц / ≥ 3 хопов) — **основной
  путь на боевом масштабе**; каждый шаг проходит ту же валидацию, что и весь SQL
  (AST + ACL + граф + скелет + whitelist key-колонок). **Ретраится упавший шаг,
  не весь план** — `diagnose_error → generate_step_sql` с контекстом шага (SQL,
  ошибка, `purpose`, статистика key-set); перегенерация целого плана дороже и шире
  по поверхности ошибки. Промежуточный key-set —
  полный, без `LIMIT`; кап кардинальности **50 000** ключей: превышение → `overflow`
  (async / отказ / флаг `approximate`); `short-circuit` — честные остановки.
  `LIMIT 1000` — только финальный результат, с флагом усечения.
  **T2 (тяжёлый одиночный план) в декомпозицию не ведёт**: approximate / matview —
  через `compact_result → interpret_result` с флагом `approximate` (пользователь
  получает полноценное объяснение); async / отказ с рекомендацией — терминал
  `degraded_out`.
- **Порядок гарантирует код:** SQL не строится без JoinPlan (`plan_joins`) и
  скелета (`build_skeleton` — джойны пишет код), не выполняется без валидации,
  декомпозиция не включается без порога. Переходов «в обход» не существует — это
  свойство графа, не дисциплины промпта.

---

## Трассировка

Ревизии: v1.11 (S99039/S99040/D-049–D-051/D-053: потолок уточнений 2 — терминал clarification, rewritten_question планера; кап LLM-вызовов 10 + ограничение попыток остатком капа во всех пяти узлах) · v1.10 (S62: cause `generator` при исчерпании fuse генератора) · v1.9 (S34: перепланирование diagnose_error → plan_joins) · v1.8 (R3 S14/BL-016: ребро generate_sql → generate_sql — generation-fail на FSM-ретрай-визите → гейт retry_generate_sql → попытка 3 strong; execute_sql + probe COUNT и diagnose_error подключены — feat-014; определение «попытки узла» — R6) · v1.6 (FIX-009/R1 S08: ребро plan_joins → clarify, clarify-механика interrupt — само-ребро, TTL-истёк через раннер) · v1.5 (FIX-008: входящие рёбра overflow/short_circuit, цикл merge_results → generate_step_sql) · v1.4 (ретрай шага, T2: approximate/matview через interpret_result) · Связанные ADR: ADR-002, ADR-004, ADR-005, ADR-006, ADR-007, ADR-009 · Канон: hw-01/README.md §2, §3.1, §6