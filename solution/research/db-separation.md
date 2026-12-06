# Разделение БД: control plane (агент) / data plane (бизнес) — исследовательский отчёт

**Сессия:** S44 (research, read-only) · **Статус:** отчёт готов — вердикт архитектора `ready` (canon-check плана `compliant` + canon-check отчёта); поправки владельца 2026-12-01 внесены, пере-проверка дельты — `with-notes` (блокеров нет, 5 note внесены); порядок согласован (R6); **рулинги R1–R11 приняты владельцем 2026-12-01** (R5 — в поправленной редакции; §10) · **Дата:** 2026-12-01
**Ветка чтения:** `harness/replan-edge` @ `5db2736` (= `inter/hw05-hw06` @ `d7d8cae` + 6 коммитов S34)
**Постановка владельца:** `docs/db-separation.md` (рамка §1, факты F1–F9, гипотезы H1–H10, вопросы Q1–Q12, волны §6)
**Правила отчёта (ARCH-GATE S44, вердикт `compliant`):** источник истины — код; рулинги — только как решения;
канон-правки — только «предложение: документ §пункт»; реализация не предлагается (Приложение А — эскиз
для рулингов, в силу вступает только после них); «Не проверено» — честно (раздел 11).

**Допущение рамки (архитектор, note):** пользовательский SQL живёт в **одном** data plane (один
бизнес-источник на запрос). FR-12 и NFR-1 не разбираются; кросс-БД джойны — вне рамки: при появлении
второго источника действует draft §5.2 (`key-set exchange` — единственный механизм, `.drafts/code-architecture-draft.md:526-527`).

**Разводка терминов (держится по всему отчёту):** *семантика полей* — типы, nullability, PK/FK, описания
(`COMMENT ON`) — **импорт** метаданных разрешён (ADR-011:79, BL-013:26); *семантика связей* — бизнес-рёбра,
глоссарий, few-shot — **только кураторство** владельца (ADR-003:107, ADR-006:60-61).

Обозначения путей: `cfg/` = `src/text_to_sql_agent/config/`, `comp/` = `…/composition/`, `ports/` = `…/application/ports/`,
`svc/` = `…/application/services/`, `infra/` = `…/infrastructure/`, `dom/` = `…/domain/`, `apps/` = `src/apps/`,
`mig/NNNN` = `src/migrations/versions/2026…_NNNN_*.py`, `it/` = `src/tests/integration/`, `ut/` = `src/tests/unit/`.

Карта вопросов → разделы: Q1 → §2 · Q2, Q3 → §3 · Q4, Q5, Q6, Q7, Q8, Q10, Q11 → §4 · H1–H10 → §5 ·
инварианты → §6 · Q9 → §7 · дрейф канона → §8 · Q12 → §9 · рулинги → §10 · «Не проверено» → §11.

---

## 1. Рамка и вердикт-резюме

1. **Подтвердилось 8 из 10 гипотез** (H1, H2, H3, H4, H6, H7, H9, H10), частично — H5 и H8. **Опровергнут F9**
   («канон отстаёт» — устаревший снапшот: prd уже v1.10, ребро S34 в каноне есть); F1–F8 подтверждены.
2. **Исполнитель расщеплению не мешает:** `PostgresExecutor` получает готовый DSN (`comp/container.py:132`,
   `infra/persistence/postgres_executor.py:100-109`). Вся сцепка — в planning-плоскости.
3. **Главная цена — не «второй PG», а четыре сцепки:** (а) мир адресуется голыми именами таблиц без схемы и
   источника по всей цепочке (права, каталог, реестр, знания, валидатор); (б) одна alembic-история создаёт оба
   плана + роли/GRANT/RLS нашими миграциями; (в) DDL-доки парсятся из файла миграции агента, а не из источника;
   (г) тестовый контур — 9 integration-файлов на одну БД.
4. **Главное честное ослабление — рубеж 5:** на внешнем источнике RLS-трипваер исчезает **молча**
   (`set_config('app.user_id')` проходит без ошибки, фильтрации строк нет), read-only держится только на
   role default источника, «one-time hardening» роли перестаёт быть нашим DDL. Требует явного рулинга (R7).
5. **Ключ кэша каталога (Q9):** сегодня кэша нет; предложенные в планах ключи (alembic head —
   `docs/something.md:103`; «permissions + graph_version» — BL-061:12-14) не отслеживают физическую схему
   источника. Рекомендация — за портом `CatalogRevision`,
   fail-closed (R5): хэш **в том же режиме видимости, что и содержимое кэша** (поправка владельца
   2026-12-01: хэш по `pg_catalog` GRANT-дрейфт не видит — §7, A′).
6. **Порядок:** до A-lite — только порт ревизии каталога (остальная «волна 0» её не касается); реализация
   разделения — ≈22–28 номинальных часов, 14–18 сессий (§9); рулинги R1–R11 приняты владельцем 2026-12-01 (§10); старт волн —
   после заморозки ДЗ-06 (V5), первым расширением выпускной; список «сейчас» — §10.1 (R6).
7. **Готовность за портами (Q11):** `SQLExecutor`, `VectorStore`, `SchemaGraphStore`, `EdgeProposalStore`,
   `PermissionStore` (кроме `columns_catalog`) расщепляемы заменой DSN; жёстко сцеплены `columns_catalog`,
   выведение `agent_planner_dsn` подстановкой пароля, граница мира `public`, индексатор DDL, миграции.

---

## 2. DSN-карта (Q1)

**Поля Settings (снимок S44, до ревизии S72):** `postgres_dsn` (:177, сервисный/владелец), `agent_ro_dsn` (:178),
`agent_trace_dsn` (:179 — объявлен, **нигде не читается**, BL-021:12-15), `valkey_url` (:180); пароли ролей
(:188-191) читает только alembic через `os.environ` (`mig/0002`:28-50; `src/migrations/env.py:19`).
`agent_planner_dsn` — свойство (:213-227): `postgres_dsn` с заменой учётки на `agent_planner:<пароль>` (:224-227)
→ **предполагает один кластер** (пин `ut/test_settings.py:147-157`). **После S72 (BL-067 1.1) свойства
удалены:** каждый канал — явное поле `Settings`, см. «Ревизию S72» ниже.

| # | Точка подключения (`file:line`) | DSN → роль | Объекты | Плоскость |
|---|---|---|---|---|
| 1 | `infra/persistence/postgres_executor.py:133` (ctor :100-109; сборка `comp/container.py:132`) | `AGENT_RO_DSN` → `agent_ro` | 7 бизнес-таблиц; GUC `statement_timeout`, `app.user_id`, `app.trace_id` | **data** |
| 2 | `infra/persistence/pg_permission_store.py:101` `settings_versions` | planner | `settings_version` | control |
| 3 | `…pg_permission_store.py:113` `fetch_rights` | planner | `settings_version`, `agent_user_roles`, `agent_permissions` | control |
| 4 | `…pg_permission_store.py:139` `data_catalog` | planner | `agent_data_sources` | control |
| 5 | `…pg_permission_store.py:160` `columns_catalog` | planner | **`information_schema.columns` бизнес-таблиц** | **data (интроспекция)** |
| 6 | `infra/memory/pgvector_store.py:266` поиск | planner | `agent_knowledge` ⨝ `agent_user_roles` ⨝ `agent_permissions` (:85-98) | control |
| 7 | `infra/memory/pgvector_store.py:334` upsert | `POSTGRES_DSN` (владелец), только `knowledge_writer=True` (`comp/container.py:150`) | `agent_knowledge` | control (offline) |
| 8 | `infra/graph/neo4j_graph_store.py:218` снапшот | planner | `agent_relationships_active`, `settings_version` (REPEATABLE READ) | control |
| 9 | `infra/graph/neo4j_graph_store.py:334` `path_semantics` | planner | `agent_relationships_active` | control |
| 10 | `infra/persistence/edge_proposal_store.py:60` | planner, INSERT-only (`mig/0009`:27) | `agent_edge_proposals` | control |
| 11 | `infra/memory/knowledge_sources.py:48` `business_tables_from_catalog` | `POSTGRES_DSN` (`comp/knowledge_docs.py:38`) | `agent_data_sources` | control (offline) |
| 12 | `infra/memory/knowledge_sources.py:188` `relationship_documents` | `POSTGRES_DSN` | `agent_relationships_active` | control (offline) |
| 13 | `src/migrations/env.py:19,34,45-50` | `POSTGRES_DSN` (владелец) | DDL обоих планов, роли, GRANT, RLS | **обе** |
| 14 | `apps/plan_joins_demo.py:39` (BL-036:11-12) | planner (`container.settings.agent_planner_dsn`, :105) | `agent_permissions` ⨝ `agent_user_roles` | control |

**Ревизия S72 (BL-067 1.1, 2026-12-06):** карта стала явной — подстановка пароля из
`POSTGRES_DSN` удалена, каждый канал — поле `Settings` (`AGENT_PLANNER_DSN`,
`AGENT_ANALYTICS_DSN`, `AUTH_OWNER_DSN` добавлены; валидатор топологии сверяет endpoint
`(hostname, port, db)`). Две точки, которых таблица выше не содержала:

| # | Точка подключения (`file:line`) | DSN → роль | Объекты | Плоскость |
|---|---|---|---|---|
| 15 | `infrastructure/auth/service.py:97` (сборка `composition/auth_runtime.py:81`) | `AUTH_OWNER_DSN` → `auth_owner` | схема `auth` (`auth_users`) | control |
| 16 | `infrastructure/observability/pg_eval_metrics_reader.py:50` | `AGENT_ANALYTICS_DSN` → `agent_analytics` | представления `v_metrics_*`/`v_eval_runs` | control (отчёт eval) |

**Grep-покрытие (снимок S44).** `grep -rnE "dsn|DSN|psycopg\.connect|\.connect\(" src --include=*.py --exclude-dir=tests` — все
13 вызовов `psycopg.connect(` вне тестов входили в таблицу. Сверка по драйверам: `grep -rlE "^import psycopg|^from psycopg|sqlalchemy|asyncpg" src`
(без тестов) → 8 модулей: `env.py`, `plan_joins_demo.py`, `neo4j_graph_store.py`, `pgvector_store.py`,
`knowledge_sources.py`, `edge_proposal_store.py`, `pg_permission_store.py`, `postgres_executor.py` — других
точек не было (asyncpg не используется). Числа касаний: `postgres_dsn` code=4/tests=24 (12 файлов),
`agent_planner_dsn` 6/9 (5), `agent_ro_dsn` 2/7 (7).
**Δ к S72:** +5 модулей/точек — `pg_trace_writer` (S49), `auth/service` (S53), `pg_eval_metrics_reader` (S55),
`pg_catalog_revision` (S70), `pg_columns_catalog` (S71); сверка S72: 20 вызовов `psycopg.connect(`, 12 psycopg-модулей.

**Роли и гранты** (`mig/0002`; роли — кластерные объекты, :52-54):
- `agent_ro`: `default_transaction_read_only = on`, `statement_timeout = '30s'` (:65-66); `USAGE ON SCHEMA public` (:67);
  `GRANT SELECT` на 7 бизнес-таблиц (:69-72). На `agent_*` грантов нет.
- `agent_planner`: `USAGE public` (:75); **`GRANT SELECT` на 7 бизнес-таблиц (:76-79)**; `SELECT` на
  `agent_permissions`, `agent_user_roles`, `agent_data_sources`, `settings_version` (:80-83); `SELECT` на вьюху
  `agent_relationships_active` (:87); `SELECT` на `agent_knowledge` (`mig/0005`:49); `INSERT` на `agent_edge_proposals` (`mig/0009`:27).
- `agent_trace`: `USAGE public`, `INSERT ON query_trace` (:90-91). `registry_writer`: `INSERT, UPDATE` на реестр и заявки (:95-98); в коде соединений нет.

**Попутное наблюдение (наименьшие привилегии):** грант planner'а на бизнес-таблицы (:76-79) нужен только ради
видимости `information_schema.columns` (F3) — ни один planner-потребитель (строки 2–6, 8–10, 14) не читает
бизнес-данные: проверено по тексту SQL каждого адаптера. После расщепления грант исчезает вместе с кластером.

---

## 3. Инвентаризация объектов (Q2) и миграций (Q3)

### 3.1 Объекты БД

| Объект | Создан | Класс | Примечание |
|---|---|---|---|
| `customers`, `campaigns`, `products`, `orders`, `order_items`, `employees`, `bonuses` | `mig/0001`:26-78 | **data plane** | FK внутри (:49-50, :59-60, :75); RLS на `employees`/`bonuses` (`mig/0004`) |
| `agent_permissions` | `mig/0001`:81-89 | control | `schema_name DEFAULT 'public'` (:83); ключ карты прав — голый `table_name` (`ports/permission_store.py:9-14`); гранулярность **до колонок** — `columns text DEFAULT '*'` (:85, `'*'` или список «a,b,c») |
| `agent_user_roles` | `mig/0001`:91-95 | control | |
| `agent_relationships` + вьюха `_active` + триггер | `mig/0001`:98-126, :179-185 | control — **SoT рёбер** | self-FK `replaced_by` (:102) — единственный FK в control plane |
| `agent_edge_proposals` | `mig/0001`:129-137 | control — очередь владельцу | `question_sample text NOT NULL` (:133) |
| `agent_data_sources` | `mig/0001`:140-144 | control — **объявленный мир** | нет колонки схемы; 7 строк `pg/sql` (`mig/0003`:149-153); триггера версий нет |
| `settings_version` + `bump_settings_version()` + 3 триггера | `mig/0001`:147-181 | control | ключи `permissions`/`user_roles`/`relationships` |
| `query_trace` (+ append-only триггер), `agent_audit` | `mig/0001`:188-236 | control | писатель в БД не реализован (BL-021) |
| `agent_knowledge` (+ `referenced_tables` `mig/0006`:30, + `content_tsv` `mig/0010`:40) | `mig/0005`:27-49 | control — derived snapshot знаний | `embedding vector(1024)` (:32) → pgvector |
| Роли `agent_ro`/`agent_planner`/`agent_trace`/`registry_writer` + настройки ролей | `mig/0002`:28-66 | кластерные | гранты на оба плана |
| RLS-политики `agent_ro_requires_user_id` | `mig/0004`:29-40 | data-объект / policy агента | |
| `EXTENSION vector` | `mig/0001`:23 | control | создаётся в той же БД, что и бизнес-таблицы |
| Граф Neo4j; сессии Valkey | sync `apps/sync_graph.py`; checkpointer | derived snapshot | из `agent_relationships_active` |

**Примечание о колоночной гранулярности прав.** Гранулярность до колонок живёт в реестре
control plane (`agent_permissions.columns`) и исполняется валидатором (рубеж 2); PG-грант —
только табличный (`SELECT` целиком, `mig/0002`:69-72) — см. H4. Поэтому split реестр не трогает
(ACL «от источника не зависит», §6 FR-4). После split явные списки колонок становятся
**заявками о чужой схеме**: переименование/удаление колонки в источнике оставляет право
висеть на несуществующем имени — единственный сигнал это смена ревизии каталога (§7
fingerprint) с пересмотром прав владельцем; `'*'` новые колонки подхватывает автоматически.
Это вторая (наряду с FR-4 «снимок отстал от источника») сторона проблемы свежести: здесь
отстают права от источника → мёртвое имя молча сужает ACL. Непосредственный эффект на
валидатор не проверялся (§11): фактические колонки валидатор берёт из `columns_catalog`,
не из прав.

### 3.2 Миграции

| Миграция | Что создаёт | Класс |
|---|---|---|
| `0001_schema_v15` | `EXTENSION vector` (:23); 7 бизнес-таблиц (:26-78); `agent_*` + `settings_version` + функции/триггеры + вьюха + `query_trace` + `agent_audit` (:81-236) — один `SCHEMA_SQL` (:21-237) | **обе** |
| `0002_roles_hardening` | 4 роли (:28-62), настройки ролей, GRANT на оба плана (:65-98); RLS не здесь (:14-15) | **обе** |
| `0003_demo_data` | демо-данные бизнеса (:24-81) + сиды реестра/прав/ролей/каталога (:86-153) | **обе** |
| `0004_rls_sensitive_tables` | `ENABLE ROW LEVEL SECURITY` + policy на `employees`/`bonuses` (:33-40) | **data** (объект), policy агента |
| `0005_vector_memory` | `agent_knowledge` + GRANT planner'у | control |
| `0006_knowledge_refs` | `ALTER agent_knowledge ADD referenced_tables` (:30) | control |
| `0007_knowledge_refs_backfill` | `UPDATE agent_knowledge` (:37, :49) | control (data) |
| `0008_demo_edge_first_touch` | `UPDATE agent_relationships` (:30, :43) | control (data) |
| `0009_edge_proposals_grant` | GRANT INSERT + sequence planner'у (:27-29) | control |
| `0010_hybrid_memory_fts` | `content_tsv`, GIN (:40-44) | control |

**Вывод о split (feasibility).** 4 из 10 миграций создают оба плана или data plane (0001–0004), 6 — только
control. «Правка применённой миграции запрещена» (D-028, `DECISIONS.md:258`) → существующую цепочку не
разрезать: `0001` — один `op.execute(SCHEMA_SQL)` на оба плана. Feasible только **новыми историями**: control-plane
baseline (agent-часть 0001 + гранты 0002 + 0005–0010) и бизнес-история (демо-схема/данные + роль/гранты/RLS агента
на бизнес-БД). Для БД заказчика бизнес-история вырождается в **onboarding-миграции** (без `CREATE TABLE` —
схема ему не принадлежит) — это и есть режим «агент рядом» из BL-013:14-17. Цена split — в первую очередь
`it/test_infra_schema.py` (см. §4, H10).

---

## 4. Точки сцепления, исполнение, индексатор, CI-гейт, тесты, инфра, граница мира

### 4.1 Точки сцепления (Q11)

**`hard` — правка контракта:**

| # | Сцепка | Evidence |
|---|---|---|
| H-1 | `columns_catalog` (интроспекция data plane) живёт в порту control plane: метод `PermissionStore` на planner-DSN | `ports/permission_store.py:76-86`; `infra/persistence/pg_permission_store.py:148-172`; инъекции `comp/container.py:215` (diagnose) и `:277` (validate) |
| H-2 | `agent_planner_dsn` выводится подстановкой пароля в `postgres_dsn` — все роли в одном кластере | `cfg/settings.py:213-227`; пины `ut/test_settings.py:147-157`, `it/test_infra_schema.py:101-107`, `it/test_resolve_access.py:40-45` |
| H-3 | Граница мира — конвенция `public`: константа валидатора, SQL-фильтры, ключ прав | `dom/sql_validation.py:78` (`PUBLIC_SCHEMA`), :377-381; `pg_permission_store.py:30-33` (`schema_name = 'public'`), :41-45 (`table_schema = 'public'`); `mig/0001`:83; у `agent_data_sources` нет колонки схемы (`mig/0001`:140-144) |
| H-4 | Мир адресуется голыми именами по всей цепочке: права → каталог → реестр (`left_table`/`right_table`, `mig/0001`:104-106) → знания (`table_name`, `referenced_tables`, `mig/0005`:30, `mig/0006`:30) → граф Neo4j → сравнение в IR валидатора (`dom/sql_validation.py:366-384`) | `data_catalog()` возвращает `frozenset[str]` (`pg_permission_store.py:135-146`); касания `data_catalog` code=18/tests=8, `columns_catalog` 30/34, `agent_data_sources` 18/11 |
| H-5 | Одна alembic-история создаёт оба плана + роли/GRANT/RLS нашими миграциями; один DSN мигратора | `src/migrations/env.py:19`; `mig/0001`:21-237; `mig/0002`; `mig/0004`:33-40 |
| H-6 | RLS-трипваер — политика на бизнес-таблицах; исполнитель лишь выставляет GUC | `mig/0004`:33-40; `postgres_executor.py:142-144` |
| H-7 | DDL-доки парсятся из файла миграции агента; для внешнего источника файл отсутствует → индексация падает | `comp/knowledge_docs.py:26,38-43`; `infra/memory/knowledge_sources.py:64-66,138-173` (ValueError при отсутствии `CREATE TABLE` в файле, :168-172) |
| H-8 | Контракт заявок не вмещает FK-кандидата: `question_sample NOT NULL` | `mig/0001`:133; ADR-006:150 |

**`soft` — правка реализации/конфига:**

| # | Что | Evidence |
|---|---|---|
| S-1 | Исполнитель: DSN — параметр конструктора; LIMIT-обёртка, таймаут, GUC не меняются | `postgres_executor.py:100-109,132,142-144` |
| S-2 | `PgVectorStore`: read/write DSN оба control plane | `comp/container.py:148-153`; `pgvector_store.py:229-241` |
| S-3 | `Neo4jGraphStore`, `PgEdgeProposalStore` — только control plane | `comp/container.py:158-167` |
| S-4 | Индексатор знаний читает только `agent_data_sources` и реестр (service DSN) | `knowledge_sources.py:38-61,176-214` |
| S-5 | `agent_trace_dsn` не читается; `registry_writer` без соединений в коде | `cfg/settings.py:179`; BL-021 |
| S-6 | Фикстуры: одна TCP-проба на все PG-тесты | `src/tests/conftest.py:47-55` |
| S-7 | compose: один сервис PG; CI: один шаг миграций | `docker-compose.yml:8-23`; `.github/workflows/ci.yml:82-83` |
| S-8 | `plan_joins_demo.py` — прямой драйвер (BL-036), но только control plane | `apps/plan_joins_demo.py:33-42` |

### 4.2 Исполнение (Q4)

- **`execute_sql`:** `make_execute_sql_node(executor)` (`comp/container.py:258`) → `PostgresExecutor.execute`
  (`postgres_executor.py:111-125`; `kind='spec'` → отказ, ADR-011) → `_execute_sql` (:127-156): нормализация
  хвостовых `;` (:131); обёртка `SELECT * FROM (<sql>) AS q LIMIT 1001` (:132; `ROW_LIMIT = 1000`,
  `ports/sql_executor.py:26`); соединение на вызов, без пула, `connect_timeout=10` (:133-141);
  `SET LOCAL statement_timeout` (:142); `set_config('app.user_id'/'app.trace_id', …, true)` (:143-144);
  `prepare=True` → extended protocol, multi-command отвергается (:150). **Read-only в транзакции явно не
  выставляется** — только role default (`mig/0002`:65).
- **`check_cost`:** стаб — `svc/stub_nodes.py:180-185` («порог T2 не активен до feat-012»); `EXPLAIN` сегодня
  не исполняется нигде (grep). Канон относит его к пулу planner (`cfg/settings.py:218`).
- **Что ломается при внешнем источнике:** (1) DSN/хост/БД — конфиг; (2) настройки роли (`read_only`,
  `statement_timeout`) — обязательства onboarding, иначе отсутствуют; (3) RLS-трипваер — молча отсутствует;
  (4) разрешение голых имён через `search_path` роли на источнике: иная схема → `UndefinedTable` →
  `SQLFailureClass.SEMANTICS` (:74-82) → diagnose → цикл перепланирования; нужен `search_path` в onboarding
  или `SET LOCAL search_path`; (5) соединение на вызов через сеть — плюс к латентности (NFR-1 не мерил);
  (6) сообщения об ошибках внешней БД могут называть объекты вне мира — остаются `_shorten` (300 симв.,
  :51, :90-94) и санитайзер подсказок diagnose (S33/S34); (7) `EXPLAIN` будущего `check_cost` обязан идти
  на бизнес-DSN под ролью с правами чтения.

### 4.3 Индексатор (Q5)

- Источники документов: **DDL — файл `mig/0001`** (`comp/knowledge_docs.py:26,41-43`), потому что «PG-каталог
  inline-комменты не хранит, файл миграции — канон DDL» (`knowledge_sources.py:5-6`); связи — вьюха
  `agent_relationships_active` (:176-214); глоссарий/few-shot — `docs/glossary.md`, `docs/few_shot.md`
  (`knowledge_docs.py:27-28,45-56`); шум — генератор (:57). Список таблиц — `agent_data_sources` (:38-61).
- **Схему/комментарии источника индексатор не читает вовсе** (нет обращений к каталогу БД): регекс
  `_CREATE_TABLE_RE` по тексту миграции (`knowledge_sources.py:64-66`), FK-фрагменты вырезаются из контента
  ради ACL (`_FK_REFERENCE_RE`, :132-135), guard `check_declared_references` (:105-129). Описания колонок —
  только инлайн `--` в миграции (`mig/0001`:28, :51, :70, :76 — единичные).
- **Шов для `SourceCatalog`:** `agent_data_sources(ds_id, protocol)` (`mig/0001`:140-144; ER :112-116, :223-226;
  ADR-011:80-84; draft §5.2 `:491-535`). Но **`ds_id`/`protocol` в рантайме не потребляется никем** — единственное
  упоминание в коде — комментарий (`knowledge_sources.py:43`); `QueryRequest` не несёт datasource (`ports/sql_executor.py:31-44`).
**Routing** «таблица → источник» нет ни в коде, ни в конфиге (ADR-011:132 — revisit-триггер «вторая внешняя СУБД →
  вынести routing/адреса источников из кода в конфиг»).

### 4.4 CI-гейт (Q6)

Не реализован: в коде есть только колонки `status` и `ci_report` (`mig/0001`:101, :124); комментарий
`neo4j_graph_store.py:65-66` («пункт наследует BL-026»); BL-026:12-13 («перевод ребра в `active` ничем не
проверяется»). Требует **данных источника** всё, что перечислено в ADR-006:106-109: колонки существуют, типы
совместимы, ключ уникален (или доля сирот), измеренный fan-out против `cardinality` (ER :211-213). Станет
сетевым к бизнес-БД; политика — fail-closed (источник недоступен → ребро не активируется).

### 4.5 Тесты (Q7)

- **Сколько БД поднимают фикстуры: одну** — `agent` @ `127.0.0.1:5432` (`ut/test_settings.py:61-63`,
  `ut/test_container_wiring.py:45-47`, `docker-compose.yml:12`); все DSN из `.env` (`src/tests/conftest.py:8-10,22-34`).
- Скип без инфры — TCP-проба `POSTGRES_HOST/PORT` (`conftest.py:47-55`); integration-файлов **9, все 9** ходят
  в PG; `src/tests/e2e/` пуста.
- Ко-локация: подстановка роли в базовый DSN (`it/test_infra_schema.py:101-107`, `it/test_resolve_access.py:40-45`);
  один запрос `information_schema.tables` на 7 бизнес- + 9 agent-таблиц (`it/test_infra_schema.py:135-143`);
  программный `upgrade head` + чтение `alembic_version` (:112-132); гранты/RLS (`:214-270`,
  `it/test_execute_sql.py:139-151,170-184`); каталог колонок/GRANT-дрейф (`it/test_resolve_access.py:117-138`);
  живой корпус по именам из каталога (`it/test_vector_memory.py:298-334`, `it/test_hybrid_memory.py:330-346`).
- Цена расщепления: **hard** — 6 мест (перечислены в §4.1 и H10), **soft** — конфиг/фикстуры (`conftest.py:49-50`,
  compose, CI, `.env.example`).

### 4.6 Инфра (Q8)

- compose: один сервис `postgres` `pgvector/pgvector:0.8.0-pg17` (`docker-compose.yml:8-23`), Neo4j (:25-43),
  Valkey (:45-54); миграции — `make infra-migrate` = одна команда `alembic upgrade head` (`Makefile:73-74`);
  CI — `.env` из примера, `docker compose up -d --wait`, `make infra-migrate`, `bash init.sh`
  (`.github/workflows/ci.yml:70-71,78-79,82-83,94-95`).
- **Что добавить/разделить (предложение):** второй сервис `business-postgres` (vanilla `postgres:17`), порт
  `127.0.0.1:5433`; агентский PG остаётся с pgvector; второй шаг миграций в CI; проба в `conftest.py` на каждую БД.
- **minikube/k8s: манифестов в репо нет** (helm/Deployment — not found); целевой контур описан только текстом
  c4-l2 (`docs/diagrams/c4-l2-container.md:3,13`: FastAPI/arq Deployment, PG StatefulSet+PVC, Alembic Job,
  «minikube — целевой dev-контур»); BL-028:11-13, :27 — ADR топологии ещё нет (ADR-012 зарезервирован под неё).
  Проектирование split в k8s (второй StatefulSet, NetworkPolicy «исполнитель → бизнес-БД») — вне этого отчёта.

### 4.7 Граница мира (Q10)

Хардкод `public`: `dom/sql_validation.py:78` (+ :377-381), `pg_permission_store.py:30-33,41-45`,
`mig/0001`:83 (`DEFAULT 'public'`, но PK уже включает `schema_name` — multi-schema в таблице прав возможна),
`agent_data_sources` без колонки схемы (`mig/0001`:140-144), регекс DDL без квалификации
(`knowledge_sources.py:66`), узлы графа — голые имена. Ключ карты прав — голый `table_name`
(`ports/permission_store.py:9-14`) → при двух схемах с одинаковым именем таблицы — коллизия.
Для per-source schema allowlist нужно: (1) `agent_data_sources` + `schema_name` (или scope на уровне
реестра подключений); (2) внутренний ключ прав/каталога/реестра/знаний — `(schema, table)`; (3) интроспекция
фильтруется `schema_name = ANY(scope)`; (4) валидатор получает allowlist схем как аргумент (домен не читает env),
исполнитель — `SET LOCAL search_path`. **NFR-4 «интроспекция не видит лишнего»:** `information_schema.columns`
фильтруется привилегиями роли (сегодня — гранты planner'а), `pg_catalog` — **нет** (читается любой ролью) →
при переходе на `pg_catalog` фильтр скоупа переходит от БД к коду (см. §6, NFR-4).

---

## 5. Вердикты по H1–H10

| # | Гипотеза (постановка) | Вердикт | Evidence |
|---|---|---|---|
| H1 | Расщепление требует нового порта/DSN для интроспекции; executor уже разведён | **confirmed** | `postgres_executor.py:100-109` + `comp/container.py:132`; интроспекция в `pg_permission_store.py:148-172` под planner-DSN, порт `ports/permission_store.py:76-86`; грант planner'а на бизнес-таблицы `mig/0002`:76-79 |
| H2 | Бизнес-таблицы и `agent_*` — одна alembic-история → нужен split миграций и ролей | **confirmed** | `mig/0001`:21-237; `mig/0003`; роли `mig/0002`:28-62 (кластерные, :52-54 — после split по инстансам создаются в каждом кластере по необходимости); `env.py:19` |
| H3 | pgvector нужен там же, где бизнес → после split бизнес-PG vanilla | **confirmed** | `mig/0001`:23 в одном `SCHEMA_SQL` с бизнес-таблицами; единственный потребитель — `agent_knowledge.embedding vector(1024)` (`mig/0005`:32); образ `docker-compose.yml:9` |
| H4 | RLS-политики и `SET LOCAL` провизионятся нашими миграциями → на внешнем источнике не гарантируются, рубеж 5 слабеет, основной границей колонок становится рубеж 2 | **confirmed** (с уточнением) | Политики — `mig/0004`:33-40; `SET LOCAL` делает **код** исполнителя (`postgres_executor.py:142-144`), не миграции. Без политик `set_config` проходит молча. Колоночный PII и сегодня закрыт только рубежом 2 (`postgres_executor.py:22-23`; `mig/0002`:69-72 — грант на таблицу целиком) — split здесь ничего не меняет; теряется только строчный трипваер «`app.user_id` выставлен» |
| H5 | Ключ кэша каталога = alembic head агента → неверен для внешнего источника; нужен fingerprint источника | **partial** | Посылка опровергнута: кэша каталога сегодня **нет** — чтение на каждый визит (`comp/container.py:195-197,274-277`); существующий кэш прав ключуется счётчиками `settings_version` (`svc/resolve_access_service.py:28-43`), физическую схему они не покрывают (`mig/0001`:147-181). Вывод верен для любого будущего кэша: `docs/something.md:103` (alembic-вариант) и BL-061:12-14 («permissions + graph_version») не отслеживают источник |
| H6 | CI-гейт либо не реализован, либо ходит в ту же БД → станет сетевым с fail-closed политикой | **confirmed** (первая дизъюнкция) | §4.4: `mig/0001`:101,124; `neo4j_graph_store.py:65-66`; BL-026:12-13; ADR-006:106-109 |
| H7 | Нет cross-DB запросов и FK между `agent_*` и бизнес-таблицами → split не рвёт целостность | **confirmed** (DDL), с оговоркой | FK только внутри бизнес-схемы (`mig/0001`:49-75) и self-FK `replaced_by` (:102); «text без FK» (ER :14, :71, :238-239); dblink/file_fdw не устанавливаются (`mig/0002`:12; feat-002 verification, `feature_list.json:30`). Оговорка: связность — логическая, по голым именам → split ничего не рвёт, но и **ничего не детектирует** (права на исчезнувшую из источника таблицу); сегодня неявные сигналы — отсутствие записи `columns_catalog`, `check_declared_references`, `ddl_documents` |
| H8 | Шов для `SourceCatalog` уже подготовлен (`ds_id`/`protocol`, индексатор читает `agent_data_sources`) | **partial** | Схемный шов есть: `mig/0001`:140-144, `mig/0003`:149-153, ADR-011:80-84, draft §5.2. Рантайм `ds_id`/`protocol` не потребляет (`knowledge_sources.py:43` — комментарий; `ports/sql_executor.py:31-44` без datasource) |
| H9 | Индексатор DDL-доков не читает `COMMENT ON TABLE/COLUMN` → описания источника сейчас теряются | **confirmed** | §4.3: `knowledge_sources.py:5-6,64-66,138-173`; для внешнего источника описания теряются целиком (нет файла миграции; :168-172 — отказ) |
| H10 | Тесты/фикстуры предполагают одну БД → split имеет цену в интеграционном контуре | **confirmed** | §4.5 |

---

## 6. Влияние на инварианты

| Инвариант | Что ломается | Чем остаётся закрыт | Что ослабляется честно |
|---|---|---|---|
| **FR-4** (prd:66) | Граница мира — константа `public` и SQL-фильтры (§4.7): источник с иной схемой → ложный denied / `UndefinedTable`. Каталог колонок (пополнение рубежа 2, ADR-005:3, v1.5) перестаёт приходить из `information_schema` под planner — нужен новый поставщик (снимок или интроспекция) | AST-валидатор, ACL по правам (control plane), `skeleton_hash`, fan-out guard, запрет DDL/DML — код, от источника не зависит | Свежесть каталога колонок = свежесть снимка/проба; отставание даёт ложные «галлюцинации» (колонка добавлена в источнике) — не утечка, а неверный исход retry/degrade |
| **FR-5** (prd:67) | Сигнал GRANT-дрейфа сегодня неявный — нет строки в `information_schema.columns` (R1 S33); после split planner на бизнес-БД не ходит — сигнал теряется | «Существует» = в `agent_data_sources` (control plane) — без изменений; различение hallucination/denied — код | До появления пробы `has_*_privilege` (волна 2) GRANT-дрейф ловится только на исполнении (`PERMISSION_DENIED`) вместо превалидации |
| **FR-6** (prd:68) | Рубеж 5: политики — наша миграция на бизнес-таблицах; на внешнем источнике их нет → `set_config('app.user_id')` проходит молча, фильтрации строк нет; read-only — только role default (`mig/0002`:65) | Рубежи 1–4 — код; `statement_timeout` дублируется `SET LOCAL` в каждой транзакции (`postgres_executor.py:142`); `LIMIT` — обёртка кода (:132) | RLS-трипваер не гарантируется; «one-time hardening» роли (NFR-3) — зона DBA источника; модель арбитража прав на внешнем PG — рулинг R7 |
| **FR-7** (prd:69) | Ничего не ломается: реестр, заявки, `settings_version` — control plane. Новое: индексатор — второй писатель очереди кандидатов; контракт заявки (`question_sample NOT NULL`, `mig/0001`:133) не вмещает FK-кандидат | SoT, ручной ввод владельца, read-only агента к реестру (`mig/0002`:87 — только вьюха), `graph_version` по счётчику `relationships` | CI-гейт активации (когда будет построен) станет сетевым к источнику; без fail-closed — риск активации по устаревшей физике. *Семантика связей* остаётся кураторской: FK — только кандидат (ADR-006:60-61, :162-163) |
| **NFR-3** (prd:84) | Роль `agent_ro` на источнике создаём не мы: `default_transaction_read_only`/`statement_timeout` на роль (`mig/0002`:65-66) — обязательства onboarding; `EXPLAIN` будущего `check_cost` обязан идти на бизнес-DSN | Канал исполнения один (порт `SQLExecutor`); запрет dblink/fdw сохраняется — интроспекция обычным psycopg-соединением, не FDW (security.md:77; feat-002 verification) | Read-only на внешнем источнике — договорённость, а не наш DDL. Попутно: в транзакции исполнителя нет `SET LOCAL transaction_read_only = on` (`postgres_executor.py:142-144`) — сейчас опора только на role default |
| **NFR-4** (prd:85) | Новый канал утечки: `pg_catalog` читается любой ролью и не фильтруется по привилегиям (в отличие от `information_schema`) → интроспекция обязана фильтровать скоупом в коде. *Семантика полей* из источника может упоминать чужие таблицы (сегодня REFERENCES вырезаются: `knowledge_sources.py:132-135`) | Мир = `agent_data_sources`, фильтр retrieval по правам (`pgvector_store.py:85-98`) — оба в control plane, не меняются | Защита скоупа интроспекции переходит от БД (привилегии planner) к коду (`WHERE` по скоупу) — минус один слой; компенсация: базовое множество из `information_schema` под ролью с грантами по allowlist + `col_description()` поверх |
| **NFR-5** (prd:86) | Права на **новую** таблицу требуют `GRANT` на источнике (действие владельца/DBA) — «без DDL» перестаёт быть абсолютным | Изменение прав на уже подключённые таблицы — `UPDATE` строки, действует со следующего запроса (`svc/resolve_access_service.py:36-43`) | Онбординг новой таблицы = правка каталога + `GRANT` на источнике + ingest; между шагами — fail-closed (объявлена, но не грантована → дефект стыка, R1 S33) |

---

## 7. Fingerprint источника (Q9)

**Готового сигнала версии физической схемы нет** (F5 подтверждён): `settings_version` покрывает только
`permissions`/`user_roles`/`relationships` (`mig/0001`:147-181; `ports/permission_store.py:30`); на
`agent_data_sources` триггера нет вовсе — объявленный мир читается на каждый запрос без кэша
(`comp/container.py:195-197`). ADR-005: «версионирование физической схемы — not found»; ADR-011 — not found;
ближайшее — риск R-D4 «расхождение метаданных» → «импорт метаданных… по расписанию; reconciliation» (`docs/RISKS.md:238-248`).

**Два каталога — два режима свежести (ловушка 2 постановки):** *объявленный мир* (`agent_data_sources`) — правится
владельцем в runtime, без счётчика версии; *физика* (`information_schema`) — меняется миграцией/DBA источника;
*снимок* (новый, волна 2) — устаревает по определению до следующего ingest. Смешение режимов = неверный вывод о кэшируемости.

| Вариант | Механика | Цена | Годится для внешнего источника |
|---|---|---|---|
| **A. Хэш среза каталога по `pg_catalog`** | один SQL (`pg_class`/`pg_attribute`/`pg_description`/`pg_constraint`) по таблицам ∈ `agent_data_sources` и схеме ∈ scope → `md5(string_agg(… ORDER BY table, attnum))`; отдельный хэш ограничений | O(колонок в скоупе): сегодня ≈60 колонок, сотни таблиц × ~15 → ~10⁴ строк, единицы мс (не мерил) | **да** — без DDL на источнике, любая роль. **Как ключ кэша до split — нет:** `pg_catalog` не фильтруется привилегиями, а базовое множество каталога — `information_schema.columns` под ролью каталога: GRANT-дрейфт меняет кэш, но не хэш → тихий stale (поправка владельца 2026-12-01) |
| **A′. Хэш в режиме видимости каталога** | `md5(string_agg(table_name, column_name, ordinal_position, data_type ORDER BY table_name, ordinal_position))` по `information_schema.columns` в скоупе, **выполняется под ролью, которой читается каталог** | один SQL, без дополнительных GRANT | **да** — ровно то, что лежит в кэше; GRANT-дрейфт меняет хэш. Для волны 2 дополняется компонентом `pg_catalog` (комментарии, ограничения) + `has_*_privilege`. Хэш — надмножество содержимого кэша намеренно (`data_type`, `ordinal_position` сверх `table_name`, `column_name` — `pg_permission_store.py:41-45`): тип и порядок колонки — тоже дрейф схемы, лишняя инвалидация безопасна (read-through) |
| B. Alembic-история источника | читаем `alembic_version` источника | дёшево, если схема источника под alembic | нет — только для нашего стенда/заказчика с alembic |
| C. DDL event trigger на источнике | триггер пишет в таблицу версий | права DDL на источнике + наши объекты в чужой БД | нет — неприемлемо для БД заказчика |
| D. Только TTL (clock-шов) | перечитывание по часам | самый дешёвый | слепое окно = TTL, устаревание принимается молча — против fail-closed (R1 S33) |
| E. A + TTL-ограничение пробы | не чаще раза в N секунд на процесс; сбой пробы — `RightsUnavailableError` | +1 шов | да |

**Рекомендация (R5, с поправкой владельца 2026-12-01): E на основе A′ до split; после split — ревизия снимка + проба источника A с
компонентом привилегий** — за портом с source-агностичным именем (`CatalogRevision`). **Хэш и каталог берутся из одного режима
видимости**, иначе ключ не отслеживает то, что лежит в кэше. «Одна реализация без ветвления по режиму» для всей цепочки — неверно:
до split инвалидация по пробе → перечитывание **живого** каталога (свежо); после split перечитывание — чтение **снимка**, устаревшего
по определению до следующего ingest: смена ревизии источника перечитыванием не лечится, нужен отдельный сигнал устаревания снимка
(R5). Связь с дисциплиной «кэш не обходит гейт»
(prd:75, FR-13): ключ кэша каталога — та же дисциплина свежести мира, что и `rights_hash + graph_version` для кэша вопросов;
NFR-4 «ACL-leak = 0» требует, чтобы проба читала только скоуп (в §6, NFR-4).

**Влияние на A-lite (кэш каталога колонок; в `feature_list.json` фича не зарегистрирована — максимум `feat-023`):**
- Если A-lite реализует ключ как alembic head (`docs/something.md:103`) или «permissions + graph_version» (BL-061:12-14),
  после split ключ перестанет отслеживать физический мир → устаревший каталог → неверные исходы FR-5.
  Переделка: класс кэша + порт + wiring-тесты; из 8 заявленных тестов плана 4 сидят на шве ревизии.
- Минимум до A-lite: заменить в плане «alembic-вариант» (`docs/something.md:103`) на A′ и дать порту имя без слова «schema_revision
  агента»; **пин режима видимости** — тест «GRANT отозван → хэш изменился → кэш перечитан» (в плане уже есть
  `test_absent_table_not_cached_as_absent`, `docs/something.md:112`). Побочный выигрыш: GRANT-миграция `alembic_version` из плана
  (`docs/something.md:105`) не нужна — проба читает то, что роль каталога и так видит. Ключ кэша `{rev: {table: cols}}` оставить голым
  (один источник) или сразу `{rev: {scope: {table: cols}}}` — иначе после multi-source переключение ключей (soft, но заденет wiring-тесты).
- **Попутно → волна 2, не долг A-lite (уточнение владельца 2026-12-01):** кэша вопросов в рантайме нет (`feat-016` — `not_started`,
  порта `SemanticCache` в `ports/` нет, теста нет); по FR-13 (prd:75) на hit SQL проходит `validate_sql` + ACL против текущего
  каталога — до split при корректной пробе каталог свеж, утечки нет. После split (каталог = снимок) закэшированный SQL может пройти
  валидатор по устаревшему снимку и упасть на исполнении — лечится не добавлением ревизии в ключ кэша вопросов (только больше
  инвалидаций), а флагом устаревания снимка из reconciliation, гейтящим весь путь ответа; требование — в сессию `feat-016`.

---

## 8. Дрейф канона

### 8.1 Найденные расхождения код ↔ документы

| # | Что | Doc | Код/факт |
|---|---|---|---|
| 1 | **F9 постановки устарел:** prd уже v1.10 (один контур, FR-2/FR-4 переформулированы), ребро S34 в каноне есть | `docs/prd.md:3`; ADR-002:3,63; c4-l3:3,36; state-agent:3,63,144 | — |
| 2 | `arch-package.md` перечисляет старые версии (ADR-005 v1.2, ADR-006 v1.3, prd v1.8, security v1.7) | `docs/arch-package.md:3` | фактически ADR-005:3 = v1.5, ADR-006:3 = v1.10, prd:3 = v1.10, security:3 = v2.2 |
| 3 | c4-l2: шапка v1.9 против строки трассировки v1.8 | `docs/diagrams/c4-l2-container.md:3` ↔ `:142` | — |
| 4 | `streamlit_app.py` указан как файл презентационного слоя | `AGENTS.md` (Architecture Boundaries), `docs/ARCHITECTURE.md:29` | файла нет (`git ls-files` + `grep -i streamlit` → только архивный BL-022); D-040 «Streamlit снят» |
| 5 | «тул `run_sql` под `agent_ro`» описан как живой | `hw-05/README.md:74` | тул-контур удалён (D-041, S39); артефакт прошлого ДЗ — отдельной сессией (D-037) |
| 6 | «промпт тул-контура — документированное исключение» — остаток | `docs/quality-document.md:27` | — |
| 7 | «MVP — DevTokenAuth (токен/выбор пользователя в Streamlit)» — остаток | `docs/prd.md:130` | D-040 |
| 8 | «волна 0 — синхронизация канона» — уже сделана (S39, 2026-11-27); `feat-024`/`feat-025` не зарегистрированы | `docs/something.md:9-19,98` | `feature_list.json` (максимум `feat-023`) |
| 9 | security §2.1 описывает второй канал planner как «`agent_knowledge` и права-таблицы», но не упоминает грант planner'а на 7 бизнес-таблиц | `docs/security.md:58-63` | `mig/0002`:76-79 |
| 10 | ADR-005/ADR-003 формулируют «права живут в той же БД» | `docs/adr/ADR-003-single-postgres.md:6`, ADR-005:6 | true для co-located; меняется при split (8.2) |

### 8.2 Суперсессии — что расщепление меняет в каноне (перечень адресов, не тексты правок; warning ARCH-GATE)

| Документ §пункт | Что перестаёт быть верным |
|---|---|
| ADR-003 §1 (`:18-21`) | «для них важна транзакционность вместе с бизнес-данными» — права/реестр уходят в другой инстанс |
| ADR-003 §2 (`:27`) | ось «Транзакционность прав и данных — один ACID-контур» |
| ADR-003 §2 (`:30`, `:34`) | «pg_dump один»; «джойн между таблицами прав, данными и рёбрами» (в коде таких джойнов и сегодня нет — единственный: права ⨝ знания, `pgvector_store.py:85-98`, оба control plane) |
| ADR-003 §4 (`:72-75`, `:79-81`) | «PostgreSQL — хранилище истины (бизнес-данные, …)» в одном инстансе; «RBAC: права и данные в одной БД» |
| ADR-003 §5 (`:134-135`, `:145-146`) | риск «один инстанс OLTP + агент» — снимается; revisit-триггер «федерация второй БД» — исполняется |
| ADR-003 §4 (`:101-102`), ADR-004 | **не меняются** при допущении «пользовательский SQL — один data plane» |
| ADR-005 §4 таблица рубеж 5 (`:129`), `:163-170`; `:6` | «БД — второй настоящий рубеж (RLS + SET LOCAL…» — на внешнем источнике частично; «права живут в той же БД» |
| ADR-006 §4.4 (`:141-158`, `:150`) | контракт заявки — только если FK-кандидаты идут в ту же таблицу (R4) |
| ADR-011 (`:132`) | revisit-триггер «вторая внешняя СУБД → routing в конфиг» — исполняется волной 1; сам механизм — без правок |
| prd §3 (`:50`), FR-6 (`:68`), NFR-3 (`:84`), §8 (`:141`) | «федерация второй БД — не-цель v1» требует переформулировки (разделение плоскостей ≠ федерация запросов), иначе реализация выглядит нарушением не-цели; NFR-3 «one-time hardening» — зона DBA источника |
| security.md §2.1 (`:58-63,69-78`), §5 (`:194-210`) | второй DSN; planner без грантов на бизнес; периметр контракта с DBA источника |
| `docs/diagrams/er-data-model.md` (`:112-116,223-226`), c4-l2 (`:23-24,49-50`) | `agent_data_sources` + новые таблицы снимка; бокс PG и пулы |
| `docs/diagrams/c4-l3-agent.md` (`:28`, `:128-129`) | «`execute_sql` — … RLS + `SET LOCAL app.user_id`», «раздельные коннекты планировщик/исполнитель» — рубеж 5 на внешнем источнике частично (семейство FR-6 / ADR-005 / c4-l2; адрес добавлен по canon-check отчёта) |

**Новый ADR (предложение):** «control plane / data plane» — либо ADR-003 v3.0 (суперсидит §2 ось и §4 RBAC-пункт),
либо отдельный ADR; номер **ADR-012 занят** резервом BL-028:27 («Топология развёртывания») → ADR-013 или объединение
с ADR-012 (разделение БД — часть топологии) — выбор владельца (R1).

---

## 9. Цена волн 0–3 (Q12)

Метод: по найденным точкам касания (файлы/числа — из grep §2, §4); номинал — в единицах реестра сессий
(«исторический номинал в часах», `solution/sessions.md:7`; калибровка S31: фактические ×1.7–2). Оценка **не
валидирована прототипом** (раздел 11).

| Волна | Состав (по коду) | Точки касания | Номинал |
|---|---|---|---|
| **0. Дешёвые антисцепки** | 0.1 `public` → scope из конфига: константа + 2 SQL + аргумент валидатора (`dom/sql_validation.py:78,377-381`; `pg_permission_store.py:30-45`; тесты `ut/test_validate_sql.py`, `it/test_resolve_access.py:247-266`, `it/test_infra_schema.py:139`) | ~6 файлов, ~8 тестов | 1.5–2 |
| | 0.2 `ds_id`/scope в сигнатуру каталога: `data_catalog()` → источник/схема (`data_catalog` 18/8; `ports/permission_store.py:67-74`; фейк `ut/fakes.py`) | ~7 файлов | 1 |
| | 0.3 вынести `columns_catalog` из `PermissionStore` в отдельный порт (адаптер — тот же DSN): порт :76-86; инъекции `comp/container.py:215,277`; фейки `ut/fakes.py:106`, `ut/test_container_wiring.py:150` | ~6 файлов, ~10 тестов | 1–1.5 |
| | 0.4 порт `CatalogRevision` с хэшем в режиме видимости каталога (A′, R5): 1 SQL, адаптер, фейк, 3 теста (в т.ч. пин «GRANT отозван → хэш изменился») | 3 файла | 0.5–1 |
| | **Итого волна 0** | | **4–5.5** (3–4 сессии) |
| **1. Реестр источников, два DSN, два PG, split миграций и ролей** | 1.1 явная карта DSN в Settings (не подстановка пароля): `cfg/settings.py:176-227`; `.env.example`; пин `ut/test_settings.py:147-157`; подстановки в `it/test_infra_schema.py:101-107`, `it/test_resolve_access.py:40-45`; `postgres_dsn` tests=24 (12 файлов) | ~15 файлов | 1.5–2 |
| | 1.2 реестр подключений (новая миграция: `conn_ref`/`schema_scope`; секреты — по имени переменной, не в БД) + ER | миграция + ER + тесты | 1 |
| | 1.3 две истории alembic: baseline control plane + бизнес-история/onboarding; `src/migrations/env.py`, `alembic.ini`, `Makefile:73-74`; тяжело `it/test_infra_schema.py` (:112-143, :172-182, :336-368) | ~8 файлов | 2.5–3 |
| | 1.4 compose/CI/конфиг: второй сервис, порт 5433; `ci.yml` второй шаг миграций; `conftest.py:47-55` проба на каждую БД | 4 файла | 0.5 |
| | 1.5 hardened executor: `SET LOCAL transaction_read_only = on`; capability-check при старте (read-only, timeout, RLS на заявленных таблицах) + `it/test_execute_sql.py` | 3 файла, ~5 тестов | 1 |
| | 1.6 канон: новый ADR, суперсессии §8.2, prd/security/ER/c4-l2/RISKS | ~8 документов | 1.5–2 |
| | **Итого волна 1** | | **8–9.5** (5–6 сессий) |
| **2. `SourceCatalog` — офлайн-индексатор** | 2.1 DDL снимка: таблицы/колонки/ключи/FK/снимки + кураторские описания (новые миграции) + ER | миграции + ER | 1–1.5 |
| | 2.2 SQL интроспекции со скоупом (базовое множество — `information_schema` под ролью с грантами по allowlist; комментарии/ограничения — `pg_catalog`/`col_description()`) + проба привилегий `has_*_privilege` → явный отчёт GRANT-дрейфа | 2 файла | 1 |
| | 2.3 команда ingest (`apps/` → `composition`), снимок одной транзакцией, fingerprint | 3 файла | 1 |
| | 2.4 FK → очередь кандидатов (отдельная таблица либо `origin` + nullable `question_sample` — R4), дедуп, INSERT-only | миграция + 2 файла | 0.5–1 |
| | 2.5 DDL-доки из снимка (заменить путь «файл миграции»: `knowledge_docs.py:26,38-43`; `knowledge_sources.py:64-66,138-173`) с сохранением вырезания FK и `check_declared_references` | 3 файла, ~8 тестов | 1–1.5 |
| | 2.6 `columns_catalog` из снимка + wiring порта ревизии (кэш A-lite — спереди) | 3 файла | 0.5–1 |
| | 2.7 отчёт reconciliation «объявлено / физика / гранты» (fail-closed по R1 S33) | 1–2 файла | 0.5 |
| | 2.8 канон: ADR (дополнение), ER, observability, RISKS (новый риск «дрейф снимка схемы») | ~5 документов | 1 |
| | **Итого волна 2** | | **6.5–8.5** (4–6 сессий) |
| **3. CI-гейт через источник** | 3.1 gate runner по ADR-006:106-109 (колонки/типы — из снимка; уникальность/сироты/fan-out — агрегаты на источнике с `statement_timeout`; без `EXPLAIN ANALYZE`); сверить с I-1 `docs/nvidia-report.md:75-78` (value-overlap + join-probe с cast-retry, пробы под сервисной ролью на этапе CI): на чужой БД это чтение **данных** вне пользовательского запроса — роль и allowlist проб в onboarding-kit (R7), PII-значения вне проб, cost-guard (3.3) обязателен | 3 файла | 2–2.5 |
| | 3.2 `ci_report` + статус `draft → active` только по passing-отчёту; активирует владелец (`registry_writer`), агент к реестру read-only (ADR-006:125-126) | 2 файла | 0.5 |
| | 3.3 fail-closed: источник недоступен → отчёт `error`, активации нет; cost-guard проб (полные сканы) | 1 файл | 0.5 |
| | 3.4 тесты + канон (ADR-006 §4.2, observability) | ~12 тестов, 2 документа | 1 |
| | **Итого волна 3** | | **4–4.5** (2–3 сессии) |

**Сумма:** волны 0–3 ≈ **22.5–28 номинала** (≈14–18 сессий; с калибровкой S31 — больше). Из них волна 0
содержит единственное, что нужно **до A-lite** — пункт 0.4 (и опционально scope-ключ кэша, §7).

---

## 10. Открытые рулинги владельцу

**Статус (2026-12-01): рулинги R1–R11 приняты владельцем в текущей редакции** — R5 в поправленной формулировке (режим видимости), R6/R7/R10 с уточнениями из разбора; R11 решён отдельно (ветка и файлы — в строке R11). Раздел сохраняется как запись решений с альтернативами.

| # | Решение | Потому что | Альтернатива и её цена |
|---|---|---|---|
| R1 | Принять целевую топологию «два инстанса PG: агент (pgvector) + бизнес (vanilla или существующая БД заказчика)» и оформить новым ADR | ADR-003 §5 (`:145-146`) и ADR-011 (`:132`) уже называют это триггерами пересмотра; без ADR реализация выглядит нарушением не-цели prd §3 | «Реплика для агентных чтений» (ADR-003:134-135) — не решает: в реплике остаются `agent_*` и наш DDL на копии данных заказчика; номер ADR: ADR-012 зарезервирован BL-028:27 → ADR-013 либо объединить с ADR-012 |
| R2 | Реестр `agent_relationships` остаётся в БД агента с ручным вводом (как сегодня); *семантика связей* — только куратор | FR-7 (prd:69); ADR-006:60-61, :125-126; ARCH-GATE: совместимо с ADR-011 §4 («видимость метаданных — импорт…, не ручной ввод» — про метаданные, ADR-011:79; «бизнес-рёбра — владелец» — ADR-011:93) | Перенос реестра в бизнес-БД — запрещён рамкой (отдача семантики источнику, которым агент не управляет) |
| R3 | Инжест — **офлайн**-индексатор `SourceCatalog` → снимок в БД агента; рантим ходит к источнику только пробой ревизии; *семантика полей* = `COMMENT ON` источника + слой кураторских уточнений в БД агента | На внешнем источнике нет файла миграции (`knowledge_sources.py:138-173` — отказ); типы/описания — разрешённый импорт (ADR-011:79, BL-013:26); глоссарий/few-shot/рёбра — куратор (ADR-003:107, ADR-006:60-61) | Live-интроспекция в рантайме — дешевле по коду (один адаптер), но канал утечки (`pg_catalog` без фильтра привилегий) и сетевая зависимость на каждый запрос |
| R4 | FK источника → **отдельная очередь** `agent_fk_candidates` (не `agent_edge_proposals`) | Контракт заявки рождён из «нет активного пути»: `question_sample NOT NULL` (`mig/0001`:133; ADR-006:150); отдельная таблица сохраняет писателя plan_joins и INSERT-only (D-030) без правки применённой миграции | Расширить `agent_edge_proposals` (`origin` + nullable `question_sample`) — одна таблица, но правка контракта и всех читателей очереди |
| R5 | Fingerprint за портом `CatalogRevision` (fail-closed при сбое пробы; TTL — только ограничитель частоты): **хэш и каталог — из одного режима видимости.** До split (0.4 / A-lite) — A′: хэш `information_schema.columns` в скоупе **под ролью каталога**, без дополнительных GRANT; после split (волна 2) — ревизия снимка как ключ кэша + проба источника A (`pg_catalog`) с компонентом привилегий `has_*_privilege` → флаг устаревания снимка. **Семантика порта меняется между фазами** (записать, не обнаруживать в волне 2): до split инвалидация по пробе → перечитывание живого каталога; после split перечитывание = чтение снимка, устаревшего до следующего ingest, — смена ревизии источника перечитыванием не лечится, нужен отдельный сигнал устаревания (reconciliation) | Поправка владельца 2026-12-01: исходная формулировка R5 содержала дефект — хэш по `pg_catalog` не фильтруется привилегиями, а базовое множество каталога — `information_schema.columns` под ролью (§6 NFR-4): GRANT-дрейфт меняет кэш, но не хэш → тихий stale, закреплённый рулингом; план A-lite уже держал пробу «alembic+GRANT» (`docs/something.md:100`, тест `:112`). Связь с NFR-4/FR-13: ключ кэша каталога — та же дисциплина свежести мира | Хэш по `pg_catalog` без компонента привилегий — дешевле на один SQL, но не отслеживает GRANT-дрейфт; alembic head источника — только для стенда и требует GRANT на `alembic_version` (`docs/something.md:105`); event trigger — права DDL в чужой БД; TTL — слепое окно |
| R6 | Порядок (**согласован с владельцем 2026-12-01**): **до A-lite — только пункт 0.4** (порт ревизии, с пином режима видимости) [+ опционально scope-ключ]; **старт волн — после заморозки ДЗ-06 (V5), первым расширением выпускной**: остаток волны 0 вместе с волной 1, далее волны 2–3; до декомпозиции / полного RBAC / внешнего datasource (ADR-011: `SourceCatalog` волны 2 — тот же импорт метаданных, ADR-011:79-84). Что делается сейчас — §10.1 | До 17.01.2027 ≈ 6,5 недель: B (11–14 ч) + A-lite (5–7) + 0.4 (1–2 реальных; 0.5–1 номинала, §9) + read-only в транзакции + рамка S35 помещаются, разделение (38–56 реальных часов: 22,5–28 номинала × калибровка S31) — нет; критерии ДЗ-06 (метрики, лог, лимит, защита — `.docs/hw-list.md:141-153`) от разделения напрямую не выигрывают. ДЗ-06 даст метрики, eval-сет и накопленный трейс (RISKS R-P1; eval-сет — open #2, prd:140: «до него метрики качества — целевые, не измеренные») — до/после-сверку для рефакторинга, чьи риски **поведенческие** (ложные галлюцинации при отставании каталога, потеря сигнала GRANT-дрейфа, канал `pg_catalog` — §6) и юнит-тестами не ловятся; на стенд-БД RLS остаётся (R8), ослабление рубежа 5 — только для внешних БД | Реализовать в окне `inter` до ДЗ-06 (ДЗ-05 уже заморожена — milestone/v4 — при дедлайне 12.01.2027, `.docs/hw-list.md:109`): сцепок экономит мало (границы B и рамка S35 в §10.1 закрывают прирост), а топологический рефакторинг встанет перед первым замером качества и разделит график с ДЗ-06 (дедлайн 17.01.2027) |
| R7 | Рубеж 5 на внешнем источнике: принять ослабление явно и закрепить три обязательства — (а) onboarding-kit для бизнес-БД (роль `agent_ro`: read-only, timeout, `GRANT SELECT` по allowlist, `search_path`; пробы CI-гейта (I-1 `docs/nvidia-report.md:75-78`) — отдельная сервисная роль вне пользовательского запроса, PII-значения вне проб; RLS — опционально, требует владельца таблиц); (б) `SET LOCAL transaction_read_only = on` в каждой транзакции исполнителя — от split не зависит, первый пункт «сейчас», §10.1; (в) capability-check при старте/периодически с честным статусом в трейсе, не молчанием — парен с onboarding-kit, в S35. **Модель арбитража прав:** сервис-роль `agent_ro` → валидатор — единственная per-user граница (ADR-011:129-131); per-user арбитр-источник (ADR-011:73) — опция источника, не дефолт | RLS исчезает молча (§6, FR-6); ADR-005:129 «агент не может ослабить рубеж ни промптом, ни SQL» — после split периметр держится контрактом с DBA источника | Полный RLS по списку таблиц силами агента — невыполним на чужой БД; planned S35 («RLS по списку таблиц») — **переформулировать рамку, не сроки** (окно 14–20.12.2026 в реестре остаётся): два артефакта — (а) DDL демо-стенда: применяется и работает на текущей одной БД, при split переезжает в бизнес-историю (цена — re-homing, не обнуление: D-028 запрещает править применённые миграции, поэтому при split создаются новые истории); (б) спецификация onboarding-kit для чужой БД, где RLS требует владельца таблиц и агент её создать не может. Если S35 сделает только (а), переносимая часть останется ненаписанной, а канон будет утверждать «агент гарантирует RLS» — ложь для внешнего источника |
| R8 | Миграции: **две истории alembic** (control-plane baseline; бизнес-история = демо-стенд + onboarding-миграции без `CREATE TABLE` для заказчика); 0001–0010 не правятся | D-028; `0001` — один `op.execute` на оба плана (`mig/0001`:21-237) | Одна история с фильтрацией по цели — дешевле на старте, но не делится без правки `0001` |
| R9 | Допущение рамки зафиксировать: **пользовательский SQL — один data plane**; мультиисточниковость (routing по `ds_id`, key-set handoff — draft §5.2, ADR-011 п. 5) — вне волн 0–3, отдельным рулингом | Иначе FR-12/NFR-1 входят в разбор, а цена удваивается | Сразу мультиисточник — цена волн ×2 (голые имена → составные ключи по всей цепочке) |
| R10 | Решение о топологии (R1) принимается **сейчас**, канон меняется в два шага (поправка владельца 2026-12-01): (1) сейчас — новый ADR со статусом «Принято» + строка «реализация — после заморозки ДЗ-06 (V5), трекер BL-xxx» — до реализации волн ADR-003 §2/§4 остаётся в силе (статуса «Отложено» в шаблоне нет — `docs/adr/ADR-TEMPLATE.md:7`; прецедент строки отсрочки — BL-047) и BL-файл; документы, описывающие текущую реализацию (prd §3, ADR-003 §2, ADR-005 §4…), **не трогать**; (2) суперсессии §8.2 — тем же коммитом, что код волн. Исключение — дрейф настоящего времени: security §2.1 не упоминает грант planner'а на 7 бизнес-таблиц (§8.1 п. 9) — чинится сейчас. Оба шага — вне S44 (read-only), отдельной docs-сессией | Если переписать канон сразу, он начнёт описывать два инстанса при одном в коде — каждый ARCH-GATE ближайших сессий будет ловить нарушение (дрейф из §8.1, только в обратную сторону); правило «docs в одном коммите с кодом» | Принять топологию без ADR до реализации — дешевле на сессию, но реализация волн выглядит нарушением не-цели prd §3 (R1) |
| R11 | **Решено владельцем 2026-12-01:** закрывающий коммит S44 — на `harness/replan-edge` (= `inter/hw05-hw06` @ `d7d8cae` + 6 коммитов S34) через `make close-session`; три untracked-файла владельца (`docs/db-separation.md`, `docs/something.md`, `docs/nvidia-report.md`) — отдельным docs-коммитом как есть, без правок. Постановка требовала `harness/db-separation-research` от inter @ SHA владельца — отклонено: отчёт самодостаточен (один файл) | Без ручного переноса правок `progress.md`/реестра на версии inter и конфликтов при последующем merge S34; файлы нужны по ссылкам отчёта | Ветка от inter — чище по постановке, но журнал сессии пришлось бы переносить вручную; ignore файлов — ссылки отчёта висели бы |

### 10.1. Список «сейчас» (предложение владельца 2026-12-01; сверено с кодом)

До старта волн разделения — независимо от срока. Строки про будущие сессии (0.4, B, eval ДЗ-06, правка S35) — условия,
которые вносятся в их файлы при создании (файлов 0.4 и B сейчас нет: `feat-024`/`feat-025` не зарегистрированы, §8.1 п. 8); остальные — новые сессии по команде владельца (S44 — read-only, код и канон не правит).

| Что | Цена | Зачем | Сверка |
|---|---|---|---|
| `SET LOCAL transaction_read_only = on` в `_execute_sql` + живой интеграционный тест | S | Дыра сегодня: опора только на role default (`postgres_executor.py:142-144` — `statement_timeout` и `set_config` без read-only; `mig/0002`:65); смена DSN/роли или дрейф default снимает единственный замок; прямо в критерий «защита» ДЗ-06 | Поведение PG прогоном не проверялось (§11 п. 4) → тест обязан идти на живой БД (`make infra-up`) и быть красным на до-фиксовом коде; правка — строка после `:142` + docstring `:13-17` |
| Рулинги R1–R11 с поправкой к R5; ADR «Принято, реализация после ДЗ-06, BL-xxx» | S | Предотвращает переделку, не создаёт дрейф (R10) | Отдельная docs-сессия; номер ADR — R1 |
| Фикс security §2.1 (грант planner'а на бизнес-таблицы) | S | Дрейф настоящего времени (§8.1 п. 9) | Той же docs-сессией |
| 0.4 `CatalogRevision` — перед A-lite, с пином режима видимости | 1–2 ч реальных (0.5–1 номинала, §9 п. 0.4) | Иначе A-lite фиксирует неверный ключ (R5) | A′ — §7; GRANT-миграция `alembic_version` (`docs/something.md:105`) не нужна |
| Две границы B в файл сессии | строка | 11–14 ч B переживают split | (а) не трогать `svc/validate_sql_service.py` — входы `_check_fanout` не меняются (S32), сервис вне прочитанного (§11 п. 7); (б) не вводить новую нормализацию имён — работать с ключом карт прав/каталога. **Расхождение в плане B:** `docs/something.md:38` предписывает узлу новую идиому `.split(".", 1)[-1]`, а домен уже считает `plan_tables` для fan-out guard (`dom/sql_validation.py:582`); строк split-идиом по точке сегодня 10 (`sql_validation.py`:370,582,584,647,723,724,726; `skeleton.py`:272; `diagnose_error_service.py`:248,311) — переиспользовать/вынести один helper, не добавлять 11-ю |
| Eval-фикстуры ДЗ-06 с `(schema, table)` + режим diff | входит в ДЗ-06 | Сеть регрессии переживёт split; «до/после» — flipped-вопросы + health-счётчики, а не только цифра | Требование — в сессию eval-сета ДЗ-06 (RISKS R-P1). Референс — I-7 `docs/nvidia-report.md:105-108` (сверено 2026-12-01): один детерминированный верификатор, flipped-questions «починено/сломано», health-счётчики, пин git-ревизии агента; формат фикстуры — `:107`. I-7 стоит P2 «после eval-сета» (`:163`) — минимальную часть (верификатор, flipped-list, health, пин ревизии) заложить вместе с eval-сетом, иначе к старту волн diff-режима не будет |
| S35 — рамка onboarding-kit + capability-check | при старте S35 | Переносимый артефакт (R7) | Рамку, не сроки |

---

## 11. Не проверено

1. **Инфра не поднята** (Docker daemon не запущен на старте): `make check` идёт со скипами БД-тестов; ни один
   интеграционный тест не исполнён — F3 (видимость `information_schema` под грантами planner) и все цитаты
   по тестам — по чтению кода.
2. **Сабагентские веера:** факты по тестам/CI, беклогу/решениям и цитаты ADR-005/ADR-006/ER/security/c4 —
   собраны тремя read-only субагентами; мной лично прочитаны line-by-line только prd, ADR-003, ADR-011,
   миграции 0001/0002/0004/env.py и ядро кода (settings/container/permission store/executor/indexer/ports).
   Остальные `file:line` — как доложены, выборочно не перечитаны.
3. **Оценка волн (§9)** — номинал по точкам касания, не валидирован прототипом; калибровочный множитель S31 —
   по одной сессии.
4. **Поведение PostgreSQL — по документации, не прогоном:** `pg_catalog` читается любой ролью без фильтра
   привилегий; `col_description()` доступна любой роли; `SET LOCAL transaction_read_only = on` первой
   командой транзакции допустима; стоимость хэша среза каталога на сотнях таблиц (единицы мс) — не мерил.
5. **Не прочитаны целиком:** ADR-004 (grep), ADR-009 (grep; попутное замечание про ключ кэша вопросов — аналогия),
   ADR-006 §4 (цитаты субагента), c4-l3, sequence-query, state-agent, `docs/audit-2026-11-23.md`.
6. **Не проверено в контексте:** `hw-05/README.md:74` — живое утверждение или исторический narrative ДЗ-05.
7. **Внутренности не прочитаны:** `svc/plan_joins_service.py`, `infra/memory/noise_corpus.py`,
   `infra/cache/valkey_checkpointer.py`, `svc/validate_sql_service.py` (полностью) — сцепка по голым именам
   за пределами grep-чисел не оценивалась.
8. **Не спроектировано:** split в k8s/minikube (манифестов в репо нет); onboarding-kit для БД заказчика
   (текст SQL ролей/грантов/RLS); взаимодействие ingest с BL-029 (долг модели данных: CSV-колонки прав).
9. **Латентность** соединения на вызов через сеть (NFR-1) — не измерялась.
10. **`feat-024`/`feat-025`** в `feature_list.json` не существуют — влияние на B/A-lite оценивалось по плану
    `docs/something.md`, а не по behavior/verification фич.
11. **Мёртвое колоночное право** (§3.1 примечание): как именно проявляется имя колонки, которой нет в
    источнике, в матчинге валидатора/мира (case/кавычки, порядок фильтров ACL↔каталог) — по чтению
    порта и wiring, поведенческий тест не писался (research read-only).
12. **I-7 «разбора NVIDIA»** — сверено по `docs/nvidia-report.md:105-108` (файл untracked, появился в репо после первого прохода):
    формулировка владельца (control vs treatment, детерминированный верификатор, список починенных/сломанных) подтверждается; исходный репозиторий NVIDIA не читался.
13. **Кэш вопросов** (FR-13, `feat-016` — `not_started`, реализации в коде нет): вывод «сегодня утечки нет» (§7) — по тексту
    FR-13 (prd:75: на hit SQL проходит `validate_sql` + ACL) и отсутствию кода; поведенчески не прогонялся.
14. **Eval-сет ДЗ-06:** формат `(schema, table)` и режим diff (§10.1) записаны как требования, не проектировались.
15. **`docs/nvidia-report.md`** — сверены только I-7 (`:105-108`) и адреса I-1 (`:75-78`); карточки I-2…I-11 и карты §3–§4 с кодом и каноном не сверялись. Снапшок документа — `milestone/v4` (`:10`: er v1.10, c4-l3 v1.6): «тул-контур»/«оба контура» (`:15, :57, :68`, I-4b, I-5a) на текущей ветке не существуют (S39, BL-048).

---

## Приложение А. Эскиз целевой схемы (материал для рулингов R1–R9; не реализация)

```
┌───────────────────── БД агента (control plane, pgvector) ─────────────────────┐
│ agent_permissions · agent_user_roles · settings_version (+ счётчики снимка)   │
│ agent_relationships — реестр, РУЧНОЙ ввод владельца (SoT рёбер)                │
│ agent_edge_proposals (нет пути) · agent_fk_candidates (FK-кандидаты, R4)      │
│ agent_data_sources (+ schema_name) — объявленный мир                          │
│ снимок источника: таблицы · колонки · ключи · FK · ревизия (fingerprint)      │
│ agent_column_semantics — кураторские описания полей (поверх COMMENT ON)       │
│ agent_knowledge (DDL-доки собираются из снимка + семантики полей)             │
│ query_trace · agent_audit                                                     │
└───────────────────────────────────────────────────────────────────────────────┘
     ▲ offline: make ingest-source (сервисный DSN)        ▲ runtime: проба CatalogRevision
     │                                                     │
┌────┴──────────── БД бизнеса (data plane: vanilla PG / БД заказчика) ───────────┐
│ существующие таблицы (демо-схема или схема заказчика)                          │
│ onboarding: роль agent_ro (read-only · timeout · GRANT по allowlist ·          │
│             search_path), RLS — опционально; роль интроспекции — офлайн        │
└───────────────────────────────────────────────────────────────────────────────┘
     ▲ runtime: PostgresExecutor(agent_ro): LIMIT 1000 · timeout 30s · SET LOCAL read-only + app.user_id
```

**Потоки.** (1) Ingest — офлайн: скоуп = `agent_data_sources` + схема; интроспекция; fingerprint; снимок одной
транзакцией; FK → очередь кандидатов; отчёт «объявлено / физика / гранты». (2) Индексация знаний — офлайн,
существующая: DDL-доки из снимка + кураторские описания (*семантика полей* — импорт), связи из реестра
(*семантика связей* — куратор), глоссарий/few-shot без изменений. (3) Рантим: `data_catalog` — объявленный мир
(control plane), `columns_catalog` — из снимка за кэшем с ключом-ревизией снимка (`CatalogRevision`); проба источника → флаг
устаревания снимка (reconciliation), не инвалидация ключа; исполнитель → бизнес-БД;
capability-check при старте. (4) Владелец — вручную, как сегодня: реестр, права, ревью FK-кандидатов,
описания полей, активация рёбер после CI-гейта (волна 3).

**Что остаётся ручным:** реестр, права, глоссарий, few-shot, описания полей (уточнения поверх импорта).
