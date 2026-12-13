# ДЗ-04. Гибридная память: граф связей (Neo4j) + усиление retrieval

- [x] **поиск по данным.** dense-нога (pgvector) + FTS-нога, слитые
  взвешенным RRF — раздел «Гибридная векторная память», разбор примера ниже.
  Доказательство: `make bench-retrieval` — hit@5 14/14 (корпус 324 документа,
  300 шумовых); контекст CLI собирается по ролям — отдельные kind-поиски
  (`glossary` 2, `relationship` 3, `few_shot` 2) плюс детерминированная выборка
  DDL по правам; на демо-вопросе — 12 документов: 3 ребра (включая
  `e_customers_orders`), 5 DDL, 0 шума.
- [x] **связи между объектами.** Реестр `agent_relationships` в PostgreSQL,
  Neo4j — снапшот топологии, пути строит `find_join_paths` (раздел «Связи
  между объектами»). Доказательство: `make sync-graph` — 7 вершин, 5 рёбер,
  `graph_version=91`; путь демо-вопроса — два ребра (`e_customers_orders`,
  `e_campaigns_orders`).
- [x] **результат ответа.** Разделы «Пример запроса/ответа» и «Ручная
  проверка»; дословные логи прогонов — [run-log.md](run-log.md). Доказательство:
  `plan_joins_demo` — `PLAN (graph_version=91)`, путь, два допущения; CLI
  получает этот план в системный промпт (`agent.plan` в trace), а SQL из трейса
  идёт по тем же трём таблицам и двум рёбрам; ответ CLI на тот же вопрос —
  13 940,00 (см. «Пример запроса/ответа»); эталонные ответы CLI (выручка
  259 898,00, 33 заказа без кампании) сверены прямым SQL.

## Карта решения

| Шаг задания | Раздел | Доказательство |
|---|---|---|
| 1. Подготовить набор данных | «Набор данных» | 7 таблиц, 5 связей, 324 документа — сверка прямым SQL: [лог](run-log.md), раздел 4 |
| 2. Реализовать векторный поиск | «Гибридная векторная память» | dense-нога pgvector: `make bench-retrieval` — hit@5 14/14 ([лог](run-log.md), раздел 5) |
| 3. Добавить хранение связей между объектами | «Связи между объектами» | реестр `agent_relationships` и его снапшот в Neo4j: `make sync-graph` — 7 вершин, 5 рёбер ([лог](run-log.md), раздел 6) |
| 4. Реализовать гибридный поиск (по смыслу + по связям) | «Гибридный поиск: как всё устроено», «retrieval + граф → JoinPlan» | `plan_joins_demo`: поиск нашёл таблицы и ребро, граф достроил путь из трёх таблиц; план передан в промпт CLI (`agent.plan`) — «Пример запроса/ответа» |
| 5. Проверить работу на примере запроса | «Пример запроса/ответа», «Ручная проверка» | `agent.plan` + SQL по тому же пути; ответ CLI 13 940,00 совпал с эталоном прямым SQL |

Формат сдачи — код и пример запроса/ответа:

- код: векторная память — [pgvector_store.py](../src/text_to_sql_agent/infrastructure/memory/pgvector_store.py),
  графовая — [neo4j_graph_store.py](../src/text_to_sql_agent/infrastructure/graph/neo4j_graph_store.py),
  их соединение в плане джойнов — [plan_joins_service.py](../src/text_to_sql_agent/application/services/plan_joins_service.py),
  сборка корпуса — [index_knowledge.py](../src/apps/index_knowledge.py);
  схемы — миграции 0005 и 0010 (векторная память, FTS), 0001 и 0008 (реестр связей);
- пример запроса/ответа — раздел «Пример запроса/ответа» и [run-log.md](run-log.md).

## Набор данных

Демо-схема — сид миграции 0003. Числа сверены прямым SQL: [лог прогонов](run-log.md),
раздел 4.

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

Карточки остальных видов (`ddl`, `relationship`, `few_shot`) — в [логе](run-log.md),
раздел 4.

## Гибридный поиск: как всё устроено

У агента две памяти. Первая — текстовая: карточки знаний о
базе (описание таблиц, определения терминов, примеры «вопрос → SQL» и карточки
связей). Она отвечает на вопрос «о чём вообще речь»: даже если спросить другими
словами смысл найдётся. Вторая — структурная: карта связей между таблицами,
на которой видно, «как дойти» от одной таблицы к другой через промежуточные.
Текстовая память может найти примечание к связи, но не построит цепочку из
трёх таблиц; карта умеет строить цепочки, но не понимает формулировок. Поэтому
они работают вместе: поиск по смыслу даёт материал и подсказывает, какая связь
уместна, карта достраивает недостающие переходы, а решение принимает код —
модель лишь выбирает из уже проверенных вариантов. Всё, что попадает в план,
сначала проходит фильтр прав: недоступная таблица для агента не существует.

**Схема 1 — офлайн: как знания появляются** (`make index-knowledge`)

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

**Схема 2 — онлайн: как строится ответ**

```text
вопрос ── normalize (ё→е, снять U+0301) ── embed (один на вопрос)
   │
   ├─ роли контекста (каждая — свой kind-поиск: dense 50 + FTS 50 → RRF):
   │    glossary top-2 · relationship top-3 · few_shot top-2
   │    + get_by_kind(ddl) — ВСЕ таблицы по правам, без эмбеддинга
   │    → дедуп → блок «знания → схема → примеры», кап ≈2К токенов
   │    → системный промпт → run_sql → ответ
   │
   └─ plan_joins (план → промпт CLI): глобальный поиск top-8 с шумом
        → кандидаты-таблицы ∩ права + подтверждённые рёбра
        → граф Neo4j (снапшот реестра) → пути → pre-rank кодом
        → выбор моделью → валидация JoinPlan → допущения
```

Внутри каждой роли — тот же гибрид: обе ноги берут по 50 кандидатов своего
вида, права проверяются в SQL каждой ноги до слияния. Шум участвует только в
глобальном поиске: он ранжируется вместе с реальными документами, но в роли не
попадает и кандидатом `plan_joins` не становится.

**Схема 3 — одна связь, три представления (истина одна)**

```text
реестр agent_relationships (PostgreSQL) — ИСТИНА:
  ключи, join_type, cardinality, meaning, usage_notes, intent_tags, weight, статус
     │
     ├─ make sync-graph ──→ Neo4j-снапшот: (:Table)-[:JOINS {rel_id, weight}]→(:Table)
     │                      только топология; смысла в графе нет
     └─ make index-knowledge ──→ карточка rel:{edge_id} в agent_knowledge
                                 текст для поиска по смыслу
семантика для ответа ← читается ОБРАТНО из реестра по rel_id (path_semantics):
  дубля смысла нет — правка реестра не расходится с графом (reconciliation-тест)
```

**Разбор примера: «Какая выручка у клиентов из Казахстана в рекламных кампаниях?»** (пользователь `u_logist`)

| Шаг | Что приходит | Что происходит | Что уходит дальше |
|---|---|---|---|
| 1 | вопрос + `user_id=u_logist` | нормализация текста, один эмбеддинг; права: 5 таблиц | `q_vector(1024)` + `allowed_tables` |
| 2 | вектор + текст + права | kind-поиски ролей: `glossary` top-2, `relationship` top-3, `few_shot` top-2; в каждой роли dense+FTS слиты RRF, права — в обеих ногах | 7 роль-документов, среди них `rel:e_campaigns_orders` и `rel:e_customers_orders` |
| 3 | права | `get_by_kind(ddl)` — все доступные DDL, ACL и `model_version` в SQL, без эмбеддинга | `ddl:campaigns`, `ddl:customers`, `ddl:order_items`, `ddl:orders`, `ddl:products` |
| 4 | 7 + 5 документов | дедуп по `source_ref`, порядок «знания → схема → примеры», кап ≈2К токенов | контекст 12 документов / 4212 символа → системный промпт |
| 5 | тот же вопрос в `plan_joins` (план идёт в промпт CLI) | глобальный поиск top-8 **с шумом** — метрика ранжирования и вход `plan_joins` | `candidate_tables=[customers, orders, campaigns]`, `hit_edge_ids=[e_campaigns_orders]` |
| 6 | кандидаты | граф перебирает пары и строит пути; семантика — из реестра по `rel_id` | 3 пути: `customers↔orders` (1.0), `customers↔orders↔campaigns` (2.2, hit), `orders↔campaigns` (1.2, hit) |
| 7 | пути + семантика | pre-rank кодом (hit → без temporal → короче → вес), выбор моделью через тул `rank_paths` | победитель: `customers↔orders↔campaigns` |
| 8 | победитель | валидатор `JoinPlan`: ≤4 таблиц, `rel_id` ⊆ снапшот, связность, ACL колонок | `PLAN (graph_version=91)` + 2 допущения из `usage_notes` |

Ролевая сборка отдаёт `e_customers_orders` вторым в `relationship`-роли, поэтому
CLI видит обе связи пути. В глобальном top-8 ребра нет: карточка 49-я в
dense-ноге (cos 0.3407) — шум ближе по вектору. `plan_joins` работает от
глобального top-8 и достраивает переход до `customers` по кандидату-таблице
(`customers` попал в кандидаты через справочник стран и пример «заказы из
РФ») — оба контура приходят к одному пути.

## Связи между объектами

Графовая память (ADR-003, ADR-006): источник рёбер —
только реестр `agent_relationships` (FK каталога — генератор кандидатов в
очередь владельцу, не ребро). Neo4j хранит производный снапшот топологии
`(:Table)-[:JOINS {rel_id, weight}]->(:Table)`; семантика в граф не
дублируется — читается из PostgreSQL по rel_id. Reconciliation-тест
«активные строки реестра = рёбра графа» ловит дрейф в любую сторону.

```bash
make infra-up && make infra-migrate && make sync-graph   # снапшот реестра → Neo4j
```

Вывод синка (живой прогон):

```text
Граф синхронизирован: 7 вершин, 5 рёбер, graph_version=91
```

(7 вершин — все бизнес-таблицы демо-схемы; повторный запуск идемпотентен.
`graph_version` — счётчик `settings_version` с именем `relationships`, его
поднимает триггер при каждой правке реестра, в том числе в интеграционных
тестах, поэтому в вашем прогоне число будет другим: 91 — на момент съёмки.)

Пути строит детерминированный код по снапшоту (`find_join_paths`): k
взвешенных путей по активным рёбрам (k = 3 на пару таблиц), фильтр прав
deny-by-default — путь через недоступную таблицу не существует в мире агента
(LLM пути не строит).

Семантика рёбер пути (`meaning`, `intent_tags`, `usage_notes`) в граф не
дублируется — читается из реестра по `rel_id` (`path_semantics`). Вывод для
пути демо-вопроса `customers → orders → campaigns` — в [логе
прогонов](run-log.md) (пользователь u_logist).

Заметка first-touch живёт в `usage_notes` ребра `e_campaigns_orders`
(миграция 008): технически верный INNER JOIN по `campaign_id` молча считает
any-touch и завышает цифру — ловушка «FK есть, смысл другой» (ADR-006 §1).
Заметка привязана к ребру, поэтому `plan_joins` печатает её для любого пути
через него — так она попала в «Допущения» демо-примера ниже.

Инварианты ([test_join_graph.py](../src/tests/integration/test_join_graph.py) —
12 integration, [test_join_paths_ranking.py](../src/tests/unit/test_join_paths_ranking.py),
[test_join_graph_skip_guard.py](../src/tests/unit/test_join_graph_skip_guard.py)):
джойн не выдумывается — путь по реальным рёбрам или пустой; прав нет —
пути нет (u_analyst без campaigns путь orders→campaigns не получает);
ребро вне active-вьюхи — ошибка дрейфа, не выдуманная семантика; правка
реестра → повторный синк меняет граф (растёт `graph_version`).

## Гибридный поиск: retrieval + граф → JoinPlan (plan_joins)

Узел plan_joins соединяет обе половины памяти: retrieval даёт
таблицы-кандидаты (∩ права) и подтверждённые вопросом рёбра (`rel:{edge_id}`;
шум кандидатами не становится), граф строит k путей по парам кандидатов.
Модель только ранжирует готовых кандидатов через тул `rank_paths`
(ADR-008, structured output) — маршрут, сборку плана и валидацию ведёт код;
выдуманный edge_id вне снапшота отсекается валидатором `domain/join_plan.py`.
План несёт `graph_version` снапшота (сверка версий графовой ноги и плана) и
`mandatory_predicates` рёбер — заготовку под генерацию SQL (узел
`generate_sql` ещё не реализован).

С S99105 план доходит до ответа: `run_agent_flow` вызывает `plan_joins` до
генерации SQL и вставляет в системный промпт блок `JOIN PLAN` — таблицы, рёбра
и ключи; событие `agent.plan` пишет `graph_version` в trace. Это мягкое
ограничение: жёсткая проверка SQL плану (`build_skeleton`/`validate_sql`) —
V4/S10, в V3 модель следует скелету, а живой прогон показывает SQL по нему.

Ретраи: попытка 2 — та же модель + текст ошибки, попытка 3 — роль
вверх при остатке бюджета; исчерпание — честный отказ с уточняющим вопросом,
не выдуманный план. «Нет активного пути» → заявка владельцу в
`agent_edge_proposals` (INSERT-only под `agent_planner`, миграция 0009).

## Пример запроса/ответа

Демо-вопрос ДЗ-04 (живой прогон):

```bash
make sync-graph && make index-knowledge
uv run --env-file .env python -m apps.plan_joins_demo "Какая выручка у клиентов из Казахстана в рекламных кампаниях?"
```

Вывод (пользователь u_logist — logistics_viewer, миграция 0003):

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

Что нашёл поиск по этому вопросу (снято скриптом из [лога прогонов](run-log.md),
раздел 5.1; `score` — взвешенный RRF, в ролях — среди документов своего вида;
`dense` — место документа в dense-ноге по всему корпусу, `—` — найден только
FTS-ногой; `cos` — косинусная близость вопроса к документу).

Глобальный поиск top-8 — вход `plan_joins`; шум ранжируется вместе со знаниями:

```text
  1. glossary:справочник стран          glossary      score 0.01475  dense   1  cos 0.4746
  2. few_shot:выручка-по-кампаниям      few_shot      score 0.01452  dense   2  cos 0.4651
  3. noise:0138                         noise         score 0.01429  dense   3  cos 0.4397
  4. noise:0002                         noise         score 0.01406  dense   4  cos 0.4374
  5. noise:0054                         noise         score 0.01385  dense   5  cos 0.4304
  6. few_shot:заказы-из-РФ              few_shot      score 0.01364  dense   6  cos 0.4151
  7. rel:e_campaigns_orders             relationship  score 0.01343  dense   7  cos 0.4004
  8. noise:0169                         noise         score 0.01324  dense   8  cos 0.3969
```

Поиск по ролям — из него собирается контекст CLI, шума нет:

```text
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
```

Поиск подтвердил вопросом одно ребро — `e_campaigns_orders` (7-я строка
глобального top-8); ребро `e_customers_orders` в глобальном top-8 отсутствует
(49-е место в dense-ноге), его добавил граф по кандидату-таблице `customers`.
CLI-контур получает это ребро иначе — из `relationship`-роли (2-е место),
вместе с полной схемой таблиц; с S99105 туда же приходит и сам `JoinPlan`
(блок `JOIN PLAN` в системном промпте). Разные входы, один путь — и теперь
этот путь доходит до SQL. Ранжирование путей — моделью: при
`LLM_REASONING_EFFORT=none` 9B-модель ошибочно предпочитает короткий путь
`orders ↔ campaigns`, поэтому для демо reasoning-канал оставляют включённым
(см. «Шаг 0»).

«Допущения» — дословные заметки рёбер пути из реестра. К этому вопросу они не
относятся: вопрос про выручку заказов в кампаниях, а не про атрибуцию «пришли
из рекламы» и не про «новых клиентов».

Ответ CLI на тот же вопрос:

```bash
uv run python -m apps.cli "Какая выручка у клиентов из Казахстана в рекламных кампаниях?" --user u_logist
```

```text
▶ Вопрос: Какая выручка у клиентов из Казахстана в рекламных кампаниях?
  · qwen3.8-9b · 1359→180 ток · 2.8с · 0.00₽
  · план: plan · graph_version=111 · таблицы=customers, orders, campaigns
  · agent.retrieve
─ Ход 1
  · qwen3.8-9b · 2229→256 ток · 4.0с · 0.00₽ · первый чанк 212мс
  → run_sql: SELECT ca.name AS campaign, SUM(CASE WHEN o.status IN ('paid', 'shipped') THEN o.total END) AS reve…
  ← 2 строк (усечён: нет)
    │ campaign       │ revenue  │
    │ Autumn Promo   │ None     │
    │ Black November │ 13940.00 │
─ Ход 2
  · qwen3.8-9b · 2438→275 ток · 4.4с · 0.00₽ · первый чанк 304мс
✓ ответ (agent_stream)
```

```text
## Выручка клиентов из Казахстана по рекламным кампаниям

| Кампания | Выручка |
|----------|---------|
| Autumn Promo | — |
| Black November | **13 940,00** |

**Итог:** у клиентов из Казахстана выручка по рекламным кампаниям составляет **13 940,00**, причём она приходится только на кампанию «Black November». Кампания «Autumn Promo» не принесла выручки (либо заказов нет, либо все заказы отменены/не оплачены).
```

План из графа пришёл в CLI (stderr, событие `agent.plan`):

```text
  · план: plan · graph_version=111 · таблицы=customers, orders, campaigns
```

`graph_version` — счётчик на момент съёмки: его поднимают и интеграционные
тесты, поэтому в других прогонах число больше 91 (план джойнов, раздел 2).

SQL из трейса — ровно этот путь и эти рёбра:

```sql
SELECT ca.name AS campaign, SUM(CASE WHEN o.status IN ('paid', 'shipped') THEN o.total END) AS revenue
FROM customers c
JOIN orders o ON o.customer_id = c.customer_id
JOIN campaigns ca ON ca.campaign_id = o.campaign_id
WHERE c.country = 'KZ'
GROUP BY ca.name
ORDER BY revenue DESC;
```

Эталон прямым SQL — **13 940,00**: 34 заказа в кампании Black November, все
`shipped`; в кампании Autumn Promo у казахстанских клиентов 33 заказа, и все
`cancelled`. Три прогона подряд дали тот же SQL и тот же ответ.

Ответ опирается на документы контекста — в системном промпте кодов и канона
нет. Код страны `'KZ'` — из `glossary:справочник стран` (первый документ
роли `glossary`): литералов «Казахстан»/«Kazakhstan» в `customers.country` нет,
фильтр по ним вернул бы 0 строк. Канон выручки (`paid` и `shipped`) — из
примера `few_shot:выручка-по-кампаниям` (первый в роли `few_shot`): только
`paid` дал бы пустую сумму (заказов `paid` в кампаниях у этих клиентов нет),
брутто по всем статусам — 35 243,00. Цепочка `customers ↔ orders ↔ campaigns`
— из карточек связей и DDL.

Событие `agent.retrieve` в трейсе того же прогона: `docs=12`, `ddl=[ddl:campaigns,
ddl:customers, ddl:order_items, ddl:orders, ddl:products]`; порядок `source_refs`
— «знания → схема → примеры» (два глоссария, три связи, DDL, два примера),
шумовых нет.

Инварианты ([test_plan_joins.py](../src/tests/unit/test_plan_joins.py) —
42 unit, [test_plan_joins_db.py](../src/tests/integration/test_plan_joins_db.py)
— 4 integration): JoinPlan ≤ 4 таблиц по rel_id, связность, ключи джойна — из
ребра реестра; выдуманный edge_id, таблицы вне прав, ключи вне ACL —
отсекаются (deny-by-default); исчерпание ретраев — отказ без плана; заявка в
очередь рёбер — INSERT-only (planner не может UPDATE/SELECT/DELETE,
agent_ro не может INSERT).

## Гибридная векторная память: dense+FTS, взвешенный RRF

Поиск — две ноги одного адаптера `PgVectorStore`, слитые взвешенным RRF
(`score = 0.9/(60 + rank_dense) + 0.1/(60 + rank_fts)`): dense-нога — pgvector
по эмбеддингу `bge-m3`, FTS-нога — полнотекстовый поиск PostgreSQL по тексту
той же карточки. Порядок задаёт dense, FTS подтягивает документы с
совпавшими идентификаторами: «Какие статусы бывают: paid, shipped,
cancelled?» — `ddl:orders` в dense 10-й, в гибриде 4-й. Права проверяются
в SQL каждой ноги до слияния (ACL-leak = 0). Замер — `make bench-retrieval`
(14 вопросов с известными целями, top_k=8, корпус 324 документа — 24
кураторских и 300 шумовых; фрагмент вывода, полный — в [логе
прогонов](run-log.md), раздел 5):

```text
Бенч retrieval: hit@5 на 14 вопросах (top_k=8, пользователь u_logist, корпус = кураторский + шумовой)
вопрос                                                dense  гибрид
Что такое выручка и как её правильно считать?             1       1
…
Как правильно фильтровать клиентов из России?             3       3
…
Как устроена таблица заказов на уровне БД?                4       4
…
Как связаны заказы и клиенты?                             1       1
…
Итог hit@5: dense 14/14, гибрид 14/14
Инвариант D-026 выполняется: гибрид ≥ dense — baseline записан в model-card §1.
```

На русских вопросах бенча гибрид совпадает с dense: без латинского
идентификатора FTS-нога ищет по всем словам сразу и мало что находит, а квота
не включается. Эффект гибрида — на вопросах с идентификаторами: там позиции
7–8 может занять rescue-квота — кураторские документы, найденные только
FTS-ногой (позиции 1–6 не меняются). На 30 вопросах квота меняет top-8 в
восьми случаях и каждый раз заменяет шум кураторским документом; кураторский
документ не вытесняется ни разу. Контексту CLI это не мешает: ролевые поиски
идут с `top_k` меньше якоря 6, и квота в них не включается. Метрики MRR/nDCG,
устройство ног, сборка контекста по ролям (цель в контексте 30/30) и разбор
квоты — в [логе прогонов](run-log.md), раздел 5.
Инварианты — [test_hybrid_memory.py](../src/tests/integration/test_hybrid_memory.py)
(9 integration), [test_pgvector_store.py](../src/tests/unit/test_pgvector_store.py),
[test_noise_corpus.py](../src/tests/unit/test_noise_corpus.py): ACL-leak = 0,
шум не попадает в промпт, гибрид ≥ dense.

## Как воспроизвести

### Шаг 0 — поднять стек

Предпосылки: Python 3.13 + [uv](https://docs.astral.sh/uv/), Docker Desktop,
LM Studio с моделями `qwen3.8-9b` и `text-embedding-bge-m3` на
`127.0.0.1:1234` (не `localhost` — IPv6-ловушка Windows).

```bash
git switch milestone/v3
cp .env.example .env   # для LM Studio дефолты рабочие (ключ sk-local)
# LLM_REASONING_EFFORT оставить пустым: с none демо plan_joins выбирает короткий путь
make infra-up          # postgres(pgvector) :5432 + neo4j :7687 (valkey не нужен)
make infra-migrate     # схема, роли БД, сид (миграция 0003) — без него прогоны падают
curl -s 127.0.0.1:1234/v1/models
```

Head БД (иначе живой прогон уедет в чужую схему):

```bash
uv run --env-file .env python -c "import psycopg,os; print(psycopg.connect(os.environ['POSTGRES_DSN']).execute('select version_num from alembic_version').fetchone())"
# ожидается ('s26_0010_hybrid_memory_fts',)
```

### Шаг 1 — прогоны

```bash
make sync-graph                                             # снапшот → Neo4j
uv run pytest src/tests/integration/test_join_graph.py -q   # верификация графа связей
make index-knowledge                                        # корпус знаний: кураторский + шум
uv run --env-file .env python -m apps.plan_joins_demo "Какая выручка у клиентов из Казахстана в рекламных кампаниях?"
uv run pytest src/tests/unit/test_plan_joins.py -q          # верификация плана джойнов
make bench-retrieval                                        # hit@5 dense vs гибрид (живой прогон)
uv run pytest src/tests/integration/test_hybrid_memory.py -q  # верификация гибридной памяти
```

## Ручная проверка: вопросы с эталонами по живой БД

Эталонные числа посчитаны прямым SQL по сиду миграции 0003; прогон — CLI
`uv run python -m apps.cli "<вопрос>" --user u_logist` (без `--user` identity —
cli-dev: прав на таблицы нет, документы в контекст не попадут). ✅live —
проверено живым прогоном; дословные выводы (SQL, ходы агента, ответы) — в
[логе прогонов](run-log.md).

Сид и корпус знаний — раздел «Набор данных». Для эталонов существенно, что
33 заказа (`paid`) идут без кампании.

| # | Вопрос (CLI) | Ожидаемый ответ | Что демонстрирует |
|---|---|---|---|
| 1 | «Какая суммарная выручка по всем заказам?» | **259 898,00** ✅live | определение выручки из глоссария попадает в контекст, и модель считает по нему: `SUM(total) WHERE status IN ('paid','shipped')` — без него канон неоткуда взять: paid-only даёт 112 786, брутто 415 327 |
| 2 | «Сколько заказов не привязано ни к одной рекламной кампании?» | **33** ✅live | NULL-ловушка: `campaign_id IS NULL` |
| 3 | «Какая выручка по каждой рекламной кампании?» | Back to School 91 427, Partner Week 67 447, Black November 55 685, Spring Sale 38 910 (Σ 253 469; ещё 2 кампании — cancelled, по канону выручки NULL) ✅live; отдельным вопросом «Какая выручка вне рекламных кампаний?» — **6 429** | few-shot LEFT JOIN: INNER JOIN молча теряет 33 заказа вне кампаний (253 469 + 6 429 = 259 898) |
| 4 | «Клиенты из Германии, у которых есть заказ в рекламной кампании (любой канал)» | **5** ✅live | цепочка customers ↔ orders ↔ campaigns; формулировка снимает двусмысленность «из рекламы» — у клиентов из Германии нет заказов в ads-кампаниях (0), но есть в кампаниях других каналов |
| 5 | «Какая выручка у клиентов из Казахстана в рекламных кампаниях?» | Black November **13 940,00**; Autumn Promo — без выручки (33 заказа, все cancelled) ✅live | демо-вопрос ДЗ-04 в CLI-контуре (см. «Пример запроса/ответа»): цепочка customers ↔ orders ↔ campaigns, код страны — из глоссария, канон выручки — из примера |


