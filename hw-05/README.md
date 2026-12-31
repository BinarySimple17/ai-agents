# ДЗ-05. Логика выполнения агента: FSM на LangGraph

15 узлов: **11 реализованных** (`resolve_access`, `clarify`, `plan_joins`,
`build_skeleton`, `generate_sql`, `validate_sql`, `execute_sql`,
`compact_result`, `interpret_result`, `diagnose_error`, `degrade`)
**+ 4 заглушки** (`plan_query`, `generate_step_sql`, `merge_results`, `check_cost`).
Один вопрос — один управляемый прогон по графу состояний:

```bash
uv run --env-file .env python -m apps.cli "Сколько заказов у клиентов из РФ?" \
    --fsm --token dev-logist-token   # демо-токен u_logist из .env.example;
    # можно не передавать --token — CLI возьмёт DEV_TOKEN из .env
```

→ ядро маршрута `resolve_access → clarify → plan_joins → build_skeleton →
generate_sql → validate_sql → check_cost → execute_sql → compact_result →
interpret_result`, исход `done`, ответ «Заказов у клиентов из РФ — 100».
Точный ответ и маршрут получены на облачной модели (см. «Ограничения» ниже); на
локальной модели из `.env.example` генерация может уйти в штатную ветку
`diagnose_error → degrade`. В шести прогонах [run-log.md](run-log.md) пять
маршрутов чистые (без ретраев), шестой завершается терминалом уточнений
(`clarification`) без обращения к БД. Ветвления, деградации и терминалы — ниже.

## Состав решения

- **шаги** — 15 узлов, шаг = узел графа; 11 реализованных + 4 заглушки;
- **переходы** — рёбра в [graph.py](../src/text_to_sql_agent/orchestration/graph.py),
  решения в [routing.py](../src/text_to_sql_agent/orchestration/routing.py),
  граница движка в [runner.py](../src/text_to_sql_agent/orchestration/runner.py);
  LLM не возвращает имя следующего узла, содержимое узлов —
  [application/services/](../src/text_to_sql_agent/application/services/);
- **ветвления** — валидатор (галлюцинация → retry, вне прав → отказ без retry),
  clarify-interrupt, probe COUNT, budget_stop;
- **инструмент** — `run_sql` (`RunSqlTool`) под ролью `agent_ro`, LIMIT 1000,
  timeout 30 s;
- **память** — три уровня: знания (pgvector + FTS), связи (Neo4j + реестр в PG),
  сессия (Valkey-checkpointer);
- **схема** — упрощённая ниже и полная
  [state-agent.md](../docs/diagrams/state-agent.md);
- **пример выполнения** — [run-log.md](run-log.md): 6 прогонов, маршруты,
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

Пять шагов видны в маршруте примера: после `generate_sql` стоят `validate_sql`
и (при отказе) `diagnose_error → generate_sql`, а к исполнению ведёт только
успешная валидация. Между шагами работают обязательные проверки:
`build_skeleton` (JOIN-скелет пишет код), `validate_sql` (AST + ACL + сверка с
графом) и `execute_sql` (read-only роль). Пропустить их нельзя: ребро к
исполнению существует только из `validate_sql`, поэтому «пять шагов» — это
логика ответа, а не сокращённый маршрут.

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
    generate_sql --> degrade: лимит попыток / бюджет

    validate_sql --> check_cost: ok (скелет не изменён)
    validate_sql --> diagnose_error: галлюцинация: таблицы/колонки нет
    validate_sql --> degrade: таблица есть, но вне прав — без retry

    diagnose_error --> generate_sql: попытка 2 (та же модель + текст ошибки)
    diagnose_error --> generate_sql: попытка 3 (+ эскалация уровнем)
    diagnose_error --> degrade: лимит 3 попыток / бюджет / дедлайн

    check_cost --> execute_sql: (заглушка порогов стоимости — всегда пропускает)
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

Шаг = узел; узел не знает про LangGraph и возвращает частичное обновление
`AgentState`. Порядок обхода пишет обёртка-биндер в `visited_nodes` — по нему
строится строка «маршрут» в трейсе.

<details>
<summary>Все 15 узлов</summary>

| Узел | Что делает | LLM | Кто решает переход после |
|---|---|---|---|
| `resolve_access` | проверяет токен, читает права и `graph_version`, кладёт `allowed_tables` в state | — | `identity_failed` → `rejected`, иначе `clarify` |
| `clarify` | классифицирует вопрос на однозначность; при неоднозначности формулирует РОВНО ОДИН вопрос и встаёт на `interrupt()` | cheap | есть вопрос и раунды < 2 → само-ребро (пауза); получено 2 ответа → `clarification`; иначе `plan_joins` |
| `plan_joins` | retrieval (dense+FTS по правам) → таблицы-кандидаты → `find_join_paths` в графе → ранжирование путей → `JoinPlan` с `rel_id` | cheap | план → `build_skeleton`, равные кандидаты → `clarify`, нет пути → `degrade` |
| `build_skeleton` | **код** собирает JOIN-скелет по плану: ключи, `join_type`, `skeleton_hash` | — | всегда `generate_sql` |
| `generate_sql` | модель наполняет скелет (5 полей: `select_list`/`where`/`group_by`/`having`/`order_by`), SQL собирает код; попытка 2 — та же модель + ошибка, попытка 3 — сильнее | mid/strong | SQL → `validate_sql`, лимит попыток исчерпан → `degrade` |
| `validate_sql` | **код**: sqlglot AST + сверка со скелетом (`skeleton_hash`, джойны ⊆ `rel_id`), права, `LIMIT 1000` принудительно | — | ok → `check_cost`, галлюцинация → `diagnose_error`, вне прав → `degrade` |
| `check_cost` | заглушка порогов стоимости: пропускает к исполнению | — | `execute_sql` / `budget_stop` (кап по стоимости) |
| `execute_sql` | **инструмент** `run_sql` под `agent_ro`; 0 строк → проба `COUNT(*)` кодом узла | — | успех → `compact_result`, ошибка → `diagnose_error` |
| `compact_result` | **код** сжимает выдачу: `row_count`, ≤ 20 строк, агрегаты (без LLM) | — | `interpret_result` |
| `interpret_result` | формулирует ответ: текст, SQL, `usage_notes` рёбер, допущения, флаги | strong | `done` |
| `diagnose_error` | классифицирует ошибку: `semantics` / `syntax` / `execute`, решает, оправдан ли retry | cheap | `generate_sql` (retry) или `degrade` |
| `degrade` | код фиксирует, чего не хватает; модель mid формулирует отказ + доступный вариант; санитайзер режет имена чужих таблиц | mid | `done` |
| `plan_query` | заглушка декомпозиции: QueryPlan по шагам | — | `generate_step_sql` / `generate_sql` |
| `generate_step_sql` | заглушка шага декомпозиции | — | `validate_sql` |
| `merge_results` | заглушка слияния шагов | — | `compact_result` |

</details>

Заглушки зарегистрированы в
[stub_nodes.py](../src/text_to_sql_agent/application/services/stub_nodes.py),
подмены — в [container.py](../src/text_to_sql_agent/composition/container.py).

## Переходы: маршрут решает код

Ребро — чистая функция от кодовых полей state: `route_flags`, `retry_count`,
`budget_used`, `deadline_at`, `error`. Текст модели лежит в содержательных полях
и не может повлиять на выбор ребра — это проверяется юнит-тестом (правило
задания: «модель наполняет узлы, маршрут задаёт state machine»).

Три уровня предохранителей, все — код:

1. **Три попытки на узел.** Инкремент `retry_count` делает гейт-узел ребра
   (`make_retry_gate` в graph.py): счётчик сбрасывается при смене ретрауемого
   узла, поэтому лимит относится к конкретному генератору, а не к прогону.
2. **Глобальные капы прогона**: ≤ 10 LLM-вызовов, ≤ 90 s, ≤ 2 ₽. Гвард стоит на
   рёбрах, ведущих в LLM-узел (`make_guarded_route` + `llm_guard`), включая
   рёбра через гейты ретраев: иначе цикл ретрая вошёл бы в генератор мимо
   исчерпанных капов. Пять LLM-узлов с внутренним лимитом попыток ограничены
   остатком капа: у `generate_sql` и `interpret_result` несколько вызовов уже на
   успешном пути (до 3 и до 2), у `clarify`/`plan_joins`/`diagnose_error` —
   только в ретраях (до 3), поэтому прогон не превышает кап; при срезе попытки
   причина указана в тексте исчерпания. Сработал кап → `budget_stop` с флагом
   `incomplete`.
3. **`recursion_limit = 50`** — страховка от комбинаций ветвлений
   (`GraphRecursionError` раннер переводит в валидный исход, не в исключение).

## Ветвления

| Ветка | Условие | Что происходит | Где в коде |
|---|---|---|---|
| **Валидация: галлюцинация** | модель сослалась на несуществующую таблицу/колонку | `diagnose_error` → retry ×2 (попытка 3 — эскалация уровнем); после третьей неудачи — `degrade` | `route_validate_sql`, `route_diagnose_error` |
| **Валидация: вне прав** | таблица существует, но не в `allowed_tables` | `degrade` **без retry**: модель не может «уговорить» валидатор | `FLAG_ACL_DENIED` |
| **Clarify-interrupt** | вопрос неоднозначен или кандидаты пути равны | пауза `interrupt()`, checkpointer в Valkey (TTL 600 s), ответ пользователя резюмирует **тот же** прогон и становится допущением | `make_clarify_node`, `ValkeyCheckpointer` |
| **Потолок уточнений** | получено 2 ответа, а планер снова просит уточнение | третий вопрос не задаётся: терминал `clarification`, `error.class=clarify_rounds_exhausted`; БД не вызывается | гвард `clarify` (`MAX_CLARIFY_ROUNDS=2`) |
| **Probe COUNT** | `execute_sql` вернул 0 строк | код исполняет `COUNT(*)` без фильтров: 0 → «реально пусто» (валидный ответ), > 0 → потерянный джойн → `diagnose_error` | `FLAG_PROBE_LOST_JOIN` (код визита, не узел) |
| **Budget stop** | кап по вызовам/₽/дедлайну достигнут | терминал `budget_stop`, частичный ответ только с `incomplete` | `llm_guard` |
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
  задании нет;
- воспроизводимость: трейс вопроса не зависит от того, что спрашивали раньше;
- безопасность: retrieval фильтрует права в **обеих** ногах, а история диалога
  таким фильтром не покрыта — это был бы канал протаскивания чужих имён в промпт;
- контекст между шагами всё равно нужен — его несёт `AgentState`, а между
  паузами — checkpointer.

Память видна в [run-log.md](run-log.md): что выбралось по ролям со скорами, как
легло в промпт, какие `usage_notes` дошли до ответа.

## Пример выполнения

Шесть прогонов FSM на разных ветках и исходах (полные маршруты, вердикты, SQL,
ответы — в [run-log.md](run-log.md)):

| Вопрос | Ветка | Узлов / вызовов | Исход |
|---|---|---|---|
| «Сколько позиций в каждом заказе?» | clarify (что считать позицией) → план `order_items + orders`, одна генерация | 11 / 4 | `done` |
| «Сколько товаров продано клиентам из РФ за 2026 год?» | clarify → resume → ответ в план, план из 4 таблиц | 11 / 3 | `done` |
| «Какая выручка по каждой рекламной кампании за 2026 год?» | одна генерация → план `orders + campaigns` | 10 / 4 | `done` |
| «Сколько премий получили сотрудники в 2026 году?» (u_hr) | clarify → resume, одна генерация | 11 / 3 | `done` |
| «Сколько премий получили сотрудники в 2026 году?» (u_logist) | вопрос вне прав: два ответа, третий вопрос не задаётся | 7 / 1 | `clarification` |
| «Какие товары покупали клиенты из РФ в 2026 году?» | clarify → `EntityResolver` → план `customers → orders → order_items → products` | 11 / 3 | `done` |

## Ограничения

1. **4 узла — заглушки**: `plan_query`, `generate_step_sql`, `merge_results`
   (декомпозиция) и `check_cost` (пороги стоимости). Рёбра заложены, флаги не
   выставляются — прогон идёт одиночным SQL.
2. **`probe` — не узел**: проба `COUNT(*)` исполняется кодом внутри
   `execute_sql`, поэтому в `visited_nodes` её нет, хотя на полной схеме она
   нарисована отдельным состоянием.
3. **Шлюз и эмбеддер**: прогоны в логе сняты на облачном шлюзе, модели
   `cheap` — `qwen/qwen4-35b-a3b`, `mid/strong` —
   `deepseek/deepseek-v4.1-flash-1214`; эскалация меняет модель, стоимость
   ненулевая.
4. **Потолок уточнений — 2 полученных ответа**: это защита от цикла
   «планер → clarify», а не диалоговая сессия. Исчерпание — валидный терминал
   `clarification` с просьбой переформулировать вопрос; следующий вопрос
   пользователя начинает новый прогон.
5. **Недетерминированность и recall**: в логе ретраев нет (`retry_count=0`),
   но кап 10 и лимит попыток — верхняя граница, а не ожидаемое число вызовов.
   Шум остаётся в top-8 retrieval; `EntityResolver` по явным сущностям вопроса
   (`товары`, `клиенты`) добавляет `products` в кандидаты — план
   `customers → orders → order_items → products` (30 товаров, 799 единиц).
   Глоссарий добавляет в кандидаты только якорь совпавшего термина,
   `fanout_guard` идёт в ранжировщик, clarify спрашивает при равнозначных
   трактовках метрик.

## Как воспроизвести

Нужны: Docker, [uv](https://docs.astral.sh/uv/) (Python 3.13), OpenAI-совместимый
шлюз и эмбеддер `text-embedding-bge-m3`. Локально — LM Studio на
`127.0.0.1:1234`; для облака — раскомментировать `LLM_BASE_URL`, вписать ключ
и выставить `EMBEDDING_BASE_URL`/`EMBEDDING_MODEL` (подсказки — в комментариях
`.env.example`). Секретов в git нет — только ваш `.env`.

```bash
cp .env.example .env        # заполнить под свой шлюз (см. выше)
./init.sh                   # uv sync + ruff + lint-imports + pytest

make infra-up && make infra-migrate && make sync-graph && make index-knowledge
# токен u_logist: в .env.example это dev-logist-token; можно не передавать
# --token — тогда CLI возьмёт DEV_TOKEN из .env
uv run --env-file .env python -m apps.cli "Сколько заказов у клиентов из РФ?" \
    --fsm --token dev-logist-token       # stdout — ответ, stderr — трейс этапов

uv run pytest src/tests/unit/test_graph.py -q               # рёбра, гейты, терминалы, потолок раундов
uv run pytest src/tests/unit/test_clarify.py -q             # interrupt/resume, гвард раундов
uv run pytest src/tests/unit/test_budget_invariant.py -q     # пять многопопыточных узлов ≤ остатка капа
uv run pytest src/tests/unit/test_valkey_checkpointer.py -q  # allowlist serde сессии
uv run pytest src/tests/unit/test_plan_joins.py -q           # план по графу, rewritten_question
uv run pytest src/tests/unit/test_run_sql_tool.py -q         # инструмент и его границы

make mini-eval                                               # mini-eval на 12 вопросах (см. mini-eval.md)
```

Полный верификационный контур — `make check` (uv sync + ruff + lint-imports +
pytest + self-tests). Прогоны в [run-log.md](run-log.md) сняты на облачном
шлюзе routerai.ru с локальным эмбеддером `text-embedding-bge-m3`;
используются PostgreSQL, Neo4j и Valkey.
