# ДЗ-05 — лог живых прогонов

Шесть вопросов через один и тот же FSM, разные ветки и исходы. Снято
2026-12-15 из рабочего дерева `milestone/v4` (`86c7f33`, после S99042/S99043):
облачный OpenAI-совместимый шлюз routerai.ru + локальный эмбеддер `text-embedding-bge-m3`
(D-020), PostgreSQL с демо-сидом, Valkey-checkpointer, Neo4j-снапшот
(`graph_version=263`). Роли моделей на снимке: cheap — `qwen/qwen4-35b-a3b`,
mid/strong — `deepseek/deepseek-v4.1-flash-1214`. Прогон —
`container.answer_question.run(question, user_id=...)`, тот же раннер, что у CLI
`--fsm`; трейс — `JsonlTracer`. Строки ниже — выдержки из трейса: поля
сокращены, числа и вердикты взяты из него без изменений. Сырые логи —
`.harness/v4-run/q*.log` / `.json`; предыдущий снимок S99041 —
`.harness/v4-run/prev-s99043/`, снимок «до» фиксов — `.harness/v4-run/before/`
(HEAD `6e703f2`, кап 8).

Что важно для этого снимка:

- **D-042** — потолок раундов уточнения: после двух полученных ответов третий
  вопрос не задаётся, прогон завершается исходом `clarification` с
  `error.class=clarify_rounds_exhausted` (видно на q4);
- **D-043/D-046** — кап LLM-вызовов 10, остаток глобального капа ограничивает
  все пять LLM-узлов; на этом снимке максимум — 5 вызовов (q3: `interpret_result`
  сделал два вызова), лимит визита не срезан;
- **D-044** — ответ на уточнение попадает в `rewritten_question`, и `plan_joins`
  строит план от него (видно на q1/q2/q5/q6);
- **S99042** — `EntityResolver` по метаданным `agent_data_sources` добавляет
  явные сущности вопроса (`products`, `customers`, `order_items`, `orders`) в
  кандидаты `plan_joins`; q6 строит план из 4 таблиц и отвечает товарами, шум
  retrieval остаётся в top-8 (D-026/D-040);
- **S99043** — глоссарий даёт в кандидаты только якорь совпавшего термина,
  `fanout_guard` идёт в payload ранжировщика, clarify спрашивает при
  равнозначных трактовках метрик; на всех шести вопросах `retry_count=0`.

Токены: `u_logist` — campaigns, customers, orders, order_items, products;
`u_hr` — employees, bonuses.

## 1. Сводка: маршрут и исход по шести вопросам

| # | Вопрос | Пользователь | Узлов | Исход | `retry_count` | LLM-вызовов | Стоимость, ₽ |
|---|---|---|---|---|---|---|---|
| q1 | Сколько позиций в каждом заказе? | u_logist | 11 | `done` | 0 | 4 | 0.126529 |
| q2 | Сколько товаров продано клиентам из РФ за 2026 год? | u_logist | 11 | `done` | 0 | 3 | 0.118910 |
| q3 | Какая выручка по каждой рекламной кампании за 2026 год? | u_logist | 10 | `done` | 0 | 5 | 0.220833 |
| q4 | Сколько премий получили сотрудники в 2026 году? | u_logist | 7 | `clarification` | 0 | 1 | 0.000000 |
| q5 | Сколько премий получили сотрудники в 2026 году? | u_hr | 11 | `done` | 0 | 3 | 0.099826 |
| q6 | Какие товары покупали клиенты из РФ в 2026 году? | u_logist | 11 | `done` | 0 | 3 | 0.124276 |

Метрика «узлов» — длина `visited_nodes`; событий `graph.node` в логе больше,
потому что узел после `interrupt()` ре-исполняется с начала (S08), а
`visited_nodes` фиксирует визит один раз. Суммарная стоимость шести прогонов —
**0.690374 руб.** (q4 — 0 ₽, до плана).

Маршруты дословно (строка «маршрут» из лога):

```text
q1: resolve_access -> clarify -> clarify -> plan_joins -> build_skeleton -> generate_sql
    -> validate_sql -> check_cost -> execute_sql -> compact_result -> interpret_result
q2: resolve_access -> clarify -> clarify -> plan_joins -> build_skeleton -> generate_sql
    -> validate_sql -> check_cost -> execute_sql -> compact_result -> interpret_result
q3: resolve_access -> clarify -> plan_joins -> build_skeleton -> generate_sql
    -> validate_sql -> check_cost -> execute_sql -> compact_result -> interpret_result
q4: resolve_access -> clarify -> clarify -> plan_joins -> clarify -> plan_joins
    -> clarify
q5: resolve_access -> clarify -> clarify -> plan_joins -> build_skeleton -> generate_sql
    -> validate_sql -> check_cost -> execute_sql -> compact_result -> interpret_result
q6: resolve_access -> clarify -> clarify -> plan_joins -> build_skeleton -> generate_sql
    -> validate_sql -> check_cost -> execute_sql -> compact_result -> interpret_result
```

q3 идёт одним чистым маршрутом (10 узлов, классификатор `unambiguous`);
q1/q2/q5/q6 добавляют второй визит `clarify` после `interrupt()` (11 узлов);
q4 заканчивается на гварде `clarify` — терминал по потолку раундов, без вопроса
и без обращения к БД.

## 2. q1: clarify, две таблицы и одна генерация

Классификатор спрашивает, что считать позицией заказа; ответ пользователя
попадает в `rewritten_question`, планер выбирает две таблицы, генерация проходит
валидатор с первого раза:

```text
clarify.verdict: {"user_id": "u_logist", "outcome": "clarify", "assumptions": 0}
CLARIFY: «Уточните, что считать «позициями» в заказе: количество строк-позиций
  или суммарное количество единиц товара (quantity)?»
  -> автоответ «Число строк-позиций в заказе — COUNT строк таблицы order_items,
     за всё время»
plan_joins.verdict: {"user_id": "u_logist", "outcome": "plan", "graph_version": 263,
  "candidate_tables": ["order_items", "orders", "customers"],
  "hit_edge_ids": ["e_orders_items"], "entity_tables": ["order_items", "orders"],
  "ambiguous": false, "entity_resolution_error": null}
generate_sql.verdict: {"outcome": "sql", "llm_calls": 1, "escalated": false, "degradations": 0, "tables": 2}
validate_sql.verdict: {"outcome": "ok", "issues_count": 0, "enforced_limit": 1000}
interpret.verdict: {"outcome": "answer", "incomplete": false, "llm_calls": 1,
  "row_count": 400, "cost_rub": 0.126529, "truncated": false, "approximate": false}
```

`retry_count = 0`, итог — `done`. SQL собран кодом по скелету, джойн — из плана
(`e_orders_items`), `LIMIT 1000` дописан валидатором:

```sql
SELECT orders.order_id, COUNT(order_items.order_item_id) AS items_count
FROM order_items
INNER JOIN orders ON order_items.order_id = orders.order_id
GROUP BY orders.order_id
ORDER BY orders.order_id LIMIT 1000
```

Ответ:

```text
В каждом заказе, содержащем хотя бы одну позицию, от 1 до 4 позиций: в среднем
2,5 позиции на заказ. Всего по 400 заказам учтено 1000 позиций. Заказы без
позиций в расчёт не попадают, поэтому характеристика относится только к заказам
с товарами; результат полный, без усечения.
```

`usage_notes`: «агрегация поверх ребра только с предагрегацией в CTE
(fanout_guard, ADR-004)». Планер получил три кандидата, скелет собрался из двух
таблиц (`order_items`, `orders`) — состав скелета определяет код
`build_skeleton`, не модель.

## 3. q3: валидация и исполнение

Классификатор фиксирует четыре допущения, планер выбирает `orders + campaigns`,
генерация проходит валидатор с первого раза:

```text
clarify.verdict: {"user_id": "u_logist", "outcome": "unambiguous", "assumptions": 4}
plan_joins.verdict: {"user_id": "u_logist", "outcome": "plan", "graph_version": 263,
  "candidate_tables": ["orders", "campaigns"], "hit_edge_ids": [],
  "entity_tables": ["campaigns"], "ambiguous": false, "entity_resolution_error": null}
generate_sql.verdict: {"outcome": "sql", "llm_calls": 1, "escalated": false, "degradations": 0, "tables": 2}
validate_sql.verdict: {"outcome": "ok", "issues_count": 0, "enforced_limit": 1000}
interpret.verdict: {"outcome": "answer", "incomplete": false, "llm_calls": 2,
  "row_count": 6, "cost_rub": 0.220833, "truncated": false, "approximate": false}
```

`retry_count = 0`, итог — `done`. `interpret_result` сделал два LLM-вызова:
первый ответ завершился без вызова инструмента (`finish_reason=stop`), повтор
вернул валидный tool call — это внутренний M1-ретрай интерпретатора, а не
FSM-ретрай (`retry_count=0`). SQL и ответ:

```sql
SELECT campaigns.name AS campaign,
       SUM(CASE WHEN orders.status IN ('paid', 'shipped') THEN orders.total ELSE 0 END) AS revenue
FROM orders
INNER JOIN campaigns ON orders.campaign_id = campaigns.campaign_id
WHERE (orders.order_date >= CAST('2026-01-01' AS DATE)
       AND orders.order_date <= CAST('2026-12-31' AS DATE))
GROUP BY campaigns.campaign_id, campaigns.name
ORDER BY revenue DESC LIMIT 1000
```

```text
За 2026 год выручка по кампаниям (оплаченные и отгруженные заказы) составила
253 469 ₽ суммарно. Лидеры: Back to School — 91 427 ₽, Partner Week — 67 447 ₽,
Black November — 55 685 ₽, Spring Sale — 38 910 ₽; Winter Warmup и Autumn Promo
дали по 0 ₽ (в кампаниях нет оплаченных/отгруженных заказов за период).

Важные оговорки: в расчёт попали только заказы, привязанные к кампании, — заказы
с пустым campaign_id (вне рекламных кампаний) в выборку не вошли, поэтому это
выручка «приписанная кампаниям», а не вся выручка за 2026 год. Кроме того,
привязка к кампании трактуется как first-touch (первый заказ клиента из
ads-кампании); надёжность идентификатора кампании гарантирована только с марта
2026, поэтому январско-февральские заказы могут быть отнесены менее точно.
Данные не усечены и не приблизительны.
```

В `usage_notes` ответа дошло предупреждение ребра `e_campaigns_orders`:
«`NULL campaign_id` — заказы вне кампаний, INNER JOIN их молча теряет
(ADR-006 §4.7)» и замечание про надёжность атрибуции с марта 2026 года.
Ветка `validate_sql → diagnose_error → generate_sql` на этом прогоне не
срабатывала; она покрыта юнит-тестами и прежними снимками.

## 4. q5: clarify, план и одна генерация (u_hr)

Уточнение о том, что считать премией, ответ пользователя, затем одна генерация
и успешная валидация:

```text
clarify.verdict: {"user_id": "u_hr", "outcome": "clarify", "assumptions": 1}
CLARIFY: «Что именно считать: количество начисленных премий (число записей) или
  общую сумму выплат в 2026 году?»
  -> автоответ «Количество премий — число записей в bonuses — за 2026 год»
plan_joins.verdict: {"user_id": "u_hr", "outcome": "plan", "graph_version": 263,
  "candidate_tables": ["bonuses", "employees"],
  "hit_edge_ids": ["e_employees_bonuses"], "entity_tables": ["bonuses", "employees"],
  "ambiguous": false, "entity_resolution_error": null}
generate_sql.verdict: {"outcome": "sql", "llm_calls": 1, "escalated": false, "degradations": 0, "tables": 2}
validate_sql.verdict: {"outcome": "ok", "issues_count": 0, "enforced_limit": 1000}
interpret.verdict: {"outcome": "answer", "incomplete": false, "llm_calls": 1,
  "row_count": 1, "cost_rub": 0.099826, "truncated": false, "approximate": false}
```

`plan_joins` не вызывал LLM: единственный путь `bonuses ↔ employees`, ранжировать
нечего. `retry_count = 0`, итог — `done`:

```sql
SELECT COUNT(bonuses.bonus_id) AS bonus_count
FROM bonuses
LEFT JOIN employees ON bonuses.employee_id = employees.employee_id
WHERE (bonuses.period LIKE '2026%') LIMIT 1000
```

```text
В 2026 году сотрудникам начислено 7 премий — это общее количество премиальных
записей с периодом 2026 года (7 записей, в среднем 7 на строку результата, т.е.
одна строка-агрегат). Данные полные: усечения и приближений нет.

Важно учитывать: LEFT JOIN с сотрудниками не меняет результат, так как считается
количество именно премиальных записей (bonus_id), поэтому 7 — это число премий,
а не обязательно число уникальных сотрудников-получателей. Кроме того, премии
есть не у всех сотрудников, так что по этому числу нельзя судить о доле
премированных; для ответа «сколько сотрудников получили премию» нужен подсчёт по
DISTINCT employee_id.
```

`usage_notes`: «LEFT JOIN … IS NULL — „не был премирован“; bonuses не у всех
сотрудников». На снимке S99041 здесь был один ретрай; текущий прогон прошёл с
первого раза.

## 5. q6: clarify, EntityResolver и план из 4 таблиц

Классификатор уточняет статус заказов, пользователь отвечает; `EntityResolver`
(S99042) по явным сущностям вопроса (`товары`, `клиенты`) добавляет
`products`/`customers` в кандидаты, граф достраивает путь
`customers → orders → order_items → products`:

```text
clarify.verdict: {"user_id": "u_logist", "outcome": "clarify", "assumptions": 4}
CLARIFY: «Учитывать ли при подборе товаров все заказы, включая
  отменённые/возвращённые, или только фактически доставленные (оплаченные)?»
  -> автоответ «Список наименований товаров с количеством проданных единиц, за 2026 год»
plan_joins.verdict: {"user_id": "u_logist", "outcome": "plan", "graph_version": 263,
  "candidate_tables": ["orders", "customers", "products"], "hit_edge_ids": [],
  "entity_tables": ["customers", "products"], "ambiguous": false,
  "entity_resolution_error": null}
generate_sql.verdict: {"outcome": "sql", "llm_calls": 1, "escalated": false, "degradations": 0, "tables": 4}
validate_sql.verdict: {"outcome": "ok", "issues_count": 0, "enforced_limit": 1000}
interpret.verdict: {"outcome": "answer", "incomplete": false, "llm_calls": 1,
  "row_count": 30, "cost_rub": 0.124276, "truncated": false, "approximate": false}
```

`retry_count = 0`, итог — `done`. SQL — соединение четырёх таблиц с фильтром
`country = 'RU'` и 2026 год, `SUM(order_items.quantity)` по товарам:

```sql
SELECT products.name AS product_name, SUM(order_items.quantity) AS quantity_sold
FROM customers
INNER JOIN orders ON customers.customer_id = orders.customer_id
INNER JOIN order_items ON orders.order_id = order_items.order_id
INNER JOIN products ON order_items.product_id = products.product_id
WHERE (customers.country = 'RU'
       AND orders.order_date >= CAST('2026-01-01' AS DATE)
       AND orders.order_date <= CAST('2026-12-31' AS DATE))
GROUP BY products.product_id, products.name
ORDER BY quantity_sold DESC LIMIT 1000
```

```text
В 2026 году клиенты из РФ покупали 30 наименований товаров — суммарно 799 единиц
(в среднем 26,6 шт. на товар, от 18 до 35 шт.). Лидеры по объёму: Product 9,
Product 26, Product 3 и Product 20 — по 35 проданных единиц каждый; далее идут
Product 14, Product 27 и Product 21 (по 33), Product 8, Product 15 и Product 2
(по 32). Самые низкие позиции в списке — Product 29 (24 шт.) и Product 5, 22, 28
(по 25 шт.).

Данные полные: результат не усечён и не приблизительный, в выборку попали все
товары, покупавшиеся этой группой клиентов в указанный период. Названия товаров
в выгрузке обезличены (Product N), поэтому конкретные товарные категории по
этому результату не определить.
```

Шум retrieval не исключается (D-026/D-040): `search` вызывается без `doc_kinds`,
шумовые документы остаются в top-8, но `_candidate_tables` их пропускает. До
S99042 retrieval не поднимал `products`/`order_items` в top-8, и q6 честно
отвечал оговоркой по двум таблицам `orders + customers` (старый снимок —
`.harness/v4-run/prev-s99043/q6_four_table_try.log`); после S99042 план стал
четырёхтабличным, ответ содержит товары и количество.

## 5а. q8 после S99043 (BL-99056)

Дополнительный контроль качества (не один из шести вопросов ДЗ): q8
«Выручка и число заказов по месяцам 2026 года» (`u_analyst`). Шум retrieval не
исключается; глоссарий-документ даёт в кандидаты только якорную таблицу
совпавшего термина, несовпавший термин не даёт ничего; в payload ранжировщика
добавлен `fanout_guard`; clarify-промпт требует уточнять равнозначные трактовки
метрик.

```text
plan_joins.verdict: {"outcome": "plan", "candidate_tables": ["orders"],
  "hit_edge_ids": [], "entity_tables": ["orders"], "ambiguous": false,
  "entity_resolution_error": null}
clarify.verdict: {"outcome": "ambiguous", "question": "…статусам paid/shipped?…"}
generate_sql.verdict: {"outcome": "sql", "llm_calls": 1, "tables": 1}
validate_sql.verdict: {"outcome": "ok", "issues_count": 0, "enforced_limit": 1000}
interpret.verdict: {"outcome": "answer", "incomplete": false, "row_count": 3}
```

Изолированный q8 `--only q8`: 3/3 PASS (0.1270 / 0.1421 / 0.1169 ₽); SQL считает
выручку и число заказов условным агрегатом по одной таблице `orders`
(`SUM(CASE WHEN status IN ('paid','shipped') THEN total ...)`,
`COUNT(DISTINCT CASE ...)`). Полный mini-eval на этом дереве — **12/12 (100%)**:
1.1367 ₽ / 151.92 с, повторно 1.1390 ₽ / 173.6 с и 1.0852 ₽ / 148.8 с; q8 PASS
с эталонными 112 578/117, 101 164/105, 46 156/45 (итого 259 898/267),
`.harness/eval/mini-eval/s99043-full-report.json`/`.md` и `report.json`/`.md`.
`make bench-retrieval` без смысловых изменений (dense/hybrid 14/14; identifier
13/16 vs 16/16; MRR/nDCG 0.559/0.599 vs 0.797/0.840).

## 6. Clarify: пауза, резюме и ответ в план (D-044)

Пауза (`q5`): вопрос про премии → `interrupt()` → сессия в Valkey
(`thread_id` в логе, TTL 600 s) → автоответ «Количество премий — число записей
в bonuses — за 2026 год» → **тот же** прогон продолжается: `clarify` ×2 в
маршруте (второй визит — резюме), затем планер. `llm_calls` в `clarify` — 1:
второй визит не повторяет классификацию.

Второй пример (`q2`) показывает D-044 в действии. Классификатор спрашивает,
что считать товарами, ответ — «Суммарное количество проданных единиц
(SUM quantity) с разбивкой по товарам, за 2026 год». Планер получает
`rewritten_question` (исходный вопрос + ответ) и строит план из четырёх таблиц:

```text
clarify.verdict: {"user_id": "u_logist", "outcome": "clarify", "assumptions": 3}
CLARIFY: «Уточните, что считать «товарами»: суммарное количество проданных
  единиц (сумма количеств в позициях заказов) или количество различных товаров
  (SKU)?»
  -> автоответ «Суммарное количество проданных единиц (SUM quantity) с разбивкой
     по товарам, за 2026 год»
plan_joins.verdict: {"outcome": "plan", "graph_version": 263,
  "candidate_tables": ["orders", "customers", "order_items", "campaigns", "products"],
  "hit_edge_ids": [], "entity_tables": ["customers", "products"],
  "ambiguous": false, "entity_resolution_error": null}
generate_sql.verdict: {"outcome": "sql", "llm_calls": 1, "escalated": false,
  "degradations": 0, "tables": 4}
validate_sql.verdict: {"outcome": "ok", "issues_count": 0, "enforced_limit": 1000}
interpret.verdict: {"outcome": "answer", "incomplete": false, "llm_calls": 1,
  "row_count": 30, "cost_rub": 0.11891, "truncated": false, "approximate": false}
```

Ответ на уточнение дошёл до планера: `plan_joins` не вызывал LLM (цепочка
путей однозначна), а `EntityResolver` добавил `customers`/`products`; план —
`customers → orders → order_items → products`, SQL:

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

```text
Клиентам из РФ за 2026 год продано 799 единиц товара — это 30 различных
товарных позиций (по каждой из них зафиксирован хотя бы один проданный
экземпляр). Выборка полная: лимит в 1000 строк не был достигнут, усечения нет,
данные точные.

Продажи распределены довольно ровно: максимум — 35 шт. на товар (Product 9,
Product 26, Product 3, Product 20), среднее по позиции — около 26,6 шт.,
минимум — 18 шт. В верхней части списка также Product 14, Product 27 и Product 21
с 33 шт. каждая.
```

`row_count=30`; `usage_notes`: `fanout_guard` и критерий «новый клиент» по
`customers.created_at`. В этом прогоне нет FSM-ретраев и эскалации — одна
генерация.

## 7. Права и граф (и терминал уточнений)

Снапшот графа один на все прогоны (5 рёбер), `graph_version` пинится в state
вместе с планом:

```text
graph_version=263 plan_graph_version=263          # q1, q2, q3, q5, q6
topology=['bonuses / employees', 'campaigns / orders', 'customers / orders',
          'order_items / orders', 'order_items / products']
paths ['bonuses', 'employees']: [{'tables': ['bonuses', 'employees'], 'rel_ids': ['e_employees_bonuses'], 'total_weight': 1.0}]
semantics e_employees_bonuses: сотрудник получил премию (или нет) | usage=LEFT JOIN … IS NULL — «не был премирован»
semantics e_campaigns_orders: заказ атрибутирован кампании | usage=… NULL campaign_id — заказы вне кампаний, INNER JOIN их молча теряет
```

ACL — в самом запросе к графу (`allowed_tables` в Cypher), deny-by-default:
одна и та же пара глазами разных пользователей даёт разные пути.

```text
acl allowed_current (u_hr):     bonuses<->employees -> [['e_employees_bonuses']]
acl allowed_current (u_logist): bonuses<->employees -> []
acl allowed_all_hr:             bonuses<->employees -> [['e_employees_bonuses']]
```

**Терминал уточнений (q4).** u_logist спрашивает про премии: в его мире таблиц
`employees`/`bonuses` не существует, классификатор уточняет, планер не находит
кандидатов, ребро `plan_joins → clarify` возвращает в уточнение. Гвард считает
**полученные ответы** и после второго не задаёт третий вопрос:

```text
clarify.verdict: {"user_id": "u_logist", "outcome": "clarify", "assumptions": 0}
CLARIFY 1: «Подскажите, пожалуйста, где учитываются премии и что именно считать
  премией (например, конкретный тип/вид начисления сотруднику)?»
  -> автоответ «Таблиц сотрудников и премий у меня нет — ответь, что данные недоступны»
plan_joins.verdict: {"outcome": "clarify", "graph_version": 0, "candidate_tables": [],
  "hit_edge_ids": [], "entity_tables": [], "ambiguous": false,
  "entity_resolution_error": null}
CLARIFY 2: «Уточните, о каких сущностях речь: в базе знаний не нашлось релевантных
  таблиц для вопроса «Сколько премий получили сотрудники в 2026 году?; уточнение:
  Таблиц сотрудников и премий у меня нет — ответь, что данные недоступны»»
  -> автоответ «Таблиц сотрудников и премий у меня нет — ответь, что данные недоступны»
plan_joins.verdict: {"outcome": "clarify", "graph_version": 0, "candidate_tables": [],
  "hit_edge_ids": [], "entity_tables": [], "ambiguous": false,
  "entity_resolution_error": null}
# третий визит clarify: rounds=2 → вопроса нет
outcome=clarification, retry_count=0, budget={"llm_calls": 1, "rub": 0.0}
error={"class": "clarify_rounds_exhausted",
       "message": "уточнение не удалось за 2 раунда — переформулируйте вопрос"}
```

Прогон завершён самим FSM за 7 узлов и **один** LLM-вызов (классификатор на
первом визите). Чужих имён в пользовательском тексте нет: в состоянии прогона
`employees|bonuses` встречается 0 раз — все вхождения в логе принадлежат
диагностическим строкам пробы ACL (`acl allowed_*: bonuses<->employees`).

## 8. Память в прогоне: выдача retrieval и сборка промпта

Ролевой retrieval — та же функция `collect_role_context`, которую вызывает
`generate_sql`: три поиска по видам (глоссарий, связи, примеры) плюс
детерминированная выборка DDL по таблицам скелета. Ниже проба снята **до**
прогона, чтобы видеть ровно тот вход, из которого узел собирает промпт
(q5, `bonuses` + `employees`):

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
(`rel:e_employees_bonuses`, `graph_version=263`), сессия (`clarify` пауза/резюме
с сохранёнными капами — в q5 после резюме счётчик продолжился, а не обнулился:
`clarify` 1 + `generate_sql` 1 + `interpret_result` 1 = 3).

## 9. Инструмент run_sql

Исполнитель один — `PostgresExecutor`: в него ходят и FSM-узел `execute_sql`, и
`RunSqlTool` тул-контура. Гарантии общие: роль `agent_ro`, `LIMIT 1000`
принудительно, timeout 30 s, RLS по `app.user_id`. Что реально исполнилось
(из ответов, `row_count`):

| Прогон | SQL, дошедший до БД | Строк |
|---|---|---|
| q1 | `order_items ⋈ orders`, `COUNT(order_items.order_item_id)`, `GROUP BY orders.order_id` | 400 |
| q2 | `customers ⋈ orders ⋈ order_items ⋈ products`, `SUM(quantity)`, фильтр РФ + 2026 | 30 |
| q3 | `orders ⋈ campaigns`, `SUM(CASE ... paid/shipped ...)` , `GROUP BY campaigns` | 6 |
| q5 | `bonuses LEFT JOIN employees`, `COUNT(bonuses.bonus_id)`, `period LIKE '2026%'` | 1 |
| q4 | не исполнялся: `clarification` до плана | — |
| q6 | `customers ⋈ orders ⋈ order_items ⋈ products`, `SUM(quantity)`, фильтр РФ + 2026 | 30 |

В q6 SQL содержит товары (`products.name`) и позиции заказов: план из 4 таблиц
собран через `EntityResolver` и граф; в q4 SQL в state `null` — до
`generate_sql` прогон не дошёл.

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
| q3 | 1 | 1 | 1 | — | 2 | — | 5 |
| q4 | 1 | — | — | — | — | — | 1 |
| q5 | 1 | — | 1 | — | 1 | — | 3 |
| q6 | 1 | — | 1 | — | 1 | — | 3 |

Сверка: `count(llm.complete)` в трейсе совпадает с `budget_used.llm_calls` во
всех шести прогонах (4/3/5/1/3/3) — учёт узлов сходится с расчётом гварда.
Ни один прогон не вышел за 10; максимум — 5 (q3: два вызова
`interpret_result`, первый без tool call). На этом снимке `retry_count=0` у
всех шести вопросов, `diagnose_error`/`degrade` не вызывались. В прошлом
локальном снимке S99039 (`.harness/v4-run/prev-s99040/`) было до 9 вызовов и
1–2 ретрая — это разница стенда/модели, а не превышение капа.

`plan_joins` зовёт LLM не на каждом визите: при единственной цепочке путей
ранжировать нечего (q2/q5/q6 — 0 вызовов; q4 — 0, потому что кандидатов нет;
q1/q3 — по одному). Поэтому «1 вызов на визит» считать нельзя — метрика берётся
из трейса.

Остальные предохранители видны косвенно: `retry_count` растёт только через
гейты (`retry_generate_sql`) — на этом снимке не вырос ни разу; `recursion_limit=50`
не сработал (максимум 11 узлов), потолок раундов уточнений сработал ровно один
раз — q4.

## 11. Что проверено тестами

```bash
uv run pytest src/tests/unit/test_graph.py -q               # рёбра, гейты, терминалы, гварды, потолок раундов
uv run pytest src/tests/unit/test_clarify.py -q             # interrupt/resume, TTL, гвард раундов
uv run pytest src/tests/unit/test_budget_invariant.py -q    # факт ≤ кап для пяти LLM-узлов (D-043/D-046)
uv run pytest src/tests/unit/test_valkey_checkpointer.py -q # allowlist serde сессии
uv run pytest src/tests/unit/test_plan_joins.py -q          # план по графу, пины версии, rewritten_question, однотабличные планы
uv run pytest src/tests/unit/test_generate_sql.py -q        # адаптивный лимит вызовов визита, 5 полей скелета (с having)
uv run pytest src/tests/unit/test_interpret.py -q           # компакт → промпт (Decimal/date)
uv run pytest src/tests/unit/test_run_sql_tool.py -q        # границы инструмента
uv run pytest src/tests/unit/test_mini_eval.py -q           # парсер/скоринг mini-eval
```

Живые прогоны выше дополняют юнит-уровень: тесты проверяют рёбра по флагам,
прогоны — что флаги реально выставляются моделью и граф доходит до терминала.
Полный контур — `make check`: на этом дереве **1114 тестов зелёные** (S99043 +
S99042 + mini-eval), плюс self-tests ритуальных скриптов (29 passed);
`make mini-eval` — **12/12 (100%)**, 1.0852 ₽, 148.8 с на последнем прогоне.
