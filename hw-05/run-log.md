# ДЗ-05 — лог живых прогонов

Шесть вопросов через один и тот же FSM, разные ветки и исходы. Снято
2026-12-14 на HEAD `6e703f2` (ветка `harness/v3-port-v4`): локальный LM Studio
(`qwen3.8-9b` на все роли, D-020), PostgreSQL с демо-сидом, Valkey-checkpointer,
Neo4j-снапшот. Прогон — `container.answer_question.run(question, user_id=...)`,
тот же раннер, что у CLI `--fsm`; трейс — `JsonlTracer`, поэтому строки ниже
приведены дословно. Сырые логи — `.harness/v4-run/q*.log` / `.json` (вне гита).

Токены: `u_logist` — campaigns, customers, orders, order_items, products;
`u_hr` — employees, bonuses.

## 1. Сводка: маршрут и исход по шести вопросам

| # | Вопрос | Пользователь | Узлов | Исход | `retry_count` | LLM-вызовов |
|---|---|---|---|---|---|---|
| q1 | Сколько позиций в каждом заказе? | u_logist | 10 | `done` | 0 | 5 |
| q2 | Сколько товаров продано клиентам из РФ за 2026 год? | u_logist | 15 | `degrade` | 2 | 8 |
| q3 | Какая выручка по каждой рекламной кампании за 2026 год? | u_logist | 13 | `done` | 1 | 6 |
| q4 | Сколько премий получили сотрудники в 2026 году? | u_logist | 10 | пауза (не завершён) | 0 | 5 |
| q5 | Сколько премий получили сотрудники в 2026 году? | u_hr | 17 | `done` | 2 | 8 |
| q6 | Какие товары покупали клиенты из РФ в 2026 году? | u_logist | 17 | `done` | 2 | 9 |

Маршруты дословно (строка «маршрут» из лога):

```text
q1: resolve_access -> clarify -> plan_joins -> build_skeleton -> generate_sql
    -> validate_sql -> check_cost -> execute_sql -> compact_result -> interpret_result
q2: resolve_access -> clarify -> clarify -> plan_joins -> build_skeleton -> generate_sql
    -> validate_sql -> diagnose_error -> generate_sql -> validate_sql -> diagnose_error
    -> generate_sql -> validate_sql -> diagnose_error -> degrade
q3: resolve_access -> clarify -> plan_joins -> build_skeleton -> generate_sql
    -> validate_sql -> diagnose_error -> generate_sql -> validate_sql -> check_cost
    -> execute_sql -> compact_result -> interpret_result
q4: resolve_access -> clarify -> clarify -> plan_joins -> clarify -> plan_joins
    -> clarify -> plan_joins -> clarify -> plan_joins
q5: resolve_access -> clarify -> clarify -> plan_joins -> build_skeleton -> generate_sql
    -> validate_sql -> diagnose_error -> generate_sql -> validate_sql -> diagnose_error
    -> generate_sql -> validate_sql -> check_cost -> execute_sql -> compact_result
    -> interpret_result
```

q6 повторяет маршрут q5 узел в узел (17 узлов, два `diagnose_error`).

## 2. Happy path: q1 «Сколько позиций в каждом заказе?»

Десять узлов, ни одного ретрая, ни одного `agent.degrade`:

```text
09:58:02.712 llm.complete: {"role": "cheap", "model": "qwen3.8-9b", "tokens_in": 1014, "tokens_out": 192, "finish_reason": "tool_calls", "latency_ms": 4220, "cost_rub": 0.0}
09:58:02.712 clarify.verdict: {"user_id": "u_logist", "outcome": "unambiguous", "assumptions": 0}
09:58:07.218 llm.complete: {"role": "cheap", "tokens_in": 1905, "tokens_out": 180, "latency_ms": 4429}
09:58:07.219 plan_joins.verdict: {"user_id": "u_logist", "outcome": "plan", "graph_version": 181, "candidate_tables": ["order_items", "products", "orders", "customers"], "hit_edge_ids": ["e_products_items"]}
09:58:10.722 llm.complete: {"role": "mid", "tokens_in": 1289, "tokens_out": 166, "latency_ms": 3433}
09:58:10.728 generate_sql.verdict: {"user_id": "u_logist", "outcome": "sql", "llm_calls": 1, "escalated": false, "degradations": 0, "tables": 3}
09:58:10.743 validate_sql.verdict: {"user_id": "u_logist", "outcome": "ok", "issues_count": 0, "enforced_limit": 1000}
09:58:13.712 llm.complete: {"role": "strong", "tokens_in": 850, "tokens_out": 162, "latency_ms": 2950}
09:58:17.137 llm.complete: {"role": "strong", "tokens_in": 911, "tokens_out": 204, "latency_ms": 3424}
09:58:17.137 interpret.verdict: {"outcome": "answer", "incomplete": false, "llm_calls": 2, "row_count": 400, "truncated": false, "approximate": false}
```

(префикс даты `2026-12-14T` и `+00:00` в строках трейса опущены для читаемости)

SQL собран кодом по скелету, джойны — из плана (`rel_id`), `LIMIT 1000`
дописан валидатором:

```sql
SELECT COUNT(order_items.order_item_id) AS positions_count
FROM products
INNER JOIN order_items ON products.product_id = order_items.product_id
INNER JOIN orders ON order_items.order_id = orders.order_id
GROUP BY orders.order_id LIMIT 1000
```

Ответ:

```text
В выборке из 400 заказов количество позиций варьируется от 1 до 4. Среднее число
позиций на заказ составляет 2,5 позиции. Всего во всех заказах содержится 1000 позиций.
```

Планер предложил четырёх кандидатов, скелет собрался из трёх таблиц (`customers`
отброшен как лишний для этого вопроса) — состав скелета определяет код
`build_skeleton`, не модель.

## 3. Ветвление: валидация → диагноз → ретрай (q3)

Первая генерация сослалась на несуществующую колонку → валидатор не пустил SQL
к исполнению → диагноз → регенерация:

```text
plan_joins.verdict: {"outcome": "plan", "graph_version": 181, "candidate_tables": ["orders", "campaigns"], "hit_edge_ids": []}
generate_sql.verdict: {"outcome": "sql", "llm_calls": 1, "escalated": false, "degradations": 0, "tables": 2}
validate_sql.verdict: {"outcome": "hallucination", "issues_count": 1, "enforced_limit": 1000}
diagnose.verdict: {"error_class": "semantics", "retry_futile": false, "llm_calls": 1}
generate_sql.verdict: {"outcome": "sql", "llm_calls": 1, "escalated": false, "degradations": 0, "tables": 2}
validate_sql.verdict: {"outcome": "ok", "issues_count": 0, "enforced_limit": 1000}
interpret.verdict: {"outcome": "answer", "incomplete": false, "llm_calls": 2, "row_count": 6}
```

`retry_count = 1`, итог — `done`. SQL и ответ:

```sql
SELECT campaigns.name AS campaign,
       SUM(CASE WHEN orders.status IN ('paid', 'shipped') THEN orders.total END) AS revenue
FROM orders INNER JOIN campaigns ON orders.campaign_id = campaigns.campaign_id
WHERE (orders.order_date >= '2026-01-01' AND orders.order_date < '2027-01-01')
GROUP BY campaigns.name LIMIT 1000
```

```text
Выручка по рекламным кампаниям за 2026 год:
Всего обработано 6 кампаний. Общая выручка — 253 469 ₽ (средняя по кампании 63 367 ₽,
минимальная 38 910 ₽, максимальная 91 427 ₽).
• Autumn Promo — 0 ₽ · • Spring Sale — 38 910 ₽ · • Winter Warmup — 0 ₽
• Black November — 55 685 ₽ · • Back to School — 91 427 ₽ · • Partner Week — 67 447 ₽
```

В `usage_notes` ответа дошло предупреждение ребра `e_campaigns_orders`:
«`NULL campaign_id` — заказы вне кампаний, INNER JOIN их молча теряет
(ADR-006 §4.7)».

## 4. Двойной ретрай и эскалация уровнем (q5, u_hr)

Две неудачи подряд, третья попытка — сильной ролью:

```text
clarify.interrupt: {"thread_id": "be90c5e959b74b9eb4d4d37e0ccab641", "user_id": "u_hr",
  "question": "Что именно вы имеете в виду под «премии в 2026 году»: все премии за весь
  2026 год (периоды '2026-Q1', '2026-Q2', '2026-Q3', '2026-Q4') или только за конкретный
  квартал/месяц?"}
plan_joins.verdict: {"outcome": "plan", "graph_version": 181, "candidate_tables": ["bonuses", "employees"], "hit_edge_ids": []}
generate_sql.verdict: {"outcome": "sql", "escalated": false, "tables": 2}   # попытка 1, mid
validate_sql.verdict: {"outcome": "hallucination", "issues_count": 1}
diagnose.verdict: {"error_class": "semantics", "retry_futile": false}
generate_sql.verdict: {"outcome": "sql", "escalated": false, "tables": 2}   # попытка 2, mid
validate_sql.verdict: {"outcome": "hallucination", "issues_count": 1}
diagnose.verdict: {"error_class": "semantics", "retry_futile": false}
generate_sql.verdict: {"outcome": "sql", "escalated": true, "tables": 2}    # попытка 3, strong
validate_sql.verdict: {"outcome": "ok", "issues_count": 0, "enforced_limit": 1000}
interpret.verdict: {"outcome": "answer", "llm_calls": 2, "row_count": 1}
```

Между первой и второй попыткой в трейсе `llm.complete` ролью `strong` — та же
модель стенда, но код выбрал эскалацию по `retry_count` (D-016), а не узел.

```sql
SELECT COUNT(bonuses.bonus_id) AS total_bonuses
FROM bonuses LEFT JOIN employees ON bonuses.employee_id = employees.employee_id
WHERE (bonuses.period LIKE '2026-%') LIMIT 1000
```

```text
В 2026 году сотрудники получили 7 премий.
usage_notes: LEFT JOIN … IS NULL — «не был премирован»; bonuses не у всех сотрудников
```

## 5. Исчерпание и честная деградация (q2)

Три генерации, три отказа валидатора, fuse исчерпан → `degrade`:

```text
clarify.interrupt: {"question": "Какое поле в таблице `orders` хранит дату заказа
  (например, `order_date`, `created_at`)?"}
plan_joins.verdict: {"outcome": "plan", "graph_version": 181, "candidate_tables": ["orders", "customers"], "hit_edge_ids": []}
validate_sql.verdict: {"outcome": "hallucination", "issues_count": 1}   # ×3, между ними diagnose ×3
diagnose.verdict: {"error_class": "semantics", "retry_futile": false}   # ×3
degrade.verdict: {"cause": "technical", "has_variant": true, "used_llm": true, "llm_calls": 1}
```

Последняя (эскалированная) попытка сдала алиасы, которых нет в `FROM`:

```sql
SELECT COUNT(*) AS sold_count
FROM orders
INNER JOIN customers ON orders.customer_id = customers.customer_id
WHERE (c.country = 'RU' AND o.order_date >= '2026-01-01' AND o.order_date < '2027-01-01')
```

Валидатор прав: `c.`/`o.` не определены. Три отказа — дефект модели на локальном
стенде, а не валидатора. Итоговое состояние:

```text
outcome=degrade, retry_count=2, budget={"llm_calls": 8, "rub": 0.0}
error={"class": "validate_hallucination", "message": "часть данных по этому вопросу вам недоступна — повторите позже"}
final_answer={"text": "К сожалению, в данный момент невозможно выполнить ваш запрос из-за
  технической ошибки на стороне системы…", "sql": null, "cause": "technical"}
```

Отказ не выдаёт частичный результат за полный и не раскрывает схему — это
валидный исход протокола, не исключение.

## 6. Clarify: пауза и резюме

Пауза (`q5`): вопрос про кварталы → `interrupt()` → сессия в Valkey
(`thread_id be90c5e9…`, TTL 600 s) → автоответ «Премии сотрудников: таблицы
`employees` и `bonuses`, все сотрудники, за 2026 год» → **тот же** прогон
продолжается: `clarify` ×2 в маршруте (второй визит — резюме), затем планер.

Второй пример (`q2`): классификатор спрашивает поле даты, ответ — «Да, группируй
по `product_id` и названию товара, за 2026 год»; прогон продолжился, но план
остался `orders × customers` — `plan_joins` работает от исходного `question`,
а не от ответа на уточнение (S08 — вне объёма). Наблюдение зафиксировано, не
исправлено ([§7](#7-права-и-граф-и-цикл-уточнений)).

## 7. Права и граф (и цикл уточнений)

Снапшот графа один на все прогоны (5 рёбер), `graph_version` пинится в state
вместе с планом:

```text
graph_version=181 plan_graph_version=181          # q5, q3, q6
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

**Цикл уточнений (q4).** u_logist спрашивает про премии: в его мире таблиц
`employees`/`bonuses` не существует, поэтому классификатор уточняет, планер не
находит пути, ребро `plan_joins → clarify` возвращает в уточнение — четыре
резюме подряд, терминал не наступил:

```text
clarify.interrupt: {"question": "Какие именно премии вы имеете в виду? В доступной
  базе знаний нет информации о таблицах или колонках, связанных с премиями сотрудников.
  Есть только данные о выручке (таблицы orders, order_items, products)…"}
… (цикл plan_joins → clarify) … outcome=None, budget={"llm_calls": 5}
```

Чужих имён в пользовательском тексте нет: в состоянии прогона `employees|bonuses`
встречается 0 раз — все 4 вхождения в логе принадлежат диагностическим строкам
пробы ACL (`acl allowed_*: bonuses<->employees`). Это наблюдение, а не
исправление: сценарий «вопрос вне прав» упирается в отсутствие терминала для
повторяющихся уточнений (кандидат в backlog).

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
(`rel:e_employees_bonuses`, `graph_version=181`), сессия (`clarify` пауза/резюме
с сохранёнными капами — в q5 после резюме счётчик продолжился, а не обнулился).

## 9. Инструмент run_sql

Единственный канал исполнения — `RunSqlTool`: роль `agent_ro`, `LIMIT 1000`
принудительно, timeout 30 s, RLS по `app.user_id`. Что реально исполнилось
(из ответов, `row_count`):

| Прогон | SQL, дошедший до БД | Строк |
|---|---|---|
| q1 | `products ⋈ order_items ⋈ orders`, `GROUP BY orders.order_id` | 400 |
| q3 | `orders ⋈ campaigns`, `SUM(...)`, `GROUP BY campaigns.name` | 6 |
| q5 | `bonuses LEFT JOIN employees`, `COUNT(bonus_id)`, `period LIKE '2026-%'` | 1 |
| q2 | не исполнялся: трижды отклонён валидатором, `degrade` до `check_cost` | — |

В q2 SQL в state остался последним сгенерированным, но `final_answer.sql = null` —
невалидированный SQL не считается результатом, даже в отчёте.

## 10. Предохранители и их видимость

| Прогон | LLM-вызовов | Кап 8 | `retry_count` | Примечание |
|---|---|---|---|---|
| q1 | 5 | ок | 0 | нейтральный прогон |
| q3 | 6 | ок | 1 | один retry |
| q5 | 8 | на границе | 2 | три генерации + два диагноза + резюме clarify |
| q2 | 8 | на границе | 2 | восьмой вызов — внутри `degrade` (вход при счётчике 7) |
| q6 | 9 | превышение на 1 | 2 | `interpret_result` делает два вызова (7 → 9) |

q6 — единственный прогон, где счётчик вышел за 8. Причина не в отсутствии
гварда: `llm_guard` проверяет `budget_used.llm_calls >= 8` **на входе** в
LLM-узел, а `interpret_result` внутри узла делает до двух вызовов (черновик +
структурированный ответ). Гвард не пустил бы в следующий узел, но внутри узла
превышение на единицу возможно. Зафиксировано как расхождение канона
(«≤ 8 вызовов на прогон», state-agent) с поведением стенда.

Остальные предохранители в прогонах видны косвенно: `retry_count` растёт только
через гейты (`retry_generate_sql`), эскалация — по счётчику (`escalated: true`
на третьей попытке q2/q5/q6), `recursion_limit=50` не сработал ни разу
(максимум 17 узлов).

## 11. Что проверено тестами

```bash
uv run pytest src/tests/unit/test_graph.py -q               # рёбра, гейты, терминалы, гварды
uv run pytest src/tests/unit/test_clarify.py -q             # interrupt/resume, TTL
uv run pytest src/tests/unit/test_valkey_checkpointer.py -q # allowlist serde сессии
uv run pytest src/tests/unit/test_plan_joins.py -q          # план по графу, пины версии
uv run pytest src/tests/unit/test_run_sql_tool.py -q        # границы инструмента
uv run pytest src/tests/unit/test_interpret.py -q           # компакт → промпт (Decimal/date)
```

Живые прогоны выше дополняют юнит-уровень: тесты проверяют рёбра по флагам,
прогоны — что флаги реально выставляются моделью и граф доходит до терминала.
Полный контур — `make check`: на этом HEAD 1046 тестов зелёные.
