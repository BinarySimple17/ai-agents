# ER Diagram — модель данных

- **Статус:** каноническая схема v1.21 (2026-12-25 — S11030/ADR-006 §4.4: `agent_edge_proposals` — `rejected` ставит администратор через dismiss (`UPDATE status`, без DELETE), `accepted` в MVP не пишется; заявка остаётся `open` после предзаполнения формы; частота очереди = `COUNT(*)` open-строк пары, сортировка `hits DESC, created_at DESC, proposal_id DESC`, `limit` 1..200 default 50; бизнес-таблицы не менялись). v1.20 (2026-12-24 — S11026/ADR-015 v1.1: `auth_owner` получает точечный `DELETE` на `agent_admins` (`ctrl_0004`) для удаления строки при деактивации администратора; остальные гранты без изменений; аудит `agent_admin_audit_log` пишется в транзакции мутации; `ctrl_0003_admin_contour`; бизнес-таблицы не менялись). v1.19 (2026-12-24 — S11025/ADR-015: админ-контур — `agent_admins` (`platform_admin`, не бизнес-роль; seed `u_admin`), append-only `agent_admin_audit_log`, `agent_refresh_jobs` (один `running`-job, частичный уникальный индекс), nullable `granted_by`/`granted_at` у `agent_user_roles` (BL-029), CHECK `status <> 'active' OR join_operator = '='` на `agent_relationships`, расширенные гранты `registry_writer` (без DELETE на реестре/заявках/аудите) и `auth_owner` (USAGE public + SELECT `agent_admins` + INSERT `agent_admin_audit_log`); `ctrl_0003_admin_contour`; бизнес-таблицы не менялись). v1.18 (2026-12-18 — S11014: business-ревизия `biz_0002_comments` — `COMMENT ON TABLE/COLUMN` для 7 таблиц и двух baseline-колонок; `obj_description`/`col_description` входят в `columns[].description`/`tables[].description`, `ddl` и `revision_hash`; `ddl_documents` ставит табличное описание в заголовок; `make refresh-schema` — цепочка снимок → знания → граф; BL-101/102 закрыты). v1.17 (2026-12-18 — S11003: control-миграция `ctrl_0002_schema_snapshot` — таблица текущего снимка business-схемы `agent_schema_snapshot` (`source_key` PK = `ds_id` источника, `schema_name`, `revision_hash` sha256 канонизированного среза `information_schema.columns`, `columns jsonb`, `ddl text`, `taken_at`); одна запись на источник, история/мультиисточники не вводятся; `agent_planner` — только SELECT, запись — сервисный `POSTGRES_DSN` ingest-а; бизнес-таблицы/роли не менялись). v1.16 (2026-12-18 — S11002: две независимые истории Alembic; объекты разбиты по плоскостям: control — `agent_*`, `settings_version`, `query_trace`, `agent_audit`, `agent_knowledge` (pgvector/FTS), схема `auth` (`src/migrations/control`), business — 7 бизнес-таблиц + демо + RLS + `agent_ro` (`src/migrations/business`); схема сущностей не менялась). v1.15 (2026-12-15 — S99042/D-054: метаданные сущностей в `agent_data_sources` — `display_name`, `description`, `aliases text[]` (нормализованные основы, seed демо-таблиц), аддитивная миграция **0016** (после v5-цепи 0011–0015); потребитель — детерминированный `EntityResolver` в `plan_joins`, шум retrieval не исключается, D-026/D-040; новый ADR не нужен — ADR-011 §5). v1.14 (2026-12-04 — S56: S55/feat-032, миграция 0015 — `v_eval_runs` в аналитическом слое (не-PII подмножество `query_trace`: `trace_id`, `status`, `latency_ms`, `ttft_ms`, `cost_rub`, `truncated`), `GRANT SELECT` — только `agent_analytics`; базовая таблица гранта не получает). v1.13 (2026-12-03 — S53/feat-030, BL-047 этап 3: схема `auth` — `AUTH_USERS` (`user_id`, `password_hash`, `is_active`; владелец `auth_owner`, миграция 0014); агентным ролям грантов нет, AST-валидатор пропускает только `public` — пароли вне агента (ADR-005). v1.12 (2026-12-02 — S35: RLS на всех 7 бизнес-таблицах по списку `app.allowed_tables` + `app.user_id` (миграция 0011, политика 0004 заменена; список — проверенные права identity, не таблицы SQL); `agent_planner` на бизнес-таблицах — 0 строк default-deny RLS, `columns_catalog` через `information_schema` жив — ADR-005 §4 v1.6). v1.11 (2026-11-27 — S39/BL-050c: контракт поля `join_operator` ребра — v1: только `'='`; ≠ `'='` отклоняется fail-closed в считывателе семантики рёбер и не подлежит активации — ADR-006 §4.2; CHECK — в ближайшей миграции). (2026-11-21 — S26 feat-021: гибридная память — `agent_knowledge.content_tsv` tsvector GENERATED (to_tsvector('russian') STORED) + GIN, CHECK `doc_kind` + `'noise'` (шумовой корпус-дистрактор), миграция 0010, D-026/BL-007; replace-семантика upsert — BL-009 M3). v1.9 (2026-11-21 — S09 feat-009: runtime-запись заявок — `agent_planner` получил INSERT на `agent_edge_proposals` + USAGE на sequence (миграция 0009, ruling Q1 ARCH-GATE S09, D-030); append-only — UPDATE/DELETE/SELECT не выданы, приватность «чужих вопросов» из 0002 не задета). v1.8 (2026-11-21 — S07 feat-007: ревизия v2 демо-ребра `e_campaigns_orders` — допущение first-touch в `usage_notes`, миграция 008, data-правка реестра без смены DDL). v1.7 (2026-11-20 — S06 fix-волна ревью: `referenced_tables` — права по всем таблицам документа, миграция 006, guard индексатора; кросс-табличные доки скрыты целиком). v1.6 (2026-11-20 — S06 feat-006: +`agent_knowledge` — векторная память знаний, dense-only (D-026 доп. 2), retrieval под ролью `agent_planner` (ruling W1 ARCH-GATE S06, c4-l2 v1.8), запись — только офлайн-индексация под сервисным DSN). v1.5 (2026-11-18 — синхронизация с ревью-03 R1/S8/N3: полный DDL-контракт ребра `agent_relationships` (единственный источник для миграций — ADR-006 §4.1); +`agent_edge_proposals` (заявки владельцу); `graph_version` в трейсе; +`agent_audit` (поля S8, append-only, отдельно от трейсов); pydantic-контракты `JoinPlan`/`QueryPlan`/`ResultCompact` и состав `AgentState` (N3). v1.4 — Neo4j вместо AGE; v1.3 — +`agent_data_sources`; v1.2 — канал `agent_trace`, счётчики `settings_version`)
- **Требования prd.md:** FR-2 (граф связей), FR-6 (RBAC как настройки), FR-7 (семантика связей), FR-11 (трейс + аудит)
- **Связанные:** ADR-003 (PG — истина, граф — снапшот), ADR-004 (декомпозиция), ADR-005 (права как данные), ADR-006 (реестр — единственный SoT, DDL §4.1), ADR-009 (кэш — вне этой схемы, Valkey), ADR-011 (agent_data_sources — каталог источников)

```mermaid
erDiagram
    CUSTOMERS ||--o{ ORDERS : "places"
    CAMPAIGNS ||--o{ ORDERS : "attributes (fk, first-touch)"
    ORDERS ||--o{ ORDER_ITEMS : "contains"
    PRODUCTS ||--o{ ORDER_ITEMS : "sold as"
    EMPLOYEES ||--o{ BONUSES : "receives (left join!)"
    AGENT_USER_ROLES }o..o{ AGENT_PERMISSIONS : "role (text, без FK)"
    AGENT_RELATIONSHIPS ||--o{ AGENT_RELATIONSHIPS : "replaced_by (устаревание вместо удаления)"
    AGENT_ADMINS }o..o{ AGENT_ADMIN_AUDIT_LOG : "actor_user_id (text, без FK)"

    CUSTOMERS {
        int customer_id PK
        string name "при реальных данных — персональные данные (синтетика v1)"
        string country "критерий «новый клиент» — по created_at"
        timestamp created_at
    }
    CAMPAIGNS {
        int campaign_id PK
        string name
        string channel "ads | email | partner"
        date started_at
    }
    ORDERS {
        int order_id PK
        int customer_id FK
        int campaign_id FK "NULL — заказ вне кампаний: любой inner джойн отфильтрует"
        date order_date
        string status "paid | shipped | cancelled"
        numeric total
    }
    ORDER_ITEMS {
        int order_item_id PK
        int order_id FK
        int product_id FK
        int quantity
        numeric unit_price
    }
    PRODUCTS {
        int product_id PK
        string name
        string category
        numeric price
    }
    EMPLOYEES {
        int employee_id PK
        string name "при реальных данных — персональные данные (синтетика v1)"
        string department "sales | logistics | hr"
        numeric salary "PII-колонка: по умолчанию вне прав, кроме hr; метка mask — PII_MASK_COLUMNS (security §3)"
    }
    BONUSES {
        int bonus_id PK
        int employee_id FK
        string period "2026-Q4"
        numeric amount
    }
    AGENT_PERMISSIONS {
        string role "логистика_viewer | hr_viewer | ..."
        string schema_name "default public"
        string table_name
        string columns "'*' | 'employee_id,name,department'"
        string updated_by
        timestamp updated_at "версия прав для инвалидации кэша"
    }
    AGENT_USER_ROLES {
        string user_id "identity из IdP, text без FK"
        string role
        string granted_by "nullable — кто выдал роль (BL-029, ctrl_0003); старые строки NULL"
        timestamp granted_at "nullable — когда выдана (BL-029)"
    }
    AGENT_RELATIONSHIPS {
        string edge_id PK "адресация в плане, валидаторе и аудите (R1)"
        int version "ревизия ребра: правка = +1"
        string status "draft | active | deprecated; агент читает только active (вьюха)"
        string replaced_by "FK → edge_id: устаревание вместо удаления"
        string left_table
        string left_columns "text[] — составные ключи"
        string right_table
        string right_columns "text[]"
        string join_operator "v1: только '=' — прочие отклоняются рубежом (ADR-006 §4.2, BL-050c); CHECK status<>'active' OR join_operator='=' (ctrl_0003); default '='"
        string join_type "inner | left — бизнес-дефолт, модель не решает"
        string cardinality "1:1 | 1:n | n:1 | n:m"
        bool fanout_guard "true — агрегация поверх ребра только с предагрегацией в CTE (ADR-004)"
        jsonb mandatory_predicates "MANDT, языковой ключ, deleted=false, tenant"
        jsonb temporal "«на дату заказа» vs «на сегодня»"
        string meaning "что связь значит бизнесу"
        string intent_tags "text[] — выбор между параллельными рёбрами"
        string usage_notes "ловушки; входят в ответ как допущения"
        numeric weight "ранжирование путей (k путей → топ-5)"
        string domain "доменная нарезка"
        string owner "ответственность"
        timestamp reviewed_at "последнее ревью владельцем"
        jsonb ci_report "протокол CI-гейта активации (ADR-006 §4.2)"
        timestamp created_at
    }
    AGENT_EDGE_PROPOSALS {
        int proposal_id PK
        string left_table
        string right_table
        string question_sample "пример вопроса без активного пути"
        int hits "частота — в админке COUNT(*) open-строк пары; колонка не инкрементится"
        string status "open | accepted | rejected; rejected ставит админ через dismiss, accepted в MVP не пишется"
        timestamp created_at
    }
    SETTINGS_VERSION {
        string name PK "'permissions' | 'user_roles' | 'relationships'"
        bigint version "инкремент триггером на INSERT/UPDATE/DELETE строк настроек; graph_version снапшота графа — производная этой ревизии (ADR-006 §4.3)"
    }
    AGENT_DATA_SOURCES {
        string table_name PK "таблица → источник (ADR-011)"
        string ds_id "'pg' | 'sap'"
        string protocol "sql | spec — форма запроса к источнику"
        string display_name "человекочитаемое имя сущности (S99042)"
        string description "краткое курируемое описание таблицы"
        string[] aliases "нормализованные основы (lowercase, ё→е); seed демо-таблиц"
    }
    AGENT_SCHEMA_SNAPSHOT {
        string source_key PK "ds_id источника ('pg'); одна текущая запись (S11003)"
        string schema_name "public — мир агента"
        string revision_hash "sha256 канонизированного среза information_schema.columns"
        jsonb columns "tables[{table, description, columns:[{name,type,nullable,position,description}]}]"
        text ddl "детерминированный DDL без FK — источник DDL-знаний"
        timestamp taken_at "момент реального изменения среза (повторный ingest не меняет)"
    }
    QUERY_TRACE {
        uuid trace_id PK
        string user_id "проверенная identity"
        string question
        jsonb assumptions "допущения clarify"
        jsonb join_plan "edge_id рёбер плана"
        string graph_version "пин снапшота реестра на прогон (state, кэш, аудит)"
        jsonb query_plan "NULL без декомпозиции"
        text sql "SQL (шаги — массивом в sql_steps)"
        int retry_count
        int latency_ms
        int ttft_ms "TTFT первого LLM-вызова — NFR-1, R-C2"
        numeric cost_rub
        jsonb node_timings "события LLM-вызовов — node/role/model/attempt/ttft_ms/latency_ms/tokens/cost_rub/cache_hit/timeout"
        bool cache_hit
        bool truncated "row_count = 1000 — флаг усечения в ответе"
        bool approximate "кап кардинальности 50 000 — результат приближённый"
        bool incomplete "true — результат неполный (budget_stop): interpret не выдал его за полный"
        string status "ok | clarification | degrade | fail | overflow | short_circuit | rejected | budget_stop | degraded_out"
        timestamp created_at
    }
    AGENT_AUDIT {
        bigint audit_id PK "поля S8 — append-only, отдельно от query_trace"
        string user_id
        string question
        text sql
        string edge_ids "рёбра плана"
        string graph_version "снапшот, по которому считали"
        int row_count
        jsonb refusals "отказы по правам (что именно, без чужой схемы)"
        numeric cost_rub
        jsonb model_levels "уровни моделей по вызовам"
        timestamp created_at "пишет отдельная INSERT-only роль; UPDATE/DELETE не выдаются"
    }
    AGENT_KNOWLEDGE {
        int id PK
        string doc_kind "ddl | relationship | glossary | few_shot — ровно 4 типа (ADR-003 §4)"
        string table_name "якорь-таблица (NULL = общий документ); сам фильтр прав — по referenced_tables"
        string[] referenced_tables "таблицы, упомянутые в документе: права проверяются по ВСЕМ (NFR-4 ACL-leak=0, ревью S06 C1); '{}' = общий документ"
        text content "чанк с префиксом-заголовком («[таблица: orders] …»)"
        vector embedding "vector(1024) — любой эмбеддер с dim=1024 (по умолчанию bge-m3); смена = переиндексация"
        string model_version "каким эмбеддером построен вектор (model-card)"
        string source_ref "UNIQUE — ключ идемпотентного upsert (файл:идентификатор)"
        timestamp created_at
        timestamp updated_at "ON CONFLICT (source_ref) DO UPDATE"
    }
    AUTH_USERS {
        string user_id PK "login = identity; FK на agent_user_roles нет (пользователь — не сущность прав)"
        string password_hash "argon2id; схема auth, владелец auth_owner (0014); агентные роли без грантов"
        boolean is_active "false — вход отклоняется"
    }
    AGENT_ADMINS {
        string user_id PK "платформенный администратор (не бизнес-роль; ADR-015, ctrl_0003)"
        string role "MVP: только platform_admin (CHECK); задел на data_owner"
        string created_by "кто завёл; 'migration' — seed u_admin"
        timestamp created_at
    }
    AGENT_ADMIN_AUDIT_LOG {
        bigint log_id PK "bigserial; append-only (без UPDATE/DELETE в грантах)"
        string actor_user_id "кто совершил действие (verified identity / service)"
        string action "admin.* действие (например user.deactivate)"
        string object_type "тип объекта (user, role, permission, catalog, relationship, refresh_job)"
        string object_id "идентификатор объекта (nullable)"
        jsonb before "состояние до (без секретов/паролей/DSN)"
        jsonb after "состояние после (без секретов/паролей/DSN)"
        timestamp created_at "индекс (created_at DESC)"
    }
    AGENT_REFRESH_JOBS {
        bigint job_id PK "bigserial"
        string status "running | done | failed; частичный уникальный индекс — не более одного running"
        jsonb steps "шаги полного refresh_schema: ingest → index-knowledge → sync-graph"
        string error "сокращённый безопасный текст ошибки"
        string started_by "кто запустил (platform_admin / auto)"
        timestamp started_at
        timestamp finished_at "NULL пока running; рестарт процесса → failed (interrupted)"
        boolean rerun_requested "true — мутация пришла во время running-job; после завершения ставится следующий прогон (без lost update)"
    }
```

### Представления аналитического слоя (миграции 0013/0015, S49/S55)

Над `query_trace` — SQL-представления (observability §2.3, eval-слой ДЗ-06):

- **`v_metrics_daily`** — по дням: `runs`, `ok_runs`, `success_rate`, `p95_latency_ms`,
  `total_cost_rub`, `avg_cost_rub`.
- **`v_metrics_per_node`** — из `node_timings` по узлам: `calls`, `p95_latency_ms`,
  `p95_ttft_ms`, `tokens_in/out`, `cost_rub`, `timeouts`.
- **`v_eval_runs`** (S55/feat-032) — не-PII подмножество для eval-отчёта:
  `trace_id`, `status`, `latency_ms`, `ttft_ms`, `cost_rub`, `truncated`
  (вопрос/SQL/допущения в представление не входят).

Читает только отдельная read-only роль **`agent_analytics`**: `GRANT SELECT` на views
(базовая `query_trace` не читается — views исполняются с правами владельца).
Роль записи `agent_trace` — INSERT-only на `query_trace` и `agent_audit` (у обеих
таблиц — append-only триггер).

## Контракты состояния и pydantic-модели (N3)

Структурированные выходы LLM — pydantic-модели (ADR-007/008, temperature 0); всё
остальное в state — данные, которыми управляет только код:

- **`JoinPlan`**: `edges[]` (каждое — `rel_id`, `from_table`/`to_table`, `from_columns`/`to_columns`,
  `join_operator`, `join_type`, `fanout_guard`/`fanout_one_side`), `tables[]` (≤ 4),
  `graph_version`, `assumptions[]`, `mandatory_predicates` (rel_id → предикаты). Валидируется кодом при парсинге: таблицы ∈ scope, рёбра ∈ активным `rel_id`, ≤ 4 таблиц, связность.
- **`QueryPlan`** (S11007): `join_plan` (`JoinPlan`), `required_tables[]`; производные
  `tables`/`single_table`/`graph_version`/`assumptions`; сверка SQL-плана с кандидатом
  `find_join_paths` по множеству таблиц и `graph_version`.
- **`SolveState` / `SolveArtifact` / `SolveExecution` / `SolveFinal`** (ADR-014 §4.2):
  `history` (`ToolObservation` ≤12), `pending_action`, `counters` (`SolveCounters`:
  `steps`, `llm_calls`, `tool_calls`, `m1_failures`, `sql_failures`, `elapsed_s`),
  `artifact` (`validated_sql`, `query_plan`, `execution` с `sql`/`row_count`/`truncated`/`compact`),
  `final` (`summary`, `sql`, `row_count`, `truncated`, `incomplete`), `status`, `plan_candidates`.
- **`ResultCompact`**: `row_count`, `aggregates`, `truncated`, `approximate` (без `sample` в
  `SolveExecution.compact` — сырые строки в state не хранятся; строки — только eval-only захват).
- **`AgentState`** (состав, N3): `question`, `user_id`, `assumptions`, `clarify_question` /
  `clarify_rounds`, `permissions` (allowed_tables/columns), `graph_version`,
  `join_plan`/`sql`/`validation`/`rows`/`row_count`/`compact` (совместимые поля),
  `solve` (`SolveState` — основной контур), `final_answer`, `error`, `outcome`,
  `route_flags`, `trace_id`, `budget_used`, `deadline_at` (90 s), `truncated` /
  `approximate` / `incomplete`. Аудит (S8) и трейс пишутся **вне** state — агент
  не может их дописать или скрыть.

## Чтение схемы

- **Бизнес-схема (7 таблиц):** классическая витрина заказов + HR-домен
  (`employees`, `bonuses`) — HR добавлен сознательно, чтобы сцены RBAC (допуск /
  deny / деградация) и семантики (`LEFT JOIN ... IS NULL` для «не был премирован»)
  были не синтетикой. Полезная ловушка в данных: `orders.campaign_id` NULLABLE —
  заказы вне кампаний молча теряются в INNER JOIN, что делает `join_type` ребра
  содержательным решением, а не деталью синтаксиса (ADR-006). Ревизия v2 ребра
  `e_campaigns_orders` (миграция 008, S07): `usage_notes` дополняется допущением
  атрибуции — «пришли из рекламы» = first-touch, any-touch завышает цифру
  (ADR-006 §4.7); `path_semantics` (S07) выводит его в ответы как допущение.
- **Комментарии бизнес-таблиц (S11014, BL-101):** `biz_0002_comments` задаёт
  `COMMENT ON TABLE` (`customers` — «Клиенты витрины заказов»; `campaigns` —
  «Рекламные кампании: каналы ads, email, partner»; `products` — «Каталог товаров»;
  `orders` — «Заказы клиентов (шапка заказа)»; `order_items` — «Позиции заказов:
  количество и цена на момент продажи»; `employees` — «Сотрудники (HR-домен)»;
  `bonuses` — «Премии сотрудников: период и сумма») и `COMMENT ON COLUMN`
  (`orders.campaign_id` — «NULL — заказ вне кампаний»; `employees.salary` —
  «PII-колонка: вне прав обычных ролей, кроме hr_viewer»). Тексты без имён чужих
  таблиц и dev-ссылок — проходят ACL-guard DDL-доков; downgrade снимает `IS NULL`.
- **RLS на бизнес-схеме (рубеж 5, 0011/S35):** все 7 бизнес-таблиц `ENABLE ROW
  LEVEL SECURITY` (без `FORCE` — владелец/миграции не режутся), ровно одна политика
  на таблицу `FOR SELECT TO agent_ro`: `current_setting('app.user_id', true) IS NOT
  NULL AND '<таблица>' = ANY(string_to_array(current_setting('app.allowed_tables',
  true), ','))`. `app.allowed_tables` — проверенные права identity (`state.permissions`
  → `ctx.scope`), не таблицы SQL: при обходе валидатора чужая таблица возвращает
  0 строк (аудит E2). Политика 0004 (`agent_ro_requires_user_id`) снята и заменена —
  PERMISSIVE-политики складываются через ИЛИ, вторая рядом расширила бы доступ.
  S11002 (split): бизнес-таблицы + RLS + `agent_ro` живут в business-БД; грантов
  на них у control-ролей нет (default-deny по разделению кластеров). GUC выставляются utility-`SET LOCAL` до запроса;
  `set_config` отозван у PUBLIC/`agent_ro` (0012, C1 ревью S35) — сырой SQL не
  перепишет GUC рубежа.
- **Таблицы настроек — данные, не конфиг** (ADR-005/006): `agent_permissions`,
  `agent_user_roles`, `agent_relationships` редактируются владельцами (реестр —
  только через ревью, роль `registry_writer`); агент только читает. Роль —
  text-значение, не FK-сущность: добавление роли не требует миграции. Версия каждой
  группы настроек — триггерный счётчик `settings_version` (ADR-005 §4): инкремент на
  INSERT/UPDATE/DELETE — покрывает revoke роли и устаревание ребра; **`graph_version`
  снапшота графа — производная ревизии реестра** (не дубль `settings_version`):
  триггер будит синк, снапшот получает новую ревизию, она пинится на прогон (state,
  ключ кэша, аудит); reconciliation-тест в CI — ADR-006 §4.3.
- **`agent_relationships` — контракт ребра R1 (DDL — ADR-006 §4.1, единственный
  источник для миграций):** реестр — **единственный SoT**; FK — генератор кандидатов
  в очередь владельцу, не ребро. Жизненный цикл `draft → CI → active` (CI по факту:
  колонки/типы/уникальность/сироты/измеренный fan-out против `cardinality`); агент
  читает только `active`-вьюху; `deprecated` + `replaced_by` вместо DELETE;
  `mandatory_predicates` (`MANDT`, `lang`, `deleted=false`, tenant) — обязательные
  предикаты скелета; `weight` + `intent_tags` — ранжирование k путей; запись —
  только владелец через ревью, изменения — в аудит.
- **`agent_edge_proposals`:** «нет активного пути» — не только отказ: заявка
  владельцу (пара сущностей, пример вопроса, частота `hits`); подтвердит — следующий
  такой вопрос уже отвечается (ADR-006 §4.4). Runtime-запись (S09, миграция 0009):
  `agent_planner` — INSERT-only (UPDATE/DELETE/SELECT не выданы — append-only через
  гранты, приватность «question_sample — чужие вопросы» из 0002 не задета); `hits`
  агент не инкрементит — частота = COUNT(*) строк для владельца (ruling Q1, D-030).
  Админ-контур (S11030): dismiss = `UPDATE status='rejected'` под `registry_writer`
  (без DELETE/INSERT; `accepted` в MVP не пишется, заявка остаётся `open` после
  предзаполнения формы); выдача — только open-строки, `hits = COUNT(*)` open-строк
  пары, сортировка `hits DESC, created_at DESC, proposal_id DESC`, `limit` 1..200.
- **`agent_data_sources` (v1.3; v1.12 — метаданные сущностей, S99042):** каталог источников
  (ADR-011) — таблица → `ds_id` + `protocol` (`sql` — PG-путь: текст + sqlglot; `spec` —
  QuerySpec для внешних ручек), плюс `display_name text`, `description text`,
  `aliases text[] NOT NULL DEFAULT '{}'` (нормализованные основы: lowercase, `ё→е`;
  seed демо-таблиц миграцией 0016, основы не дублируются между таблицами). Источник
  вычисляет код, LLM о нём не знает; `aliases` — подсказка `EntityResolver` для
  явных сущностей вопроса (ACL поверх прав, кап 3 таблицы, неоднозначность → без
  инъекции). В v1 — 7 строк `pg/sql` (по строке на бизнес-таблицу); таблицу создаёт
  первая миграция (feat-002), SAP добавляется после ДЗ-06 без правки схемы.
- **`agent_schema_snapshot` (S11003, control-миграция `ctrl_0002_schema_snapshot`):**
  один текущий снимок business-схемы в control-БД (ADR-014 §4.6.1(4)). `make ingest-schema`
  под `AGENT_RO_DSN` читает `information_schema.columns` по `public` (описания —
  `col_description` и `obj_description` из `COMMENT ON`), считает sha256 канонизированного
  среза `(table, position, column, type, nullable, description, table_description)`
  (без `taken_at`/FK/PK), пишет `columns jsonb` (`tables[{table, description, columns}]`)
  и детерминированный `ddl` (без `REFERENCES`, табличное описание — строка `-- <описание>`
  перед `CREATE TABLE`) upsert-ом по `source_key` (`WHERE revision_hash IS DISTINCT FROM`
  — идемпотентно). Runtime читает снимок под `agent_planner` (только SELECT):
  `columns_catalog` и DDL-знания (`ddl_documents`, заголовок `[таблица: T] <описание>`)
  используют его вместо `information_schema`/файла migration; перед прогоном
  `SchemaFreshnessRunner` сравнивает живой fingerprint business-схемы с `revision_hash`
  и при расхождении/отсутствии/недоступности отказывает fail-closed (`make refresh-schema`).
  Комментарии из `COMMENT ON` (`biz_0002_comments`, S11014) переносятся в `columns`/`ddl`
  и входят в хэш (R8 S11003, R3–R5 S11014); inline-комментарии `--` из миграционного файла
  в БД не хранятся (BL-101 закрыт); штатная цепочка снимок → знания → граф —
  `make refresh-schema`; freshness сверяет только снимок (остаточный риск); история
  снимков/reconciliation/мультиисточники вне минимального контура.
- **`columns` семантика:** `'*'` — все колонки; список — только перечисленные
  (`employees.salary` по умолчанию недоступен никому, кроме `hr_viewer`).
- **`status` — полная коллекция терминалов FSM** (state-agent.md): `rejected`
  (identity fail-closed), `budget_stop` (кап 2 ₽) и `degraded_out` (T2-исход) —
  аудит-значимые исходы наравне с остальными; `incomplete = true` сопровождает
  частичный результат `budget_stop`, `truncated`/`approximate` — усечение и
  приближение, которые не выдаются за полное (eval-сет отсеивает такие из эталонов).
- **`query_trace` — observational-таблица** (FR-11): append-only трейс каждого
  прогона — основа eval-сета («вопрос → эталонный SQL / путь / ребро»), калибровки
  T1/T2 и будущего динамического роутера (revisit ADR-007). `graph_version` — с каким
  снапшотом реестра считали (иначе кэш/воспроизводимость не разобрать). `user_id` —
  text из identity, без FK: пользователь — не сущность нашей БД (аутентификация вне
  агента). `node_timings` — по-узловые события LLM-вызовов: экономика по узлам для
  пересчёта §4.3 ADR-007, индикаторы R-C2/R-C4. Append-only обеспечен физически:
  пишет отдельная роль `agent_trace` — единственный грант INSERT (security §2.2).
- **`agent_audit` — поля S8, append-only, отдельно от трейсов:** пользователь,
  вопрос, SQL, `edge_id` рёбер, `graph_version`, число строк, отказы по правам,
  стоимость, уровни моделей. Пишется вне state агента (не допишет и не скроет);
  PII в логах и трейсах редактируется (security §5).
- **`agent_knowledge` (v1.10, S26) — векторная память знаний** (feat-006/feat-021, ADR-003 §4):
  4 кураторских типа документов (DDL, связи с семантикой, глоссарий, few-shot) +
  шумовой корпус-дистрактор `doc_kind='noise'` (S26, D-026: ранжируется вместе с
  реальными, в промпт не попадает; `table_name NULL`, `referenced_tables` — по
  упоминаниям, ruling N2 ARCH-GATE S26 — guard прав универсален); автонаполнение
  кураторских знаний запрещено. Поиск — гибрид dense+FTS (D-026, S26/BL-007):
  dense — HNSW по cosine; нога идентификаторов — `content_tsv tsvector GENERATED ALWAYS AS
  (to_tsvector('russian', content)) STORED` + GIN (миграция 0010; конфиг литералом —
  immutable; нормализация U+0301/ё→е — хелпером ДО записи; запрос с латинским
  токеном — identifier-gated OR, русский — plainto-AND); слияние — взвешенный RRF
  α_dense=0.5 (D-026 доп. 6) в адаптере, кап глубины ноги, rescue-квоты нет;
  kind-фильтр ролей (`doc_kinds`) применяется в ОБЕИХ ногах ДО RRF; фильтр
  `model_version` (смена эмбеддера —
  BL-009 M3). Карточки рёбер несут `intent_tags` и колонки джойна (V6).
  **Фильтр прав — джойн в SQL ОБЕИХ ног по ВСЕМ таблицам документа ДО
  слияния** (`referenced_tables`, миграции 006+007 — инвариант ревью S06 Critical-1:
  кросс-табличный few-shot «orders+campaigns» скрыт от пользователя без прав на
  campaigns; ADR-005 «граница знаний = граница прав», NFR-4 ACL-leak = 0);
  `'{}'` — общий документ. Каналы (ruling W1 ARCH-GATE S06): чтение — роль
  `agent_planner` (гранты control-baseline S11002: SELECT на `agent_knowledge`
  и control-таблицы), запись — только офлайн-индексация под
  сервисным DSN (`make index-knowledge` — флаг knowledge_writer контейнера,
  ревью S06 I2), replace-семантика полной коллекции (upsert + транзакционное
  удаление устаревших `source_ref` её неймспейсов — BL-009 M3, ruling N1 S26);
  индексатор читает список бизнес-таблиц из каталога `agent_data_sources` (SoT —
  ADR-011, BL-009 M1) и guard-ом запрещает контент с необъявленными таблицами.
- **Админ-контур (S11025/ADR-015, control-миграция `ctrl_0003_admin_contour`):**
  `agent_admins` — платформенные администраторы (не бизнес-роль; `role` в MVP —
  только `platform_admin`, seed `u_admin` с `created_by='migration'`, бизнес-роли
  ему не назначаются; проверка членства — на каждый админ-запрос по verified
  JWT, fail-closed); `agent_admin_audit_log` — append-only журнал административных
  действий (кто/что/объект/было/стало/когда; `before`/`after` без секретов, паролей,
  хэшей и DSN; UPDATE/DELETE не выданы ни одной роли; индекс `(created_at DESC)`);
  `agent_refresh_jobs` — фоновые задачи полного refresh (`ingest → index-knowledge
  → sync-graph`), шаги в `steps`, один `running`-job (частичный уникальный индекс),
  рестарт процесса → `failed`; `agent_user_roles` — nullable `granted_by`/
  `granted_at` (BL-029, след выдачи; существующие строки NULL); CHECK
  `status <> 'active' OR join_operator = '='` на `agent_relationships` (контракт v1).
  **Гранты (расширение существующих ролей, без новой роли):** `registry_writer` —
  `SELECT, INSERT, UPDATE, DELETE` на `agent_permissions`/`agent_user_roles`/
  `agent_data_sources`; `SELECT, INSERT, UPDATE` на `agent_relationships` (**без
  DELETE**); `SELECT, UPDATE` на `agent_edge_proposals` (**без DELETE/INSERT** —
  INSERT baseline-гранта `ctrl_0001` отзывается в `ctrl_0003`, заявки создаёт
  планировщик); `SELECT` на `agent_admins`, `settings_version`; `SELECT, INSERT,
  UPDATE` на `agent_refresh_jobs` (+ sequence); `SELECT, INSERT` на
  `agent_admin_audit_log` (+ sequence), без UPDATE/DELETE и с триггером
  `agent_admin_audit_log_append_only` (`BEFORE UPDATE OR DELETE` → исключение);
  `auth_owner` — ровно `USAGE ON SCHEMA public` + `SELECT` на `agent_admins` +
  `DELETE` на `agent_admins` (точечный грант `ctrl_0004`, S11026 — удаление при
  деактивации администратора) + `INSERT` на `agent_admin_audit_log` (+ sequence),
  на остальные control-таблицы грантов нет; `USAGE` на схему `auth` у
  `registry_writer` и прочих агентных ролей по-прежнему нет. Снимок схемы
  читается существующим `agent_planner`.
- **Чего в схеме нет сознательно:** таблицы пользователей/сессий (история диалога —
  не-цель v1), таблицы кэша (Valkey — не истина, ADR-003), per-user GRANT-ов в
  PostgreSQL (права живут здесь, в настройках — ADR-005).

---

## Трассировка

Ревизии: v1.21 (S11030/ADR-006 §4.4: `agent_edge_proposals` — `rejected` ставит админ через dismiss, `accepted` в MVP не пишется; частота очереди = `COUNT(*)` open-строк пары) · v1.20 (S11026/ADR-015 v1.1: `auth_owner` + `DELETE agent_admins` (`ctrl_0004`), аудит в транзакции мутации) · v1.19 (S11025/ADR-015: админ-контур — agent_admins, agent_admin_audit_log, agent_refresh_jobs, granted_by/at, CHECK join_operator, гранты registry_writer/auth_owner, ctrl_0003) · v1.17 (S11003: agent_schema_snapshot — текущий снимок схемы, ctrl_0002) · v1.16 (S11002: две истории Alembic, объекты по плоскостям control/business) · v1.15 (S99042: agent_data_sources — display_name/description/aliases, миграция 0016, EntityResolver D-054; ADR-011 §5) · v1.14 (S55: v_eval_runs, миграция 0015) · v1.13 (S53: auth/AUTH_USERS, миграция 0014) · v1.12 (S35: RLS по списку прав) · v1.11 (S39/BL-050c: join_operator — контракт v1, только '=') · v1.10 (S26: гибридная память — content_tsv+GIN, CHECK doc_kind + 'noise', миграция 0010, D-026/BL-007; replace-семантика upsert — BL-009 M3) · v1.9 (S09: agent_planner — INSERT-only на agent_edge_proposals, миграция 0009, ruling Q1/D-030) · v1.8 (S07: ревизия v2 демо-ребра e_campaigns_orders — first-touch в usage_notes, миграция 008) · v1.7 (S06 fix-волна: referenced_tables — инвариант прав по всем таблицам, миграции 006+007 — content-based backfill 0007 закрывает окно апгрейда) · v1.6 (S06: agent_knowledge — векторная память, dense-only, ruling W1) · v1.5 (контракт ребра R1, agent_edge_proposals, graph_version, аудит S8, pydantic N3) · Связанные ADR: ADR-003, ADR-004, ADR-005, ADR-006, ADR-007, ADR-009, ADR-011, ADR-015 · Канон: hw-01/README.md §3.3, §3.5