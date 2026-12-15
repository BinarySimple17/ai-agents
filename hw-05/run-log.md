# ДЗ-05 — лог живых прогонов

Шесть вопросов через один и тот же FSM, разные ветки и исходы. Снято
2026-12-15 из рабочего дерева `harness/q4-q6-quality` (после S99041 и фиксов
q4/q6): облачный OpenAI-совместимый шлюз routerai.ru + локальный эмбеддер
`text-embedding-bge-m3` (D-020), PostgreSQL с демо-сидом, Valkey-checkpointer,
Neo4j-снапшот (`graph_version=241`). Роли моделей на снимке: cheap —
`qwen/qwen4-35b-a3b`, mid/strong — `deepseek/deepseek-v4.1-flash-1214`. Прогон —
`container.answer_question.run(question, user_id=...)`, тот же раннер, что у CLI
`--fsm`; трейс — `JsonlTracer`. Строки ниже — выдержки из трейса: поля
сокращены, числа и вердикты взяты из него без изменений. Сырые логи —
`.harness/v4-run/q*.log` / `.json`; предыдущие снимки —
`.harness/v4-run/prev-s99040/`, `.harness/v4-run/before/`.

Что важно для этого снимка:

- **D-042** — потолок раундов уточнения: два полученных ответа, третий вопрос
  не задаётся;
- **D-043/D-046** — кап LLM-вызовов 10, остаток глобального капа ограничивает
  все пять LLM-узлов; на этом снимке максимум — 7 вызовов (q4);
- **D-044** — ответ на уточнение попадает в `rewritten_question`, и `plan_joins`
  строит план от него (видно на q1/q2/q5/q6);
- **S99041** — однотабличные планы, обязательные таблицы пути по глоссарию/сущности
  вопроса, полный контекст ошибок на ретраях, поле `having` в `fill_skeleton`/
  `assemble_sql`;
- **q4/q6** — сниппет/бюджет контекста генерации увеличены (600/3000), формула
  выручки в глоссарии — условный агрегат; шумовой корпус `noise:` исключён из
  рантайм-поиска `plan_joins` и `clarify` (`CANONICAL_DOC_KINDS`).

Токены: `u_logist` — campaigns, customers, orders, order_items, products;
`u_hr` — employees, bonuses.

## 1. Сводка: маршрут и исход по шести вопросам

| # | Вопрос | Пользователь | Узлов | Исход | `retry_count` | LLM-вызовов |
|---|---|---|---|---|---|---|
| q1 | Сколько позиций в каждом заказе? | u_logist | 11 | `done` | 0 | 4 |
| q2 | Сколько товаров продано клиентам из РФ за 2026 год? | u_logist | 11 | `done` | 0 | 3 |
| q3 | Какая выручка по каждой рекламной кампании за 2026 год? | u_logist | 10 | `done` | 0 | 4 |
| q4 | Сколько премий получили сотрудники в 2026 году? | u_logist | 18 | `done` (честный отказ) | 1 | 7 |
| q5 | Сколько премий получили сотрудники в 2026 году? | u_hr | 11 | `done` | 0 | 3 |
| q6 | Какие товары покупали клиенты из РФ в 2026 году? | u_logist | 11 | `done` | 0 | 3 |

Метрика «узлов» — длина `visited_nodes`; событий `graph.node` в логе больше,
потому что узел после `interrupt()` ре-исполняется с начала (S08), а
`visited_nodes` фиксирует визит один раз.

Маршруты дословно (строка «маршрут» из лога):

```text
q1: resolve_access -> clarify -> clarify -> plan_joins -> build_skeleton -> generate_sql
    -> validate_sql -> check_cost -> execute_sql -> compact_result -> interpret_result
q2: resolve_access -> clarify -> clarify -> plan_joins -> build_skeleton -> generate_sql
    -> validate_sql -> check_cost -> execute_sql -> compact_result -> interpret_result
q3: resolve_access -> clarify -> plan_joins -> build_skeleton -> generate_sql
    -> validate_sql -> check_cost -> execute_sql -> compact_result -> interpret_result
q4: resolve_access -> clarify -> clarify -> plan_joins -> clarify -> plan_joins
    -> build_skeleton -> generate_sql -> validate_sql -> check_cost -> execute_sql
    -> diagnose_error -> generate_sql -> validate_sql -> check_cost -> execute_sql
    -> compact_result -> interpret_result
q5: resolve_access -> clarify -> clarify -> plan_joins -> build_skeleton -> generate_sql
    -> validate_sql -> check_cost -> execute_sql -> compact_result -> interpret_result
q6: resolve_access -> clarify -> clarify -> plan_joins -> build_skeleton -> generate_sql
    -> validate_sql -> check_cost -> execute_sql -> compact_result -> interpret_result
```

q3 идёт одним чистым маршрутом (10 узлов); q1/q2/q5/q6 добавляют второй визит
`clarify` после `interrupt()` (11 узлов); q4 проходит два уточнения, затем
честный отказ после `diagnose_error`/ретрая (18 узлов, `retry_count=1`).
Суммарная стоимость шести прогонов — 0.8308 руб.

## 2. q1: уточнение определения, две таблицы, без ретраев

Классификатор уточняет, что считать позициями, пользователь отвечает
«Число строк-позиций в заказе — COUNT строк таблицы order_items, за всё время»;
планер получает четырёх кандидатов и выбирает две таблицы; одна генерация
проходит валидатор:

```text
CLARIFY: "Под «позициями» нужно считать количество строк-позиций в заказе или
  суммарное количество единиц товара (quantity)?"
  -> автоответ "Число строк-позиций в заказе — COUNT строк таблицы order_items, за всё время"
plan_joins.verdict: {"outcome": "plan", "graph_version": 241, "candidate_tables": ["order_items", "products", "orders", "customers"], "hit_edge_ids": ["e_orders_items", "e_products_items"]}
generate_sql.verdict: {"outcome": "sql", "llm_calls": 1, "escalated": false, "degradations": 0, "tables": 2}
validate_sql.verdict: {"outcome": "ok", "issues_count": 0, "enforced_limit": 1000}
interpret.verdict: {"outcome": "answer", "incomplete": false, "row_count": 400, "cost_rub": 0.129461}
```

`retry_count = 0`, итог — `done`. SQL собран кодом по скелету, джойны — из
плана (`e_orders_items`), `LIMIT 1000` дописан валидатором:

```sql
SELECT order_items.order_id, COUNT(*) AS items_count
FROM order_items
INNER JOIN orders ON order_items.order_id = orders.order_id
GROUP BY order_items.order_id
ORDER BY order_items.order_id LIMIT 1000
```

Ответ: 400 заказов (order_id 1–400), от 1 до 4 позиций на заказ, суммарно
1000 позиций, выдача не усечена. `usage_notes` — предупреждение `fanout_guard`
(агрегация поверх ребра только с предагрегацией в CTE).

## 3. q2: clarify и четырёхтабличный план (D-044)

Ответ на уточнение доходит до планера через `rewritten_question`, и путь
покрывает сущность вопроса `products` вместе с `customers`:

```text
CLARIFY: "Что считать «товарами»: количество проданных единиц (сумма количества
  позиций в заказах) или количество уникальных номенклатурных позиций (SKU)?"
  -> автоответ "Суммарное количество проданных единиц (SUM quantity) с разбивкой
     по товарам, за 2026 год"
plan_joins.verdict: {"outcome": "plan", "graph_version": 241, "candidate_tables": ["order_items", "orders", "campaigns", "customers", "products"], "hit_edge_ids": ["e_products_items"]}
generate_sql.verdict: {"outcome": "sql", "llm_calls": 1, "escalated": false, "degradations": 0, "tables": 4}
validate_sql.verdict: {"outcome": "ok", "issues_count": 0, "enforced_limit": 1000}
interpret.verdict: {"outcome": "answer", "incomplete": false, "llm_calls": 1, "row_count": 30, "cost_rub": 0.108671}
```

```sql
SELECT products.product_id, products.name, SUM(order_items.quantity) AS total_quantity
FROM customers
INNER JOIN orders ON customers.customer_id = orders.customer_id
INNER JOIN order_items ON orders.order_id = order_items.order_id
INNER JOIN products ON order_items.product_id = products.product_id
WHERE (customers.country = 'RU'
       AND orders.order_date >= CAST('2026-01-01' AS DATE)
       AND orders.order_date <= CAST('2026-12-31' AS DATE))
GROUP BY products.product_id, products.name
ORDER BY total_quantity DESC LIMIT 1000
```

Ответ: за 2026 год клиентам из РФ продано 799 единиц по 30 наименованиям;
максимум 35 единиц (Product 9, 26, 3, 20), минимум 18. `plan_joins` не вызывал
LLM: обязательные таблицы `customers`/`products` оставили один покрывающий
путь из четырёх таблиц, ранжировать было нечего.

## 4. q3: выручка по кампаниям, условный агрегат

Классификатор не задаёт вопрос; планер выбирает `orders + campaigns`, генерация
проходит валидатор с первого раза:

```text
plan_joins.verdict: {"outcome": "plan", "graph_version": 241, "candidate_tables": ["orders", "campaigns", "order_items", "products", "customers"], "hit_edge_ids": ["e_campaigns_orders"]}
generate_sql.verdict: {"outcome": "sql", "llm_calls": 1, "escalated": false, "degradations": 0, "tables": 2}
validate_sql.verdict: {"outcome": "ok", "issues_count": 0, "enforced_limit": 1000}
interpret.verdict: {"outcome": "answer", "incomplete": false, "llm_calls": 1, "row_count": 6, "cost_rub": 0.148769}
```

```sql
SELECT campaigns.name AS campaign,
       SUM(CASE WHEN orders.status IN ('paid', 'shipped') THEN orders.total ELSE 0 END) AS revenue
FROM orders
INNER JOIN campaigns ON orders.campaign_id = campaigns.campaign_id
WHERE (orders.order_date BETWEEN '2026-01-01' AND '2026-12-31')
GROUP BY campaigns.campaign_id, campaigns.name
ORDER BY revenue DESC LIMIT 1000
```

Ответ перечисляет все 6 кампаний: Back to School — 91 427 ₽, Partner Week —
67 447 ₽, Black November — 55 685 ₽, Spring Sale — 38 910 ₽; Winter Warmup и
Autumn Promo — 0 ₽; итого 253 469 ₽. `usage_notes`: first-touch атрибуция,
`campaign_id` надёжен с марта 2026, `NULL campaign_id` теряется при INNER JOIN.

## 5. q5: clarify, план и одна генерация (u_hr)

```text
CLARIFY: "Вас интересует количество начисленных премий (число записей) или
  общая сумма выплат в 2026 году?"
  -> автоответ "Количество премий — число записей в bonuses — за 2026 год"
plan_joins.verdict: {"outcome": "plan", "graph_version": 241, "candidate_tables": ["bonuses", "employees"], "hit_edge_ids": ["e_employees_bonuses"]}
generate_sql.verdict: {"outcome": "sql", "llm_calls": 1, "escalated": false, "degradations": 0, "tables": 2}
validate_sql.verdict: {"outcome": "ok", "issues_count": 0, "enforced_limit": 1000}
interpret.verdict: {"outcome": "answer", "incomplete": false, "llm_calls": 1, "row_count": 1, "cost_rub": 0.08275}
```

```sql
SELECT COUNT(bonuses.bonus_id) AS bonuses_count
FROM bonuses
LEFT JOIN employees ON bonuses.employee_id = employees.employee_id
WHERE (bonuses.period LIKE '2026%') LIMIT 1000
```

Ответ: 7 премий за 2026 год (число записей в реестре, не число уникальных
сотрудников). `plan_joins` не вызывал LLM: единственный путь
`bonuses ↔ employees`.

## 6. q6: четыре таблицы и товары в ответе

После исключения шумового корпуса из рантайм-поиска планер видит `products` и
`order_items`; уточнение теперь спрашивает про дату периода, а не утверждает,
что товаров нет:

```text
CLARIFY: "По какой дате считать 2026 год — по дате оформления заказа или по
  другой дате (оплата/доставка)?"
  -> автоответ "Список наименований товаров с количеством проданных единиц, за 2026 год"
plan_joins.verdict: {"outcome": "plan", "graph_version": 241, "candidate_tables": ["orders", "customers", "order_items", "products"], "hit_edge_ids": ["e_products_items"]}
generate_sql.verdict: {"outcome": "sql", "llm_calls": 1, "escalated": false, "degradations": 0, "tables": 4}
validate_sql.verdict: {"outcome": "ok", "issues_count": 0, "enforced_limit": 1000}
interpret.verdict: {"outcome": "answer", "incomplete": false, "llm_calls": 1, "row_count": 30, "cost_rub": 0.161268}
```

```sql
SELECT products.product_id, products.name,
       SUM(CASE WHEN customers.country = 'RU'
                     AND orders.order_date BETWEEN CAST('2026-01-01' AS DATE)
                                              AND CAST('2026-12-31' AS DATE)
                THEN order_items.quantity ELSE 0 END) AS sold_quantity
FROM customers
INNER JOIN orders ON customers.customer_id = orders.customer_id
INNER JOIN order_items ON orders.order_id = order_items.order_id
INNER JOIN products ON order_items.product_id = products.product_id
GROUP BY products.product_id, products.name
HAVING SUM(CASE WHEN customers.country = 'RU'
                     AND orders.order_date BETWEEN CAST('2026-01-01' AS DATE)
                                              AND CAST('2026-12-31' AS DATE)
                THEN order_items.quantity ELSE 0 END) > 0
ORDER BY products.name LIMIT 1000
```

Ответ: 30 различных товаров, суммарно 799 единиц; среднее 26,6, минимум 18,
максимум 35 (Product 20, 26, 14, 27 и др.); данные полные. `retry_count = 0`.

## 7. Права и граф (и честный отказ q4)

Снапшот графа один на все прогоны (5 рёбер), `graph_version` пинится в state
вместе с планом:

```text
graph_version=241 plan_graph_version=241          # q1, q2, q3, q5, q6
topology=['bonuses / employees', 'campaigns / orders', 'customers / orders',
          'order_items / orders', 'order_items / products']
paths ['customers', 'orders']: [{'tables': ['customers', 'orders'], 'rel_ids': ['e_customers_orders'], 'total_weight': 1.0}]
paths ['orders', 'order_items']: [{'tables': ['orders', 'order_items'], 'rel_ids': ['e_orders_items'], 'total_weight': 0.9}]
paths ['order_items', 'products']: [{'tables': ['order_items', 'products'], 'rel_ids': ['e_products_items'], 'total_weight': 0.8}]
```

ACL — в самом запросе к графу (`allowed_tables` в Cypher), deny-by-default:

```text
acl allowed_current (u_hr):     bonuses<->employees -> [['e_employees_bonuses']]
acl allowed_current (u_logist): bonuses<->employees -> []
acl allowed_all_hr:             bonuses<->employees -> [['e_employees_bonuses']]
```

**q4 (u_logist спрашивает про премии).** В его мире таблиц `employees`/`bonuses`
не существует. Классификатор и планер дважды уточняют, затем строят план по
доступным таблицам; первая генерация возвращает заглушку, проба COUNT даёт
0 строк, `diagnose_error` запускает повтор, и итоговый ответ честно говорит,
что данные о премиях недоступны (SQL считает заказы, а не премии):

```text
CLARIFY 1: «В доступных мне данных нет информации о сотрудниках и премиях —
  уточните, откуда берутся данные о премиях …»
CLARIFY 2: «В реестре нет ни таблицы сотрудников, ни таблицы премий
  (доступны только orders, order_items, campaigns) — поэтому посчитать премии
  за 2026 год невозможно …»
plan_joins.verdict 1: {"outcome": "clarify", "graph_version": 241, "candidate_tables": ["orders", "order_items", "campaigns"], "hit_edge_ids": ["e_campaigns_orders"]}
plan_joins.verdict 2: {"outcome": "plan", "graph_version": 241, "candidate_tables": ["orders", "order_items", "campaigns", "customers"], "hit_edge_ids": ["e_campaigns_orders"]}
diagnose.verdict: {"error_class": "empty", "retry_futile": false, "llm_calls": 1}
sql: SELECT COUNT(*) AS orders_2026 FROM orders
     WHERE (EXTRACT(YEAR FROM order_date) = 2026) LIMIT 1000
outcome=done, retry_count=1, budget={"llm_calls": 7, "rub": 0.199924}
```

Итоговый текст прямо указывает, что запрос считает заказы, а не премии, и что
корректный ответ по премиям из доступных данных получить нельзя. Чужих таблиц
в исполненном SQL нет.

## 8. Память в прогоне: выдача retrieval и сборка промпта

Ролевой retrieval — та же функция `collect_role_context`, которую вызывает
`generate_sql`: три поиска по видам (глоссарий, связи, примеры) плюс
детерминированная выборка DDL по правам. `plan_joins` и `clarify` используют
`CANONICAL_DOC_KINDS` — шумовой корпус `noise:` в рантайм-поиск не входит.
Ниже проба снята **до** прогона (q5, `bonuses` + `employees`):

```text
glossary:
  - glossary:премирован score=0.0082 chars=350
relationship:
  - rel:e_employees_bonuses score=0.0082 chars=253
ddl:                                     # детерминированно get_by_kind, score=None
  - ddl:bonuses chars=273
  - ddl:employees chars=403
few_shot:
  - few_shot:не-премированы score=0.0082 chars=323
rerank_failed=False ddl_error=None
```

Промпт: 1671 символ, пять блоков, порядок «знания → DDL → пример», `degradations=[]`:

```text
skeleton_tables=['bonuses', 'employees'] block_chars=1671
  - 361 chars: [glossary] ## [термин: премирован] — таблицы bonuses, employees …
  - 268 chars: [relationship] [связь: employees → bonuses] join_type=left, cardinality=1:n …
  - 279 chars: [ddl] [таблица: bonuses] DDL демо-схемы (PostgreSQL): CREATE TABLE bonuses …
  - 409 chars: [ddl] [таблица: employees] DDL демо-схемы (PostgreSQL): CREATE TABLE employees …
  - 334 chars: [few_shot] ## [few-shot: не-премированы] — таблицы employees, bonuses …
```

Три уровня памяти видны одновременно: знания (корпус + скоры), связи
(`rel:e_employees_bonuses`, `graph_version=241`), сессия (`clarify` пауза/резюме
с сохранёнными капами — в q5 после резюме счётчик продолжился: `clarify` 1 +
`generate_sql` 1 + `interpret_result` 1 = 3).

## 9. Инструмент run_sql

Исполнитель один — `PostgresExecutor`: в него ходят и FSM-узел `execute_sql`, и
`RunSqlTool` тул-контура. Гарантии общие: роль `agent_ro`, `LIMIT 1000`
принудительно, timeout 30 s, RLS по `app.user_id`. Что реально исполнилось
(из ответов, `row_count`):

| Прогон | SQL, дошедший до БД | Строк |
|---|---|---|
| q1 | `order_items ⋈ orders`, `COUNT(*)`, `GROUP BY order_items.order_id` | 400 |
| q2 | `customers ⋈ orders ⋈ order_items ⋈ products`, `SUM(quantity)`, РФ + 2026 | 30 |
| q3 | `orders ⋈ campaigns`, `SUM(CASE ... paid/shipped)`, `GROUP BY campaigns.name` | 6 |
| q4 | `orders`, `COUNT(*)` за 2026 (после probe/retry; честный отказ по премиям) | 1 |
| q5 | `bonuses LEFT JOIN employees`, `COUNT(bonuses.bonus_id)`, `period LIKE '2026%'` | 1 |
| q6 | `customers ⋈ orders ⋈ order_items ⋈ products`, `SUM(CASE ...)` + `HAVING`, `GROUP BY products` | 30 |

Все запросы прошли AST-валидатор (`validate_sql: ok`, `LIMIT 1000`); тексты
модели не содержат джойнов — FROM/JOIN собраны кодом из `JoinPlan`.

## 10. Предохранители и их видимость

Кап LLM-вызовов — 10 (`fsm_max_llm_calls`, D-043). Расчёт: худший нормальный
путь M1 = clarify 1 + plan_joins 1 + generate_sql 3 + diagnose 2 +
interpret_result 2 = 9, плюс один вызов запаса. `llm_guard` проверяет
`budget_used.llm_calls >= 10` на входе в LLM-узел; после D-046 остаток капа
действует для всех пяти LLM-узлов: `call_limit = max(1, min(MAX_ATTEMPTS, max_llm_calls))`,
`MAX_ATTEMPTS = 3`.

Вызовы по узлам — из трейса (`llm.complete` между `graph.node`):

| Прогон | clarify | plan_joins | generate_sql | diagnose_error | interpret_result | degrade | Итого |
|---|---|---|---|---|---|---|---|
| q1 | 1 | 1 | 1 | — | 1 | — | 4 |
| q2 | 1 | — | 1 | — | 1 | — | 3 |
| q3 | 1 | 1 | 1 | — | 1 | — | 4 |
| q4 | 1 | 2 | 2 | 1 | 1 | — | 7 |
| q5 | 1 | — | 1 | — | 1 | — | 3 |
| q6 | 1 | — | 1 | — | 1 | — | 3 |

Сверка: `count(llm.complete)` в трейсе совпадает с `budget_used.llm_calls` во
всех шести прогонах (4/3/4/7/3/3) — учёт узлов сходится с расчётом гварда.
Ни один прогон не вышел за 10; максимум — 7 (q4). `retry_count=1` только у q4
(пустая заглушка → probe COUNT → `diagnose_error` → повтор), у остальных 0;
`degrade` не вызывался ни разу.

`plan_joins` зовёт LLM не на каждом визите: при единственной цепочке путей
ранжировать нечего (q2/q5/q6 — 0 вызовов; q1/q3 — по одному; q4 — два визита
с ранжированием). Поэтому «1 вызов на визит» считать нельзя — метрика берётся
из трейса.

Остальные предохранители видны косвенно: `retry_count` растёт только через
гейты (`retry_generate_sql`) — на этом снимке вырос один раз (q4);
`recursion_limit=50` не сработал (максимум 18 узлов), потолок раундов уточнений
не исчерпан (q4 завершился ответом после двух уточнений).

## 11. Что проверено тестами

```bash
uv run pytest src/tests/unit/test_graph.py -q               # рёбра, гейты, терминалы, гварды, потолок раундов
uv run pytest src/tests/unit/test_clarify.py -q             # interrupt/resume, TTL, гвард раундов, doc_kinds без noise
uv run pytest src/tests/unit/test_budget_invariant.py -q    # факт ≤ кап для пяти LLM-узлов (D-043/D-046)
uv run pytest src/tests/unit/test_valkey_checkpointer.py -q # allowlist serde сессии
uv run pytest src/tests/unit/test_plan_joins.py -q          # план по графу, пины версии, rewritten_question, шум не тратит top-k
uv run pytest src/tests/unit/test_generate_sql.py -q        # адаптивный лимит, 5 полей скелета, полный q4 few-shot
uv run pytest src/tests/unit/test_interpret.py -q           # компакт → промпт (Decimal/date)
uv run pytest src/tests/unit/test_run_sql_tool.py -q        # границы инструмента
uv run pytest src/tests/unit/test_mini_eval.py -q           # парсер/скоринг mini-eval
```

Живые прогоны выше дополняют юнит-уровень: тесты проверяют рёбра по флагам,
прогоны — что флаги реально выставляются моделью и граф доходит до терминала.
Полный контур — `make check`: на этом дереве **1090 тестов зелёные** (S99041 +
mini-eval + q4/q6), плюс self-tests ритуальных скриптов (29 passed).
