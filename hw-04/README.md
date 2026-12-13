# ДЗ-04. Память агента: векторный поиск + граф связей

**Коротко.** Демо-вопрос и ответ одной командой:

```bash
uv run python -m apps.cli "Какая выручка у клиентов из Казахстана в рекламных кампаниях?" --user u_logist
```

→ **13 940,00**. Граф строит план `customers ↔ orders ↔ campaigns`, план уходит
в системный промпт CLI (`agent.plan` в trace), SQL идёт по тем же таблицам и
рёбрам. Ответ на другие вопросы и все числа — в разделах ниже и в
[логе прогонов](run-log.md).

Что сдаётся:

- [x] **набор данных** — 7 таблиц, 5 связей, корпус 324 документа ([раздел](#набор-данных));
- [x] **векторный поиск** — dense (pgvector) + FTS, взвешенный RRF; `make bench-retrieval` — hit@5 14/14 ([раздел](#векторный-поиск));
- [x] **хранение связей** — реестр `agent_relationships` в PostgreSQL, Neo4j — снапшот топологии; пути строит `find_join_paths` ([раздел](#связи-между-объектами));
- [x] **гибридный поиск** — смысл + связи: retrieval даёт таблицы и рёбра, граф достраивает путь, `JoinPlan` уходит в промпт ([раздел](#гибридный-поиск-смысл--связи));
- [x] **пример запроса и ответа** — план, SQL, ответ и ручная проверка ([раздел](#пример-запроса-и-ответа), [раздел](#ручная-проверка)).

Формат сдачи — код и пример запроса/ответа:

- код: векторная память — [pgvector_store.py](../src/text_to_sql_agent/infrastructure/memory/pgvector_store.py),
  графовая — [neo4j_graph_store.py](../src/text_to_sql_agent/infrastructure/graph/neo4j_graph_store.py),
  соединение в плане джойнов — [plan_joins_service.py](../src/text_to_sql_agent/application/services/plan_joins_service.py),
  сборка корпуса — [index_knowledge.py](../src/apps/index_knowledge.py);
  схемы — миграции 0005 и 0010 (векторная память, FTS), 0001 и 0008 (реестр связей);
- пример запроса/ответа — разделы «Пример запроса и ответа» и «Ручная проверка»,
  дословные выводы — [run-log.md](run-log.md).

## Набор данных

Демо-схема — сид миграции 0003. Числа сверены прямым SQL ([лог](run-log.md), §1).

| Таблица | Строк | Содержимое |
|---|---|---|
| `customers` | 20 | клиенты: по 5 из России, Казахстана, Германии и Белоруссии; страна хранится кодом (`RU`, `KZ`, `DE`, `BY`) |
| `campaigns` | 6 | кампании; канал: `ads` — 3, `email` — 2, `partner` — 1 |
| `products` | 30 | товары |
| `orders` | 400 | заказы: 133 `paid`, 134 `shipped`, 133 `cancelled`; у 33 нет кампании |
| `order_items` | 1000 | позиции заказов |
| `employees` | 12 | сотрудники |
| `bonuses` | 7 | премии сотрудников |

Связи между таблицами — активные рёбра реестра `agent_relationships` (все пять):

| Ребро | Соединение | Джойн | Мощность | Вес | Смысл |
|---|---|---|---|---|---|
| `e_customers_orders` | `customers.customer_id = orders.customer_id` | inner | 1:n | 1.0 | клиент разместил заказ |
| `e_campaigns_orders` | `campaigns.campaign_id = orders.campaign_id` | inner | n:1 | 1.2 | заказ атрибутирован кампании |
| `e_orders_items` | `orders.order_id = order_items.order_id` | inner | 1:n | 0.9 | заказ раскрывается в позиции |
| `e_products_items` | `products.product_id = order_items.product_id` | inner | 1:n | 0.8 | товар продаётся в позициях заказов |
| `e_employees_bonuses` | `employees.employee_id = bonuses.employee_id` | left | 1:n | 1.0 | сотрудник получил премию (или нет) |

Вес — приоритет ребра при ранжировании путей. У рёбер `e_orders_items` и
`e_products_items` стоит `fanout_guard`: агрегация поверх них требует
предагрегации (ADR-004).

Корпус знаний `agent_knowledge` — 324 документа:

| Вид (`doc_kind`) | Штук | Что в карточке | Пример |
|---|---|---|---|
| `ddl` | 7 | DDL таблицы демо-схемы | `ddl:orders` |
| `relationship` | 5 | карточка ребра: ключи джойна, тип, смысл, теги, заметки | `rel:e_campaigns_orders` |
| `glossary` | 7 | определение термина и таблица, где он живёт | `glossary:справочник стран` |
| `few_shot` | 5 | пример «вопрос → SQL» с комментарием | `few_shot:выручка-по-кампаниям` |
| `noise` | 300 | дистракторы для замера; в промпт не попадают | `noise:0138` |

Одна карточка целиком — та, из которой агент берёт код страны для демо-вопроса:

```text
## [термин: справочник стран] — таблица customers

Страны клиентов в демо-данных — кодами в `customers.country`: `'RU'`
(Россия), `'KZ'` (Казахстан), `'DE'` (Германия), `'BY'` (Беларусь).
Литералы «Россия»/«Russia»/«Казахстан» в данных не встречаются — фильтр
по ним честно возвращает 0 строк. Если фильтр по стране вернул 0 строк —
проверьте фактические значения (`SELECT DISTINCT country FROM customers`).
```

## Векторный поиск

Две ноги одного адаптера `PgVectorStore`, слитые взвешенным RRF:

`score = 0.5 / (60 + rank_dense) + 0.5 / (60 + rank_fts)`

- **dense** — pgvector по эмбеддингу `bge-m3` (1024), HNSW cosine;
- **FTS** — PostgreSQL `ts_rank` по generated-колонке `content_tsv`
  (`to_tsvector('russian', content)`, GIN-индекс).

Права проверяются в SQL каждой ноги до слияния: недоступная таблица не
возвращается ни одной ногой. Идентификаторы режутся на лексемы
(`e_customers_orders` → `e`, `custom`, `order`); если в вопросе есть латинский
токен, FTS-нога ищет по OR латинских лексем, иначе — `plainto_tsquery`
(AND всех слов, русский вопрос остаётся dense-ведомым).

Вес 0.5 выбран замером: при 0.9 документ, найденный только FTS-ногой, не может
войти в top-8 ни при каком k (`0.1/(k+1) < 0.9/(k+8)`), и нога была мертва без
костыля; при 0.5 обе ноги влияют на порядок. На 16 вопросах с идентификаторами:
hit@5 16/16, MRR@8 **0.797**, nDCG@8 **0.840** (у dense-only — 13/16, 0.559,
0.599); на 14 вопросах без идентификаторов метрики не меняются.

Замер — `make bench-retrieval` (14 вопросов с известными целями, top_k=8,
корпус 324 документа, пользователь `u_logist`):

```text
Итог hit@5: dense 14/14, гибрид 14/14
```

14/14 значит «поиск находит нужное». Вклад FTS-ноги виден на вопросах
с идентификаторами: «Какие статусы бывают: paid, shipped, cancelled?» —
`ddl:orders` в dense 10-й, в гибриде 4-й; «Как связаны orders и order_items?» —
карточка связи `rel:e_orders_items` в dense 9-я, в гибриде **3-я**, потому что
FTS-нога ценит её выше. Полный вывод — [лог](run-log.md), §3.

## Связи между объектами

Графовая память (ADR-003, ADR-006): источник рёбер — только реестр
`agent_relationships` в PostgreSQL. Neo4j хранит производный снапшот топологии
`(:Table)-[:JOINS {rel_id, weight}]->(:Table)`; смысл в граф не дублируется —
читается из PostgreSQL по `rel_id`. Reconciliation-тест «активные строки реестра
= рёбра графа» ловит дрейф в любую сторону.

```bash
make infra-up && make infra-migrate && make sync-graph
```

```text
Граф синхронизирован: 7 вершин, 5 рёбер, graph_version=123
```

`graph_version` — счётчик ревизии реестра: число в вашем прогоне будет другим.

Пути строит детерминированный код по снапшоту (`find_join_paths`): до трёх
взвешенных путей на пару таблиц, фильтр прав deny-by-default — путь через
недоступную таблицу не существует в мире агента (LLM пути не строит).

Семантика рёбер (`meaning`, `intent_tags`, `usage_notes`) в граф не
дублируется — читается из реестра по `rel_id`. Заметка first-touch живёт
в `usage_notes` ребра `e_campaigns_orders`: технически верный INNER JOIN
по `campaign_id` молча считает any-touch и завышает цифру — ловушка
«FK есть, смысл другой» (ADR-006 §1).

## Гибридный поиск: смысл + связи

У агента две памяти. Текстовая — карточки знаний: DDL, термины, примеры
«вопрос → SQL», карточки связей. Структурная — карта связей между таблицами.
Текстовая отвечает на вопрос «о чём речь», но не построит цепочку из трёх
таблиц; карта строит цепочки, но не понимает формулировок. Поэтому они
работают вместе: поиск даёт материал и подсказывает уместные рёбра, граф
достраивает переходы, решение принимает код — модель выбирает из проверенных
вариантов.

**Офлайн: как знания появляются** (`make index-knowledge`)

```text
DDL из миграции 0001 (7 таблиц по каталогу)  ─┐
активные рёбра реестра (active-вьюха)        ─┤   документ = {source_ref,
docs/glossary.md (7 терминов)                ─┼→   doc_kind, table_name,
docs/few_shot.md (5 примеров)                ─┤    referenced_tables, content,
шумовой генератор, seed 20261121 (300 шт.)   ─┘    model_version}
                                                     │
                                    embed (bge-m3, 1024) × батчи по 16
                                                     │
                                    PostgreSQL + pgvector: agent_knowledge
                                    (vector HNSW, content_tsv GIN, unique source_ref)
```

**Онлайн: как строится ответ**

```text
вопрос ── normalize (ё→е, снять U+0301) ── embed (один на вопрос)
   │
   ├─ роли контекста (каждая — свой kind-поиск: dense 50 + FTS 50 → RRF):
   │    glossary top-2 · relationship top-3 · few_shot top-2
   │    + get_by_kind(ddl) — ВСЕ таблицы по правам, без эмбеддинга
   │    → дедуп → блок «знания → схема → примеры», кап ≈2К токенов
   │    → системный промпт → run_sql → ответ
   │
   └─ plan_joins: глобальный поиск top-8 с шумом
        → кандидаты-таблицы ∩ права + подтверждённые рёбра
        → граф Neo4j (снапшот реестра) → пути → pre-rank кодом
        → выбор моделью → валидация JoinPlan → блок JOIN PLAN в промпт
```

`plan_joins` валидирует план до передачи: таблицы ≤ 4 по `rel_id`, связность,
ключи джойна — из ребра реестра, права на колонки; выдуманный `edge_id` вне
снапшота отсекается. «Нет активного пути» — заявка владельцу в
`agent_edge_proposals` (INSERT-only).

Разбор демо-вопроса по шагам (пользователь `u_logist`):

| Шаг | Что приходит | Что происходит | Что уходит дальше |
|---|---|---|---|
| 1 | вопрос + `user_id` | нормализация, один эмбеддинг; права: 5 таблиц | `q_vector(1024)` + `allowed_tables` |
| 2 | вектор + текст + права | kind-поиски ролей: `glossary` 2, `relationship` 3, `few_shot` 2; в каждой роли dense+FTS, права — в обеих ногах | 7 роль-документов, среди них `rel:e_campaigns_orders` и `rel:e_customers_orders` |
| 3 | права | `get_by_kind(ddl)` — все доступные DDL, ACL в SQL, без эмбеддинга | `ddl:campaigns`, `ddl:customers`, `ddl:order_items`, `ddl:orders`, `ddl:products` |
| 4 | 7 + 5 документов | дедуп, порядок «знания → схема → примеры», кап ≈2К токенов | контекст 12 документов / 4047 символов |
| 5 | тот же вопрос в `plan_joins` | глобальный поиск top-8 с шумом | `candidate_tables=[customers, orders, campaigns]`, `hit_edge_ids=[e_campaigns_orders]` |
| 6 | кандидаты | граф перебирает пары и строит пути; семантика — из реестра по `rel_id` | 3 пути: `customers↔orders` (1.0), `customers↔orders↔campaigns` (2.2, hit), `orders↔campaigns` (1.2, hit) |
| 7 | пути | pre-rank кодом (hit → без temporal → короче → вес), выбор моделью через тул `rank_paths` | победитель: `customers↔orders↔campaigns` |
| 8 | победитель | валидатор `JoinPlan`: ≤4 таблиц, `rel_id` ⊆ снапшот, связность, ACL колонок | `PLAN` + таблицы/рёбра/ключи → блок `JOIN PLAN` в системный промпт |

Ролевая сборка отдаёт `e_customers_orders` вторым в `relationship`-роли, поэтому
CLI видит обе связи пути. В глобальном top-8 этого ребра нет (49-е место
в dense-ноге) — его достраивает граф по кандидату-таблице `customers`.

## Пример запроса и ответа

Демо-вопрос ДЗ-04. Сначала план (инспектор узла `plan_joins`):

```bash
uv run --env-file .env python -m apps.plan_joins_demo "Какая выручка у клиентов из Казахстана в рекламных кампаниях?"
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

«Допущения» — заметки рёбер из реестра; инспектор печатает их все, к вопросу
о выручке эти две не относятся. В промпт CLI они не подаются: блок `JOIN PLAN`
несёт только таблицы, рёбра и ключи.

Затем ответ CLI:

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

SQL из трейса — те же таблицы и рёбра, что в плане:

```sql
SELECT ca.name AS campaign, SUM(CASE WHEN o.status IN ('paid', 'shipped') THEN o.total END) AS revenue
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

Эталон прямым SQL — **13 940,00**: в Black November 34 заказа, все `shipped`;
в Autumn Promo у казахстанских клиентов 33 заказа, все `cancelled`. Код страны
`'KZ'` — из `glossary:справочник стран` (литералов «Казахстан» в данных нет),
канон выручки (`paid` + `shipped`) — из `few_shot:выручка-по-кампаниям`
(только `paid` дал бы пустую сумму; брутто по всем статусам — 35 243,00).
Цепочка `customers ↔ orders ↔ campaigns` — из карточек связей и DDL.

Тип джойна плану пока не подчинён — это подсказка, а не контракт: в демо
и план, и SQL используют inner; там, где нужно сохранить строки без пары
(«выручка по каждой кампании»), модель берёт `LEFT JOIN` на том же ребре.

## Ручная проверка

Эталоны посчитаны прямым SQL по сиду миграции 0003; прогон —
`uv run python -m apps.cli "<вопрос>" --user u_logist` (без `--user` identity —
`cli-dev`: прав на таблицы нет, документы в контекст не попадут). SQL — из
трейса, полные транскрипты — [лог](run-log.md), §7.

| # | Вопрос | План (таблицы) | Ответ | Что демонстрирует |
|---|---|---|---|---|
| 1 | «Какая суммарная выручка по всем заказам?» | `orders, order_items` | **259 898,00** | канон выручки из глоссария: `SUM(total) WHERE status IN ('paid','shipped')`; paid-only дал бы 112 786, брутто — 415 327 |
| 2 | «Сколько заказов не привязано ни к одной рекламной кампании?» | `orders, campaigns` | **33** | NULL-ловушка: `campaign_id IS NULL` |
| 3 | «Какая выручка по каждой рекламной кампании?» | `orders, campaigns` | Back to School 91 427, Partner Week 67 447, Black November 55 685, Spring Sale 38 910 (Σ **253 469,00**); Autumn Promo и Winter Warmup — NULL | `LEFT JOIN`: INNER потерял бы кампании без выручки |
| 3а | «Какая выручка вне рекламных кампаний?» | `orders, order_items` | **6 429,00** | 253 469 + 6 429 = 259 898 — полная выручка сходится |
| 4 | «Сколько клиентов из Германии имеют заказ в рекламной кампании (любой канал)?» | `customers, orders, campaigns` | **5** | цепочка customers ↔ orders ↔ campaigns; код страны `'DE'` — из справочника |

## Как воспроизвести

Предпосылки: Python 3.13 + [uv](https://docs.astral.sh/uv/), Docker Desktop,
LM Studio с моделями `qwen3.8-9b` и `text-embedding-bge-m3` на
`127.0.0.1:1234` (не `localhost` — IPv6-ловушка Windows).

```bash
cp .env.example .env   # для LM Studio дефолты рабочие (ключ sk-local)
# LLM_REASONING_EFFORT оставить пустым: с none модель ошибается в ранжировании путей
make infra-up          # postgres(pgvector) :5432 + neo4j :7687 (valkey не нужен)
make infra-migrate     # схема, роли БД, сид (миграция 0003)
curl -s 127.0.0.1:1234/v1/models
```

Проверка головы схемы (иначе прогон уедет в чужую схему):

```bash
uv run --env-file .env python -c "import psycopg,os; print(psycopg.connect(os.environ['POSTGRES_DSN']).execute('select version_num from alembic_version').fetchone())"
# ожидается ('s26_0010_hybrid_memory_fts',)
```

Прогоны:

```bash
make sync-graph          # снапшот реестра → Neo4j
make index-knowledge     # корпус знаний: кураторский + шум
make bench-retrieval     # hit@5 dense vs гибрид
uv run --env-file .env python -m apps.plan_joins_demo "Какая выручка у клиентов из Казахстана в рекламных кампаниях?"
uv run python -m apps.cli "Какая выручка у клиентов из Казахстана в рекламных кампаниях?" --user u_logist
```

Проверка кода: `make check` (ruff + pytest; БД-тесты без инфры скипаются).
