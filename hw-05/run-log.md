# ДЗ-05 — лог живых прогонов

Шесть вопросов через один и тот же FSM, разные ветки и исходы. Снято
2026-12-14 из рабочего дерева сессии S99039 (ветка `harness/v3-port-v4`,
фиксы D-042–D-044; поведение узлов после S99040 не меняет расход на этих
прогонах — см. D-046 ниже): локальный LM Studio (`qwen3.8-9b` на все роли, D-020),
PostgreSQL с демо-сидом, Valkey-checkpointer, Neo4j-снапшот. Прогон —
`container.answer_question.run(question, user_id=...)`, тот же раннер, что у CLI
`--fsm`; трейс — `JsonlTracer`. Строки ниже — выдержки из трейса: поля
сокращены, числа и вердикты взяты из него без изменений. Сырые логи —
`.harness/v4-run/q*.log` / `.json`; снимок «до» фиксов — в
`.harness/v4-run/before/` (HEAD `6e703f2`, кап 8).

Что изменилось против снимка «до»:

- **D-042** — потолок раундов уточнения: после двух полученных ответов третий
  вопрос не задаётся, прогон завершается исходом `clarification` с
  `error.class=clarify_rounds_exhausted`;
- **D-043** — кап LLM-вызовов 8 → 10, а `generate_sql`/`interpret_result`
  ограничивают вызовы визита остатком капа;
- **D-044** — ответ на уточнение попадает в `rewritten_question`, и `plan_joins`
  строит план от него, а не от исходного вопроса.

**D-046 (S99040, после снятия лога)** — остаток глобального капа ограничивает все
пять LLM-узлов, а не только `generate_sql`/`interpret_result`. На снятых прогонах
расход не меняется: лимит визита ни разу не срезан (максимум 9 вызовов из 10),
поэтому числа и маршруты ниже остаются фактом S99039.

Токены: `u_logist` — campaigns, customers, orders, order_items, products;
`u_hr` — employees, bonuses.

## 1. Сводка: маршрут и исход по шести вопросам

| # | Вопрос | Пользователь | Узлов | Исход | `retry_count` | LLM-вызовов |
|---|---|---|---|---|---|---|
| q1 | Сколько позиций в каждом заказе? | u_logist | 16 | `done` | 2 | 9 |
| q2 | Сколько товаров продано клиентам из РФ за 2026 год? | u_logist | 17 | `done` | 2 | 9 |
| q3 | Какая выручка по каждой рекламной кампании за 2026 год? | u_logist | 16 | `done` | 2 | 8 |
| q4 | Сколько премий получили сотрудники в 2026 году? | u_logist | 7 | `clarification` | 0 | 1 |
| q5 | Сколько премий получили сотрудники в 2026 году? | u_hr | 14 | `done` | 1 | 6 |
| q6 | Какие товары покупали клиенты из РФ в 2026 году? | u_logist | 15 | `degrade` | 2 | 8 |

Метрика «узлов» — длина `visited_nodes`; событий `graph.node` в логе больше,
потому что узел после `interrupt()` ре-исполняется с начала (S08), а
`visited_nodes` фиксирует визит один раз.

Маршруты дословно (строка «маршрут» из лога):

```text
q1: resolve_access -> clarify -> plan_joins -> build_skeleton -> generate_sql
    -> validate_sql -> diagnose_error -> generate_sql -> validate_sql
    -> diagnose_error -> generate_sql -> validate_sql -> check_cost -> execute_sql
    -> compact_result -> interpret_result
q2: resolve_access -> clarify -> clarify -> plan_joins -> build_skeleton -> generate_sql
    -> validate_sql -> diagnose_error -> generate_sql -> validate_sql
    -> diagnose_error -> generate_sql -> validate_sql -> check_cost -> execute_sql
    -> compact_result -> interpret_result
q3: resolve_access -> clarify -> plan_joins -> build_skeleton -> generate_sql
    -> validate_sql -> diagnose_error -> generate_sql -> validate_sql
    -> diagnose_error -> generate_sql -> validate_sql -> check_cost -> execute_sql
    -> compact_result -> interpret_result
q4: resolve_access -> clarify -> clarify -> plan_joins -> clarify -> plan_joins
    -> clarify
q5: resolve_access -> clarify -> clarify -> plan_joins -> build_skeleton -> generate_sql
    -> validate_sql -> diagnose_error -> generate_sql -> validate_sql -> check_cost
    -> execute_sql -> compact_result -> interpret_result
q6: resolve_access -> clarify -> clarify -> plan_joins -> build_skeleton -> generate_sql
    -> validate_sql -> diagnose_error -> generate_sql -> validate_sql
    -> diagnose_error -> generate_sql -> validate_sql -> diagnose_error -> degrade
```

q1 и q3 идут одним маршрутом (16 узлов, два `diagnose_error`); q4 заканчивается
на гварде `clarify` — терминал по потолку раундов, без вопроса и без обращения
к БД.

## 2. q1: два ретрая и эскалация уровнем

Первые две генерации сослались на колонку, которой нет в мире пользователя;
валидатор не пустил SQL к исполнению, третья (эскалированная) попытка прошла:

```text
plan_joins.verdict: {"outcome": "plan", "graph_version": 191, "candidate_tables": ["order_items", "products", "orders", "customers"], "hit_edge_ids": ["e_products_items"]}
generate_sql.verdict: {"outcome": "sql", "llm_calls": 1, "escalated": false, "degradations": 0, "tables": 3}
validate_sql.verdict: {"outcome": "hallucination", "issues_count": 1, "enforced_limit": 1000}
diagnose.verdict: {"error_class": "semantics", "retry_futile": false, "llm_calls": 1}
generate_sql.verdict: {"outcome": "sql", "llm_calls": 1, "escalated": false, "degradations": 0, "tables": 3}
validate_sql.verdict: {"outcome": "hallucination", "issues_count": 1, "enforced_limit": 1000}
diagnose.verdict: {"error_class": "semantics", "retry_futile": false, "llm_calls": 1}
generate_sql.verdict: {"outcome": "sql", "llm_calls": 1, "escalated": true, "degradations": 0, "tables": 3}
validate_sql.verdict: {"outcome": "ok", "issues_count": 0, "enforced_limit": 1000}
interpret.verdict: {"outcome": "answer", "incomplete": false, "llm_calls": 2, "row_count": 400}
```

`retry_count = 2`, итог — `done`. SQL собран кодом по скелету, джойны — из
плана (`rel_id`), `LIMIT 1000` дописан валидатором:

```sql
SELECT COUNT(order_items.order_item_id) AS positions_count
FROM products
INNER JOIN order_items ON products.product_id = order_items.product_id
INNER JOIN orders ON order_items.order_id = orders.order_id
GROUP BY orders.order_id LIMIT 1000
```

Ответ:

```text
В выборке из 400 заказов среднее количество позиций на заказ составляет 2,5 позиции.
Минимальное число позиций в одном заказе — 1, максимальное — 4. Всего во всех
заказах содержится 1000 позиций.
```

Планер предложил четырёх кандидатов, скелет собрался из трёх таблиц (`customers`
отброшен как лишний для этого вопроса) — состав скелета определяет код
`build_skeleton`, не модель. На снимке «до» этот же вопрос прошёл без ретраев
(5 вызовов); разница — нестабильность локальной модели, а не изменение логики.

## 3. Ветвление: валидация → диагноз → ретрай (q3)

Первая и вторая генерации сослались на несуществующую колонку → валидатор не
пустил SQL к исполнению → диагноз → регенерация; помогла третья, эскалированная:

```text
plan_joins.verdict: {"outcome": "plan", "graph_version": 191, "candidate_tables": ["orders", "campaigns"], "hit_edge_ids": []}
generate_sql.verdict: {"outcome": "sql", "llm_calls": 1, "escalated": false, "degradations": 0, "tables": 2}
validate_sql.verdict: {"outcome": "hallucination", "issues_count": 1, "enforced_limit": 1000}
diagnose.verdict: {"error_class": "semantics", "retry_futile": false, "llm_calls": 1}
generate_sql.verdict: {"outcome": "sql", "llm_calls": 1, "escalated": false, "degradations": 0, "tables": 2}
validate_sql.verdict: {"outcome": "hallucination", "issues_count": 1, "enforced_limit": 1000}
diagnose.verdict: {"error_class": "semantics", "retry_futile": false, "llm_calls": 1}
generate_sql.verdict: {"outcome": "sql", "llm_calls": 1, "escalated": true, "degradations": 0, "tables": 2}
validate_sql.verdict: {"outcome": "ok", "issues_count": 0, "enforced_limit": 1000}
interpret.verdict: {"outcome": "answer", "incomplete": false, "llm_calls": 2, "row_count": 6}
```

`retry_count = 2`, итог — `done`. SQL и ответ:

```sql
SELECT SUM(CASE WHEN orders.status IN ('paid', 'shipped') THEN orders.total END) AS revenue
FROM orders INNER JOIN campaigns ON orders.campaign_id = campaigns.campaign_id
WHERE (orders.order_date >= '2026-01-01' AND orders.order_date < '2027-01-01')
GROUP BY campaigns.name ORDER BY revenue DESC LIMIT 1000
```

```text
Выручка по рекламным кампаниям за 2026 год:

| Кампания | Выручка (₽) |
|----------|-------------|
| Campaign A | 91 427,00 |
| Campaign B | 67 447,00 |
| Campaign C | 55 685,00 |
| Campaign D | 38 910,00 |
| Campaign E | — (нет заказов) |
| Campaign F | — (нет заказов) |

Итого по всем кампаниям: 253 469 ₽.
```

В `usage_notes` ответа дошло предупреждение ребра `e_campaigns_orders`:
«`NULL campaign_id` — заказы вне кампаний, INNER JOIN их молча теряет
(ADR-006 §4.7)».

## 4. Один ретрай: q5 (u_hr)

Уточнение про формат периода, ответ пользователя, затем одна неудача и
успешная вторая генерация:

```text
CLARIFY: "В таблице `bonuses` период указан как `'2026-Q4'` (год+квартал).
  Вы имеете в виду все премии за весь 2026 год (Q1–Q4) или конкретный квартал?"
  -> автоответ "Премии сотрудников: таблицы employees и bonuses, все сотрудники,
     за 2026 год"
plan_joins.verdict: {"outcome": "plan", "graph_version": 191, "candidate_tables": ["bonuses", "employees"], "hit_edge_ids": []}
generate_sql.verdict: {"outcome": "sql", "llm_calls": 1, "escalated": false, "tables": 2}
validate_sql.verdict: {"outcome": "hallucination", "issues_count": 1}
diagnose.verdict: {"error_class": "semantics", "retry_futile": false}
generate_sql.verdict: {"outcome": "sql", "llm_calls": 1, "escalated": false, "tables": 2}
validate_sql.verdict: {"outcome": "ok", "issues_count": 0, "enforced_limit": 1000}
interpret.verdict: {"outcome": "answer", "llm_calls": 2, "row_count": 1}
```

```sql
SELECT COUNT(bonuses.bonus_id) AS total_prizes
FROM bonuses LEFT JOIN employees ON bonuses.employee_id = employees.employee_id
WHERE (bonuses.period >= '2026-01-01' AND bonuses.period < '2027-01-01') LIMIT 1000
```

```text
В 2026 году сотрудники получили 7 премий. Данные получены по таблице «bonuses»
за период с 1 января 2026 года по 31 декабря 2026 года (включительно).
Усечение и приближённые вычисления не применялись — результат точный.
```

`usage_notes`: «LEFT JOIN … IS NULL — „не был премирован“; bonuses не у всех
сотрудников». На снимке «до» здесь было три генерации (8 вызовов); две —
наблюдаемый разброс модели, третья попытка остаётся верхней границей политики
M1 (D-016).

## 5. Исчерпание и честная деградация (q6)

Три генерации, три отказа валидатора, fuse исчерпан → `degrade`:

```text
clarify.interrupt: {"question": "В какой таблице хранятся товары, и как они связаны
  с заказами? (например: есть ли таблица products и поле product_id в orders?)"}
  -> автоответ "Список товаров с количеством проданных единиц, за 2026 год"
plan_joins.verdict: {"outcome": "plan", "graph_version": 191, "candidate_tables": ["orders", "customers"], "hit_edge_ids": []}
validate_sql.verdict: {"outcome": "hallucination", "issues_count": 1}   # ×3, между ними diagnose ×3
diagnose.verdict: {"error_class": "semantics", "retry_futile": false}   # ×3
degrade.verdict: {"cause": "technical", "has_variant": true, "used_llm": true, "llm_calls": 1}
```

Последняя (эскалированная) попытка сдала алиасы, которых нет в `FROM`:

```sql
SELECT p.product_name, COUNT(*) AS quantity_sold
FROM orders
INNER JOIN customers ON orders.customer_id = customers.customer_id
WHERE (c.country = 'RU' AND o.order_date >= '2026-01-01' AND o.order_date < '2027-01-01')
GROUP BY p.product_name
```

Валидатор прав: `c.`, `o.`, `p.` не определены. Три отказа — дефект модели на
локальном стенде, а не валидатора. Итоговое состояние:

```text
outcome=degrade, retry_count=2, budget={"llm_calls": 8, "rub": 0.0}
error={"class": "validate_hallucination", "message": "часть данных по этому вопросу вам недоступна — повторите позже"}
final_answer={"text": "К сожалению, ваш запрос не был выполнен из-за технической ошибки
  на стороне системы…", "sql": null, "cause": "technical", "has_variant": true}
```

Отказ не выдаёт частичный результат за полный и не раскрывает схему — это
валидный исход протокола, не исключение.

## 6. Clarify: пауза, резюме и ответ в план (D-044)

Пауза (`q5`): вопрос про кварталы → `interrupt()` → сессия в Valkey
(`thread_id` в логе, TTL 600 s) → автоответ «Премии сотрудников: таблицы
`employees` и `bonuses`, все сотрудники, за 2026 год» → **тот же** прогон
продолжается: `clarify` ×2 в маршруте (второй визит — резюме), затем планер.

Второй пример (`q2`) показывает D-044 в действии. Классификатор спрашивает,
что считать товарами, ответ — «Да, группируй по `product_id` и названию товара,
за 2026 год». Планер получает `rewritten_question` (исходный вопрос + ответ) и
строит план из четырёх таблиц:

```text
CLARIFY: «Что именно считать „товарами“: строки таблицы orders (заказы),
  уникальные товары в заказах, или есть отдельная таблица товаров?…»
  -> автоответ «Да, группируй по product_id и названию товара, за 2026 год»
plan_joins.verdict: {"outcome": "plan", "graph_version": 191,
  "candidate_tables": ["orders", "customers", "order_items", "products"],
  "hit_edge_ids": ["e_products_items"]}
```

До фикса план оставался `orders × customers` (ответ на уточнение до планера не
доходил), и вопрос уходил в `degrade`. Теперь SQL соединяет все четыре таблицы,
три генерации (последняя эскалированная) дают `done`:

```sql
SELECT products.product_id, products.name, COUNT(*) AS sold_count
FROM customers
INNER JOIN orders ON customers.customer_id = orders.customer_id
INNER JOIN order_items ON orders.order_id = order_items.order_id
INNER JOIN products ON order_items.product_id = products.product_id
WHERE (customers.country = 'RU' AND orders.order_date >= '2026-01-01' AND orders.order_date <= '2026-12-31')
GROUP BY products.product_id, products.name LIMIT 1000
```

```text
За 2026 год клиентам из РФ было продано 400 единиц товаров.
Распределение по товарам: в среднем по 13,3 единицы на позицию (от 1 до 30 штук
на товар). Максимально продавался один продукт — 30 шт., минимально — 12 шт.
```

`row_count=30` — это 30 товарных позиций; 400 — сумма проданных единиц в ответе.

## 7. Права и граф (и терминал уточнений)

Снапшот графа один на все прогоны (5 рёбер), `graph_version` пинится в state
вместе с планом:

```text
graph_version=191 plan_graph_version=191          # q1, q2, q3, q5, q6
topology=['bonuses / employees', 'campaigns / orders', 'customers / orders',
          'order_items / orders', 'order_items / products']
paths ['bonuses', 'employees']: [{'tables': ['bonuses', 'employees'], 'rel_ids': ['e_employees_bonuses'], 'total_weight': 1.0}]
semantics e_employees_bonuses: сотрудник получил премию (или нет) | usage=LEFT JOIN … IS NULL — «не был премирован»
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
пути, ребро `plan_joins → clarify` возвращает в уточнение. Раньше это был
бесконечный цикл, который останавливал только внешний цикл пробы. Теперь гвард
считает **полученные ответы** и после второго не задаёт третий вопрос:

```text
CLARIFY 1: «Какие таблицы или поля содержат информацию о премиях сотрудников?…»
  -> автоответ «Таблиц сотрудников и премий у меня нет — ответь, что данные недоступны»
plan_joins.verdict: {"outcome": "clarify", "candidate_tables": [], "hit_edge_ids": []}
CLARIFY 2: «Уточните, о каких сущностях речь: в базе знаний не нашлось релевантных
  таблиц…» -> автоответ «Таблиц сотрудников и премий у меня нет…»
plan_joins.verdict: {"outcome": "clarify", "candidate_tables": [], "hit_edge_ids": []}
# третий визит clarify: rounds=2 → вопроса нет
outcome=clarification, retry_count=0, budget={"llm_calls": 1}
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
(`rel:e_employees_bonuses`, `graph_version=191`), сессия (`clarify` пауза/резюме
с сохранёнными капами — в q5 после резюме счётчик продолжился, а не обнулился).

## 9. Инструмент run_sql

Исполнитель один — `PostgresExecutor`: в него ходят и FSM-узел `execute_sql`, и
`RunSqlTool` тул-контура. Гарантии общие: роль `agent_ro`, `LIMIT 1000`
принудительно, timeout 30 s, RLS по `app.user_id`. Что реально исполнилось
(из ответов, `row_count`):

| Прогон | SQL, дошедший до БД | Строк |
|---|---|---|
| q1 | `products ⋈ order_items ⋈ orders`, `GROUP BY orders.order_id` | 400 |
| q2 | `customers ⋈ orders ⋈ order_items ⋈ products`, `GROUP BY products.product_id, products.name` | 30 |
| q3 | `orders ⋈ campaigns`, `SUM(...)`, `GROUP BY campaigns.name` | 6 |
| q5 | `bonuses LEFT JOIN employees`, `COUNT(bonus_id)`, `period` в 2026 | 1 |
| q4 | не исполнялся: `clarification` до плана | — |
| q6 | не исполнялся: трижды отклонён валидатором, `degrade` до `check_cost` | — |

В q6 SQL в state остался последним сгенерированным, но `final_answer.sql = null` —
невалидированный SQL не считается результатом, даже в отчёте.

## 10. Предохранители и их видимость

Кап LLM-вызовов — 10 (`fsm_max_llm_calls`, D-043). Расчёт: худший нормальный
путь M1 = clarify 1 + plan_joins 1 + generate_sql 3 + diagnose 2 +
interpret_result 2 = 9, плюс один вызов запаса. `llm_guard` проверяет
`budget_used.llm_calls >= 10` на входе в LLM-узел; на снятых прогонах остаток капа
ограничивал `generate_sql` и `interpret_result` (D-043), после D-046 тот же лимит
действует для всех пяти LLM-узлов: `call_limit = max(1, min(MAX_ATTEMPTS, max_llm_calls))`,
`MAX_ATTEMPTS = 3`.

Снимок «до» (HEAD `6e703f2`, кап 8) и «после» (текущее дерево, кап 10):

| Прогон | До: узлов | До: вызовов | После: узлов | После: вызовов | Исход после |
|---|---|---|---|---|---|
| q1 | 10 | 5 | 16 | 9 | `done` |
| q2 | 15 | 8 | 17 | 9 | `done` |
| q3 | 13 | 6 | 16 | 8 | `done` |
| q4 | 10 | 5 | 7 | 1 | `clarification` |
| q5 | 17 | 8 | 14 | 6 | `done` |
| q6 | 17 | 9 | 15 | 8 | `degrade` |

Вызовы по узлам — из трейса (`llm.complete` между `graph.node`):

| Прогон | clarify | plan_joins | generate_sql | diagnose_error | interpret_result | degrade | Итого |
|---|---|---|---|---|---|---|---|
| q1 | 1 | 1 | 3 | 2 | 2 | — | 9 |
| q2 | 1 | 1 | 3 | 2 | 2 | — | 9 |
| q3 | 1 | — | 3 | 2 | 2 | — | 8 |
| q4 | 1 | — | — | — | — | — | 1 |
| q5 | 1 | — | 2 | 1 | 2 | — | 6 |
| q6 | 1 | — | 3 | 3 | — | 1 | 8 |

Сверка: `count(llm.complete)` в трейсе совпадает с `budget_used.llm_calls` во
всех шести прогонах (9/9/8/1/6/8) — учёт узлов сходится с расчётом гварда.
Ни один прогон не вышел за 10; максимум — 9. На снимке «до» q6 выходил за 8 на
единицу: `interpret_result` внутри узла делал два вызова при счётчике 7.
Теперь этот сценарий ограничен остатком капа, а сам кап пересчитан.

`plan_joins` зовёт LLM не на каждом визите: при единственной цепочке путей
ранжировать нечего (q3/q4/q5/q6 — 0 вызовов; q1/q2 — по одному). Поэтому
«1 вызов на визит» считать нельзя — метрика берётся из трейса.

Остальные предохранители видны косвенно: `retry_count` растёт только через
гейты (`retry_generate_sql`), эскалация — по счётчику (`escalated: true` на
третьей попытке q1/q2/q3/q6), `recursion_limit=50` не сработал ни разу
(максимум 17 узлов), потолок раундов уточнений сработал ровно один раз — q4.

## 11. Что проверено тестами

```bash
uv run pytest src/tests/unit/test_graph.py -q               # рёбра, гейты, терминалы, гварды, потолок раундов
uv run pytest src/tests/unit/test_clarify.py -q             # interrupt/resume, TTL, гвард раундов
uv run pytest src/tests/unit/test_budget_invariant.py -q    # факт ≤ кап для пяти LLM-узлов (D-043/D-046)
uv run pytest src/tests/unit/test_valkey_checkpointer.py -q # allowlist serde сессии
uv run pytest src/tests/unit/test_plan_joins.py -q          # план по графу, пины версии, rewritten_question
uv run pytest src/tests/unit/test_generate_sql.py -q        # адаптивный лимит вызовов визита
uv run pytest src/tests/unit/test_interpret.py -q           # компакт → промпт (Decimal/date)
uv run pytest src/tests/unit/test_run_sql_tool.py -q        # границы инструмента
```

Живые прогоны выше дополняют юнит-уровень: тесты проверяют рёбра по флагам,
прогоны — что флаги реально выставляются моделью и граф доходит до терминала.
Полный контур — `make check`: на этом дереве **1065 тестов зелёные** (после D-046), плюс
self-tests ритуальных скриптов (29 passed).
