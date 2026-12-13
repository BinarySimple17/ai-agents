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

```

На текущем корпусе rescue-квота слотов не добавляет: все FTS-only кандидаты —
либо шум (исключён), либо уже в dense top-50. «Как связаны orders и
order_items?» — граница α=0.9: карточка в dense 9-я, но в гибридный top-8 не
входит — документ, найденный только FTS-ногой, при весе 0.1 выше не
поднимается. Для контекста это не проблема: `relationship`-роль отдаёт
`rel:e_orders_items` первой.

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
