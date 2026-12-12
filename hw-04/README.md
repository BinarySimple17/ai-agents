# ДЗ-04. Гибридная память: граф связей (Neo4j) + усиление retrieval

- [x] **поиск по данным.** dense-нога (pgvector) + FTS-нога, слитые
  взвешенным RRF — раздел «Гибридная векторная память», разбор примера ниже.
  Доказательство: `make bench-retrieval` — hit@5 14/14 (корпус 324 документа,
  300 шумовых); на демо-вопросе — карточка `rel:e_campaigns_orders` и
  кандидаты `campaigns`, `orders`, `customers`.
- [x] **связи между объектами.** Реестр `agent_relationships` в PostgreSQL,
  Neo4j — снапшот топологии, пути строит `find_join_paths` (раздел «Связи
  между объектами»). Доказательство: `make sync-graph` — 7 вершин, 5 рёбер,
  `graph_version=9`; путь демо-вопроса — два рёбра (`e_campaigns_orders`,
  `e_customers_orders`).
- [x] **результат ответа.** Разделы «Пример запроса/ответа» и «Ручная
  проверка». Доказательство: `plan_joins_demo` — `PLAN (graph_version=9)`,
  путь, два допущения; ответ CLI на тот же вопрос — 20; эталонные ответы CLI
  (выручка 259 898,00, 33 заказа без кампании) сверены прямым SQL (живые
  прогоны 2026-12-12).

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
активные рёбра реестра agent_relationships   ─┤   документ = {source_ref,
docs/glossary.md (7 терминов)                ─┼→   doc_kind, table_name,
docs/few_shot.md (5 примеров)                ─┤    referenced_tables, content,
шумовой генератор, seed 20261121 (300 шт.)   ─┘    model_version}
                                                     │
                                    embed (bge-m3, 1024) × батчи по 16
                                                     │
                                    PostgreSQL + pgvector: agent_knowledge
                                    (vector HNSW, content_tsv GIN, unique source_ref)
```

**Схема 2 — онлайн: как рождается ответ** (`search` → план)

```text
вопрос ── normalize (ё→е, снять U+0301) ──┬─→ embed ─→ dense-нога: 1-(embedding<=>q), LIMIT 50
                                          └─→ tsquery ─→ FTS-нога: ts_rank(content_tsv), LIMIT 50
                                 права проверяются в SQL КАЖДОЙ ноги, ДО слияния
                                                     │
                              взвешенный RRF: 0.9/(60+rank_dense) + 0.1/(60+rank_fts)
                                                     │
                                                  top-8
                                     ┌───────────────┴────────────────┐
                        CLI-контур: шум отброшен,             plan_joins: кандидаты-таблицы ∩
                        кураторские документы → блок          права + подтверждённые рёбра
                        системного промпта → SQL → ответ               │
                                                                       ▼
                                              граф Neo4j (снапшот реестра) → пути
                                              → pre-rank кодом → выбор моделью
                                              → валидация JoinPlan → допущения
```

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

**Разбор примера: «клиенты, пришедшие из рекламы»** (пользователь `u_logist`)

| Шаг | Что приходит | Что происходит | Что уходит дальше |
|---|---|---|---|
| 1 | вопрос + `user_id=u_logist` | нормализация текста, эмбеддинг, tsquery; права: 5 таблиц | `q_vector(1024)` + tsquery + `allowed_tables` |
| 2 | вектор + текст + права | dense и FTS ищут по 50 кандидатов, права — в обеих ногах | ранги двух ног |
| 3 | ранги | RRF-слияние, дедуп по `source_ref`, срез | top-8: `rel:e_campaigns_orders`, 4 шумовых, 2 few-shot, 1 glossary |
| 4 | top-8 | шум в работу не идёт; таблицы документов ∩ права | `candidate_tables=[campaigns, orders, customers]`, `hit_edge_ids=[e_campaigns_orders]` |
| 5 | кандидаты | граф перебирает пары и строит пути; семантика — из реестра по `rel_id` | 3 пути: `campaigns↔orders` (1.2, hit), `campaigns↔orders↔customers` (2.2, hit), `orders↔customers` (1.0) |
| 6 | пути + семантика | pre-rank кодом (hit → без temporal → короче → вес), выбор моделью через тул `rank_paths` | победитель: `campaigns↔orders↔customers` |
| 7 | победитель | валидатор `JoinPlan`: ≤4 таблиц, `rel_id` ⊆ снапшот, связность, ACL колонок | `PLAN (graph_version=9)` + 2 допущения из `usage_notes` |

Ребро `e_customers_orders` в top-8 не попало — его слоты занял шумовой
корпус. Граф это компенсировал: кандидатов-таблиц хватило, чтобы достроить
второй хоп. Модель не строит джойны: выдуманный `rel_id` отсекается
валидатором до исполнения.

## Связи между объектами

Графовая память (feat-007, ADR-003 v2.1 / ADR-006 v1.3): источник рёбер —
только реестр `agent_relationships` (FK каталога — генератор кандидатов в
очередь владельцу, не ребро). Neo4j хранит производный снапшот топологии
`(:Table)-[:JOINS {rel_id, weight}]->(:Table)`; семантика в граф не
дублируется — читается из PostgreSQL по rel_id. Reconciliation-тест
«активные строки реестра = рёбра графа» ловит дрейф в любую сторону.

```bash
make infra-up && make infra-migrate && make sync-graph   # снапшот реестра → Neo4j
```

Вывод синка (2026-12-12, живой прогон):

```text
Граф синхронизирован: 7 вершин, 5 рёбер, graph_version=9
```

(7 вершин — все бизнес-таблицы демо-схемы; повторный запуск идемпотентен.)

Пути строит детерминированный код по снапшоту (`find_join_paths`): k
взвешенных путей по активным рёбрам, фильтр прав deny-by-default — путь
через недоступную таблицу не существует в мире агента (LLM пути не строит).

Семантика рёбер пути для демо-пары ДЗ-04 «клиенты, пришедшие из рекламы» —
вывод `path_semantics` (2026-12-12, живой прогон, пользователь u_logist):

```text
Путь: customers -> orders -> campaigns (weight=2.2)
  ребро e_customers_orders: join_type=inner, meaning='клиент разместил заказ'
    intent_tags=['buyer', 'client']
    usage_notes: customers.created_at — критерий «новый клиент» (по created_at)
  ребро e_campaigns_orders: join_type=inner, meaning='заказ атрибутирован кампании'
    intent_tags=['attribution', 'ads']
    usage_notes: «пришли из рекламы» = first-touch: первый заказ клиента из
      ads-кампании; any-touch завышает цифру; campaign_id надёжен с 2026-03;
      NULL campaign_id — заказы вне кампаний, INNER JOIN их молча теряет
      (ADR-006 §4.7)
```

Допущение first-touch живёт в `usage_notes` ребра (миграция 008): технически
верный INNER JOIN по `campaign_id` молча считает any-touch и завышает цифру —
ловушка «FK есть, смысл другой» (ADR-006 §1).

Инварианты ([test_join_graph.py](../src/tests/integration/test_join_graph.py) —
12 integration, [test_join_paths_ranking.py](../src/tests/unit/test_join_paths_ranking.py),
[test_join_graph_skip_guard.py](../src/tests/unit/test_join_graph_skip_guard.py)):
джойн не выдумывается — путь по реальным рёбрам или пустой; прав нет —
пути нет (u_analyst без campaigns путь orders→campaigns не получает);
ребро вне active-вьюхи — честная ошибка дрейфа; правка реестра → повторный
синк меняет граф (`graph_version` = счётчику настроек).

## Гибридный поиск: retrieval + граф → JoinPlan (plan_joins)

Узел plan_joins (feat-009) соединяет обе половины памяти: retrieval даёт
таблицы-кандидаты (∩ права) и подтверждённые вопросом рёбра (`rel:{edge_id}`;
шум кандидатами не становится), граф строит k путей по парам кандидатов.
Модель только ранжирует готовых кандидатов через тул `rank_paths`
(ADR-008, structured output) — маршрут, сборку плана и валидацию ведёт код;
выдуманный edge_id вне снапшота отсекается валидатором `domain/join_plan.py`.

Ретраи M1 (D-016): попытка 2 — та же модель + текст ошибки, попытка 3 — роль
вверх при остатке бюджета; исчерпание — честный отказ с уточняющим вопросом,
не выдуманный план. «Нет активного пути» → заявка владельцу в
`agent_edge_proposals` (INSERT-only под `agent_planner`, миграция 0009).

## Пример запроса/ответа

Демо-вопрос вехи (layer-3 живой прогон, 2026-12-12):

```bash
make sync-graph && make index-knowledge
uv run --env-file .env python -m apps.plan_joins_demo "клиенты, пришедшие из рекламы"
```

Вывод (пользователь u_logist — logistics_viewer, миграция 0003):

```text
Вопрос: «клиенты, пришедшие из рекламы» (пользователь u_logist)
Retrieval: кандидаты-таблицы ['campaigns', 'orders', 'customers']; рёбра с релевантностью: e_campaigns_orders
Исход: PLAN (graph_version=9)
Путь: campaigns ↔ orders ↔ customers
  джойн 1: campaigns(campaign_id) = orders(campaign_id) [e_campaigns_orders, inner]
  джойн 2: orders(customer_id) = customers(customer_id) [e_customers_orders, inner]
Допущения (usage_notes рёбер):
  - «пришли из рекламы» = first-touch: первый заказ клиента из ads-кампании; any-touch завышает цифру; campaign_id надёжен с 2026-03; NULL campaign_id — заказы вне кампаний, INNER JOIN их молча теряет (ADR-006 §4.7)
  - customers.created_at — критерий «новый клиент» (по created_at)
```

Ребро `e_customers_orders` в top-8 не попало (слоты занял шумовой корпус) —
путь через него даёт графовая нога. Ранжирование путей — моделью; при
`LLM_REASONING_EFFORT=none` (режим стриминга ДЗ-03) 9B-модель ошибочно
предпочитает короткий путь `campaigns ↔ orders` — демо гонять с
reasoning-каналом.

`mandatory_predicates` рёбер — skeleton-якоря для build_skeleton (S10);
graph_version плана = пину снапшота (сверка версий графовой ноги и плана).

Ответ CLI на тот же вопрос (живой прогон 2026-12-12):

```bash
uv run python -m apps.cli "клиенты, пришедшие из рекламы" --user u_logist
```

```text
→ run_sql: SELECT COUNT(DISTINCT o.customer_id) AS clients_from_ads
           FROM orders o WHERE o.campaign_id IS NOT NULL
**Клиенты, пришедшие из рекламы:** **20**
```

Ожидаемый результат — 20: клиенты хотя бы с одним заказом в кампании (в сиде
таковы все). CLI-контур (retrieval + тул `run_sql`) в V3 не проходит через
`plan_joins`, поэтому допущение first-touch на этот ответ не влияет;
раскрытие допущения в ответе заложено за interpret_result (feat-015).

Инварианты ([test_plan_joins.py](../src/tests/unit/test_plan_joins.py) —
42 unit, [test_plan_joins_db.py](../src/tests/integration/test_plan_joins_db.py)
— 4 integration): JoinPlan ≤ 4 таблиц по rel_id, связность, ключи джойна — из
ребра реестра; выдуманный edge_id, таблицы вне прав, ключи вне ACL —
отсекаются (deny-by-default); исчерпание ретраев — честный отказ; заявка в
очередь рёбер — INSERT-only (planner не может UPDATE/SELECT/DELETE,
agent_ro не может INSERT).

## Гибридная векторная память: dense+FTS, взвешенный RRF

Поиск — гибрид двух ног внутри адаптера `PgVectorStore` (feat-021, канон
D-026): (A) dense — pgvector cosine, HNSW; (B) FTS — generated-колонка
`content_tsv = to_tsvector('russian', content)` + GIN (миграция 0010),
ловит латинские идентификаторы точным термом — слабое место dense.
Слияние — взвешенный RRF:
`score = 0.9/(60+rank_dense) + 0.1/(60+rank_fts)`; α_dense=0.9 — якорь
канона (невзвешенный RRF проигрывает чистому dense: BEIR ArguAna nDCG@10
0.560 vs 0.642); каждая нога берёт ≤ 50 строк, срез top_k — после слияния.

Фильтр прав — в обеих ногах до слияния (NFR-4 ACL-leak = 0): джойн с
настройками прав живёт в SQL каждой ноги по всем `referenced_tables`.
Нормализация (ё→е, снятие акута U+0301 — акут режет термы пополам) —
один хелпер на upsert и запрос. `upsert` — replace-семантика коллекции:
устаревшие `source_ref` удаляются той же транзакцией; смена эмбеддера —
фильтр по `model_version` (смешения векторных пространств нет); список
бизнес-таблиц — каталог `agent_data_sources` (SoT: новая таблица попадает
в DDL-доки без правки кода).

Для честного замера корпус дополнен 300 шумовыми документами
(`doc_kind='noise'`, stdlib-генератор с фиксированным сидом; каждый
дистрактор упоминает ту же таблицу и лексику, что цель). Шум ранжируется
вместе с реальными документами, но не попадает в промпт и не даёт
кандидатов plan_joins.

Замер hit@5 — `make bench-retrieval` (layer-3, 14 фиксированных русских
вопросов с известными целями, top_k=8; живой корпус 324 документа =
24 кураторских + 300 шумовых). Фрагмент вывода — 4 строки из 14, «…» по месту
пропущенных (порядок — как в датасете бенча):

```text
Бенч retrieval: hit@5 на 14 вопросах (top_k=8, пользователь u_logist, корпус = кураторский + шумовой)
вопрос                                                dense  гибрид
Что такое выручка и как её правильно считать?             1       1
…
Как правильно фильтровать клиентов из России?             3       3
…
Как устроена таблица заказов на уровне БД?                4       4
…
Как связаны заказы и клиенты?                             2       2
…
Итог hit@5: dense 14/14, гибрид 14/14
Инвариант D-026 выполняется: гибрид ≥ dense — baseline записан в model-card §1.
```

Baseline зафиксирован в [model-card §1](../docs/model-card.md); реранкер —
кандидат только при недостаточном baseline (D-026), не потребовался.
Инварианты ([test_hybrid_memory.py](../src/tests/integration/test_hybrid_memory.py)
— 7 integration; unit — [test_pgvector_store.py](../src/tests/unit/test_pgvector_store.py),
[test_noise_corpus.py](../src/tests/unit/test_noise_corpus.py)):

- ACL-leak = 0: точный текстовый матч по недоступной таблице не
  возвращается ни одной ногой;
- дистракторы в выдаче поиска допустимы, в retrieval-блоке промпта — никогда;
- гибрид ≥ dense (D-026); вопрос с «ё»/акутом находит документ без них.

## Как воспроизвести

### Шаг 0 — поднять стек

Предпосылки: Python 3.13 + [uv](https://docs.astral.sh/uv/), Docker Desktop,
LM Studio с моделями `qwen3.8-9b` и `text-embedding-bge-m3` на
`127.0.0.1:1234` (не `localhost` — IPv6-ловушка Windows).

```bash
git switch milestone/v3
cp .env.example .env   # для LM Studio дефолты рабочие (ключ sk-local)
make infra-up          # postgres(pgvector) :5432 + neo4j :7687 (valkey не нужен)
make infra-migrate     # схема, роли БД, сид (миграция 0003) — без него прогоны падают
curl -s 127.0.0.1:1234/v1/models
```

Head БД (иначе живой прогон уедет в чужую схему другой ветки):

```bash
uv run --env-file .env python -c "import psycopg,os; print(psycopg.connect(os.environ['POSTGRES_DSN']).execute('select version_num from alembic_version').fetchone())"
# ожидается ('s26_0010_hybrid_memory_fts',)
```

### Шаг 1 — прогоны

```bash
make sync-graph                                             # снапшот → Neo4j
uv run pytest src/tests/integration/test_join_graph.py -q   # верификация feat-007
make index-knowledge                                        # корпус знаний: кураторский + шум (S26)
uv run --env-file .env python -m apps.plan_joins_demo "клиенты, пришедшие из рекламы"
uv run pytest src/tests/unit/test_plan_joins.py -q          # верификация feat-009 (фича)
make bench-retrieval                                        # hit@5 dense vs гибрид (S26, layer-3)
uv run pytest src/tests/integration/test_hybrid_memory.py -q  # верификация feat-021 (фича)
```

Вывод `path_semantics` (блок «Связи между объектами») снимается тем же
контейнером — путь по снапшоту + семантика рёбер из реестра PG:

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

## Ручная проверка: вопросы с эталонами по живой БД

Эталонные числа посчитаны прямым SQL по сиду миграции 0003 (пересверены
2026-12-12 — совпали); прогон — CLI `uv run python -m apps.cli "<вопрос>"
--user u_logist` (без `--user` identity — cli-dev: прав на таблицы нет,
документы в контекст не попадут). ✅live — проверено живым прогоном
2026-12-12.

Сид: 20 клиентов (по 5 на страну RU/KZ/DE/BY), 6 кампаний, 30 товаров,
400 заказов (paid 133 / shipped 134 / cancelled 133, **33 без кампании**),
1000 позиций.

| # | Вопрос (CLI) | Ожидаемый ответ | Что демонстрирует |
|---|---|---|---|
| 1 | «Какая суммарная выручка по всем заказам?» | **259 898,00** ✅live | канон глоссария пинит определение: `SUM(total) WHERE status IN ('paid','shipped')` — без него модель колебалась (paid-only 112 786, брутто 415 327) |
| 2 | «Сколько заказов не привязано ни к одной рекламной кампании?» | **33** ✅live | NULL-ловушка: `campaign_id IS NULL` |
| 3 | «Какая выручка по каждой рекламной кампании?» | Back to School 91 427, Partner Week 67 447, Black November 55 685, Spring Sale 38 910 (Σ 253 469; ещё 2 кампании — cancelled, по канону выручки NULL) ✅live; фоллоуап «…а вне кампаний?» — **6 429** | few-shot LEFT JOIN: INNER JOIN молча теряет 33 заказа вне кампаний (253 469 + 6 429 = 259 898) |
| 4 | «Клиенты из Германии, пришедшие из рекламных кампаний» | **5** ✅live | цепочка customers ↔ orders ↔ campaigns; модель сама отметила дедупликацию JOIN-строк |
| 5 | «Клиенты, пришедшие из рекламы» | **20** ✅live | флагманский вопрос ДЗ-04 в CLI-контуре (см. «Пример запроса/ответа») |


