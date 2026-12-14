# ДЗ-04 — лог живых прогонов

Дословные выводы команд: stdout/stderr CLI и события трейса `.harness/traces/trace.jsonl`.
Блоки — фрагменты вывода (служебные строки и повторы опущены); текст ответов,
SQL и числа не редактировались. Это доказательство к разделам [README](README.md).

Условия съёмки (2026-12-13):

- PostgreSQL с pgvector: схема на голове `s26_0010_hybrid_memory_fts`, сид миграции 0003;
- Neo4j: снапшот реестра связей, 7 вершин / 5 рёбер;
- шлюз LM Studio `127.0.0.1:1234`: `qwen3.8-9b` (ответы), `text-embedding-bge-m3` (эмбеддинги);
- пользователь `u_logist` (logistics_viewer): 5 таблиц, без `employees`/`bonuses`;
- корпус знаний: 324 документа — 24 кураторских и 300 шумовых.

## 1. Набор данных

Прямой SQL по базе:

```text
customers: 20          campaigns: 6         products: 30
orders: 400            order_items: 1000    employees: 12       bonuses: 7

orders по статусам: cancelled 133, paid 133 (33 без кампании), shipped 134
customers по странам: BY 5, DE 5, KZ 5, RU 5

agent_knowledge: 324 документа
  ddl 7 · relationship 5 · glossary 7 · few_shot 5 · noise 300
  model_version: text-embedding-bge-m3
```

Активные рёбра реестра `agent_relationships_active`:

```text
e_campaigns_orders   campaigns(campaign_id)  = orders(campaign_id)       inner  n:1  вес 1.2
e_customers_orders   customers(customer_id)  = orders(customer_id)       inner  1:n  вес 1.0
e_employees_bonuses  employees(employee_id)  = bonuses(employee_id)      left   1:n  вес 1.0
e_orders_items       orders(order_id)        = order_items(order_id)     inner  1:n  вес 0.9
e_products_items     products(product_id)    = order_items(product_id)   inner  1:n  вес 0.8
```

## 2. Синк графа и индексация знаний

```bash
make sync-graph
make index-knowledge
```

```text
Граф синхронизирован: 7 вершин, 5 рёбер, graph_version=123
Проиндексировано 324 документов (модель text-embedding-bge-m3):
  ddl: 7
  relationship: 5
  glossary: 7
  few_shot: 5
  noise: 300
```

`graph_version` — счётчик ревизии реестра; число в вашем прогоне будет другим.

## 3. Векторный поиск: бенч dense против гибрида

```bash
make bench-retrieval
```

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
MRR@8 / nDCG@8: dense 0.827 / 0.853, гибрид 0.827 / 0.853
Бенч retrieval: hit@5 на 16 вопросах — вопросы с идентификаторами (top_k=8, пользователь u_logist, корпус = кураторский + шумовой)
вопрос                                                dense  гибрид
Что такое e_customers_orders?                             1       1
Чем unit_price отличается от price?                       —       3
Какие статусы бывают: paid, shipped, cancelled?           —       4
Что означает канал ads?                                   2       1
Где хранится started_at?                                  2       1
Как считается first-touch?                                1       1
Что такое таблица products?                               2       1
Как связаны orders и order_items?                         —       3
Что такое e_products_items?                               1       1
Что означает fanout_guard?                                1       1
Что такое cardinality n:1?                                2       1
Почему NULL campaign_id теряется при INNER JOIN?          2       1
Где хранится customer_id?                                 4       3
Что означает status = cancelled?                          1       1
Как посчитать выручку по campaigns?                       1       1
Что такое total в orders?                                 5       2

Итог hit@5 (вопросы с идентификаторами): dense 13/16, гибрид 16/16
MRR@8 / nDCG@8 (вопросы с идентификаторами): dense 0.559 / 0.599, гибрид 0.797 / 0.840
```

Прогон 2026-12-14 на тех же корпусе и базе; вывод воспроизводится командой.

Цифра — место первой цели в выдаче, «—» — цели нет в top-8. Core-14 значит
«поиск находит нужное», а не «гибрид лучше dense»: на обычных вопросах ноги
не различаются. Identifier-16 — вопросы, где цель задана точным
идентификатором или термином карточки; здесь FTS-нога обязана внести вклад:
гибрид закрывает все 16 (dense-only — 13/16), MRR@8 0.797 против 0.559,
nDCG@8 0.840 против 0.599. Вклад FTS-ноги виден и в выдаче:

```text
Вопрос: Какие статусы бывают: paid, shipped, cancelled?
  ddl:orders: в dense-ноге 10-й (вне top-8), в гибриде 4-й
  гибрид top-8: glossary:выручка, glossary:справочник статусов заказа,
    few_shot:выручка-по-кампаниям, ddl:orders, glossary:заказ вне кампании,
    rel:e_customers_orders, noise:0172, noise:0262

Вопрос: Как связаны orders и order_items?
  rel:e_orders_items: в dense-ноге 9-й (вне top-8), в гибриде 3-й
  гибрид top-8: noise:0023, noise:0047, rel:e_orders_items, noise:0084,
    noise:0216, noise:0132, noise:0296, glossary:позиция заказа
```

Во втором примере карточка связи поднимается с 9-го места в dense на 3-е:
FTS-нога ценит её выше, и при равных весах ног (`score = 0.5/(60+rank_dense) +
0.5/(60+rank_fts)`) она обгоняет шум. Отдельной «квоты» для FTS-ноги нет —
вклад даёт сам RRF.

## 4. План демо-вопроса: граф и JoinPlan

```bash
uv run --env-file .env python -m apps.plan_joins_demo \
  "Какая выручка у клиентов из Казахстана в рекламных кампаниях?"
```

```text
Вопрос: «Какая выручка у клиентов из Казахстана в рекламных кампаниях?» (пользователь u_logist)
Retrieval: кандидаты-таблицы ['customers', 'orders', 'campaigns']; рёбра с релевантностью: e_campaigns_orders
Исход: PLAN (graph_version=123)
Путь: customers ↔ orders ↔ campaigns
  джойн 1: customers(customer_id) = orders(customer_id) [e_customers_orders, inner]
  джойн 2: orders(campaign_id) = campaigns(campaign_id) [e_campaigns_orders, inner]
Допущения (usage_notes рёбер):
  - customers.created_at — критерий «новый клиент» (по created_at)
  - «пришли из рекламы» = first-touch: первый заказ клиента из ads-кампании; any-touch завышает цифру; campaign_id надёжен с 2026-03; NULL campaign_id — заказы вне кампаний, INNER JOIN их молча теряет (ADR-006 §4.7)
```

Допущения — заметки рёбер из реестра; к вопросу о выручке они не относятся и в
промпт CLI не подаются.

## 5. Что нашёл поиск по демо-вопросу

Глобальный top-8 — вход `plan_joins`; шум ранжируется вместе со знаниями:

```text
  1. glossary:справочник стран          glossary      score 0.01475
  2. few_shot:выручка-по-кампаниям      few_shot      score 0.01452
  3. noise:0138                         noise         score 0.01429
  4. noise:0002                         noise         score 0.01406
  5. noise:0054                         noise         score 0.01385
  6. few_shot:заказы-из-РФ              few_shot      score 0.01364
  7. rel:e_campaigns_orders             relationship  score 0.01343
  8. noise:0169                         noise         score 0.01324
```

Роли контекста CLI — из них собирается системный промпт, шума нет:

```text
[glossary] top-2:     glossary:справочник стран, glossary:клиент из РФ
[relationship] top-3: rel:e_campaigns_orders, rel:e_customers_orders, rel:e_products_items
[few_shot] top-2:     few_shot:выручка-по-кампаниям, few_shot:заказы-из-РФ
[ddl] по правам:      ddl:campaigns, ddl:customers, ddl:order_items, ddl:orders, ddl:products
```

Контекст CLI: 12 документов, 4047 символов; два глоссария, три связи, пять DDL,
два примера — «знания → схема → примеры», шума нет.

## 6. Ответ CLI на демо-вопрос

```bash
uv run python -m apps.cli "Какая выручка у клиентов из Казахстана в рекламных кампаниях?" --user u_logist
```

stderr:

```text
▶ Вопрос: Какая выручка у клиентов из Казахстана в рекламных кампаниях?
  · qwen3.8-9b · 1359→180 ток · 3.1с · 0.00₽
  · план: plan · graph_version=123 · таблицы=customers, orders, campaigns
  · agent.retrieve
─ Ход 1
  · qwen3.8-9b · 2229→256 ток · 4.4с · 0.00₽ · первый чанк 233мс
  → run_sql: SELECT ca.name AS campaign, SUM(CASE WHEN o.status IN ('paid', 'shipped') THEN o.total END) AS reve…
  ← 2 строк (усечён: нет)
    │ campaign       │ revenue  │
    │ Autumn Promo   │ None     │
    │ Black November │ 13940.00 │
─ Ход 2
  · qwen3.8-9b · 2438→275 ток · 4.8с · 0.00₽ · первый чанк 290мс
✓ ответ (agent_stream)
```

Событие `agent.plan` из трейса:

```json
{"event": "agent.plan", "payload": {"outcome": "plan", "graph_version": 123, "tables": ["customers", "orders", "campaigns"], "edges": [{"rel_id": "e_customers_orders", "from": "customers", "to": "orders", "join_type": "inner"}, {"rel_id": "e_campaigns_orders", "from": "orders", "to": "campaigns", "join_type": "inner"}], "candidate_tables": ["orders", "customers", "campaigns"], "hit_edge_ids": ["e_campaigns_orders"]}}
```

SQL из трейса — те же таблицы и рёбра, что в плане:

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

Ответ:

```text
## Выручка клиентов из Казахстана по рекламным кампаниям

| Кампания | Выручка |
|----------|---------|
| Autumn Promo | — |
| Black November | **13 940,00** |

**Итог:** у клиентов из Казахстана выручка по рекламным кампаниям составляет **13 940,00**, причём она приходится только на кампанию «Black November». Кампания «Autumn Promo» не принесла выручки (либо заказов нет, либо все заказы отменены/не оплачены).
```

Эталон прямым SQL — 13 940,00: в Black November 34 заказа, все `shipped`;
в Autumn Promo у казахстанских клиентов 33 заказа, все `cancelled`.
Код страны `'KZ'` модель берёт из `glossary:справочник стран`, канон выручки
(`paid` + `shipped`) — из `few_shot:выручка-по-кампаниям`.

## 7. Ручная проверка

Та же команда CLI; SQL — из трейса, числа — из результата `run_sql`.

| # | Вопрос | План (таблицы) | SQL | Ответ |
|---|---|---|---|---|
| 1 | Какая суммарная выручка по всем заказам? | `orders, order_items` | `SELECT SUM(CASE WHEN status IN ('paid','shipped') THEN total END) FROM orders` | **259 898,00** |
| 2 | Сколько заказов не привязано ни к одной кампании? | `orders, campaigns` | `SELECT COUNT(*) FROM orders WHERE campaign_id IS NULL` | **33** |
| 3 | Какая выручка по каждой рекламной кампании? | `orders, campaigns` | `SELECT ca.name, SUM(CASE WHEN o.status IN ('paid','shipped') THEN o.total END) FROM campaigns ca LEFT JOIN orders o ON o.campaign_id = ca.campaign_id GROUP BY ca.name` | 6 строк: Back to School 91 427, Partner Week 67 447, Black November 55 685, Spring Sale 38 910 (Σ **253 469,00**); Autumn Promo и Winter Warmup — NULL |
| 3а | Какая выручка вне рекламных кампаний? | `orders, order_items` | `SELECT SUM(...) FROM orders WHERE campaign_id IS NULL` | **6 429,00** |
| 4 | Сколько клиентов из Германии имеют заказ в рекламной кампании (любой канал)? | `customers, orders, campaigns` | `COUNT(DISTINCT c.customer_id) … WHERE country='DE' AND campaign_id IS NOT NULL` | **5** |

Строка 3: `LEFT JOIN` нужен, чтобы не потерять кампании без выручки; на ребре
`e_campaigns_orders` в реестре стоит тип `inner`, и расхождение типов — осознанная
граница: тип джойна в плане пока подсказка, а не контракт.

Полный прогон строки 3 (stderr):

```text
▶ Вопрос: Какая выручка по каждой рекламной кампании?
  · план: plan · graph_version=123 · таблицы=orders, campaigns
  · agent.retrieve
─ Ход 1
  · qwen3.8-9b · 2201→173 ток · 4.5с · 0.00₽ · первый чанк 2021мс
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
  · qwen3.8-9b · 2468→151 ток · 2.6с · 0.00₽ · первый чанк 343мс [ответ из reasoning]
✓ ответ (agent_stream)
```

Сверка: 253 469,00 (в кампаниях) + 6 429,00 (вне кампаний) = 259 898,00.
