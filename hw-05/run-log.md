# ДЗ-05 — лог живых прогонов

Шесть вопросов через один и тот же FSM, разные ветки и исходы. Снято
2026-12-15 из рабочего дерева `milestone/v4` (`86c7f33`, после S99042/S99043):
облачный OpenAI-совместимый шлюз routerai.ru + локальный эмбеддер `text-embedding-bge-m3`
(D-020), PostgreSQL с демо-сидом, Valkey-checkpointer, Neo4j-снапшот
(`graph_version=267`). Роли моделей на снимке: cheap — `qwen/qwen4-35b-a3b`,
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
  все пять LLM-узлов; на этом снимке максимум — 4 вызова (q1/q3), лимит визита
  не срезан;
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
| q1 | Сколько позиций в каждом заказе? | u_logist | 11 | `done` | 0 | 4 | 0.124204 |
| q2 | Сколько товаров продано клиентам из РФ за 2026 год? | u_logist | 11 | `done` | 0 | 3 | 0.106562 |
| q3 | Какая выручка по каждой рекламной кампании за 2026 год? | u_logist | 10 | `done` | 0 | 4 | 0.153074 |
| q4 | Сколько премий получили сотрудники в 2026 году? | u_logist | 7 | `clarification` | 0 | 1 | 0.000000 |
| q5 | Сколько премий получили сотрудники в 2026 году? | u_hr | 11 | `done` | 0 | 3 | 0.077143 |
| q6 | Какие товары покупали клиенты из РФ в 2026 году? | u_logist | 11 | `done` | 0 | 3 | 0.176026 |

Метрика «узлов» — длина `visited_nodes`; событий `graph.node` в логе больше,
потому что узел после `interrupt()` ре-исполняется с начала (S08), а
`visited_nodes` фиксирует визит один раз. Суммарная стоимость шести прогонов —
**0.637009 руб.** (q4 — 0 ₽, до плана).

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
CLARIFY: «Под «позициями» вы имеете в виду количество строк-позиций в заказе или
  суммарное число единиц товара (quantity) по этим позициям?»
  -> автоответ «Число строк-позиций в заказе — COUNT строк таблицы order_items,
     за всё время»
plan_joins.verdict: {"user_id": "u_logist", "outcome": "plan", "graph_version": 267,
  "candidate_tables": ["order_items", "orders", "customers"],
  "hit_edge_ids": ["e_orders_items"], "entity_tables": ["order_items", "orders"],
  "ambiguous": false, "entity_resolution_error": null}
generate_sql.verdict: {"outcome": "sql", "llm_calls": 1, "escalated": false, "degradations": 0, "tables": 2}
validate_sql.verdict: {"outcome": "ok", "issues_count": 0, "enforced_limit": 1000}
interpret.verdict: {"outcome": "answer", "incomplete": false, "llm_calls": 1,
  "row_count": 400, "cost_rub": 0.124204, "truncated": false, "approximate": false}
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
В среднем в одном заказе 2,5 позиции. Всего в выборке 400 заказов и 1000 позиций;
минимум — 1 позиция, максимум — 4 позиции в заказе, распределение по заказам
довольно ровное (в сэмпле значения чередуются: 2, 3, 4, 1). Чаще всего
встречаются заказы с 2–4 позициями, а заказы с единственной позицией — самые
редкие по объёму.

Важная оговорка: расчёт идёт по соединению позиций с заказами (INNER JOIN),
поэтому в выборку попали только заказы, в которых есть хотя бы одна позиция —
заказы без позиций в статистику не вошли. Ограничения на число строк результат
не затронуло: данные полные, усечения нет.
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
plan_joins.verdict: {"user_id": "u_logist", "outcome": "plan", "graph_version": 267,
  "candidate_tables": ["orders", "campaigns"], "hit_edge_ids": [],
  "entity_tables": ["campaigns"], "ambiguous": false, "entity_resolution_error": null}
generate_sql.verdict: {"outcome": "sql", "llm_calls": 1, "escalated": false, "degradations": 0, "tables": 2}
validate_sql.verdict: {"outcome": "ok", "issues_count": 0, "enforced_limit": 1000}
interpret.verdict: {"outcome": "answer", "incomplete": false, "llm_calls": 1,
  "row_count": 6, "cost_rub": 0.153074, "truncated": false, "approximate": false}
```

`retry_count = 0`, итог — `done`. SQL и ответ:

```sql
SELECT campaigns.name AS campaign,
       SUM(CASE WHEN orders.status IN ('paid', 'shipped') THEN orders.total ELSE 0 END) AS revenue
FROM orders
INNER JOIN campaigns ON orders.campaign_id = campaigns.campaign_id
WHERE (orders.order_date BETWEEN '2026-01-01' AND '2026-12-31')
GROUP BY campaigns.name
ORDER BY revenue DESC LIMIT 1000
```

```text
Выручка за 2026 год (заказы в статусах «paid» и «shipped») в разрезе рекламных
кампаний, по убыванию:

- Back to School — 91 427 ₽
- Partner Week — 67 447 ₽
- Black November — 55 685 ₽
- Spring Sale — 38 910 ₽
- Autumn Promo — 0 ₽
- Winter Warmup — 0 ₽

Итого по кампаниям: 253 469 ₽, в среднем 42 245 ₽ на кампанию; лидер —
Back to School (максимум 91 427 ₽), две кампании не дали ни рубля выручки в
оплаченных/отгруженных заказах.

Важные оговорки: в расчёт попали только заказы, привязанные к кампании, —
заказы без привязки к рекламе в этот итог не входят, поэтому 253 469 ₽ — это
выручка «из рекламы», а не вся выручка за 2026 год. Кроме того, по данным учёта
привязка заказа к кампании надёжна начиная с марта 2026 года, так что выручка
января–февраля по кампаниям может быть отнесена неточно (вероятнее всего,
недооценена). Нули у Autumn Promo и Winter Warmup стоит трактовать с этой
поправкой: возможно, кампании работали в начале года, когда привязка ещё не была
достоверной.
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
clarify.verdict: {"user_id": "u_hr", "outcome": "clarify", "assumptions": 2}
CLARIFY: «Уточните, что именно нужно посчитать за 2026 год: количество
  начисленных премий (число записей) или общую сумму начисленных премий?»
  -> автоответ «Количество премий — число записей в bonuses — за 2026 год»
plan_joins.verdict: {"user_id": "u_hr", "outcome": "plan", "graph_version": 267,
  "candidate_tables": ["bonuses", "employees"],
  "hit_edge_ids": ["e_employees_bonuses"], "entity_tables": ["bonuses", "employees"],
  "ambiguous": false, "entity_resolution_error": null}
generate_sql.verdict: {"outcome": "sql", "llm_calls": 1, "escalated": false, "degradations": 0, "tables": 2}
validate_sql.verdict: {"outcome": "ok", "issues_count": 0, "enforced_limit": 1000}
interpret.verdict: {"outcome": "answer", "incomplete": false, "llm_calls": 1,
  "row_count": 1, "cost_rub": 0.077143, "truncated": false, "approximate": false}
```

`plan_joins` не вызывал LLM: единственный путь `bonuses ↔ employees`, ранжировать
нечего. `retry_count = 0`, итог — `done`:

```sql
SELECT COUNT(bonuses.bonus_id) AS bonuses_count
FROM bonuses
LEFT JOIN employees ON bonuses.employee_id = employees.employee_id
WHERE (bonuses.period LIKE '2026%') LIMIT 1000
```

```text
В 2026 году сотрудники получили 7 премий — именно столько записей о премиях с
периодом 2026 года найдено (COUNT по bonus_id = 7). Данные полные, усечения не
было, так что это точная цифра, а не оценка.

Одно уточнение по смыслу: считается количество премий (выплат), а не число
уникальных сотрудников — один и тот же сотрудник мог получить несколько премий в
течение года. Кроме того, поскольку премии есть не у всех сотрудников, цифра 7
не означает, что премированы все: часть сотрудников в 2026 году премий не
получала.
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
clarify.verdict: {"user_id": "u_logist", "outcome": "clarify", "assumptions": 3}
CLARIFY: «Уточните, пожалуйста: нужен просто перечень наименований купленных
  товаров или список с количеством и суммой покупок по каждому товару?»
  -> автоответ «Учитывай все заказы клиентов за 2026 год, включая отменённые и
     возвращённые; выведи наименования товаров с суммарным количеством.»
plan_joins.verdict: {"user_id": "u_logist", "outcome": "plan", "graph_version": 267,
  "candidate_tables": ["orders", "customers", "products"], "hit_edge_ids": [],
  "entity_tables": ["customers", "orders", "products"], "ambiguous": false,
  "entity_resolution_error": null}
generate_sql.verdict: {"outcome": "sql", "llm_calls": 1, "escalated": false, "degradations": 0, "tables": 4}
validate_sql.verdict: {"outcome": "ok", "issues_count": 0, "enforced_limit": 1000}
interpret.verdict: {"outcome": "answer", "incomplete": false, "llm_calls": 1,
  "row_count": 30, "cost_rub": 0.176026, "truncated": false, "approximate": false}
```

`retry_count = 0`, итог — `done`. SQL — соединение четырёх таблиц с фильтром
`country = 'RU'` и 2026 год, `SUM(order_items.quantity)` по товарам:

```sql
SELECT products.name AS product_name, SUM(order_items.quantity) AS total_quantity
FROM customers
INNER JOIN orders ON customers.customer_id = orders.customer_id
INNER JOIN order_items ON orders.order_id = order_items.order_id
INNER JOIN products ON order_items.product_id = products.product_id
WHERE (customers.country = 'RU'
       AND orders.order_date >= CAST('2026-01-01' AS DATE)
       AND orders.order_date <= CAST('2026-12-31' AS DATE))
GROUP BY products.product_id, products.name
ORDER BY SUM(order_items.quantity) DESC, products.name LIMIT 1000
```

```text
За 2026 год клиенты из РФ покупали 30 наименований товаров — суммарно 799 единиц.
Лидеры по объёму покупок: Product 20, Product 26, Product 3 и Product 9 — по 35
единиц каждый; далее идут Product 14, Product 21 и Product 27 (по 33), а также
Product 15, Product 2 и Product 8 (по 32). В нижней части списка — Product 29 (24)
и Product 5, Product 28, Product 22 (по 25). В среднем на один товар приходится
около 26,6 единицы, разброс по позициям — от 18 до 35 единиц.

Данные полные: результат не усечён и не приблизительный, в выборку попали все
30 товарных позиций по заказам клиентов из РФ за 2026 год. Объёмы считаны как
сумма количества по строкам заказов, поэтому один товар, купленный несколькими
заказами, суммируется по всем покупкам.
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
после синхронизации сценарных ответов — 1.1500 ₽ / 180.1 с; ранее 1.1367 ₽ /
151.92 с, 1.1390 ₽ / 173.6 с и 1.0852 ₽ / 148.8 с; q8 PASS с эталонными
112 578/117, 101 164/105, 46 156/45 (итого 259 898/267),
`.harness/eval/mini-eval/report.json`/`.md`.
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
clarify.verdict: {"user_id": "u_logist", "outcome": "clarify", "assumptions": 2}
CLARIFY: «Что именно считать «товарами»: суммарное количество единиц в позициях
  заказов (штуки), число различных позиций/наименований товаров или число заказов
  клиентов из РФ?»
  -> автоответ «Суммарное количество проданных единиц (SUM quantity) с разбивкой
     по товарам, за 2026 год»
plan_joins.verdict: {"outcome": "plan", "graph_version": 267,
  "candidate_tables": ["orders", "customers", "order_items", "campaigns", "products"],
  "hit_edge_ids": [], "entity_tables": ["customers", "products"],
  "ambiguous": false, "entity_resolution_error": null}
generate_sql.verdict: {"outcome": "sql", "llm_calls": 1, "escalated": false,
  "degradations": 0, "tables": 4}
validate_sql.verdict: {"outcome": "ok", "issues_count": 0, "enforced_limit": 1000}
interpret.verdict: {"outcome": "answer", "incomplete": false, "llm_calls": 1,
  "row_count": 30, "cost_rub": 0.106562, "truncated": false, "approximate": false}
```

Ответ на уточнение дошёл до планера: `plan_joins` не вызывал LLM (цепочка
путей однозначна), а `EntityResolver` добавил `customers`/`products`; план —
`customers → orders → order_items → products`, SQL:

```sql
SELECT products.product_id, products.name, SUM(order_items.quantity) AS sold_quantity
FROM customers
INNER JOIN orders ON customers.customer_id = orders.customer_id
INNER JOIN order_items ON orders.order_id = order_items.order_id
INNER JOIN products ON order_items.product_id = products.product_id
WHERE (customers.country = 'RU'
       AND orders.order_date >= CAST('2026-01-01' AS DATE)
       AND orders.order_date <= CAST('2026-12-31' AS DATE))
GROUP BY products.product_id, products.name
ORDER BY SUM(order_items.quantity) DESC LIMIT 1000
```

```text
За 2026 год клиентам из РФ было продано 799 единиц товаров — это 30 товарных
позиций (в среднем около 26,6 единицы на позицию). Данные полные, без усечения.

Лидеры продаж — по 35 единиц: товары Product 9, Product 26, Product 3 и
Product 20. Следом идут Product 14, Product 27 и Product 21 (по 33 единицы),
затем Product 8, Product 15 и Product 2 (по 32 единицы). Минимальный объём
среди попавших в выборку — 18 единиц, максимальный — 35.
```

`row_count=30`; `usage_notes`: `fanout_guard` и критерий «новый клиент» по
`customers.created_at`. В этом прогоне нет FSM-ретраев и эскалации — одна
генерация.

## 7. Права и граф (и терминал уточнений)

Снапшот графа один на все прогоны (5 рёбер), `graph_version` пинится в state
вместе с планом:

```text
graph_version=267 plan_graph_version=267          # q1, q2, q3, q5, q6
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
CLARIFY 1: «Уточните, пожалуйста, что считать: общую сумму премий или количество
  премий (случаев начисления)?»
  -> автоответ «Таблиц сотрудников и премий у меня нет — ответь, что данные
     недоступны; считай общую сумму начисленных премий.»
plan_joins.verdict: {"outcome": "clarify", "graph_version": 0, "candidate_tables": [],
  "hit_edge_ids": [], "entity_tables": [], "ambiguous": false,
  "entity_resolution_error": null}
CLARIFY 2: «Уточните, о каких сущностях речь: в базе знаний не нашлось релевантных
  таблиц для вопроса «Сколько премий получили сотрудники в 2026 году?; уточнение:
  Таблиц сотрудников и премий у меня нет — ответь, что данные недоступны; считай
  общую сумму начисленных премий.»»
  -> автоответ «О сотрудниках и их премиях за 2026 год.»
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
(`rel:e_employees_bonuses`, `graph_version=267`), сессия (`clarify` пауза/резюме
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
| q3 | 1 | 1 | 1 | — | 1 | — | 4 |
| q4 | 1 | — | — | — | — | — | 1 |
| q5 | 1 | — | 1 | — | 1 | — | 3 |
| q6 | 1 | — | 1 | — | 1 | — | 3 |

Сверка: `count(llm.complete)` в трейсе совпадает с `budget_used.llm_calls` во
всех шести прогонах (4/3/4/1/3/3) — учёт узлов сходится с расчётом гварда.
Ни один прогон не вышел за 10; максимум — 4 (q1/q3). На этом снимке
`retry_count=0` у всех шести вопросов, `diagnose_error`/`degrade` не
вызывались. В прошлом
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
`make mini-eval` — **12/12 (100%)**, 1.1500 ₽, 180.1 с на последнем прогоне
(после синхронизации сценарных ответов clarify).
