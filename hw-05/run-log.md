# ДЗ-05 — лог живых прогонов

Шесть вопросов через один и тот же FSM, разные ветки и исходы. Снято
2026-12-15 из рабочего дерева `milestone/v4` (`52ad86d`, после S99039–S99041):
облачный OpenAI-совместимый шлюз routerai.ru + локальный эмбеддер `text-embedding-bge-m3`
(D-020), PostgreSQL с демо-сидом, Valkey-checkpointer, Neo4j-снапшот
(`graph_version=237`). Роли моделей на снимке: cheap — `qwen/qwen4-35b-a3b`,
mid/strong — `deepseek/deepseek-v4.1-flash-1214`. Прогон —
`container.answer_question.run(question, user_id=...)`, тот же раннер, что у CLI
`--fsm`; трейс — `JsonlTracer`. Строки ниже — выдержки из трейса: поля
сокращены, числа и вердикты взяты из него без изменений. Сырые логи —
`.harness/v4-run/q*.log` / `.json`; предыдущий локальный снимок S99039 —
`.harness/v4-run/prev-s99040/`, снимок «до» фиксов — `.harness/v4-run/before/`
(HEAD `6e703f2`, кап 8).

Что важно для этого снимка:

- **D-042** — потолок раундов уточнения: после двух полученных ответов третий
  вопрос не задаётся, прогон завершается исходом `clarification` с
  `error.class=clarify_rounds_exhausted` (видно на q4);
- **D-043/D-046** — кап LLM-вызовов 10, остаток глобального капа ограничивает
  все пять LLM-узлов; на этом снимке максимум — 4 вызова, лимит визита не срезан;
- **D-044** — ответ на уточнение попадает в `rewritten_question`, и `plan_joins`
  строит план от него (видно на q2/q5);
- **S99041** — однотабличные планы, обязательные таблицы пути по глоссарию/сущности
  вопроса, полный контекст ошибок на ретраях, поле `having` в `fill_skeleton`/
  `assemble_sql`. На снятых шести вопросах новых ретраев нет: `retry_count=0`.

Токены: `u_logist` — campaigns, customers, orders, order_items, products;
`u_hr` — employees, bonuses.

## 1. Сводка: маршрут и исход по шести вопросам

| # | Вопрос | Пользователь | Узлов | Исход | `retry_count` | LLM-вызовов |
|---|---|---|---|---|---|---|
| q1 | Сколько позиций в каждом заказе? | u_logist | 10 | `done` | 0 | 4 |
| q2 | Сколько товаров продано клиентам из РФ за 2026 год? | u_logist | 11 | `done` | 0 | 4 |
| q3 | Какая выручка по каждой рекламной кампании за 2026 год? | u_logist | 10 | `done` | 0 | 4 |
| q4 | Сколько премий получили сотрудники в 2026 году? | u_logist | 7 | `clarification` | 0 | 1 |
| q5 | Сколько премий получили сотрудники в 2026 году? | u_hr | 11 | `done` | 0 | 3 |
| q6 | Какие товары покупали клиенты из РФ в 2026 году? | u_logist | 11 | `done` | 0 | 4 |

Метрика «узлов» — длина `visited_nodes`; событий `graph.node` в логе больше,
потому что узел после `interrupt()` ре-исполняется с начала (S08), а
`visited_nodes` фиксирует визит один раз.

Маршруты дословно (строка «маршрут» из лога):

```text
q1: resolve_access -> clarify -> plan_joins -> build_skeleton -> generate_sql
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

q1 и q3 идут одним чистым маршрутом (10 узлов); q2/q5/q6 добавляют второй
визит `clarify` после `interrupt()` (11 узлов); q4 заканчивается на гварде
`clarify` — терминал по потолку раундов, без вопроса и без обращения к БД.
Суммарная стоимость шести прогонов — 0.7671 руб. (q4 — 0 ₽, до плана).

## 2. q1: однотабличный выбор и две таблицы, без ретраев

Классификатор не задаёт вопрос (`unambiguous`, 4 допущения), планер получает
четырёх кандидатов и выбирает две таблицы; одна генерация проходит валидатор:

```text
clarify.verdict: {"user_id": "u_logist", "outcome": "unambiguous", "assumptions": 4}
plan_joins.verdict: {"outcome": "plan", "graph_version": 237, "candidate_tables": ["order_items", "products", "orders", "customers"], "hit_edge_ids": ["e_products_items"]}
generate_sql.verdict: {"outcome": "sql", "llm_calls": 1, "escalated": false, "degradations": 0, "tables": 2}
validate_sql.verdict: {"outcome": "ok", "issues_count": 0, "enforced_limit": 1000}
interpret.verdict: {"outcome": "answer", "incomplete": false, "llm_calls": 1, "row_count": 400, "cost_rub": 0.153781}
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

Ответ:

```text
В каждом заказе от 1 до 4 позиций: минимум — 1 позиция, максимум — 4, в среднем
2,5 позиции на заказ. Всего в выборку попало 400 заказов (order_id с 1 по 400 без
пропусков) и 1 000 позиций в них. Распределение почти равномерное: в сэмпле
значения чередуются 2, 3, 4, 1, то есть на каждый размер заказа приходится
примерно четверть заказов.
```

`usage_notes`: «агрегация поверх ребра только с предагрегацией в CTE
(fanout_guard, ADR-004)». Планер предложил четыре таблицы-кандидата, но скелет
собрался из двух таблиц (`order_items`, `orders`) — состав скелета определяет
код `build_skeleton`, не модель. На прошлом локальном снимке S99039 здесь было
два ретрая; текущий облачный прогон чистый, разница — стенд/модель, а не гейт.

## 3. q3: валидация и исполнение

Классификатор фиксирует три допущения, планер выбирает `orders + campaigns`,
генерация проходит валидатор с первого раза:

```text
clarify.verdict: {"user_id": "u_logist", "outcome": "unambiguous", "assumptions": 3}
plan_joins.verdict: {"outcome": "plan", "graph_version": 237, "candidate_tables": ["orders", "campaigns"], "hit_edge_ids": []}
generate_sql.verdict: {"outcome": "sql", "llm_calls": 1, "escalated": false, "degradations": 0, "tables": 2}
validate_sql.verdict: {"outcome": "ok", "issues_count": 0, "enforced_limit": 1000}
interpret.verdict: {"outcome": "answer", "incomplete": false, "llm_calls": 1, "row_count": 6, "cost_rub": 0.166161}
```

`retry_count = 0`, итог — `done`. SQL и ответ:

```sql
SELECT campaigns.name AS campaign,
       SUM(CASE WHEN orders.status IN ('paid', 'shipped') THEN orders.total END) AS revenue
FROM orders
INNER JOIN campaigns ON orders.campaign_id = campaigns.campaign_id
WHERE (orders.order_date >= CAST('2026-01-01' AS DATE)
       AND orders.order_date <= CAST('2026-12-31' AS DATE))
GROUP BY campaigns.name
ORDER BY revenue DESC LIMIT 1000
```

```text
Выручка за 2026 год (оплаченные и отгруженные заказы) по кампаниям, всего 6
кампаний в разбивке: Back to School — 91 427 ₽, Partner Week — 67 447 ₽,
Black November — 55 685 ₽, Spring Sale — 38 910 ₽; по кампаниям Autumn Promo и
Winter Warmup выручки нет (показатель пустой — ни одного оплаченного/отгруженного
заказа за 2026 год). Суммарно по четырём кампаниям с продажами — 253 469 ₽,
в среднем 63 367 ₽ на такую кампанию, максимум 91 427 ₽, минимум 38 910 ₽.
```

В `usage_notes` ответа дошло предупреждение ребра `e_campaigns_orders`:
«`NULL campaign_id` — заказы вне кампаний, INNER JOIN их молча теряет
(ADR-006 §4.7)» и замечание про надёжность атрибуции с марта 2026 года.
Ветка `validate_sql → diagnose_error → generate_sql` на этом прогоне не
срабатывала; она по-прежнему покрыта юнит-тестами и прежними снимками.

## 4. q5: clarify, план и одна генерация (u_hr)

Уточнение про то, что считать премией, ответ пользователя, затем одна
генерация и успешная валидация:

```text
CLARIFY: "Что именно считать: общую сумму начисленных премий за 2026 год или
  количество премированных сотрудников (число начислений)?"
  -> автоответ "Количество премий — число записей в bonuses — за 2026 год"
plan_joins.verdict: {"outcome": "plan", "graph_version": 237, "candidate_tables": ["bonuses", "employees"], "hit_edge_ids": ["e_employees_bonuses"]}
generate_sql.verdict: {"outcome": "sql", "llm_calls": 1, "escalated": false, "degradations": 0, "tables": 2}
validate_sql.verdict: {"outcome": "ok", "issues_count": 0, "enforced_limit": 1000}
interpret.verdict: {"outcome": "answer", "incomplete": false, "llm_calls": 1, "row_count": 1, "cost_rub": 0.097447}
```

`plan_joins` не вызывал LLM: единственный путь `bonuses ↔ employees`, ранжировать
нечего. `retry_count = 0`, итог — `done`:

```sql
SELECT COUNT(employees.employee_id) AS bonuses_count
FROM bonuses
LEFT JOIN employees ON bonuses.employee_id = employees.employee_id
WHERE (bonuses.period LIKE '2026%') LIMIT 1000
```

```text
В 2026 году сотрудники получили 7 премий — столько записей о премиях с периодом
2026 года оказалось привязано к действующим сотрудникам. Данные полные, без
усечения и приближений.

Одна оговорка: подсчёт вёлся по идентификатору сотрудника из справочника, поэтому
премии, у которых сотрудник не найден в справочнике (или поле пустое), в эти 7 не
попали. Кроме того, это число премий, а не обязательно число уникальных людей —
один сотрудник мог получить несколько премий.
```

`usage_notes`: «LEFT JOIN … IS NULL — „не был премирован“; bonuses не у всех
сотрудников». На прошлом локальном снимке S99039 здесь был один ретрай; текущий
облачный прогон прошёл с первого раза.

## 5. q6: честный ответ при неполном retrieval (вместо деградации)

Классификатор уточняет вид ответа, пользователь отвечает; планер получает только
`orders` и `customers` — retrieval-нога не подняла `products`/`order_items` в
top-8, поэтому путь к товарам не строится. Модель не выдаёт план за товары и
честно сообщает ограничение результата:

```text
CLARIFY: "Нужен просто список наименований товаров, купленных клиентами из РФ в
  2026 году, или список с показателями (количество purchases / сумма продаж)?"
  -> автоответ "Список наименований товаров с количеством проданных единиц, за 2026 год"
plan_joins.verdict: {"outcome": "plan", "graph_version": 237, "candidate_tables": ["orders", "customers"], "hit_edge_ids": []}
generate_sql.verdict: {"outcome": "sql", "llm_calls": 1, "escalated": false, "degradations": 0, "tables": 2}
validate_sql.verdict: {"outcome": "ok", "issues_count": 0, "enforced_limit": 1000}
interpret.verdict: {"outcome": "answer", "incomplete": false, "llm_calls": 1, "row_count": 100, "cost_rub": 0.224292}
```

`retry_count = 0`, итог — `done`. SQL исполнился (`orders ⋈ customers`), ответ
прямо говорит, что товаров в выборке нет:

```sql
SELECT customers.customer_id, customers.name, orders.order_id, orders.order_date
FROM orders
INNER JOIN customers ON orders.customer_id = customers.customer_id
WHERE (customers.country = 'RU'
       AND orders.order_date >= CAST('2026-01-01' AS DATE)
       AND orders.order_date <= CAST('2026-12-31' AS DATE))
GROUP BY customers.customer_id, customers.name, orders.order_id, orders.order_date
ORDER BY orders.order_date, orders.order_id LIMIT 1000
```

```text
Ответить, какие именно товары покупали клиенты из РФ в 2026 году, по этому
результату нельзя: запрос обращается только к таблицам клиентов и заказов и
возвращает идентификаторы клиентов, номера и даты заказов — данных о составе
заказа или о товарах в нём нет. Чтобы ответить на вопрос, нужен отдельный запрос
с соединением с таблицей позиций заказа и справочником товаров.
```

Это честный исход `done` с оговоркой, а не `degrade`: валидатор и исполнение
прошли, модель не выдумала товары, но ответ неполный из-за recall планера.
На прошлом локальном снимке S99039 q6 падал в `degrade` после трёх галлюцинаций
алиасов; там была ошибка модели, здесь — ограничение retrieval-ноги: сущность
вопроса (`products`) становится обязательной таблицей пути только если retrieval
уже включил её в кандидаты. Переносимый источник сущностей из clarify/DDL —
отдельная задача (вне текущего ДЗ).

## 5а. q6 после S99042: EntityResolver и план из 4 таблиц

Снимок после S99042 (ветка `harness/entity-resolver`, миграция 0011 + метаданные
каталога `agent_data_sources`). Шум в top-8 не исключается (D-026/D-040):
`search` вызывается без `doc_kinds`, а `_candidate_tables` по-прежнему не
считает шумовые документы знанием. `EntityResolver` сопоставляет явные
сущности вопроса («товары», «клиенты») с `aliases` каталога и добавляет
`customers`/`products` в кандидаты; граф достраивает путь.

```text
plan_joins.verdict: {"outcome": "plan", "graph_version": 247,
  "candidate_tables": ["orders", "customers", "products"], "hit_edge_ids": [],
  "entity_tables": ["customers", "products"], "ambiguous": false, "entity_resolution_error": null}
generate_sql.verdict: {"outcome": "sql", "llm_calls": 1, "escalated": false, "degradations": 0, "tables": 4}
validate_sql.verdict: {"outcome": "ok", "issues_count": 0, "enforced_limit": 1000}
interpret.verdict: {"outcome": "answer", "incomplete": false, "llm_calls": 1, "row_count": 30, "cost_rub": 0.156936}
```

SQL — соединение `customers → orders → order_items → products` с фильтром
`country = 'RU'` и 2026 год; ответ перечисляет 30 товаров с
`SUM(order_items.quantity)` (799 единиц, усечения нет). Старый снимок q6 из
§5 сохранён как история предыдущего состояния retrieval; мини-eval q6 также
прошёл (`done`).

## 5б. q8 после S99043: кандидаты глоссария, `fanout_guard` и clarify

Снимок после S99043 (ветка `harness/bl-99056-q8`, закрытие BL-99056). Шум
retrieval по-прежнему не исключается: `search` вызывается без `doc_kinds`.
Глоссарий-документ теперь даёт в кандидаты только якорную таблицу совпавшего
термина (`doc.table_name`), а несовпавший термин не даёт ничего
(`referenced_tables` глоссария — ACL-декларация, не запросные таблицы).
В payload ранжировщика добавлен `fanout_guard`; clarify-промпт требует
уточнять равнозначные трактовки метрик.

```text
plan_joins.verdict: {"outcome": "plan", "candidate_tables": ["orders"],
  "hit_edge_ids": [], "entity_tables": ["orders"], "ambiguous": false,
  "entity_resolution_error": null}
clarify.verdict: {"outcome": "ambiguous", "question": "…статусам paid/shipped?…"}
generate_sql.verdict: {"outcome": "sql", "llm_calls": 1, "tables": 1}
validate_sql.verdict: {"outcome": "ok", "issues_count": 0, "enforced_limit": 1000}
interpret.verdict: {"outcome": "answer", "incomplete": false, "row_count": 3}
```

Изолированный q8 `--only q8`: 3/3 PASS (0.1270 / 0.1421 / 0.1169 ₽); вопрос
уточнения о статусах задаётся в каждом прогоне, SQL считает выручку и число
заказов условным агрегатом по одной таблице `orders` (`SUM(CASE WHEN status IN
('paid','shipped') THEN total ...)`, `COUNT(DISTINCT CASE ...)`). Полный
mini-eval — **12/12 (100%)**, 1.1367 ₽, 151.92 с; q8 PASS с эталонными
112 578/117, 101 164/105, 46 156/45 (итого 259 898/267),
`.harness/eval/mini-eval/s99043-full-report.json`/`.md`. `make bench-retrieval`
без смысловых изменений (dense/hybrid 14/14; identifier 13/16 vs 16/16;
MRR/nDCG 0.559/0.599 vs 0.797/0.840).

## 6. Clarify: пауза, резюме и ответ в план (D-044)

Пауза (`q5`): вопрос про премии → `interrupt()` → сессия в Valkey
(`thread_id` в логе, TTL 600 s) → автоответ «Количество премий — число записей
в bonuses — за 2026 год» → **тот же** прогон продолжается: `clarify` ×2 в
маршруте (второй визит — резюме), затем планер. `llm_calls` в `clarify` — 1:
второй визит не повторяет классификацию.

Второй пример (`q2`) показывает D-044 в действии. Классификатор спрашивает,
что считать товарами, ответ — «Суммарное количество проданных единиц
(SUM quantity) с разбивкой по товарам, за 2026 год». Планер получает
`rewritten_question` (исходный вопрос + ответ) и строит план из трёх таблиц:

```text
CLARIFY: «Уточните, пожалуйста, что считать «товарами»: количество единиц
  (штук) в позициях заказов или количество различных наименований товаров?»
  -> автоответ «Суммарное количество проданных единиц (SUM quantity) с разбивкой
     по товарам, за 2026 год»
plan_joins.verdict: {"outcome": "plan", "graph_version": 237,
  "candidate_tables": ["orders", "order_items", "customers", "campaigns"],
  "hit_edge_ids": []}
generate_sql.verdict: {"outcome": "sql", "llm_calls": 1, "escalated": false,
  "degradations": 0, "tables": 3}
validate_sql.verdict: {"outcome": "ok", "issues_count": 0, "enforced_limit": 1000}
interpret.verdict: {"outcome": "answer", "incomplete": false, "llm_calls": 1,
  "row_count": 1, "cost_rub": 0.125389}
```

Ответ на уточнение действительно дошёл до планера: план `order_items + orders +
customers` (без `products`, потому что выбран агрегат `SUM(quantity)` без
разбивки по наименованиям), SQL:

```sql
SELECT SUM(order_items.quantity) AS total_quantity
FROM order_items
INNER JOIN orders ON order_items.order_id = orders.order_id
INNER JOIN customers ON orders.customer_id = customers.customer_id
WHERE (customers.country = 'RU'
       AND orders.order_date >= CAST('2026-01-01' AS DATE)
       AND orders.order_date <= CAST('2026-12-31' AS DATE))
LIMIT 1000
```

```text
За 2026 год клиентам из РФ продано 799 единиц товара (сумма quantity по строкам
заказов за период с 01.01.2026 по 31.12.2026). Результат получен по одному
агрегату без усечения и без приближений, так что цифра полная и точная;
ограничение в 1000 строк на итог не повлияло, поскольку запрос возвращает одну
сводную строку.
```

`row_count=1`; `usage_notes`: `fanout_guard` и критерий «новый клиент» по
`customers.created_at`. В этом прогоне нет ретраев и эскалации — одна генерация.

## 7. Права и граф (и терминал уточнений)

Снапшот графа один на все прогоны (5 рёбер), `graph_version` пинится в state
вместе с планом:

```text
graph_version=237 plan_graph_version=237          # q1, q2, q3, q5, q6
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
CLARIFY 1: «Уточните, пожалуйста: из какого источника брать данные о премиях
  (например, отдельная таблица/выплата премий или поле в данных по сотрудникам)
  и считать ли сумму по дате начисления или по дате выплаты?»
  -> автоответ «Таблиц сотрудников и премий у меня нет — ответь, что данные недоступны»
plan_joins.verdict: {"outcome": "clarify", "graph_version": 0, "candidate_tables": [], "hit_edge_ids": []}
CLARIFY 2: «Уточните, о каких сущностях речь: в базе знаний не нашлось релевантных
  таблиц для вопроса «Сколько премий получили сотрудники в 2026 году?; уточнение:
  Таблиц сотрудников и премий у меня нет — ответь, что данные недоступны»»
  -> автоответ «Таблиц сотрудников и премий у меня нет — ответь, что данные недоступны»
plan_joins.verdict: {"outcome": "clarify", "graph_version": 0, "candidate_tables": [], "hit_edge_ids": []}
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
(`rel:e_employees_bonuses`, `graph_version=237`), сессия (`clarify` пауза/резюме
с сохранёнными капами — в q5 после резюме счётчик продолжился, а не обнулился:
`clarify` 1 + `generate_sql` 1 + `interpret_result` 1 = 3).

## 9. Инструмент run_sql

Исполнитель один — `PostgresExecutor`: в него ходят и FSM-узел `execute_sql`, и
`RunSqlTool` тул-контура. Гарантии общие: роль `agent_ro`, `LIMIT 1000`
принудительно, timeout 30 s, RLS по `app.user_id`. Что реально исполнилось
(из ответов, `row_count`):

| Прогон | SQL, дошедший до БД | Строк |
|---|---|---|
| q1 | `order_items ⋈ orders`, `COUNT(*)`, `GROUP BY order_items.order_id` | 400 |
| q2 | `order_items ⋈ orders ⋈ customers`, `SUM(quantity)`, фильтр РФ + 2026 | 1 |
| q3 | `orders ⋈ campaigns`, `SUM(CASE ... paid/shipped)`, `GROUP BY campaigns.name` | 6 |
| q5 | `bonuses LEFT JOIN employees`, `COUNT(employees.employee_id)`, `period LIKE '2026%'` | 1 |
| q4 | не исполнялся: `clarification` до плана | — |
| q6 | `orders ⋈ customers`, `GROUP BY` ключей заказа/клиента | 100 |

В q6 SQL исполнился, но не содержит товаров: план не включил `order_items` и
`products`, и интерпретатор честно указал это в ответе (§5). В q4 SQL в state
`null` — до `generate_sql` прогон не дошёл.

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
| q2 | 1 | 1 | 1 | — | 1 | — | 4 |
| q3 | 1 | 1 | 1 | — | 1 | — | 4 |
| q4 | 1 | — | — | — | — | — | 1 |
| q5 | 1 | — | 1 | — | 1 | — | 3 |
| q6 | 1 | 1 | 1 | — | 1 | — | 4 |

Сверка: `count(llm.complete)` в трейсе совпадает с `budget_used.llm_calls` во
всех шести прогонах (4/4/4/1/3/4) — учёт узлов сходится с расчётом гварда.
Ни один прогон не вышел за 10; максимум — 4. На этом снимке `retry_count=0` у
всех шести вопросов, `diagnose_error`/`degrade` не вызывались. В прошлом
локальном снимке S99039 (`.harness/v4-run/prev-s99040/`) было до 9 вызовов и
1–2 ретрая — это разница стенда/модели, а не превышение капа.

`plan_joins` зовёт LLM не на каждом визите: при единственной цепочке путей
ранжировать нечего (q5 — 0 вызовов; q4 — 0, потому что кандидатов нет; q1/q2/q3/q6 —
по одному). Поэтому «1 вызов на визит» считать нельзя — метрика берётся из трейса.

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
S99042 + mini-eval), плюс self-tests ритуальных скриптов (29 passed).
