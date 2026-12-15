# ДЗ-05. Логика выполнения агента: FSM на LangGraph

**Коротко.** 15 узлов канона hw-01 §2.1: **11 реализованных** (`resolve_access`,
`clarify`, `plan_joins`, `build_skeleton`, `generate_sql`, `validate_sql`,
`execute_sql`, `compact_result`, `interpret_result`, `diagnose_error`, `degrade`)
**+ 4 заглушки** (`plan_query`, `generate_step_sql`, `merge_results`, `check_cost`).
Один вопрос — один управляемый прогон по графу состояний:

```bash
uv run --env-file .env python -m apps.cli "Сколько заказов у клиентов из РФ?" \
    --fsm --token "$TOKEN_U_LOGIST"
```

→ ядро маршрута `resolve_access → clarify → plan_joins → build_skeleton →
generate_sql → validate_sql → check_cost → execute_sql → compact_result →
interpret_result`, исход `done`, ответ «Заказов у клиентов из РФ — 100».
В шести живых прогонах [лога](run-log.md) (облачный шлюз, 2026-12-15, снимок
`milestone/v4` `86c7f33`) маршруты чистые: `retry_count=0` в q1/q2/q3/q5/q6, q4
завершается терминалом уточнений (`clarification`) без обращения к БД.
Ветвления, деградации и терминалы — в разделах ниже.

Что сдаётся:

- [x] **шаги** — 15 узлов канона hw-01 §2.1, шаг = узел графа; 11 реализованных + 4 заглушки с заложенными рёбрами ([таблица](#шаги-агента));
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
- схема — [раздел ниже](#схема-логики-упрощённая) и полная [state-agent.md](../docs/diagrams/state-agent.md) v1.10;
- пример выполнения — [run-log.md](run-log.md): 6 живых прогонов, дословные маршруты,
  вердикты узлов, SQL и ответы.

## Минимальный сценарий ДЗ — 5 шагов

Ядро ДЗ — пять шагов, которые несёт FSM: доступ → уточнение → план → генерация →
ответ.

```mermaid
stateDiagram-v2
    [*] --> resolve_access: проверенный токен → права и graph_version
    resolve_access --> clarify: вопрос однозначен или получен ответ
    clarify --> plan_joins: допущения зафиксированы
    plan_joins --> generate_sql: JoinPlan по активным рёбрам графа
    generate_sql --> interpret_result: SQL собран кодом и исполнен
    interpret_result --> [*]: ответ бизнес-понятиями
```

Эти пять шагов видны в фактическом маршруте q1: после `generate_sql` стоят
`validate_sql` и (при отказе) `diagnose_error → generate_sql`, а к исполнению
ведёт только успешная валидация — на этом снимке третья генерация
([run-log §1](run-log.md#1-сводка-маршрут-и-исход-по-шести-вопросам)). Между
шагами работают обязательные, а не опциональные проверки — `build_skeleton`
(JOIN-скелет пишет код), `validate_sql` (AST + ACL + сверка с графом) и
`execute_sql` (read-only роль). Пропустить их нельзя: ребро к исполнению
существует только из `validate_sql`, поэтому «пять шагов» — это логика ответа,
а не сокращённый маршрут.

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
    clarify --> clarification: вопрос не сформулирован / ответа нет / раунды исчерпаны

    plan_joins --> build_skeleton: k путей из графа → JoinPlan (rel_id)
    plan_joins --> clarify: равные кандидаты пути
    plan_joins --> degrade: активного пути нет

    build_skeleton --> generate_sql: JOIN-скелет пишет код (ключи, тип) + skeleton_hash

    generate_sql --> validate_sql: модель наполняет скелет (SELECT/WHERE/GROUP BY/HAVING/ORDER BY — 5 полей)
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

<details>
<summary>Расширение до канона — все 15 узлов</summary>

| Узел | Что делает | LLM | Кто решает переход после |
|---|---|---|---|
| `resolve_access` | проверяет токен, читает права и `graph_version`, кладёт `allowed_tables` в state | — | `identity_failed` → `rejected`, иначе `clarify` |
| `clarify` | классифицирует вопрос на однозначность; при неоднозначности формулирует РОВНО ОДИН вопрос и встаёт на `interrupt()` | cheap | есть вопрос и раунды < 2 → само-ребро (пауза); получено 2 ответа → `clarification`; иначе `plan_joins` |
| `plan_joins` | retrieval (dense+FTS по правам) → таблицы-кандидаты → `find_join_paths` в графе → ранжирование путей → `JoinPlan` с `rel_id` | cheap | план → `build_skeleton`, равные кандидаты → `clarify`, нет пути → `degrade` |
| `build_skeleton` | **код** собирает JOIN-скелет по плану: ключи, `join_type`, `skeleton_hash` | — | всегда `generate_sql` (T1 → `plan_query`, заглушка) |
| `generate_sql` | модель наполняет скелет (5 полей: `select_list`/`where`/`group_by`/`having`/`order_by`), SQL собирает код; M1: попытка 2 — та же модель + ошибка, попытка 3 — сильнее | mid/strong | SQL → `validate_sql`, исчерпан fuse → `degrade` |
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

</details>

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
2. **Глобальные капы прогона**: ≤ 10 LLM-вызовов, ≤ 90 s, ≤ 2 ₽. Гвард стоит на
   рёбрах, ведущих в LLM-узел (`make_guarded_route` + `llm_guard`), включая
   рёбра через гейты ретраев — иначе цикл ретрая вошёл бы в генератор мимо
   исчерпанных капов. Пять LLM-узлов с внутренним M1-циклом ограничены остатком
   капа (`m1_policy.attempts_within_cap`, D-046): у `generate_sql` и
   `interpret_result` несколько вызовов уже на успешном пути (до 3 и до 2), у
   `clarify`/`plan_joins`/`diagnose_error` — только в M1-ретраях (до 3), поэтому
   факт прогона не превышает кап; срез попытки называет причину в тексте
   исчерпания. Сработал кап → `budget_stop` с флагом `incomplete`.
3. **`recursion_limit = 50`** — страховка от комбинаций ветвлений
   (`GraphRecursionError` раннер переводит в валидный исход, не в исключение).

## Ветвления

| Ветка | Условие | Что происходит | Где в коде / лог |
|---|---|---|---|
| **Валидация: галлюцинация** | модель сослалась на несуществующую таблицу/колонку | `diagnose_error` → retry ×2 (попытка 3 — эскалация уровнем); после третьей неудачи — `degrade` | `route_validate_sql`, `route_diagnose_error`; [§3](run-log.md#3-q3-валидация-и-исполнение), `test_graph.py`/`test_generate_sql.py` |
| **Валидация: вне прав** | таблица существует, но не в `allowed_tables` | `degrade` **без retry**: модель не может «уговорить» валидатор | `FLAG_ACL_DENIED`; [§7](run-log.md#7-права-и-граф-и-терминал-уточнений) |
| **Clarify-interrupt** | вопрос неоднозначен или кандидаты пути равны | пауза `interrupt()`, checkpointer в Valkey (TTL 600 s), ответ пользователя резюмирует **тот же** прогон и становится допущением | `make_clarify_node`, `ValkeyCheckpointer`; [§6](run-log.md#6-clarify-пауза-резюме-и-ответ-в-план-d-044) |
| **Потолок уточнений** | получено 2 ответа, а планер снова просит уточнение | третий вопрос не задаётся: терминал `clarification`, `error.class=clarify_rounds_exhausted`; БД не вызывается | гвард `clarify` (`MAX_CLARIFY_ROUNDS=2`, D-042); [§7](run-log.md#7-права-и-граф-и-терминал-уточнений) |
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
пользователя. `initial_state(question, user_id)` собирает прогон с нуля:

- задача — один вопрос → один ответ; требований «помнить предыдущий диалог» в
  каноне нет (prd.md, FR-1…FR-14);
- воспроизводимость: трейс вопроса не зависит от того, что спрашивали раньше;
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

| Вопрос | Ветка | Узлов / вызовов | Исход |
|---|---|---|---|
| «Сколько позиций в каждом заказе?» | clarify (что считать позицией) → план `order_items + orders`, одна генерация | 11 / 4 | `done` |
| «Сколько товаров продано клиентам из РФ за 2026 год?» | clarify → resume → ответ в план (D-044), план из 4 таблиц | 11 / 3 | `done` |
| «Какая выручка по каждой рекламной кампании за 2026 год?» | одна генерация → план `orders + campaigns`; `interpret_result` 2 вызова | 10 / 5 | `done` |
| «Сколько премий получили сотрудники в 2026 году?» (u_hr) | clarify → resume, одна генерация | 11 / 3 | `done` |
| «Сколько премий получили сотрудники в 2026 году?» (u_logist) | вопрос вне прав: два ответа, третий вопрос не задаётся | 7 / 1 | `clarification` |
| «Какие товары покупали клиенты из РФ в 2026 году?» | clarify → `EntityResolver` (S99042) → план `customers → orders → order_items → products` | 11 / 3 | `done` |

## Ограничения стенда

1. **4 узла — заглушки**: `plan_query`, `generate_step_sql`, `merge_results`
   (декомпозиция T1, ADR-004) и `check_cost` (пороги T2, веха V5). Рёбра
   заложены, флаги не выставляются — прогон идёт одиночным SQL.
2. **`probe` — не узел**: проба `COUNT(*)` исполняется кодом внутри
   `execute_sql`, поэтому в `visited_nodes` её нет, хотя в канонической схеме она
   нарисована отдельным состоянием.
3. **Стенд — облачный шлюз + локальный эмбеддер** (D-020): на снимке `cheap` —
   `qwen/qwen4-35b-a3b`, `mid/strong` — `deepseek/deepseek-v4.1-flash-1214`;
   эскалация видна в трейсе ролью и реально меняет модель, экономика ненулевая.
4. **Потолок уточнений — 2 полученных ответа** (D-042): это защита от цикла
   «планер → clarify», а не диалоговая сессия. Исчерпание — валидный терминал
   `clarification` с просьбой переформулировать вопрос; следующий вопрос
   пользователя начинает новый прогон.
5. **Недетерминированность и recall**: на снимке 2026-12-15 (`86c7f33`)
   ретраев нет (`retry_count=0`), но на прошлом локальном прогоне S99039 было
   1–2 ретрая. q6 закрыт S99042: шум остаётся в top-8 retrieval (D-026/D-040),
   а `EntityResolver` по явным сущностям вопроса (`товары`, `клиенты`) из
   метаданных `agent_data_sources` добавляет `products` в кандидаты — план
   `customers → orders → order_items → products`, ответ содержит 30 товаров и
   799 единиц. S99043 ограничила кандидатов глоссария якорем совпавшего термина
   и добавила `fanout_guard`/правило clarify для трактовок метрик. Кап 10 и
   потолок попыток — верхняя граница, а не ожидаемое число вызовов.

## Как воспроизвести

```bash
make infra-up && make infra-migrate && make sync-graph && make index-knowledge
export AGENT_DEV_TOKENS="$(grep '^AGENT_DEV_TOKENS=' .env.local | cut -d= -f2-)"
TOKEN_U_LOGIST=$(printf '%s' "$AGENT_DEV_TOKENS" | tr ',' '\n' | sed -n 's/^u_logist://p')
uv run --env-file .env python -m apps.cli "Сколько заказов у клиентов из РФ?" \
    --fsm --token "$TOKEN_U_LOGIST"       # stdout — ответ, stderr — трейс этапов

uv run pytest src/tests/unit/test_graph.py -q               # рёбра, гейты, терминалы, потолок раундов
uv run pytest src/tests/unit/test_clarify.py -q             # interrupt/resume, гвард раундов
uv run pytest src/tests/unit/test_budget_invariant.py -q     # пять многопопыточных узлов ≤ остатка капа (D-043/D-046)
uv run pytest src/tests/unit/test_valkey_checkpointer.py -q  # allowlist serde сессии
uv run pytest src/tests/unit/test_plan_joins.py -q           # план по графу, rewritten_question
uv run pytest src/tests/unit/test_run_sql_tool.py -q         # инструмент и его границы

make mini-eval                                               # mini-eval на 12 вопросах (см. mini-eval.md)
```

Полный верификационный контур — `make check` (uv sync + ruff + lint-imports +
pytest + self-tests). Прогоны в [run-log.md](run-log.md) сняты 2026-12-15 из
рабочего дерева `milestone/v4` (`86c7f33`, после S99042/S99043); стенд —
облачный шлюз routerai.ru, локальный эмбеддер `text-embedding-bge-m3`, Valkey,
PostgreSQL. Предыдущий снимок S99041 — в `.harness/v4-run/prev-s99043/`,
локальный снимок S99039 и снимок «до» фиксов — в `.harness/v4-run/prev-s99040/`
и `.harness/v4-run/before/`.
