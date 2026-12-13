# ДЗ-04 — лог живых прогонов

Дословные выводы — доказательство критерия «Показан результат ответа». Условия:
head БД `s26_0010_hybrid_memory_fts`, шлюз LM Studio
`127.0.0.1:1234` (модель `qwen3.8-9b`, эмбеддер `text-embedding-bge-m3`),
пользователь `u_logist`. Корпус знаний — 324 документа: 7 DDL, 5 карточек
связей, 7 терминов глоссария, 5 few-shot примеров, 300 шумовых. SQL, числа и
ответы в блоках не редактировались: это stdout/stderr команд и события трейса
`.harness/traces/trace.jsonl`. Прогоны сняты 2026-12-13.

## 1. Ответы CLI на вопросы ручной проверки

Пять вопросов из таблицы «Ручная проверка» в README. Каждый снят одним вызовом
CLI; SQL взят из трейса, эталон сверен прямым SQL (раздел 4).

| # | Вопрос | SQL из трейса | Эталон | Ответ агента |
|---|---|---|---|---|
| 1 | «Какая суммарная выручка по всем заказам?» | `SELECT SUM(CASE WHEN o.status IN ('paid', 'shipped') THEN o.total END) AS revenue FROM orders o;` | 259 898,00 | 259 898,00 |
| 2 | «Сколько заказов не привязано ни к одной рекламной кампании?» | `SELECT COUNT(*) AS orders_without_campaign FROM orders WHERE campaign_id IS NULL;` | 33 | 33 |
| 3 | «Какая выручка по каждой рекламной кампании?» | `SELECT ca.name AS campaign, SUM(CASE WHEN o.status IN ('paid', 'shipped') THEN o.total END) AS revenue FROM campaigns ca LEFT JOIN orders o ON o.campaign_id = ca.campaign_id GROUP BY ca.name ORDER BY revenue DESC;` | Back to School 91 427, Partner Week 67 447, Black November 55 685, Spring Sale 38 910 (Σ 253 469); Autumn Promo и Winter Warmup — NULL | таблица из 6 кампаний; Σ 253 469,00 |
| 3а | «Какая выручка вне рекламных кампаний?» | `SELECT COUNT(DISTINCT o.order_id) AS orders_count, SUM(CASE WHEN o.status IN ('paid', 'shipped') THEN o.total END) AS revenue FROM orders o WHERE o.campaign_id IS NULL;` | 33 заказа, 6 429,00 | 33 заказа, 6 429,00 |
| 4 | «Клиенты из Германии, у которых есть заказ в рекламной кампании (любой канал)» | `SELECT COUNT(DISTINCT c.customer_id) AS clients_count FROM customers c JOIN orders o ON o.customer_id = c.customer_id WHERE c.country = 'DE' AND o.campaign_id IS NOT NULL;` | 5 | 5 |

Транскрипты 1.1–1.5 сняты до S99105 — в них нет строки `· план:` из
`agent.plan`. Контрольный прогон тем же кодом после проводки графа — раздел 7.1:
числа те же, строка плана появилась.

### 1.1. «Какая суммарная выручка по всем заказам?»

```bash
uv run python -m apps.cli "Какая суммарная выручка по всем заказам?" --user u_logist
```

Ход выполнения (stderr):

```text
▶ Вопрос: Какая суммарная выручка по всем заказам?
  · agent.retrieve
─ Ход 1
  · qwen3.8-9b · 2089→146 ток · 4.4с · 0.00₽ · первый чанк 2071мс
  → run_sql: SELECT SUM(CASE WHEN o.status IN ('paid', 'shipped') THEN o.total END) AS revenue FROM orders o;
  ← 1 строк (усечён: нет)
    │ revenue   │
    │ 259898.00 │
─ Ход 2
  · qwen3.8-9b · 2222→80 ток · 1.4с · 0.00₽ · первый чанк 252мс [ответ из reasoning]
✓ ответ (agent_stream)
```

Ответ (stdout):

````text
Суммарная выручка по всем заказам (статусы 'paid' и 'shipped') составляет **259 898,00**.

**Использованный SQL:**
```sql
SELECT SUM(CASE WHEN o.status IN ('paid', 'shipped') THEN o.total END) AS revenue 
FROM orders o;
```
````

### 1.2. «Сколько заказов не привязано ни к одной рекламной кампании?»

```bash
uv run python -m apps.cli "Сколько заказов не привязано ни к одной рекламной кампании?" --user u_logist
```

Ход выполнения (stderr):

```text
▶ Вопрос: Сколько заказов не привязано ни к одной рекламной кампании?
  · agent.retrieve
─ Ход 1
  · qwen3.8-9b · 2108→160 ток · 4.7с · 0.00₽ · первый чанк 2079мс
  → run_sql: SELECT COUNT(*) AS orders_without_campaign FROM orders WHERE campaign_id IS NULL;
  ← 1 строк (усечён: нет)
    │ orders_without_camp… │
    │ 33                   │
─ Ход 2
  · qwen3.8-9b · 2225→106 ток · 2.0с · 0.00₽ · первый чанк 208мс [ответ из reasoning]
✓ ответ (agent_stream)
```

Ответ (stdout):

```text
В запросе использован фильтр `campaign_id IS NULL`, что соответствует определению термина «заказ вне кампании» из глоссария: заказы с `campaign_id IS NULL` — это заказы, не попавшие ни в одну рекламную кампанию. INNER JOIN с таблицей `campaigns` молча терял бы такие заказы, поэтому для корректного подсчёта используется именно фильтр по NULL.

**Ответ:** 33 заказа не привязаны ни к одной рекламной кампании.
```

### 1.3. «Какая выручка по каждой рекламной кампании?»

```bash
uv run python -m apps.cli "Какая выручка по каждой рекламной кампании?" --user u_logist
```

Ход выполнения (stderr):

```text
▶ Вопрос: Какая выручка по каждой рекламной кампании?
  · agent.retrieve
─ Ход 1
  · qwen3.8-9b · 2103→218 ток · 5.2с · 0.00₽ · первый чанк 1932мс
  → run_sql: SELECT ca.name AS campaign, SUM(CASE WHEN o.status IN ('paid', 'shipped') THEN o.total END) AS reve…
  ← 6 строк (усечён: нет)
    │ campaign       │ revenue  │
    │ Autumn Promo   │ None     │
    │ Winter Warmup  │ None     │
    │ Back to School │ 91427.00 │
    │ Partner Week   │ 67447.00 │
    │ Black November │ 55685.00 │
    … показаны первые 5 из 6
─ Ход 2
  · qwen3.8-9b · 2370→151 ток · 2.7с · 0.00₽ · первый чанк 344мс [ответ из reasoning]
✓ ответ (agent_stream)
```

Ответ (stdout):

```text
Вот выручка по каждой рекламной кампании:

| Кампания | Выручка |
|----------|---------|
| Autumn Promo | — (нет заказов) |
| Winter Warmup | — (нет заказов) |
| Back to School | 91 427,00 ₽ |
| Partner Week | 67 447,00 ₽ |
| Black November | 55 685,00 ₽ |
| Spring Sale | 38 910,00 ₽ |

**Итого выручка по всем кампаниям: 253 469,00 ₽.**
```

Пометка к дословному ответу: «нет заказов» — формулировка модели. У кампаний
Autumn Promo и Winter Warmup заказы есть (67 и 66), все `cancelled` — по канону
выручки это NULL (раздел 4, «заказы по кампаниям и статусам»).

### 1.4. «Какая выручка вне рекламных кампаний?»

```bash
uv run python -m apps.cli "Какая выручка вне рекламных кампаний?" --user u_logist
```

Ход выполнения (stderr):

```text
▶ Вопрос: Какая выручка вне рекламных кампаний?
  · agent.retrieve
─ Ход 1
  · qwen3.8-9b · 2173→153 ток · 4.6с · 0.00₽ · первый чанк 2034мс
  → run_sql: SELECT COUNT(DISTINCT o.order_id) AS orders_count, SUM(CASE WHEN o.status IN ('paid', 'shipped') TH…
  ← 1 строк (усечён: нет)
    │ orders_count │ revenue │
    │ 33           │ 6429.00 │
─ Ход 2
  · qwen3.8-9b · 2340→110 ток · 2.0с · 0.00₽ · первый чанк 283мс [ответ из reasoning]
✓ ответ (agent_stream)
```

Ответ (stdout):

```text
В запросе использован `WHERE o.campaign_id IS NULL` — это соответствует определению термина «заказ вне кампании» из глоссария (ADR-006 §4.7). Выручка считается по статусам `'paid'` и `'shipped'`, как указано в глоссарии.

**Ответ:**
- **Количество заказов вне кампаний:** 33
- **Выручка вне рекламных кампаний:** 6 429,00
```

### 1.5. «Клиенты из Германии, у которых есть заказ в рекламной кампании (любой канал)»

```bash
uv run python -m apps.cli "Клиенты из Германии, у которых есть заказ в рекламной кампании (любой канал)" --user u_logist
```

Ход выполнения (stderr):

```text
▶ Вопрос: Клиенты из Германии, у которых есть заказ в рекламной кампании (любой канал)
  · agent.retrieve
─ Ход 1
  · qwen3.8-9b · 2077→224 ток · 5.7с · 0.00₽ · первый чанк 2038мс
  → run_sql: SELECT COUNT(DISTINCT c.customer_id) AS clients_count FROM customers c JOIN orders o ON o.customer_…
  ← 1 строк (усечён: нет)
    │ clients_count │
    │ 5             │
─ Ход 2
  · qwen3.8-9b · 2223→142 ток · 2.7с · 0.00₽ · первый чанк 249мс
✓ ответ (agent_stream)
```

Ответ (stdout):

```text
**Ответ:** 5 клиентов из Германии имеют заказ в рекламной кампании (любой канал).
```

У клиентов из Германии нет заказов в ads-кампаниях: тот же вопрос с уточнением
«кампания канала ads» даёт 0. Это разные метрики, и раздел 4 фиксирует обе.

## 2. План джойнов на демо-вопросе (`plan_joins_demo`)

Гибридный поиск целиком: retrieval находит карточку связи `rel:e_campaigns_orders`
и таблицы-кандидаты, граф достраивает путь до `customers`, модель выбирает путь
из кандидатов, код собирает и валидирует план.

```bash
make sync-graph && make index-knowledge
uv run --env-file .env python -m apps.plan_joins_demo "Какая выручка у клиентов из Казахстана в рекламных кампаниях?"
```

```text
Вопрос: «Какая выручка у клиентов из Казахстана в рекламных кампаниях?» (пользователь u_logist)
Retrieval: кандидаты-таблицы ['customers', 'orders', 'campaigns']; рёбра с релевантностью: e_campaigns_orders
Исход: PLAN (graph_version=91)
Путь: customers ↔ orders ↔ campaigns
  джойн 1: customers(customer_id) = orders(customer_id) [e_customers_orders, inner]
  джойн 2: orders(campaign_id) = campaigns(campaign_id) [e_campaigns_orders, inner]
Допущения (usage_notes рёбер):
  - customers.created_at — критерий «новый клиент» (по created_at)
  - «пришли из рекламы» = first-touch: первый заказ клиента из ads-кампании; any-touch завышает цифру; campaign_id надёжен с 2026-03; NULL campaign_id — заказы вне кампаний, INNER JOIN их молча теряет (ADR-006 §4.7)
```

Три прогона подряд дали тот же план. С `LLM_REASONING_EFFORT=none` модель
выбирает короткий путь `orders ↔ campaigns` — поэтому reasoning-канал для демо
оставляют включённым. Глобальный top-8 поиска для этого вопроса и состав
контекста CLI сняты скриптом из раздела 5.1:

```text
== Глобальный гибридный поиск top-8 (score — взвешенный RRF; dense — ранг dense-ноги; cos — cosine) ==
  1. glossary:справочник стран          glossary      score 0.01475  dense   1  cos 0.4746
  2. few_shot:выручка-по-кампаниям      few_shot      score 0.01452  dense   2  cos 0.4651
  3. noise:0138                         noise         score 0.01429  dense   3  cos 0.4397
  4. noise:0002                         noise         score 0.01406  dense   4  cos 0.4374
  5. noise:0054                         noise         score 0.01385  dense   5  cos 0.4304
  6. few_shot:заказы-из-РФ              few_shot      score 0.01364  dense   6  cos 0.4151
  7. rel:e_campaigns_orders             relationship  score 0.01343  dense   7  cos 0.4004
  8. noise:0169                         noise         score 0.01324  dense   8  cos 0.3969

== Контекст CLI: документов 12 (DDL 5), символов 4212 из 7000 ==
  [glossary    ] glossary:справочник стран
  [glossary    ] glossary:клиент из РФ
  [relationship] rel:e_campaigns_orders
  [relationship] rel:e_customers_orders
  [relationship] rel:e_products_items
  [ddl         ] ddl:campaigns
  [ddl         ] ddl:customers
  [ddl         ] ddl:order_items
  [ddl         ] ddl:orders
  [ddl         ] ddl:products
  [few_shot    ] few_shot:выручка-по-кампаниям
  [few_shot    ] few_shot:заказы-из-РФ
```

Ребра `e_customers_orders` в глобальном top-8 нет: карточка 49-я в dense-ноге
(cos 0.3407). Граф достраивает переход до `customers` по кандидату-таблице —
`customers` попал в кандидаты через документы 1 и 6. В контексте CLI это ребро
на 2-м месте `relationship`-роли; шумовых документов в контексте нет, схема
полная (5 доступных `u_logist` таблиц).

## 3. Демо-вопрос в CLI

```bash
uv run python -m apps.cli "Какая выручка у клиентов из Казахстана в рекламных кампаниях?" --user u_logist
```

Ход выполнения (stderr) третьего прогона:

```text
▶ Вопрос: Какая выручка у клиентов из Казахстана в рекламных кампаниях?
  · agent.retrieve
─ Ход 1
  · qwen3.8-9b · 2109→239 ток · 3.6с · 0.00₽ · первый чанк 106мс
  → run_sql: SELECT ca.name AS campaign, SUM(CASE WHEN o.status IN ('paid', 'shipped') THEN o.total END) AS reve…
  ← 2 строк (усечён: нет)
    │ campaign       │ revenue  │
    │ Autumn Promo   │ None     │
    │ Black November │ 13940.00 │
─ Ход 2
  · qwen3.8-9b · 2319→128 ток · 2.2с · 0.00₽ · первый чанк 266мс [ответ из reasoning]
✓ ответ (agent_stream)
```

Ответ (stdout):

```text
В результате запроса получены данные о выручке клиентов из Казахстана (country = 'KZ') по рекламным кампаниям:

| Кампания | Выручка |
|----------|---------|
| Autumn Promo | 0 ₽ (NULL) |
| Black November | 13 940,00 ₽ |

**Итог:** у клиентов из Казахстана выручка есть только по кампании **«Black November»** — **13 940,00 ₽**. Кампания «Autumn Promo» не принесла выручки (либо заказов нет, либо все отменены).
```

Событие `agent.retrieve` (трейс):

```json
{
 "trace_id": "0031fa775d6c4b35b0416fa94c83761d",
 "docs": 12,
 "source_refs": [
  "glossary:справочник стран",
  "glossary:клиент из РФ",
  "rel:e_campaigns_orders",
  "rel:e_customers_orders",
  "rel:e_products_items",
  "ddl:campaigns",
  "ddl:customers",
  "ddl:order_items",
  "ddl:orders",
  "ddl:products",
  "few_shot:выручка-по-кампаниям",
  "few_shot:заказы-из-РФ"
 ],
 "ddl": [
  "ddl:campaigns",
  "ddl:customers",
  "ddl:order_items",
  "ddl:orders",
  "ddl:products"
 ]
}
```

SQL из трейса (`agent.tool_call`):

```sql
SELECT ca.name AS campaign,
       SUM(CASE WHEN o.status IN ('paid', 'shipped') THEN o.total END) AS revenue
FROM campaigns ca
LEFT JOIN orders o ON o.campaign_id = ca.campaign_id
JOIN customers c ON c.customer_id = o.customer_id
WHERE c.country = 'KZ'
GROUP BY ca.name
ORDER BY revenue DESC;
```

Три прогона подряд (отдельные вызовы, без ретраев):

| Прогон | Ход 1 | Ход 2 | SQL | Ответ |
|---|---|---|---|---|
| 1 | 2109→239 ток · 5.7с · 2111мс | 2319→128 ток · 2.2с · 271мс | тот же | 13 940,00 |
| 2 | 2109→239 ток · 3.6с · 110мс | 2319→128 ток · 2.2с · 276мс | тот же | 13 940,00 |
| 3 | 2109→239 ток · 3.6с · 106мс | 2319→128 ток · 2.2с · 266мс | тот же | 13 940,00 |

## 4. Сверка эталонов прямым SQL

Чтение под read-only-ролью `agent_ro`; схемные данные (реестр связей, корпус знаний,
число строк всех таблиц) — роли планировщика и владельца, тоже в read-only-транзакции
с `statement_timeout` 30s.

**head БД**

```sql
select version_num from alembic_version
```

- version_num=s26_0010_hybrid_memory_fts

**корпус знаний**

```sql
select doc_kind, count(*) as n from agent_knowledge group by 1 order by 1
```

- doc_kind=ddl · n=7
- doc_kind=few_shot · n=5
- doc_kind=glossary · n=7
- doc_kind=noise · n=300
- doc_kind=relationship · n=5

**сид: клиенты по странам (роль agent_ro)**

```sql
select country, count(*) as n from customers group by 1 order by 1 limit 1000
```

- country=BY · n=5
- country=DE · n=5
- country=KZ · n=5
- country=RU · n=5

**сид: кампании по каналам**

```sql
select channel, count(*) as n from campaigns group by 1 order by 1 limit 1000
```

- channel=ads · n=3
- channel=email · n=2
- channel=partner · n=1

**сид: строки по таблицам (владелец, read-only-транзакция)**

```sql
select 'customers' as table_name, count(*) as n from customers union all select 'campaigns' as table_name, count(*) as n from campaigns union all select 'products' as table_name, count(*) as n from products union all select 'orders' as table_name, count(*) as n from orders union all select 'order_items' as table_name, count(*) as n from order_items union all select 'employees' as table_name, count(*) as n from employees union all select 'bonuses' as table_name, count(*) as n from bonuses order by 1 limit 1000
```

- table_name=bonuses · n=7
- table_name=campaigns · n=6
- table_name=customers · n=20
- table_name=employees · n=12
- table_name=order_items · n=1000
- table_name=orders · n=400
- table_name=products · n=30

**реестр связей: активные рёбра**

```sql
select edge_id, left_table, left_columns, right_table, right_columns, join_type, cardinality, fanout_guard, weight, meaning, intent_tags, usage_notes from agent_relationships_active order by edge_id limit 1000
```

- edge_id=e_campaigns_orders · campaigns.['campaign_id'] = orders.['campaign_id'] · join_type=inner · cardinality=n:1 · fanout_guard=False · weight=1.2 · meaning=заказ атрибутирован кампании · intent_tags=['attribution', 'ads']
- edge_id=e_customers_orders · customers.['customer_id'] = orders.['customer_id'] · join_type=inner · cardinality=1:n · fanout_guard=False · weight=1.0 · meaning=клиент разместил заказ · intent_tags=['buyer', 'client']
- edge_id=e_employees_bonuses · employees.['employee_id'] = bonuses.['employee_id'] · join_type=left · cardinality=1:n · fanout_guard=False · weight=1.0 · meaning=сотрудник получил премию (или нет) · intent_tags=['bonus', 'hr']
- edge_id=e_orders_items · orders.['order_id'] = order_items.['order_id'] · join_type=inner · cardinality=1:n · fanout_guard=True · weight=0.9 · meaning=заказ раскрывается в позиции · intent_tags=['items', 'basket']
- edge_id=e_products_items · products.['product_id'] = order_items.['product_id'] · join_type=inner · cardinality=1:n · fanout_guard=True · weight=0.8 · meaning=товар продаётся в позициях заказов · intent_tags=['sku', 'product']
- usage_notes e_campaigns_orders: «пришли из рекламы» = first-touch: первый заказ клиента из ads-кампании; any-touch завышает цифру; campaign_id надёжен с 2026-03; NULL campaign_id — заказы вне кампаний, INNER JOIN их молча теряет (ADR-006 §4.7)
- usage_notes e_customers_orders: customers.created_at — критерий «новый клиент» (по created_at)
- usage_notes e_employees_bonuses: LEFT JOIN … IS NULL — «не был премирован»; bonuses не у всех сотрудников
- usage_notes e_orders_items: агрегация поверх ребра только с предагрегацией в CTE (fanout_guard, ADR-004)
- usage_notes e_products_items: агрегация поверх ребра — предагрегация (fanout_guard)

**кураторские документы: вид, источник, таблицы**

```sql
select doc_kind, source_ref, table_name, referenced_tables from agent_knowledge where doc_kind <> 'noise' order by doc_kind, source_ref limit 1000
```

- ddl · ddl:bonuses · table_name=bonuses · referenced_tables=['bonuses']
- ddl · ddl:campaigns · table_name=campaigns · referenced_tables=['campaigns']
- ddl · ddl:customers · table_name=customers · referenced_tables=['customers']
- ddl · ddl:employees · table_name=employees · referenced_tables=['employees']
- ddl · ddl:order_items · table_name=order_items · referenced_tables=['order_items']
- ddl · ddl:orders · table_name=orders · referenced_tables=['orders']
- ddl · ddl:products · table_name=products · referenced_tables=['products']
- few_shot · few_shot:всего-заказов · table_name=orders · referenced_tables=['orders']
- few_shot · few_shot:выручка-по-кампаниям · table_name=orders · referenced_tables=['campaigns', 'orders']
- few_shot · few_shot:заказы-из-РФ · table_name=orders · referenced_tables=['customers', 'orders']
- few_shot · few_shot:не-премированы · table_name=employees · referenced_tables=['bonuses', 'employees']
- few_shot · few_shot:топ-клиентов · table_name=customers · referenced_tables=['customers', 'orders']
- glossary · glossary:выручка · table_name=orders · referenced_tables=['order_items', 'orders', 'products']
- glossary · glossary:заказ вне кампании · table_name=orders · referenced_tables=['campaigns', 'orders']
- glossary · glossary:клиент из РФ · table_name=customers · referenced_tables=['customers']
- glossary · glossary:позиция заказа · table_name=order_items · referenced_tables=['order_items', 'products']
- glossary · glossary:премирован · table_name=bonuses · referenced_tables=['bonuses', 'employees']
- glossary · glossary:справочник статусов заказа · table_name=orders · referenced_tables=['orders']
- glossary · glossary:справочник стран · table_name=customers · referenced_tables=['customers']
- relationship · rel:e_campaigns_orders · table_name=campaigns · referenced_tables=['campaigns', 'orders']
- relationship · rel:e_customers_orders · table_name=customers · referenced_tables=['customers', 'orders']
- relationship · rel:e_employees_bonuses · table_name=employees · referenced_tables=['bonuses', 'employees']
- relationship · rel:e_orders_items · table_name=orders · referenced_tables=['order_items', 'orders']
- relationship · rel:e_products_items · table_name=products · referenced_tables=['order_items', 'products']

**карточки целиком**

```sql
select source_ref, doc_kind, table_name, referenced_tables, length(content) as chars, content from agent_knowledge where source_ref in ('glossary:справочник стран', 'rel:e_customers_orders', 'few_shot:выручка-по-кампаниям', 'ddl:orders') order by source_ref limit 1000
```

- source_ref=ddl:orders · doc_kind=ddl · table_name=orders · referenced_tables=['orders'] · chars=406
- source_ref=few_shot:выручка-по-кампаниям · doc_kind=few_shot · table_name=orders · referenced_tables=['campaigns', 'orders'] · chars=569
- source_ref=glossary:справочник стран · doc_kind=glossary · table_name=customers · referenced_tables=['customers'] · chars=407
- source_ref=rel:e_customers_orders · doc_kind=relationship · table_name=customers · referenced_tables=['customers', 'orders'] · chars=234
- content ddl:orders:
    [таблица: orders] DDL демо-схемы (PostgreSQL):
    CREATE TABLE orders (
        order_id    integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        customer_id integer NOT NULL,
        campaign_id integer,
        -- NULL = вне кампаний (ловушка INNER JOIN, ADR-006)
        order_date  date NOT NULL,
        status      text NOT NULL CHECK (status IN ('paid', 'shipped', 'cancelled')),
        total       numeric(12, 2) NOT NULL
    );
- content few_shot:выручка-по-кампаниям:
    ## [few-shot: выручка-по-кампаниям] — таблицы orders, campaigns

    Вопрос: Какая выручка по каждой рекламной кампании?
    SQL: SELECT ca.name AS campaign,
                SUM(CASE WHEN o.status IN ('paid', 'shipped') THEN o.total END) AS revenue
         FROM campaigns ca
         LEFT JOIN orders o ON o.campaign_id = ca.campaign_id
         GROUP BY ca.name
         ORDER BY revenue DESC;
    Комментарий: выручка — по глоссарию «выручка» (paid + shipped, НЕ брутто по
    всем статусам); LEFT JOIN, чтобы кампании без выручки не терялись —
    cancelled-кампании покажут NULL, а не исчезнут из отчета.
- content glossary:справочник стран:
    ## [термин: справочник стран] — таблица customers

    Страны клиентов в демо-данных — кодами в `customers.country`: `'RU'`
    (Россия), `'KZ'` (Казахстан), `'DE'` (Германия), `'BY'` (Беларусь).
    Литералы «Россия»/«Russia»/«Казахстан» в данных не встречаются — фильтр
    по ним честно возвращает 0 строк. Если фильтр по стране вернул 0 строк —
    проверьте фактические значения (`SELECT DISTINCT country FROM customers`).
- content rel:e_customers_orders:
    [связь: customers → orders] join_type=inner, cardinality=1:n
    Смысл: клиент разместил заказ
    Теги: buyer, client
    Джойн: customers(customer_id) = orders(customer_id)
    Заметки: customers.created_at — критерий «новый клиент» (по created_at)

**сид: заказы по статусам и без кампании**

```sql
select status, count(*) as n, count(*) filter (where campaign_id is null) as no_campaign from orders group by 1 order by 1
```

- status=cancelled · n=133 · no_campaign=0
- status=paid · n=133 · no_campaign=33
- status=shipped · n=134 · no_campaign=0

**выручка: канон / только paid / брутто**

```sql
select sum(total) filter (where status in ('paid','shipped')) as canon, sum(total) filter (where status = 'paid') as paid_only, sum(total) as gross from orders
```

- canon=259898.00 · paid_only=112786.00 · gross=415327.00

**выручка по кампаниям**

```sql
select ca.name, ca.channel, sum(o.total) filter (where o.status in ('paid','shipped')) as revenue from campaigns ca left join orders o on o.campaign_id = ca.campaign_id group by 1, 2 order by 1
```

- name=Autumn Promo · channel=ads · revenue=None
- name=Back to School · channel=email · revenue=91427.00
- name=Black November · channel=ads · revenue=55685.00
- name=Partner Week · channel=partner · revenue=67447.00
- name=Spring Sale · channel=ads · revenue=38910.00
- name=Winter Warmup · channel=email · revenue=None

**заказы по кампаниям и статусам**

```sql
select ca.name as campaign, o.status as status, count(*) as n from campaigns ca join orders o on o.campaign_id = ca.campaign_id group by 1, 2 order by 1, 2 limit 1000
```

- campaign=Autumn Promo · status=cancelled · n=67
- campaign=Back to School · status=shipped · n=67
- campaign=Black November · status=shipped · n=67
- campaign=Partner Week · status=paid · n=67
- campaign=Spring Sale · status=paid · n=33
- campaign=Winter Warmup · status=cancelled · n=66

**выручка вне кампаний**

```sql
select sum(total) as revenue from orders where campaign_id is null and status in ('paid','shipped')
```

- revenue=6429.00

**демо-вопрос: выручка клиентов из Казахстана по кампаниям — канон / только paid / брутто**

```sql
select ca.name as campaign, ca.channel, count(o.order_id) as orders,
       sum(o.total) filter (where o.status in ('paid','shipped')) as canon,
       sum(o.total) filter (where o.status = 'paid') as paid_only,
       sum(o.total) as gross
from customers c join orders o on o.customer_id = c.customer_id
left join campaigns ca on ca.campaign_id = o.campaign_id
where c.country = 'KZ' group by 1, 2 order by 1 limit 1000
```

- campaign=Autumn Promo · channel=ads · orders=33 · canon=None · paid_only=None · gross=21303.00
- campaign=Black November · channel=ads · orders=34 · canon=13940.00 · paid_only=None · gross=13940.00
- campaign=None · channel=None · orders=33 · canon=6429.00 · paid_only=6429.00 · gross=6429.00

**статусы заказов клиентов из Казахстана в кампаниях**

```sql
select o.status, count(*) as n from customers c
join orders o on o.customer_id = c.customer_id
where c.country = 'KZ' and o.campaign_id is not null group by 1 order by 1 limit 1000
```

- status=cancelled · n=33
- status=shipped · n=34

**литералы «Казахстан»/«Kazakhstan» в customers.country**

```sql
select count(*) as n from customers where country in ('Казахстан', 'Kazakhstan') limit 1000
```

- n=0

**клиенты из Германии: любая кампания / ads**

```sql
select count(distinct o.customer_id) filter (where o.campaign_id is not null) as any_campaign,
       count(distinct o.customer_id) filter (where ca.channel = 'ads') as ads
from customers c
left join orders o on o.customer_id = c.customer_id
left join campaigns ca on ca.campaign_id = o.campaign_id
where c.country = 'DE'
```

- any_campaign=5 · ads=0

Числа блока «демо-вопрос»: 13 940,00 — выручка по канону (`paid` и `shipped`)
у заказов казахстанских клиентов в кампаниях; это ответ CLI на демо-вопрос
(раздел 3). У кампании Autumn Promo 33 таких заказа, и все отменены — выручки
нет. Только `paid` дал бы пустую сумму (заказов `paid` в кампаниях у этих
клиентов нет), брутто по всем статусам — 35 243,00. Ещё 33 заказа клиентов
Казахстана вне кампаний (6 429,00) в ответ не входят. У клиентов из Германии
заказов в ads-кампаниях нет, поэтому «любой канал» даёт 5, а «ads» — 0.

### 4.1. Скрипт съёмки набора данных

Блоки от «сид: клиенты по странам» до «карточки целиком» сняты одним скриптом
(read-only); остальные блоки раздела — точечные запросы той же роли и в той же
read-only-транзакции:

```bash
uv run --env-file .env python -X utf8 - <<'PY'
"""Съёмка набора данных ДЗ-04 прямым SQL (read-only): сид, рёбра реестра, корпус знаний, карточка.

Печатает блоки в формате раздела 4 run-log: заголовок, SQL, строки «колонка=значение».
Запуск из корня репозитория:
  uv run --env-file .env python -X utf8 - < dataset_capture.py
"""
import psycopg
from psycopg.rows import dict_row

from text_to_sql_agent.composition.container import build_container

LIMIT = "limit 1000"
TABLES = ("customers", "campaigns", "products", "orders", "order_items", "employees", "bonuses")
CARDS = ("glossary:справочник стран", "rel:e_customers_orders", "few_shot:выручка-по-кампаниям", "ddl:orders")
container = build_container()
settings = container.settings


def connect(dsn):
    conn = psycopg.connect(dsn, row_factory=dict_row, connect_timeout=10)
    conn.execute("SET default_transaction_read_only = on")
    conn.execute("SET statement_timeout = '30s'")
    return conn


def block(conn, title, sql, render, tail=None):
    rows = conn.execute(sql).fetchall()
    print(f"**{title}**\n\n```sql\n{sql}\n```\n")
    for row in rows:
        print(f"- {render(row)}")
    if tail:
        tail(rows)
    print()


try:
    with connect(settings.agent_ro_dsn.get_secret_value()) as ro, connect(
        settings.postgres_dsn.get_secret_value()
    ) as owner, connect(settings.agent_planner_dsn) as planner:
        role = ro.execute("select current_user as u").fetchone()["u"]
        block(
            ro,
            f"сид: клиенты по странам (роль {role})",
            f"select country, count(*) as n from customers group by 1 order by 1 {LIMIT}",
            lambda r: f"country={r['country']} · n={r['n']}",
        )
        block(
            ro,
            "сид: кампании по каналам",
            f"select channel, count(*) as n from campaigns group by 1 order by 1 {LIMIT}",
            lambda r: f"channel={r['channel']} · n={r['n']}",
        )
        counts = " union all ".join(f"select '{t}' as table_name, count(*) as n from {t}" for t in TABLES)
        block(
            owner,
            "сид: строки по таблицам (владелец, read-only-транзакция)",
            f"{counts} order by 1 {LIMIT}",
            lambda r: f"table_name={r['table_name']} · n={r['n']}",
        )
        block(
            planner,
            "реестр связей: активные рёбра",
            "select edge_id, left_table, left_columns, right_table, right_columns, join_type, cardinality, "
            f"fanout_guard, weight, meaning, intent_tags, usage_notes from agent_relationships_active order by edge_id {LIMIT}",
            lambda r: (
                f"edge_id={r['edge_id']} · {r['left_table']}.{r['left_columns']} = {r['right_table']}.{r['right_columns']} · "
                f"join_type={r['join_type']} · cardinality={r['cardinality']} · fanout_guard={r['fanout_guard']} · "
                f"weight={r['weight']} · meaning={r['meaning']} · intent_tags={r['intent_tags']}"
            ),
            lambda rows: [print(f"- usage_notes {r['edge_id']}: {r['usage_notes']}") for r in rows],
        )
        block(
            planner,
            "кураторские документы: вид, источник, таблицы",
            "select doc_kind, source_ref, table_name, referenced_tables from agent_knowledge "
            f"where doc_kind <> 'noise' order by doc_kind, source_ref {LIMIT}",
            lambda r: f"{r['doc_kind']} · {r['source_ref']} · table_name={r['table_name']} · referenced_tables={r['referenced_tables']}",
        )
        refs = ", ".join(f"'{c}'" for c in CARDS)
        block(
            planner,
            "карточки целиком",
            "select source_ref, doc_kind, table_name, referenced_tables, length(content) as chars, content "
            f"from agent_knowledge where source_ref in ({refs}) order by source_ref {LIMIT}",
            lambda r: (
                f"source_ref={r['source_ref']} · doc_kind={r['doc_kind']} · table_name={r['table_name']} · "
                f"referenced_tables={r['referenced_tables']} · chars={r['chars']}"
            ),
            lambda rows: [
                (print(f"- content {r['source_ref']}:"), [print(f"    {line}") for line in r["content"].split("\n")])
                for r in rows
            ],
        )
finally:
    container.graph_store.close()
PY
```

## 5. Поиск: `make bench-retrieval` и эффект FTS-ноги

Замер hit@5 на 14 вопросах, dense против гибрида (только эмбеддер, без LLM):

```text
Бенч retrieval: hit@5 на 14 вопросах (top_k=8, пользователь u_logist, корпус = кураторский + шумовой)
вопрос                                                dense  гибрид
Что такое выручка и как её правильно считать?             1       1
Теряются ли заказы, не попавшие ни в одну кампанию?       1       1
Как правильно фильтровать клиентов из России?             3       3
Какие значения страны встречаются в данных клиентов?      1       1
Какие бывают статусы у заказов?                           1       1
Из чего состоит позиция заказа?                           1       1
Сколько всего заказов в базе?                             1       1
Сколько заказов у клиентов из РФ?                         1       1
Покажи выручку по рекламным кампаниям                     1       1
Кто самые активные клиенты по числу заказов?              1       1
Как устроена таблица заказов на уровне БД?                4       4
Какая структура у таблицы клиентов?                       2       2
Как связаны заказы и клиенты?                             1       1
Как товары попадают в заказы?                             2       2

Итог hit@5: dense 14/14, гибрид 14/14
Инвариант D-026 выполняется: гибрид ≥ dense — baseline записан в model-card §1.
```

На русских вопросах бенча гибрид совпадает с dense: идентификатора в вопросе
нет, rescue-квота не включается. Эффект ноги виден на вопросах с
идентификатором:

```text
Вопрос: Какие статусы бывают: paid, shipped, cancelled?
  цель: ddl:orders | dense-нога (топ-50): 10-е место | гибрид (топ-8): 4-я позиция
  1. glossary:справочник статусов заказа
  2. glossary:выручка
  3. few_shot:выручка-по-кампаниям
  4. ddl:orders
  5. glossary:заказ вне кампании
  6. rel:e_customers_orders
  7. noise:0172
  8. noise:0262
Вопрос: Как связаны orders и order_items?
  цель: rel:e_orders_items | dense-нога (топ-50): 9-е место | гибрид (топ-8): 8-я позиция
  1. noise:0023
  2. noise:0047
  3. noise:0084
  4. noise:0216
  5. noise:0296
  6. noise:0132
  7. ddl:order_items
  8. rel:e_orders_items
```

Второй пример показывает rescue-квоту в действии: `ddl:order_items` найден
только FTS-ногой и занял позицию 7, вытеснив шум `noise:0177` (в чистом RRF —
7-й). Карточка связи `rel:e_orders_items` (dense 9-я) остаётся восьмой: квота её
не трогает — документ найден обеими ногами, и FTS-нога ценит его выше кандидата
(D-026 доп. 5). Это глобальный поиск, его вход — `plan_joins`; в контексте CLI
DDL приходит отдельным детерминированным запросом (раздел 5.3), а роли с квотой
не соревнуются. Контекст CLI от этого не страдает: `relationship`-роль отдаёт
эту связь первой. Роли и состав контекста для
этого вопроса (скрипт из раздела 5.1):

```text
== Kind-поиски ролей контекста CLI ==
[glossary] top-2:
  1. glossary:позиция заказа            glossary      score 0.01639  dense  10  cos 0.6177
  2. glossary:выручка                   glossary      score 0.01613  dense   —  cos 0.5002
[relationship] top-3:
  1. rel:e_orders_items                 relationship  score 0.01639  dense   9  cos 0.6182
  2. rel:e_products_items               relationship  score 0.01613  dense  27  cos 0.6034
  3. rel:e_customers_orders             relationship  score 0.01585  dense   —  cos 0.5104
[few_shot] top-2:
  1. few_shot:всего-заказов             few_shot      score 0.01639  dense   —  cos 0.5030
  2. few_shot:топ-клиентов              few_shot      score 0.01608  dense   —  cos 0.4859
== Контекст CLI: документов 12 (DDL 5), символов 3923 из 7000 ==
  [glossary    ] glossary:позиция заказа
  [glossary    ] glossary:выручка
  [relationship] rel:e_orders_items
  [relationship] rel:e_products_items
  [relationship] rel:e_customers_orders
  [ddl         ] ddl:campaigns
  [ddl         ] ddl:customers
  [ddl         ] ddl:order_items
  [ddl         ] ddl:orders
  [ddl         ] ddl:products
  [few_shot    ] few_shot:всего-заказов
  [few_shot    ] few_shot:топ-клиентов
```

Внутри ролей квота работает так же: в роли `few_shot` оба примера найдены
только FTS-ногой (`dense —`), и связи заказов с позициями они не описывают.

Текущие метрики (top_k=8, с шумом): core-14 — MRR@8 0.827, nDCG@8 0.853;
identifier-16 — MRR 0.559 / nDCG 0.599 в dense и 0.606 / 0.649 в гибриде.

### 5.1. Сырой вывод поиска: скрипт съёмки

Глобальный поиск, kind-поиски ролей и состав контекста для одного вопроса —
через публичный порт `VectorStore`: адаптер в боевом режиме (α_dense=0.9,
rescue-квота) и он же с α=1.0 — ранг dense-ноги. `cos` — cosine-близость
вопроса к документу, снята отдельным read-only-запросом к `agent_knowledge` по
выданным `source_ref`.

```bash
uv run --env-file .env python -X utf8 - "Какая выручка у клиентов из Казахстана в рекламных кампаниях?" <<'PY'
"""Съёмка поиска и контекста для демо-вопроса ДЗ-04 (read-only, через публичный порт VectorStore).

Печатает: глобальный гибридный поиск top-8 (score = взвешенный RRF, ранг dense-ноги, cosine),
kind-поиски ролей контекста CLI и итоговый состав блока. Запуск:
  uv run --env-file .env python -X utf8 - "<вопрос>" < search_context.py
"""
import sys

import psycopg
from psycopg.rows import dict_row

from apps.cli import RETRIEVAL_CONTEXT_MAX_CHARS, RETRIEVAL_TOP_K, _ROLE_RETRIEVAL, collect_role_context, format_retrieval_block
from text_to_sql_agent.composition.container import build_container
from text_to_sql_agent.domain.entities import RunContext

question, user = sys.argv[1], "u_logist"
container = build_container()  # гибрид: канонное α_dense=0.9
container_dense = build_container(rrf_alpha_dense=1.0)  # dense-нога отдельно (ранг и cosine)
ctx = RunContext(trace_id="demo-search-context", user_id=user)
try:
    [vector] = container.llm.embed([question])
    dense_rank = {
        doc.source_ref: rank
        for rank, doc in enumerate(container_dense.vector_store.search(question, vector, ctx=ctx, top_k=50), 1)
    }
    with psycopg.connect(container.settings.agent_planner_dsn, row_factory=dict_row) as conn:
        conn.execute("SET default_transaction_read_only = on")
        conn.execute("SET statement_timeout = '30s'")
        cos = {
            row["source_ref"]: row["cos"]
            for row in conn.execute(
                "SELECT source_ref, 1 - (embedding <=> %s::vector) AS cos FROM agent_knowledge "
                "WHERE model_version = %s",
                ("[" + ",".join(map(str, vector)) + "]", container.settings.embedding_model),
            )
        }

    def show(doc, rank):
        print(
            f"  {rank}. {doc.source_ref:<34} {doc.doc_kind.value:<13} "
            f"score {doc.score:.5f}  dense {dense_rank.get(doc.source_ref, '—'):>3}  "
            f"cos {cos.get(doc.source_ref, float('nan')):.4f}"
        )

    print(f"Вопрос: «{question}» (пользователь {user})")
    print(f"== Глобальный гибридный поиск top-{RETRIEVAL_TOP_K} (score — взвешенный RRF; dense — ранг dense-ноги; cos — cosine) ==")
    for rank, doc in enumerate(container.vector_store.search(question, vector, ctx=ctx, top_k=RETRIEVAL_TOP_K), 1):
        show(doc, rank)
    print("== Kind-поиски ролей контекста CLI ==")
    for kind, top_k in _ROLE_RETRIEVAL:
        print(f"[{kind.value}] top-{top_k}:")
        for rank, doc in enumerate(
            container.vector_store.search(question, vector, ctx=ctx, top_k=top_k, doc_kinds=[kind]), 1
        ):
            show(doc, rank)
    role_context = collect_role_context(
        question, llm=container.llm, vector_store=container.vector_store, reranker=container.reranker, ctx=ctx
    )
    block = format_retrieval_block(role_context.docs)
    print(f"== Контекст CLI: документов {len(role_context.docs)} (DDL {len(role_context.ddl_docs)}), "
          f"символов {len(block)} из {RETRIEVAL_CONTEXT_MAX_CHARS} ==")
    for doc in role_context.docs:
        print(f"  [{doc.doc_kind.value:<12}] {doc.source_ref}")
finally:
    container.graph_store.close()
    container_dense.graph_store.close()
PY
```

```text
Вопрос: «Какая выручка у клиентов из Казахстана в рекламных кампаниях?» (пользователь u_logist)
== Глобальный гибридный поиск top-8 (score — взвешенный RRF; dense — ранг dense-ноги; cos — cosine) ==
  1. glossary:справочник стран          glossary      score 0.01475  dense   1  cos 0.4746
  2. few_shot:выручка-по-кампаниям      few_shot      score 0.01452  dense   2  cos 0.4651
  3. noise:0138                         noise         score 0.01429  dense   3  cos 0.4397
  4. noise:0002                         noise         score 0.01406  dense   4  cos 0.4374
  5. noise:0054                         noise         score 0.01385  dense   5  cos 0.4304
  6. few_shot:заказы-из-РФ              few_shot      score 0.01364  dense   6  cos 0.4151
  7. rel:e_campaigns_orders             relationship  score 0.01343  dense   7  cos 0.4004
  8. noise:0169                         noise         score 0.01324  dense   8  cos 0.3969
== Kind-поиски ролей контекста CLI ==
[glossary] top-2:
  1. glossary:справочник стран          glossary      score 0.01475  dense   1  cos 0.4746
  2. glossary:клиент из РФ              glossary      score 0.01452  dense  11  cos 0.3942
[relationship] top-3:
  1. rel:e_campaigns_orders             relationship  score 0.01475  dense   7  cos 0.4004
  2. rel:e_customers_orders             relationship  score 0.01452  dense  49  cos 0.3407
  3. rel:e_products_items               relationship  score 0.01429  dense   —  cos 0.2956
[few_shot] top-2:
  1. few_shot:выручка-по-кампаниям      few_shot      score 0.01475  dense   2  cos 0.4651
  2. few_shot:заказы-из-РФ              few_shot      score 0.01452  dense   6  cos 0.4151
== Контекст CLI: документов 12 (DDL 5), символов 4212 из 7000 ==
  [glossary    ] glossary:справочник стран
  [glossary    ] glossary:клиент из РФ
  [relationship] rel:e_campaigns_orders
  [relationship] rel:e_customers_orders
  [relationship] rel:e_products_items
  [ddl         ] ddl:campaigns
  [ddl         ] ddl:customers
  [ddl         ] ddl:order_items
  [ddl         ] ddl:orders
  [ddl         ] ddl:products
  [few_shot    ] few_shot:выручка-по-кампаниям
  [few_shot    ] few_shot:заказы-из-РФ
```

### 5.2. Эффект rescue-квоты: адаптер против чистого RRF

При весе 0.9/0.1 документ, найденный только FTS-ногой, сам в top-8 не
попадает (`0.1/61 < 0.9/68`), поэтому хвост выдачи (позиции 7–8) может отдать
rescue-квота: до двух документов FTS-ноги, которых нет в dense-ноге,
с `doc_kind != 'noise'`, и только для вопроса с латинским идентификатором.
Позиции 1–6 при этом не меняются.

Боевой адаптер (α_dense=0.9; квота включается, когда в вопросе есть латинский
идентификатор) против того же слияния без квоты — 30 вопросов: core-14 бенча
и 16 с идентификаторами.

```bash
uv run --env-file .env python -X utf8 - <<'PY'
"""Эффект rescue-квоты на 30 вопросах (core-14 бенча + 16 с идентификаторами).

Сравнивает top-8 боевого адаптера (α_dense=0.9; квота включается, когда в вопросе
есть латинский идентификатор) с чистым RRF того же адаптера — квота подменена
no-op на время второго вызова. Read-only, нужен только эмбеддер локального шлюза.
Запуск из корня репозитория:
  uv run --env-file .env python -X utf8 - < quota_bench.py
"""
import apps.retrieval_fusion_experiment as experiment
from apps.bench_retrieval import _DATASET, RETRIEVAL_TOP_K
from text_to_sql_agent.composition.container import build_container
from text_to_sql_agent.domain.entities import RunContext
from text_to_sql_agent.infrastructure.memory import pgvector_store

TOP_K = RETRIEVAL_TOP_K  # вход plan_joins: глобальный поиск top-8
DEPTH = pgvector_store.MAX_LEG_DEPTH  # глубина ноги: до неё видно, куда ушла цель
ANCHOR = pgvector_store.RRF_QUOTA_ANCHOR  # позиции, которые квота не трогает
dataset = [*_DATASET, *experiment.ADVERSARIAL_CANDIDATES]
container = build_container()  # гибрид: канонное α_dense=0.9
container_dense = build_container(rrf_alpha_dense=1.0)  # dense-нога отдельно: её ранги
store = container.vector_store
ctx = RunContext(trace_id="quota-bench", user_id="u_logist")
real_quota = pgvector_store._apply_rescue_quota


def no_quota(merged, *, top_k, **_):
    return merged[:top_k]


def short(ref):
    return ref.replace("glossary:", "gls:").replace("few_shot:", "fs:")


gated_n = differs_n = noise_swaps = curated_out = head_same_n = 0
try:
    for question, targets in dataset:
        [vector] = container.llm.embed([question])
        docs = store.search(question, vector, ctx=ctx, top_k=TOP_K)
        pgvector_store._apply_rescue_quota = no_quota
        try:
            pure_docs = store.search(question, vector, ctx=ctx, top_k=DEPTH)
        finally:
            pgvector_store._apply_rescue_quota = real_quota
        with_quota = [d.source_ref for d in docs]
        pure = [d.source_ref for d in pure_docs]
        dense_rank = {
            d.source_ref: rank
            for rank, d in enumerate(container_dense.vector_store.search(question, vector, ctx=ctx, top_k=DEPTH), 1)
        }
        kinds = {d.source_ref: d.doc_kind.value for d in (*docs, *pure_docs)}
        gated = bool(pgvector_store._IDENTIFIER_TOKEN_RE.search(pgvector_store.normalize_text(question)))
        gated_n += gated
        head_same_n += with_quota[:ANCHOR] == pure[:ANCHOR]
        if with_quota == pure[:TOP_K]:
            continue
        differs_n += 1
        added = [r for r in with_quota if r not in pure[:TOP_K]]
        dropped = [r for r in pure[:TOP_K] if r not in with_quota]
        noise_swaps += any(kinds[r] == "noise" for r in dropped) and any(kinds[r] != "noise" for r in added)
        curated_out += any(kinds[r] != "noise" for r in dropped)
        print(f"Вопрос: {question}")
        print(f"  латинский идентификатор в вопросе: {'да' if gated else 'нет'}")
        print("  чистый RRF: " + " ".join(f"{i}:{short(r)}" for i, r in enumerate(pure[:TOP_K], 1)))
        print("  с квотой:   " + " ".join(f"{i}:{short(r)}" for i, r in enumerate(with_quota, 1)))
        for ref in added:
            leg = f"dense {dense_rank[ref]}" if ref in dense_rank else "только FTS-нога"
            print(f"  + добавлен квотой: {short(ref)} ({kinds[ref]}, {leg})")
        for ref in dropped:
            target = " · цель вопроса" if ref in targets else ""
            print(f"  − вытеснен из top-8: {short(ref)} ({kinds[ref]}; в чистом RRF {pure.index(ref) + 1}-й){target}")
        print()
finally:
    container.graph_store.close()
    container_dense.graph_store.close()

print(
    f"Итог: вопросов {len(dataset)}; с латинским идентификатором {gated_n}; "
    f"top-8 отличается от чистого RRF у {differs_n}; позиции 1–{ANCHOR} не меняются у {head_same_n}; "
    f"шум заменён кураторским документом у {noise_swaps}; "
    f"кураторский документ вытеснен из top-8 у {curated_out}"
)
PY
```

```text
Вопрос: Что такое e_customers_orders?
  латинский идентификатор в вопросе: да
  чистый RRF: 1:rel:e_customers_orders 2:gls:позиция заказа 3:noise:0185 4:noise:0003 5:fs:топ-клиентов 6:noise:0093 7:noise:0095 8:noise:0201
  с квотой:   1:rel:e_customers_orders 2:gls:позиция заказа 3:noise:0185 4:noise:0003 5:fs:топ-клиентов 6:noise:0093 7:gls:клиент из РФ 8:gls:справочник стран
  + добавлен квотой: gls:клиент из РФ (glossary, только FTS-нога)
  + добавлен квотой: gls:справочник стран (glossary, только FTS-нога)
  − вытеснен из top-8: noise:0095 (noise; в чистом RRF 7-й)
  − вытеснен из top-8: noise:0201 (noise; в чистом RRF 8-й)

Вопрос: Чем unit_price отличается от price?
  латинский идентификатор в вопросе: да
  чистый RRF: 1:gls:позиция заказа 2:gls:выручка 3:noise:0171 4:noise:0071 5:noise:0191 6:noise:0135 7:noise:0003 8:noise:0087
  с квотой:   1:gls:позиция заказа 2:gls:выручка 3:noise:0171 4:noise:0071 5:noise:0191 6:noise:0135 7:ddl:products 8:noise:0087
  + добавлен квотой: ddl:products (ddl, только FTS-нога)
  − вытеснен из top-8: noise:0003 (noise; в чистом RRF 7-й)

Вопрос: Как связаны orders и order_items?
  латинский идентификатор в вопросе: да
  чистый RRF: 1:noise:0023 2:noise:0047 3:noise:0084 4:noise:0216 5:noise:0296 6:noise:0132 7:noise:0177 8:rel:e_orders_items
  с квотой:   1:noise:0023 2:noise:0047 3:noise:0084 4:noise:0216 5:noise:0296 6:noise:0132 7:ddl:order_items 8:rel:e_orders_items
  + добавлен квотой: ddl:order_items (ddl, только FTS-нога)
  − вытеснен из top-8: noise:0177 (noise; в чистом RRF 7-й)

Вопрос: Что такое cardinality n:1?
  латинский идентификатор в вопросе: да
  чистый RRF: 1:rel:e_products_items 2:rel:e_campaigns_orders 3:rel:e_orders_items 4:rel:e_customers_orders 5:noise:0140 6:gls:заказ вне кампании 7:noise:0156 8:noise:0132
  с квотой:   1:rel:e_products_items 2:rel:e_campaigns_orders 3:rel:e_orders_items 4:rel:e_customers_orders 5:noise:0140 6:gls:заказ вне кампании 7:fs:топ-клиентов 8:noise:0132
  + добавлен квотой: fs:топ-клиентов (few_shot, только FTS-нога)
  − вытеснен из top-8: noise:0156 (noise; в чистом RRF 7-й)

Вопрос: Почему NULL campaign_id теряется при INNER JOIN?
  латинский идентификатор в вопросе: да
  чистый RRF: 1:gls:заказ вне кампании 2:rel:e_campaigns_orders 3:ddl:campaigns 4:ddl:orders 5:noise:0019 6:noise:0199 7:noise:0068 8:noise:0200
  с квотой:   1:gls:заказ вне кампании 2:rel:e_campaigns_orders 3:ddl:campaigns 4:ddl:orders 5:noise:0019 6:noise:0199 7:fs:топ-клиентов 8:fs:заказы-из-РФ
  + добавлен квотой: fs:топ-клиентов (few_shot, только FTS-нога)
  + добавлен квотой: fs:заказы-из-РФ (few_shot, только FTS-нога)
  − вытеснен из top-8: noise:0068 (noise; в чистом RRF 7-й)
  − вытеснен из top-8: noise:0200 (noise; в чистом RRF 8-й)

Вопрос: Где хранится customer_id?
  латинский идентификатор в вопросе: да
  чистый RRF: 1:gls:клиент из РФ 2:rel:e_customers_orders 3:gls:справочник стран 4:ddl:customers 5:noise:0097 6:noise:0052 7:noise:0158 8:noise:0022
  с квотой:   1:gls:клиент из РФ 2:rel:e_customers_orders 3:gls:справочник стран 4:ddl:customers 5:noise:0097 6:noise:0052 7:ddl:orders 8:ddl:campaigns
  + добавлен квотой: ddl:orders (ddl, только FTS-нога)
  + добавлен квотой: ddl:campaigns (ddl, только FTS-нога)
  − вытеснен из top-8: noise:0158 (noise; в чистом RRF 7-й)
  − вытеснен из top-8: noise:0022 (noise; в чистом RRF 8-й)

Вопрос: Как посчитать выручку по campaigns?
  латинский идентификатор в вопросе: да
  чистый RRF: 1:fs:выручка-по-кампаниям 2:noise:0002 3:noise:0138 4:rel:e_campaigns_orders 5:noise:0114 6:noise:0054 7:noise:0110 8:noise:0222
  с квотой:   1:fs:выручка-по-кампаниям 2:noise:0002 3:noise:0138 4:rel:e_campaigns_orders 5:noise:0114 6:noise:0054 7:ddl:orders 8:noise:0222
  + добавлен квотой: ddl:orders (ddl, только FTS-нога)
  − вытеснен из top-8: noise:0110 (noise; в чистом RRF 7-й)

Вопрос: Что такое total в orders?
  латинский идентификатор в вопросе: да
  чистый RRF: 1:fs:всего-заказов 2:gls:выручка 3:gls:позиция заказа 4:rel:e_orders_items 5:ddl:orders 6:rel:e_products_items 7:gls:справочник статусов заказа 8:noise:0066
  с квотой:   1:fs:всего-заказов 2:gls:выручка 3:gls:позиция заказа 4:rel:e_orders_items 5:ddl:orders 6:rel:e_products_items 7:gls:справочник статусов заказа 8:fs:выручка-по-кампаниям
  + добавлен квотой: fs:выручка-по-кампаниям (few_shot, только FTS-нога)
  − вытеснен из top-8: noise:0066 (noise; в чистом RRF 8-й)

Итог: вопросов 30; с латинским идентификатором 16; top-8 отличается от чистого RRF у 8; позиции 1–6 не меняются у 30; шум заменён кураторским документом у 8; кураторский документ вытеснен из top-8 у 0
```

Следствие для `plan_joins`: узел работает от глобального top-8 и не берёт
шум кандидатами. Для «Как связаны orders и order_items?» квота добавляет
`ddl:order_items`, а карточка связи `rel:e_orders_items` остаётся в top-8 —
план строится по обеим таблицам:

```bash
uv run --env-file .env python -m apps.plan_joins_demo "Как связаны orders и order_items?"
```

```text
Вопрос: «Как связаны orders и order_items?» (пользователь u_logist)
Retrieval: кандидаты-таблицы ['order_items', 'orders']; рёбра с релевантностью: e_orders_items
Исход: PLAN (graph_version=101)
Путь: order_items ↔ orders
  джойн 1: order_items(order_id) = orders(order_id) [e_orders_items, inner]
Допущения (usage_notes рёбер):
  - агрегация поверх ребра только с предагрегацией в CTE (fanout_guard, ADR-004)
```

Два прогона подряд дали тот же результат. Квота в CLI-контуре не участвует:
ролевые поиски идут с top_k 2–3 меньше якоря 6, нужный документ приходит
`relationship`-ролью первой строкой (раздел 5.3). Код адаптера в этой сессии
исправлен (S99103 F25): замещение адресное, регресс-тесты — в
`test_pgvector_store.py`.

Попавший в квоту документ не всегда относится к вопросу: для «Что такое
e_customers_orders?» это глоссарий «клиент из РФ» и «справочник стран», для
«Что такое cardinality n:1?» — пример «топ-клиентов». Для `plan_joins` такой
документ может добавить лишнюю таблицу в кандидаты. В контексте CLI квота не
участвует — ролевые поиски идут с top_k 2–3 меньше якоря 6, а DDL добирается
детерминированно по правам (раздел 5.3); поэтому контекст гарантирует
присутствие нужного документа, а не отсутствие лишних.

### 5.3. Устройство поиска и замер ролевого контекста

Детали, сокращённые в README раздела «Гибридная векторная память» до абзаца
с доказательством; порядок абзацев — как в прежнем разделе.

Поиск — гибрид двух ног внутри адаптера `PgVectorStore`: (A) dense — pgvector
cosine по HNSW; (B) FTS — PostgreSQL `ts_rank` по generated-колонке
`content_tsv = to_tsvector('russian', content)` с GIN-индексом (миграция 0010).
Идентификаторы режутся на лексемы (`e_customers_orders` → `e`, `custom`,
`order`). Если в вопросе есть латинский токен, FTS-нога отбирает документы,
совпавшие хотя бы с одной латинской лексемой и хотя бы с одной лексемой
вопроса, и ранжирует их по `ts_rank`; без латинского токена работает
`plainto_tsquery` (AND всех слов), и русский вопрос остаётся dense-ведомым.

Обе ноги берут не больше 50 строк. Их ранги складываются взвешенным RRF:

    score = 0.9/(60 + rank_dense) + 0.1/(60 + rank_fts)

Ранги 1-based: `rank_dense` и `rank_fts` — позиции документа в своей ноге;
документ, найденный только одной ногой, получает вклад только от неё.
`top_k` отрезается после слияния. Вес dense — 0.9 против 0.1 у FTS, поэтому
порядок задаёт dense, а FTS лишь сдвигает документы, найденные обеими ногами.

Карточка ребра несёт в индексируемом тексте `intent_tags` («attribution, ads»)
и колонки джойна (`campaigns(campaign_id) = orders(campaign_id)`), а не только
`meaning` и `usage_notes`: идентификаторы попадают и в dense-вектор, и в
FTS-леммы, поэтому вопросы про атрибуцию находят карточку надёжнее.

Фильтр прав — в обеих ногах до слияния (NFR-4 ACL-leak = 0): джойн с
настройками прав живёт в SQL каждой ноги по всем `referenced_tables`.
Нормализация (ё→е, снятие акута U+0301 — акут режет термы пополам) —
один хелпер на upsert и запрос. `upsert` — replace-семантика коллекции:
устаревшие `source_ref` удаляются той же транзакцией; смена эмбеддера —
фильтр по `model_version` (смешения векторных пространств нет); список
бизнес-таблиц — каталог `agent_data_sources` (SoT: новая таблица попадает
в DDL-доки без правки кода).

Без шума замер тривиален (цель — один из двух десятков документов), поэтому
корпус дополнен 300 шумовыми документами (`doc_kind='noise'`,
stdlib-генератор с фиксированным сидом): каждый дистрактор собран вокруг
одной-двух бизнес-таблиц и их доменной лексики, поэтому похож на настоящее
знание. Шум ранжируется вместе с реальными документами, но не попадает в
промпт и не даёт кандидатов plan_joins.

Глобальный top-8 с шумом — измерительная метрика ранжирования и вход
`plan_joins`; контекст CLI из него не собирается. Роли разделены: глоссарий,
связи и примеры ищутся отдельными kind-поисками с малыми `top_k`, DDL
выбирается детерминированно по правам. На замере 30 вопросов (core-14 +
identifier-16) цель присутствует в ролевом контексте 30/30, шумовых документов
0, блок занимает 3612–4565 символов из 7000. Реранкер подключён заглушкой
(`NoopReranker`): порт и проводка есть, внешних вызовов нет — реальный адаптер
включается заменой реализации в composition, когда появится необходимость.

**Метрики (top_k=8, с шумом).** core-14 — MRR@8 0.827, nDCG@8 0.853;
identifier-16 — MRR 0.559 / nDCG 0.599 в dense и 0.606 / 0.649 в гибриде.
Baseline зафиксирован в [model-card §1](../docs/model-card.md); реранкер —
кандидат только при недостаточном baseline, не потребовался.

**Инварианты тестов** ([test_hybrid_memory.py](../src/tests/integration/test_hybrid_memory.py)
— 9 integration; unit — [test_pgvector_store.py](../src/tests/unit/test_pgvector_store.py),
[test_noise_corpus.py](../src/tests/unit/test_noise_corpus.py)):

- ACL-leak = 0: точный текстовый матч по недоступной таблице не
  возвращается ни одной ногой;
- дистракторы в выдаче поиска допустимы, в retrieval-блоке промпта — никогда;
- ролевой kind-поиск шум не возвращает (фильтр вида — в обеих ногах до
  слияния), а `get_by_kind(ddl)` не обходит ACL: `u_logist` получает 5 таблиц,
  `u_hr` — 2 HR-таблицы;
- гибрид ≥ dense; вопрос с «ё»/акутом находит документ без них.

**Замер ролевого контекста** — 30 вопросов (core-14 бенча и 16 с
идентификаторами): есть ли цель в контексте CLI, сколько шумовых документов,
какой размер блока.

```bash
uv run --env-file .env python -X utf8 - <<'PY'
"""Замер ролевого контекста CLI на 30 вопросах (core-14 бенча + 16 с идентификаторами):
присутствие цели, число шумовых документов, размер блока. Запуск:
  uv run --env-file .env python -X utf8 - < role_context_bench.py
"""
import psycopg
from psycopg.rows import dict_row

import apps.retrieval_fusion_experiment as experiment
from apps.bench_retrieval import _DATASET
from apps.cli import RETRIEVAL_CONTEXT_MAX_CHARS, collect_role_context, format_retrieval_block
from text_to_sql_agent.composition.container import build_container
from text_to_sql_agent.application.ports.vector_store import DocKind
from text_to_sql_agent.domain.entities import RunContext

dataset = [*_DATASET, *experiment.ADVERSARIAL_CANDIDATES]
container = build_container()
ctx = RunContext(trace_id="role-context-bench", user_id="u_logist")
try:
    with psycopg.connect(container.settings.agent_planner_dsn, row_factory=dict_row) as conn:
        conn.execute("SET default_transaction_read_only = on")
        conn.execute("SET statement_timeout = '30s'")
        allowed = frozenset(r["table_name"] for r in conn.execute(
            "SELECT p.table_name FROM agent_permissions p JOIN agent_user_roles r ON r.role = p.role "
            "WHERE r.user_id = %s", (ctx.user_id,)).fetchall())
    found, noise, sizes = 0, 0, []
    print(f"{'вопрос':<52} {'цель':>5} {'док.':>5} {'шум':>4} {'симв.':>6}")
    for question, targets in dataset:
        rc = collect_role_context(
            question, llm=container.llm, vector_store=container.vector_store, reranker=container.reranker, ctx=ctx
        )
        hit = any(doc.source_ref in targets for doc in rc.docs)
        n_noise = sum(doc.doc_kind is DocKind.NOISE for doc in rc.docs)
        size = len(format_retrieval_block(rc.docs))
        found += hit
        noise += n_noise
        sizes.append(size)
        print(f"{question:<52} {'да' if hit else 'НЕТ':>5} {len(rc.docs):>5} {n_noise:>4} {size:>6}")
    print(f"\nИтог: вопросов {len(dataset)}, цель в контексте {found}/{len(dataset)}, "
          f"шумовых документов {noise}, блок {min(sizes)}–{max(sizes)} символов из {RETRIEVAL_CONTEXT_MAX_CHARS}")
finally:
    container.graph_store.close()
PY
```

```text
вопрос                                                цель  док.  шум  симв.
Что такое выручка и как её правильно считать?           да    12    0   4447
Теряются ли заказы, не попавшие ни в одну кампанию?     да    12    0   3985
Как правильно фильтровать клиентов из России?           да    12    0   4028
Какие значения страны встречаются в данных клиентов?    да    12    0   4028
Какие бывают статусы у заказов?                         да    12    0   3752
Из чего состоит позиция заказа?                         да    12    0   3872
Сколько всего заказов в базе?                           да    12    0   3711
Сколько заказов у клиентов из РФ?                       да    12    0   3777
Покажи выручку по рекламным кампаниям                   да    12    0   4547
Кто самые активные клиенты по числу заказов?            да    12    0   4263
Как устроена таблица заказов на уровне БД?              да    12    0   3612
Какая структура у таблицы клиентов?                     да    12    0   3888
Как связаны заказы и клиенты?                           да    12    0   4263
Как товары попадают в заказы?                           да    12    0   4012
Что такое e_customers_orders?                           да    12    0   3752
Чем unit_price отличается от price?                     да    12    0   4265
Какие статусы бывают: paid, shipped, cancelled?         да    12    0   4510
Что означает канал ads?                                 да    12    0   4122
Где хранится started_at?                                да    12    0   3963
Как считается first-touch?                              да    12    0   4281
Что такое таблица products?                             да    12    0   4358
Как связаны orders и order_items?                       да    12    0   3923
Что такое e_products_items?                             да    12    0   4123
Что означает fanout_guard?                              да    12    0   4565
Что такое cardinality n:1?                              да    12    0   3878
Почему NULL campaign_id теряется при INNER JOIN?        да    12    0   4140
Где хранится customer_id?                               да    12    0   4028
Что означает status = cancelled?                        да    12    0   4310
Как посчитать выручку по campaigns?                     да    12    0   4296
Что такое total в orders?                               да    12    0   4081

Итог: вопросов 30, цель в контексте 30/30, шумовых документов 0, блок 3612–4565 символов из 7000
```

## 6. Граф: синк и семантика рёбер пути

```bash
make sync-graph
```

```text
Граф синхронизирован: 7 вершин, 5 рёбер, graph_version=91
```

`graph_version` — счётчик правок реестра (`settings_version`, имя
`relationships`); интеграционные тесты тоже его поднимают, поэтому при повторном
прогоне число будет другим.

Семантика рёбер пути демо-вопроса (`customers → orders → campaigns`) читается
из реестра по `rel_id` — в граф Neo4j она не дублируется:

```bash
uv run --env-file .env python - <<'PY'
import psycopg
from psycopg.rows import dict_row
from text_to_sql_agent.composition.container import build_container
from text_to_sql_agent.domain.entities import RunContext

c, user = build_container(), "u_logist"          # пользователь миграции 0003
try:
    with psycopg.connect(c.settings.agent_planner_dsn, row_factory=dict_row) as conn:
        rows = conn.execute(
            "SELECT p.table_name FROM agent_permissions p "
            "JOIN agent_user_roles r ON r.role = p.role WHERE r.user_id = %s", (user,)
        ).fetchall()
    allowed = frozenset(r["table_name"] for r in rows)
    ctx = RunContext(trace_id="demo-path-semantics", user_id=user)
    for path in c.graph_store.find_join_paths("customers", "campaigns", ctx=ctx,
                                              allowed_tables=allowed, k=3):
        print("Путь:", " -> ".join(path.tables), f"(weight={path.total_weight})")
        for s in c.graph_store.path_semantics([e.rel_id for e in path.edges], ctx=ctx):
            print(f"  ребро {s.rel_id}: join_type={s.join_type}, meaning={s.meaning!r}")
            print(f"    intent_tags={s.intent_tags}")
            print(f"    usage_notes: {s.usage_notes}")
finally:
    c.graph_store.close()
PY
```

```text
Путь: customers -> orders -> campaigns (weight=2.2)
  ребро e_customers_orders: join_type=inner, meaning='клиент разместил заказ'
    intent_tags=['buyer', 'client']
    usage_notes: customers.created_at — критерий «новый клиент» (по created_at)
  ребро e_campaigns_orders: join_type=inner, meaning='заказ атрибутирован кампании'
    intent_tags=['attribution', 'ads']
    usage_notes: «пришли из рекламы» = first-touch: первый заказ клиента из ads-кампании; any-touch завышает цифру; campaign_id надёжен с 2026-03; NULL campaign_id — заказы вне кампаний, INNER JOIN их молча теряет (ADR-006 §4.7)
```

## 7. CLI получает JoinPlan из графа (S99105)

До S99105 ответ CLI собирался только retrieval-контуром: модель видела карточки
рёбер `rel:*` (pgvector), но не путь, построенный Neo4j. После проводки
`run_agent_flow` вызывает `PlanJoinsService.plan` до генерации SQL и вставляет
блок `JOIN PLAN` в системный промпт; событие `agent.plan` фиксирует путь и
`graph_version`. План — мягкое ограничение: жёсткая проверка SQL плану
(`build_skeleton`/`validate_sql`) — V4/S10 (D-032).

```bash
uv run --env-file .env python -m apps.cli "Какая выручка у клиентов из Казахстана в рекламных кампаниях?" --user u_logist
```

Stderr (фрагмент):

```text
▶ Вопрос: Какая выручка у клиентов из Казахстана в рекламных кампаниях?
  · план: plan · graph_version=109 · таблицы=customers, orders, campaigns
  · agent.retrieve
─ Ход 1
  · qwen3.8-9b · 2229→256 ток · 5.1с · 0.00₽ · первый чанк 962мс
  → run_sql: SELECT ca.name AS campaign, SUM(CASE WHEN o.status IN ('paid', 'shipped') THEN o.total END) AS reve…
```

Событие `agent.plan` из трейса:

```json
{"event": "agent.plan", "payload": {"outcome": "plan", "graph_version": 109, "tables": ["customers", "orders", "campaigns"], "edges": [{"rel_id": "e_customers_orders", "from": "customers", "to": "orders", "join_type": "inner"}, {"rel_id": "e_campaigns_orders", "from": "orders", "to": "campaigns", "join_type": "inner"}], "candidate_tables": ["customers", "orders", "campaigns"], "hit_edge_ids": ["e_campaigns_orders"]}}
```

SQL из трейса (`agent.tool_call`) — ровно этот путь и эти рёбра:

```sql
SELECT ca.name AS campaign,
       SUM(CASE WHEN o.status IN ('paid', 'shipped') THEN o.total END) AS revenue
FROM customers c
JOIN orders o ON o.customer_id = c.customer_id
JOIN campaigns ca ON ca.campaign_id = o.campaign_id
WHERE c.country = 'KZ'
GROUP BY ca.name
ORDER BY revenue DESC;
```

Три прогона подряд: `agent.plan` = `plan` (`graph_version=109`), SQL одинаковый,
ответ 13 940,00. При недоступном Neo4j/плане — `agent.degrade`, ответ идёт
прежним retrieval-путём (проверено юнит-тестом `test_agent_flow_plan_service_error_falls_back`).

### 7.1. Контрольный прогон эталонов после S99105

Те же вопросы ручной проверки, снятые текущим кодом (транскрипты 1.1–1.5 — до
проводки графа, поэтому без строки плана). `graph_version` здесь 111: счётчик
поднимают и интеграционные тесты, поэтому в разделах 2 и 7 он другой — важна
форма события, а не число.

```text
▶ Вопрос: Какая суммарная выручка по всем заказам?
  · qwen3.8-9b · 1359→180 ток · 2.9с · 0.00₽
  · план: plan · graph_version=111 · таблицы=orders, order_items
  · agent.retrieve
─ Ход 1
  · qwen3.8-9b · 2229→256 ток · 4.1с · 0.00₽ · первый чанк 208мс
  → run_sql: SELECT SUM(CASE WHEN o.status IN ('paid', 'shipped') THEN o.total END) AS revenue FROM orders o;
  ← 1 строк (усечён: нет)
    │ revenue   │
    │ 259898.00 │
```

| # | Вопрос | `agent.plan`: таблицы | Ответ | Эталон |
|---|---|---|---|---|
| 1 | суммарная выручка | `orders, order_items` | 259 898,00 | 259 898,00 |
| 2 | заказы вне кампаний | `orders, campaigns` | 33 | 33 |
| 3 | выручка по кампаниям | `orders, campaigns` | 6 строк, Σ 253 469,00 | Σ 253 469,00 |
| 3а | выручка вне кампаний | `orders, order_items` | 6 429,00 | 6 429,00 |
| 4 | клиенты Германии с заказом в кампании | `customers, orders, campaigns` | 5 | 5 |
| 5 | демо-вопрос ДЗ-04 | `customers, orders, campaigns` | 13 940,00 | 13 940,00 |

Все шесть прогонов напечатали строку `· план:` — граф участвует в каждом ответе.
Числа не изменились. Строка 4 нестабильна по вызову тула (модель 2 из 3 раз
отвечает SQL-блоком без `run_sql`); на прогоне с вызовом результат — 5, как и
до S99105.

Тип джойна плану не подчинён: в строке 3 план даёт `orders ↔ campaigns` с inner,
а SQL берёт `campaigns LEFT JOIN orders` — иначе пропадут кампании без выручки
(Autumn Promo, Winter Warmup). Это не дефект прогона, а граница V3: жёсткая
конформность с типом — V4/S10 (BL-99017).
