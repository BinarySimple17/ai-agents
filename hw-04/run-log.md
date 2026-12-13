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

## 2. План джойнов на флагманском вопросе (`plan_joins_demo`)

Гибридный поиск целиком: retrieval находит карточку связи `rel:e_campaigns_orders`
и допущение first-touch из `usage_notes`, граф достраивает путь до `customers`,
модель выбирает путь из кандидатов, код собирает и валидирует план.

```bash
make sync-graph && make index-knowledge
uv run --env-file .env python -m apps.plan_joins_demo "клиенты, пришедшие из рекламы"
```

```text
Вопрос: «клиенты, пришедшие из рекламы» (пользователь u_logist)
Retrieval: кандидаты-таблицы ['campaigns', 'orders', 'customers']; рёбра с релевантностью: e_campaigns_orders
Исход: PLAN (graph_version=87)
Путь: campaigns ↔ orders ↔ customers
  джойн 1: campaigns(campaign_id) = orders(campaign_id) [e_campaigns_orders, inner]
  джойн 2: orders(customer_id) = customers(customer_id) [e_customers_orders, inner]
Допущения (usage_notes рёбер):
  - «пришли из рекламы» = first-touch: первый заказ клиента из ads-кампании; any-touch завышает цифру; campaign_id надёжен с 2026-03; NULL campaign_id — заказы вне кампаний, INNER JOIN их молча теряет (ADR-006 §4.7)
  - customers.created_at — критерий «новый клиент» (по created_at)
```

Глобальный top-8 поиска для этого вопроса:

```text
  1. rel:e_campaigns_orders
  2. noise:0138
  3. few_shot:выручка-по-кампаниям
  4. noise:0002
  5. noise:0054
  6. few_shot:заказы-из-РФ
  7. glossary:заказ вне кампании
  8. noise:0251
```

Ребра `e_customers_orders` в этой выдаче нет: карточка стоит 9-й (dense
cos 0.4800 против 0.4811 у 8-го слота). Второй хоп достраивает граф по
кандидату-таблице `customers`.

Контекст CLI для того же вопроса собирается не из этого top-8: три kind-поиска
плюс `get_by_kind(ddl)`:

```text
документов 12 (DDL 5), символов 4244 из 7000
  [glossary    ] glossary:заказ вне кампании
  [glossary    ] glossary:справочник стран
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

`e_customers_orders` — 2-е место в `relationship`-роли; шумовых документов в
контексте нет, схема полная (5 доступных `u_logist` таблиц).

## 3. Флагманский вопрос в CLI

```bash
uv run python -m apps.cli "клиенты, пришедшие из рекламы" --user u_logist
```

Ход выполнения (stderr):

```text
▶ Вопрос: клиенты, пришедшие из рекламы
  · agent.retrieve
─ Ход 1
  · qwen3.8-9b · 2101→216 ток · 4.5с · 0.00₽ · первый чанк 348мс
  → run_sql: SELECT COUNT(DISTINCT o.customer_id) AS clients_from_ads FROM orders o JOIN campaigns ca ON o.campa…
  ← 1 строк (усечён: нет)
    │ clients_from_ads │
    │ 10               │
─ Ход 2
  · qwen3.8-9b · 2242→167 ток · 3.3с · 0.00₽ · первый чанк 257мс
✓ ответ (agent_stream)
```

Событие `agent.retrieve` (трейс):

```json
{"docs": 12,
 "source_refs": ["glossary:заказ вне кампании", "glossary:справочник стран",
                 "rel:e_campaigns_orders", "rel:e_customers_orders",
                 "rel:e_products_items", "ddl:campaigns", "ddl:customers",
                 "ddl:order_items", "ddl:orders", "ddl:products",
                 "few_shot:выручка-по-кампаниям", "few_shot:заказы-из-РФ"],
 "ddl": ["ddl:campaigns", "ddl:customers", "ddl:order_items", "ddl:orders",
         "ddl:products"]}
```

SQL из трейса (`agent.tool_call`):

```sql
SELECT COUNT(DISTINCT o.customer_id) AS clients_from_ads
FROM orders o
JOIN campaigns ca ON o.campaign_id = ca.campaign_id
WHERE ca.channel = 'ads';
```

Ответ (stdout):

```text
**Клиентов, пришедших из рекламы: 10**
```

Два прогона подряд дали 10. Ответ зависит от колонки `campaigns.channel`,
которая приходит в контексте вместе с полным DDL; без неё модель считала бы
`campaign_id IS NOT NULL` и получила 20 — заказы в любой кампании.

## 4. Сверка эталонов прямым SQL

Чтение под read-only-ролью `agent_ro` (схемные данные — в read-only-транзакции).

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

**выручка вне кампаний**

```sql
select sum(total) as revenue from orders where campaign_id is null and status in ('paid','shipped')
```

- revenue=6429.00

**клиенты: любая кампания / ads any-touch / ads first-touch**

```sql
with first as (select distinct on (o.customer_id) o.customer_id, o.campaign_id
               from orders o order by o.customer_id, o.order_date, o.order_id)
select (select count(distinct o.customer_id) from orders o where o.campaign_id is not null) as any_campaign,
       (select count(distinct o.customer_id) from orders o join campaigns ca on ca.campaign_id = o.campaign_id
        where ca.channel = 'ads') as ads_any_touch,
       (select count(*) from first f join campaigns ca on ca.campaign_id = f.campaign_id
        where ca.channel = 'ads') as ads_first_touch
```

- any_campaign=20 · ads_any_touch=10 · ads_first_touch=8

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

Числа блока «клиенты»: 20 — any-touch по любой кампании; 10 — any-touch по
ads-кампаниям (ответ CLI на флагманский вопрос, раздел 3); 8 — first-touch из
`usage_notes` (допущение `plan_joins`). У клиентов из Германии заказы в
ads-кампаниях отсутствуют, поэтому «любой канал» даёт 5, а «ads» — 0.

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
  цель: rel:e_orders_items | dense-нога (топ-50): 9-е место | гибрид (топ-8): нет в топ-8
  1. noise:0023
  2. noise:0047
  3. noise:0084
  4. noise:0216
  5. noise:0296
  6. noise:0132
  7. ddl:order_items
  8. noise:0177
top-8 демо-вопроса:
  1. rel:e_campaigns_orders
  2. noise:0138
  3. few_shot:выручка-по-кампаниям
  4. noise:0002
  5. noise:0054
  6. few_shot:заказы-из-РФ
  7. glossary:заказ вне кампании
  8. noise:0251
```

На текущем корпусе rescue-квота слотов не добавляет: все FTS-only кандидаты —
либо шум (исключён), либо уже в dense top-50. «Как связаны orders и
order_items?» — граница α=0.9: карточка в dense 9-я, но в гибридный top-8 не
входит — документ, найденный только FTS-ногой, при весе 0.1 выше не
поднимается. Для контекста это не проблема: `relationship`-роль отдаёт
`rel:e_orders_items` первой.

Текущие метрики (top_k=8, с шумом): core-14 — MRR@8 0.827, nDCG@8 0.853;
identifier-16 — MRR 0.559 / nDCG 0.599 в dense и 0.606 / 0.649 в гибриде.

## 6. Граф: синк и семантика рёбер пути

```bash
make sync-graph
```

```text
Граф синхронизирован: 7 вершин, 5 рёбер, graph_version=87
```

`graph_version` — счётчик правок реестра (`settings_version`, имя
`relationships`); интеграционные тесты тоже его поднимают, поэтому при повторном
прогоне число будет другим.

Семантика рёбер пути читается из реестра по `rel_id` — в граф Neo4j она не
дублируется:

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
