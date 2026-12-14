# ДЗ-05. Логика выполнения агента: FSM на LangGraph

**Коротко.** Один вопрос — один управляемый прогон по графу состояний:

```bash
uv run --env-file .env python -m apps.cli "Сколько заказов у клиентов из РФ?" \
    --fsm --token "$TOKEN_U_LOGIST"
```

→ маршрут `resolve_access → clarify → plan_joins → build_skeleton → generate_sql
→ validate_sql → check_cost → execute_sql → compact_result → interpret_result`,
исход `done`, ответ «У клиентов из РФ оформлено 100 заказов». Ветвления, ретраи и
деградации на других вопросах — в разделах ниже и в [логе прогонов](run-log.md).

Что сдаётся:

- [x] **шаги** — 15 узлов канона hw-01 §2.1, шаг = узел графа; 11 узлов реализованы, 4 — заглушки с заложенными рёбрами ([таблица](#шаги-агента));
- [x] **переходы** — рёбра в [graph.py](../src/text_to_sql_agent/orchestration/graph.py), решения в [routing.py](../src/text_to_sql_agent/orchestration/routing.py); LLM не возвращает имя следующего узла ([раздел](#переходы-маршрут-решает-код));
- [x] **ветвления** — валидатор (галлюцинация → retry, вне прав → отказ без retry), clarify-interrupt, probe COUNT, budget_stop ([раздел](#ветвления));
- [x] **инструмент** — `run_sql` (`RunSqlTool`) под ролью `agent_ro`, LIMIT 1000, timeout 30 s ([раздел](#инструмент-run_sql));
- [x] **память** — три уровня: знания (pgvector + FTS), связи (Neo4j + реестр в PG), сессия (Valkey-checkpointer) ([раздел](#память));
- [x] **схема** — упрощённая ниже + полная каноническая [state-agent.md](../docs/diagrams/state-agent.md).

Формат сдачи — код и схема + пример выполнения:

- код — FSM: [graph.py](../src/text_to_sql_agent/orchestration/graph.py) (узлы/рёбра/гейты),
  [routing.py](../src/text_to_sql_agent/orchestration/routing.py) (все решения рёбер),
  [runner.py](../src/text_to_sql_agent/orchestration/runner.py) (граница движка);
  содержимое узлов — [application/services/](../src/text_to_sql_agent/application/services/);
- схема — [раздел ниже](#схема-логики-упрощённая) и полная [state-agent.md](../docs/diagrams/state-agent.md) v1.8;
- пример выполнения — [run-log.md](run-log.md): 6 живых прогонов, дословные маршруты,
  вердикты узлов, SQL и ответы.

## Схема логики (упрощённая)

Основной путь — сверху вниз; ветвления — от `validate_sql`, `clarify` и рёбер-гейтов.
Полная схема (15 узлов, 9 терминалов, цикл декомпозиции, гейты ретраев) —
[state-agent.md](../docs/diagrams/state-agent.md).

```mermaid
stateDiagram-v2
    [*] --> resolve_access: проверенный токен → user_id + права + graph_version

    resolve_access --> clarify: identity подтверждена
    resolve_access --> rejected: identity не проверена (fail-closed)

    clarify --> clarify: неоднозначный вопрос → interrupt() (сессия в Valkey, TTL 10 мин)
    clarify --> plan_joins: допущения зафиксированы
    clarify --> clarification: вопрос не сформулирован / ответа нет

    plan_joins --> build_skeleton: k путей из графа → JoinPlan (rel_id)
    plan_joins --> clarify: равные кандидаты пути
    plan_joins --> degrade: активного пути нет

    build_skeleton --> generate_sql: JOIN-скелет пишет код (ключи, тип) + skeleton_hash

    generate_sql --> validate_sql: модель наполняет скелет (SELECT/WHERE/GROUP/ORDER)
    generate_sql --> degrade: M1 исчерпан / бюджет

    validate_sql --> check_cost: ok (скелет не изменён)
    validate_sql --> diagnose_error: галлюцинация: таблицы/колонки нет
    validate_sql --> degrade: таблица есть, но вне прав — без retry

    diagnose_error --> generate_sql: попытка 2 (та же модель + текст ошибки)
    diagnose_error --> generate_sql: попытка 3 (+ эскалация уровнем)
    diagnose_error --> degrade: лимит 3 попыток / бюджет / дедлайн

    check_cost --> execute_sql: (заглушка T2 — всегда пропускает)
    execute_sql --> compact_result: успех
    execute_sql --> diagnose_error: SQL-ошибка
    execute_sql --> compact_result: 0 строк + probe COUNT (код, не узел)
    compact_result --> interpret_result: компакт ≤ 20 строк + агрегаты
    interpret_result --> done: текст + SQL + usage_notes рёбер + флаги

    done --> [*]
    degrade --> done: отказ бизнес-понятиями, схема не раскрыта
    rejected --> [*]
    clarification --> [*]
    budget_stop --> [*]
```

## Шаги агента

Шаг = узел; узел не знает про LangGraph (ADR-002 §5) и возвращает частичное
обновление `AgentState`. Порядок обхода пишет обёртка-биндер в `visited_nodes` —
по нему строится строка «маршрут» в трейсе.

| Узел | Что делает | LLM | Кто решает переход после |
|---|---|---|---|
| `resolve_access` | проверяет токен, читает права и `graph_version`, кладёт `allowed_tables` в state | — | `identity_failed` → `rejected`, иначе `clarify` |
| `clarify` | классифицирует вопрос на однозначность; при неоднозначности формулирует РОВНО ОДИН вопрос и встаёт на `interrupt()` | cheap | есть вопрос → само-ребро (пауза), нет → `clarification`, иначе `plan_joins` |
| `plan_joins` | retrieval (dense+FTS по правам) → таблицы-кандидаты → `find_join_paths` в графе → ранжирование путей → `JoinPlan` с `rel_id` | mid | план → `build_skeleton`, равные кандидаты → `clarify`, нет пути → `degrade` |
| `build_skeleton` | **код** собирает JOIN-скелет по плану: ключи, `join_type`, `skeleton_hash` | — | всегда `generate_sql` (T1 → `plan_query`, заглушка) |
| `generate_sql` | модель наполняет скелет (4 поля), SQL собирает код; M1: попытка 2 — та же модель + ошибка, попытка 3 — сильнее | mid/strong | SQL → `validate_sql`, исчерпан fuse → `degrade` |
| `validate_sql` | **код**: sqlglot AST + сверка со скелетом (`skeleton_hash`, джойны ⊆ `rel_id`), права, `LIMIT 1000` принудительно | — | ok → `check_cost`, галлюцинация → `diagnose_error`, вне прав → `degrade` |
| `check_cost` | заглушка порогов T2 (веха V5): пропускает к исполнению | — | `execute_sql` / `budget_stop` (кап по стоимости) |
| `execute_sql` | **инструмент** `run_sql` под `agent_ro`; 0 строк → проба `COUNT(*)` кодом узла | — | успех → `compact_result`, ошибка → `diagnose_error` |
| `compact_result` | **код** сжимает выдачу: `row_count`, ≤ 20 строк, агрегаты (без LLM) | — | `interpret_result` |
| `interpret_result` | формулирует ответ: текст, SQL, `usage_notes` рёбер, допущения, флаги | strong | `done` |
| `diagnose_error` | классифицирует ошибку: `semantics` / `syntax` / `execute`, решает, оправдан ли retry | cheap | `generate_sql` (retry) или `degrade` |
| `degrade` | код фиксирует, чего не хватает; модель mid формулирует отказ + доступный вариант; санитайзер режет имена чужих таблиц | mid | `done` |
| `plan_query` | заглушка декомпозиции T1 (ADR-004): QueryPlan по шагам | — | `generate_step_sql` / `generate_sql` |
| `generate_step_sql` | заглушка шага декомпозиции | — | `validate_sql` |
| `merge_results` | заглушка слияния шагов | — | `compact_result` |

Реализованы 11 узлов (`resolve_access`, `clarify`, `plan_joins`, `build_skeleton`,
`generate_sql`, `validate_sql`, `execute_sql`, `compact_result`, `interpret_result`,
`diagnose_error`, `degrade`); `plan_query`, `generate_step_sql`, `merge_results`,
`check_cost` — заглушки, рёбра под них заложены и активируются флагами.
Заглушки зарегистрированы в [stub_nodes.py](../src/text_to_sql_agent/application/services/stub_nodes.py),
подмены — только в [container.py](../src/text_to_sql_agent/composition/container.py).

## Переходы: маршрут решает код

Ребро — чистая функция от кодовых полей state: `route_flags`, `retry_count`,
`budget_used`, `deadline_at`, `error`. Текст модели лежит в содержательных полях
и физически не может повлиять на выбор ребра — это проверяется юнит-тестом
(инвариант hw-01 §2.1: «модель наполняет узлы, маршрут задаёт state machine»).

Три уровня предохранителей, все — код:

1. **Попытки на узел ≤ 3** (политика M1, D-016). Инкремент `retry_count` делает
   не узел, а гейт-узел ребра (`make_retry_gate` в graph.py): счётчик
   сбрасывается при смене ретрауемого узла, поэтому «три попытки» — про
   конкретный генератор, а не про прогон.
2. **Глобальные капы прогона**: ≤ 8 LLM-вызовов, ≤ 90 s, ≤ 2 ₽. Гвард стоит на
   рёбрах, ведущих в LLM-узел (`make_guarded_route` + `llm_guard`), включая
   рёбра через гейты ретраев — иначе цикл ретрая вошёл бы в генератор мимо
   исчерпанных капов. Сработал кап → `budget_stop` с флагом `incomplete`.
3. **`recursion_limit = 50`** — страховка от комбинаций ветвлений
   (`GraphRecursionError` раннер переводит в валидный исход, не в исключение).

## Ветвления

| Ветка | Условие | Что происходит | Где в коде / лог |
|---|---|---|---|
| **Валидация: галлюцинация** | модель сослалась на несуществующую таблицу/колонку | `diagnose_error` → retry ×2 (попытка 3 — эскалация уровнем); после третьей неудачи — `degrade` | `route_validate_sql`, `route_diagnose_error`; [§3](run-log.md#3-ветвление-валидация--диагноз--ретрай-q3) |
| **Валидация: вне прав** | таблица существует, но не в `allowed_tables` | `degrade` **без retry**: модель не может «уговорить» валидатор | `FLAG_ACL_DENIED`; [§7](run-log.md#7-права-и-граф-и-цикл-уточнений) |
| **Clarify-interrupt** | вопрос неоднозначен или кандидаты пути равны | пауза `interrupt()`, checkpointer в Valkey (TTL 600 s), ответ пользователя резюмирует **тот же** прогон и становится допущением | `make_clarify_node`, `ValkeyCheckpointer`; [§6](run-log.md#6-clarify-пауза-и-резюме) |
| **Probe COUNT** | `execute_sql` вернул 0 строк | код исполняет `COUNT(*)` без фильтров: 0 → «реально пусто» (валидный ответ), > 0 → потерянный джойн → `diagnose_error` | `FLAG_PROBE_LOST_JOIN` (код визита, не узел) |
| **Budget stop** | кап по вызовам/₽/дедлайну достигнут | терминал `budget_stop`, частичный ответ только с `incomplete` | `llm_guard`; [§10](run-log.md#10-предохранители-и-их-видимость) |
| **Нет пути в графе** | `find_join_paths` не дал активного пути под права пользователя | `plan_joins → degrade` без генерации | `FLAG_PLAN_JOINS_NO_PATH` |

## Инструмент: run_sql

[RunSqlTool](../src/text_to_sql_agent/application/services/run_sql_tool.py) — единственный
канал исполнения SQL. В FSM он вызывается узлом `execute_sql`; в tool-контуре CLI
тот же объект вызывается по tool call. Границы одинаковые:

- роль `agent_ro` (read-only), `LIMIT 1000` принудительно, timeout 30 s;
- ACL: под `agent_ro` действует RLS по `app.user_id` — таблица вне прав не
  отдаст строк, даже если валидатор пропустил;
- `EXPLAIN` разрешён, `EXPLAIN ANALYZE` — нет (он исполняет запрос).

## Память

| Уровень | Что хранит | Где | Кто читает в прогоне |
|---|---|---|---|
| **Знания** (семантическая) | 324 документа корпуса: DDL таблиц, карточки связей, глоссарий, few-shot; шум 300 дистракторов | `agent_knowledge`, pgvector + FTS (`content_tsv` + GIN), гибридный RRF α=0.5 | `plan_joins` (таблицы/рёбра), `generate_sql` (DDL скелета, глоссарий, примеры) |
| **Связи** (структурная) | снапшот топологии Neo4j: 5 рёбер, `graph_version`; семантика — реестр `agent_relationships` (ключи, `join_type`, `meaning`, `usage_notes`) | Neo4j + PostgreSQL | `find_join_paths` по `allowed_tables`; `path_semantics` по `rel_id`; `usage_notes` уходят в ответ |
| **Сессия** (рабочая) | `AgentState` прогона: план, скелет, SQL, счётчики капов, `visited_nodes` | LangGraph + [ValkeyCheckpointer](../src/text_to_sql_agent/infrastructure/cache/valkey_checkpointer.py), TTL 600 s | resume после `interrupt()`; тот же `thread_id`, капы персистятся |

Чего нет и почему: **эпизодической памяти** — истории прошлых вопросов
пользователя. `initial_state(question, user_id)` собирает прогон с нуля, и это
осознанное решение, а не пропуск:

- задача — один вопрос → один ответ; требований «помнить предыдущий диалог» в
  каноне нет (prd.md, FR-1…FR-14);
- воспроизводимость: трейс вопроса не зависит от того, что спрашивали раньше, —
  иначе разбор инцидента и бенч retrieval теряют точку отсчёта;
- безопасность: retrieval фильтрует права в **обеих** ногах, а история диалога
  таким фильтром не покрыта — это был бы канал протаскивания чужих имён в промпт;
- контекст между шагами всё равно нужен — его несёт `AgentState`, а между
  паузами — checkpointer.

Память видна в логе прогона: [§8](run-log.md#8-память-в-прогоне-выдача-retrieval-и-сборка-промпта)
— что выбралось по ролям со скорами, как легло в промпт, какие `usage_notes`
дошли до ответа.

## Пример выполнения

Шесть живых прогонов на одном стенде, разные ветки и исходы
(полные маршруты, вердикты, SQL, ответы — в [run-log.md](run-log.md)):

| Вопрос | Ветка | Исход |
|---|---|---|
| «Сколько позиций в каждом заказе?» | happy path, 10 узлов | `done` |
| «Какая выручка по каждой рекламной кампании за 2026 год?» | валидатор → диагноз → retry | `done` |
| «Сколько товаров продано клиентам из РФ за 2026 год?» | три галлюцинации → эскалация → исчерпание | `degrade` |
| «Сколько премий получили сотрудники в 2026 году?» (u_hr) | clarify → resume, два retry + эскалация | `done` |
| «Сколько премий получили сотрудники в 2026 году?» (u_logist) | вопрос вне прав: правленый мир, цикл уточнений | пауза (наблюдение) |
| «Какие товары покупали клиенты из РФ в 2026 году?» | clarify → resume, два retry | `done` |

## Ограничения стенда (не баги)

1. **4 узла — заглушки**: `plan_query`, `generate_step_sql`, `merge_results`
   (декомпозиция T1, ADR-004) и `check_cost` (пороги T2, веха V5). Рёбра
   заложены, флаги не выставляются — прогон идёт одиночным SQL.
2. **`probe` — не узел**: проба `COUNT(*)` исполняется кодом внутри
   `execute_sql`, поэтому в `visited_nodes` её нет, хотя в канонической схеме она
   нарисована отдельным состоянием.
3. **LM Studio — одна модель на все роли** (D-020): эскалация «уровнем вверх»
   видна в трейсе (`role: strong`), но играет та же `qwen3.8-9b`. Ненулевая
   экономика — только на облачном шлюзе (ADR-007).
4. **Кап по вызовам проверяется на входе в узел**: `interpret_result` делает до
   двух вызовов, поэтому в q6 счётчик дошёл до 9 при капе 8 — гвард не пустил бы
   в следующий LLM-узел, но внутри узла превышение на единицу возможно. Честный
   разбор — [§10](run-log.md#10-предохранители-и-их-видимость).
5. **Ответ на уточнение не влияет на выбор таблиц**: `plan_joins` сознательно
   работает от `question`, а не от `rewritten_question` (S08 — вне объёма);
   в q2/q6 уточнение про группировку по товарам план не изменило.
6. **Вопрос вне прав ведёт в цикл уточнений, а не в отказ** (q4): для
   u_logist таблиц `employees`/`bonuses` «не существует», поэтому классификатор
   честно уточняет, а планер каждый раз не находит пути и возвращает в clarify.
   Терминала не наступает — зафиксировано наблюдением, не исправлением.
7. **Планер недетерминирован** на локальной модели: фиксируем факт прогона,
   а не ожидание.

## Как воспроизвести

```bash
make infra-up && make infra-migrate && make sync-graph && make index-knowledge
TOKEN_U_LOGIST=<user_id:token из AGENT_DEV_TOKENS в .env>
uv run --env-file .env python -m apps.cli "Сколько заказов у клиентов из РФ?" \
    --fsm --token "$TOKEN_U_LOGIST"       # stdout — ответ, stderr — трейс этапов

uv run pytest src/tests/unit/test_graph.py -q              # рёбра, гейты, терминалы
uv run pytest src/tests/unit/test_clarify.py -q            # interrupt/resume
uv run pytest src/tests/unit/test_valkey_checkpointer.py -q # allowlist serde сессии
uv run pytest src/tests/unit/test_plan_joins.py -q         # план по графу
uv run pytest src/tests/unit/test_run_sql_tool.py -q       # инструмент и его границы
```

Полный верификационный контур — `make check` (uv sync + ruff + lint-imports +
pytest + self-tests). Прогоны в [run-log.md](run-log.md) сняты на HEAD `6e703f2`
ветки `harness/v3-port-v4`, стенд — локальный LM Studio, Valkey, PostgreSQL.
