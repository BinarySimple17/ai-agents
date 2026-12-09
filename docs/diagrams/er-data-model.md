# ER Diagram — модель данных

- **Статус:** каноническая схема v1.25 (2026-12-09 — S90/BL-105/101: evidence очереди FK-кандидатов `agent_fk_candidate_evidence` (`ctrl_0011`: append-only, FK `ON DELETE NO ACTION`, `UNIQUE (candidate_id, snapshot_revision, fingerprint)`) и политика подавления source-комментариев `agent_source_suppressions` (`ctrl_0012`: адрес таблица/колонка + `content_sha256`-пин + `reason/decided_by/decided_at`, два partial unique index); ADR-013 §4a.14). v1.23 (2026-12-09 — S89/BL-100/098: точность DDL-снимка — `agent_source_columns` +`type_modifier`/`is_identity`/`identity_generation`, `agent_source_constraints` +`definition` (только `contype='c'`); все колонки nullable, строки v1 читаются как раньше; ревизия снимка `v1:` → `v2:`; `data_type` не меняется — вход CI-семейств; `ctrl_0009_snapshot_ddl_fidelity` + уточнение `ctrl_0010_source_identity_pair` (пара identity строго: `TRUE`+форма или `FALSE`/`NULL`+NULL); ADR-013 §4a.13). v1.22 (2026-12-08 — S84/BL-067 3.2–3.3: реестр защищён на уровне БД — CHECK оператора, BEFORE INSERT/UPDATE триггер активации (passing-отчёт v1 по текущему снимку; запрет подмены `ci_report` не владельцем и правки проверяемых колонок active-ребра без понижения в `draft`), SECURITY DEFINER `agent_activate_edge(edge_id)`; DDL колонок не менялся, версия при активации не растёт; ADR-013 §4a.10). v1.21 (2026-12-08 — S83/BL-067 3.1: формат `ci_report` — контракт v1 (`version`, `edge_version`, `verdict`, `checks[]` фикс. порядка, `snapshot_revision`, `cost`, `errors[]`, `probed_at`, `fingerprint`); заполняет gate runner, статус ребра не меняет; миграция `biz_0003` — роль проб `agent_ci_probe`, DDL реестра не менялся; ADR-013 §4a.9). v1.20 (2026-12-07 — S82/BL-067 2.7–2.8: формат `reconciliation` — версионированный JSONB (`version`, `verdict`, `compared_with`, `classes`, `counts`), блокирующие классы → служебная строка `incomplete` без таблиц/колонок и без сдвига указателя; DDL не менялся, рулинги R1–R8 — ADR-013 §4a.8). v1.19 (2026-12-07 — S80/BL-067 2.5: DDL-доки индексатора — из текущего снимка `agent_source_*` вместо файла миграции, FK не рендерятся, guard на снимке; сид кураторских описаний `ctrl_0006_desc_seed` восстанавливает inline-знания 0001, потерянные в снимке; схема не менялась, рулинги R1–R5 — ADR-013 §4a.6). v1.18 (2026-12-07 — S79/BL-067 2.3–2.4: ingest-снимок и очередь FK-кандидатов — `revision = "v1:"+sha256(канонический JSON снимка + дрейф)`, идемпотентность no-op/ре-активация/новая строка (`ctrl_0005_fk_candidates`); `agent_fk_candidates` — отдельная очередь владельцу (идентичность по содержимому без `constraint_name`, `text[]` в порядке ключа, INSERT-only ingest, `status` меняет владелец); `agent_edge_proposals` не меняется; рулинги R1–R5 — ADR-013 §4a.5). v1.17 (2026-12-07 — S77/BL-067 2.1: снимок каталога источника в control plane — `agent_source_snapshots` (`is_current` вместо отдельной таблицы указателя, retention-all, `reconciliation jsonb` — резерв 2.7), `agent_source_tables`/`agent_source_columns`/`agent_source_constraints` (composite FK ON DELETE CASCADE; `text[]` сохраняют порядок ключа), кураторские описания `agent_source_descriptions` (без `snapshot_id`, два partial unique); ревизия `ctrl_0003_source_snapshot` (+ уточнение `ctrl_0004_source_fk_check`); гранты: `agent_planner` — SELECT на снимок/таблицы/колонки/описания, `constraints` не грантована; связь с `agent_data_sources` — логическая (не FK: у реестра нет ключа ds_id+schema_name); рулинги R1–R5 — ADR-013 §4a.3). v1.16 (2026-12-06 — S74/BL-067 1.2: `agent_data_sources` + `conn_ref` (имя env-переменной канала исполнения, не DSN/пароль; CHECK `^[A-Z][A-Z0-9_]*$`) и `schema_name` (схема мира скаляром, как `agent_permissions.schema_name`; CHECK `^[a-z_][a-z0-9_]*$`); ревизия `ctrl_0002_registry_connections`, до волны 2 реестр — декларация, runtime-истина — `Settings.world_schema`). v1.15 (2026-12-06 — S73/BL-067 1.3: две истории Alembic — control baseline (`src/migrations/control/`, `alembic_version_control`) и business history (`src/migrations/business/`, `alembic_version_business`); объекты разложены по плоскостям, legacy 0001–0015 заморожена и конвертируется `stamp` без DDL; single = co-located, split — S75). v1.14 (2026-12-04 — S56: S55/feat-032, миграция 0015 — `v_eval_runs` в аналитическом слое (не-PII подмножество `query_trace`: `trace_id`, `status`, `latency_ms`, `ttft_ms`, `cost_rub`, `truncated`), `GRANT SELECT` — только `agent_analytics`; базовая таблица гранта не получает). v1.13 (2026-12-03 — S53/feat-030, BL-047 этап 3: схема `auth` — `AUTH_USERS` (`user_id`, `password_hash`, `is_active`; владелец `auth_owner`, миграция 0014); агентным ролям грантов нет, AST-валидатор пропускает только `public` — пароли вне агента (ADR-005). v1.12 (2026-12-02 — S35: RLS на всех 7 бизнес-таблицах по списку `app.allowed_tables` + `app.user_id` (миграция 0011, политика 0004 заменена; список — проверенные права identity, не таблицы SQL); `agent_planner` на бизнес-таблицах — 0 строк default-deny RLS, `columns_catalog` через `information_schema` жив — ADR-005 §4 v1.6). v1.11 (2026-11-27 — S39/BL-050c: контракт поля `join_operator` ребра — v1: только `'='`; ≠ `'='` отклоняется fail-closed в считывателе семантики рёбер и не подлежит активации — ADR-006 §4.2; CHECK — в ближайшей миграции). (2026-11-21 — S26 feat-021: гибридная память — `agent_knowledge.content_tsv` tsvector GENERATED (to_tsvector('russian') STORED) + GIN, CHECK `doc_kind` + `'noise'` (шумовой корпус-дистрактор), миграция 0010, D-026/BL-007; replace-семантика upsert — BL-009 M3). v1.9 (2026-11-21 — S09 feat-009: runtime-запись заявок — `agent_planner` получил INSERT на `agent_edge_proposals` + USAGE на sequence (миграция 0009, ruling Q1 ARCH-GATE S09, D-030); append-only — UPDATE/DELETE/SELECT не выданы, приватность «чужих вопросов» из 0002 не задета). v1.8 (2026-11-21 — S07 feat-007: ревизия v2 демо-ребра `e_campaigns_orders` — допущение first-touch в `usage_notes`, миграция 008, data-правка реестра без смены DDL). v1.7 (2026-11-20 — S06 fix-волна ревью: `referenced_tables` — права по всем таблицам документа, миграция 006, guard индексатора; кросс-табличные доки скрыты целиком). v1.6 (2026-11-20 — S06 feat-006: +`agent_knowledge` — векторная память знаний, dense-only (D-026 доп. 2), retrieval под ролью `agent_planner` (ruling W1 ARCH-GATE S06, c4-l2 v1.8), запись — только офлайн-индексация под сервисным DSN). v1.5 (2026-11-18 — синхронизация с ревью-03 R1/S8/N3: полный DDL-контракт ребра `agent_relationships` (единственный источник для миграций — ADR-006 §4.1); +`agent_edge_proposals` (заявки владельцу); `graph_version` в трейсе; +`agent_audit` (поля S8, append-only, отдельно от трейсов); pydantic-контракты `JoinPlan`/`QueryPlan`/`ResultCompact` и состав `AgentState` (N3). v1.4 — Neo4j вместо AGE; v1.3 — +`agent_data_sources`; v1.2 — канал `agent_trace`, счётчики `settings_version`)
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
    AGENT_DATA_SOURCES }o..o{ AGENT_SOURCE_SNAPSHOTS : "логический скоуп ds_id+schema_name (без FK)"
    AGENT_DATA_SOURCES }o..o{ AGENT_SOURCE_DESCRIPTIONS : "кураторский слой (логически)"
    AGENT_SOURCE_SNAPSHOTS ||--o{ AGENT_SOURCE_TABLES : "снимок таблиц"
    AGENT_SOURCE_TABLES ||--o{ AGENT_SOURCE_COLUMNS : "колонки"
    AGENT_SOURCE_TABLES ||--o{ AGENT_SOURCE_CONSTRAINTS : "ключи/fk"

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
        string join_operator "v1: только '=' — прочие отклоняются рубежом (ADR-006 §4.2, BL-050c); default '='"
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
        jsonb ci_report "протокол CI-гейта v1 (S83): version/edge_version/verdict/checks[]/snapshot_revision/cost/errors[]; статус не меняет (ADR-013 §4a.9)"
        timestamp created_at
    }
    AGENT_EDGE_PROPOSALS {
        int proposal_id PK
        string left_table
        string right_table
        string question_sample "пример вопроса без активного пути"
        int hits "частота — ранжирует очередь владельцу"
        string status "open | accepted | rejected"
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
        string conn_ref "v1.16: имя env-переменной канала исполнения (не DSN/пароль)"
        string schema_name "v1.16: схема мира (скаляр; runtime-истина до волны 2 — Settings.world_schema)"
    }
    AGENT_SOURCE_SNAPSHOTS {
        bigint snapshot_id PK
        string ds_id "источник; логическая связь с agent_data_sources (без FK)"
        string schema_name "схема мира (CHECK ^[a-z_][a-z0-9_]*$)"
        string revision "fingerprint CatalogRevision; UNIQUE (ds_id,schema_name,revision) WHERE status='complete'"
        timestamp taken_at
        string status "complete | incomplete | error"
        jsonb reconciliation "S82: version/verdict/compared_with/classes/counts"
        bool is_current "текущий снимок: partial unique (ds_id,schema_name) WHERE is_current; только complete"
    }
    AGENT_SOURCE_TABLES {
        bigint snapshot_id PK "FK → snapshots ON DELETE CASCADE"
        string table_name PK
        text comment "COMMENT ON источника (метаданные, не бизнес-данные)"
    }
    AGENT_SOURCE_COLUMNS {
        bigint snapshot_id PK "FK (snapshot_id, table_name) → tables ON DELETE CASCADE"
        string table_name PK
        string column_name PK
        int ordinal_position "порядок колонки в таблице"
        string data_type
        bool is_nullable
        text column_default
        text comment
    }
    AGENT_SOURCE_CONSTRAINTS {
        bigint snapshot_id PK "FK (snapshot_id, table_name) → tables ON DELETE CASCADE"
        string table_name PK
        string constraint_name PK
        char constraint_type "p | u | f | c"
        string[] columns "порядок колонок ключа сохраняется"
        string referenced_table "NULL кроме f"
        string[] referenced_columns "NULL кроме f"
        char on_delete "a | r | c | n | d (pg_catalog)"
        char on_update "a | r | c | n | d (pg_catalog)"
    }
    AGENT_SOURCE_DESCRIPTIONS {
        string ds_id "кураторский слой: без snapshot_id, переживает ingest"
        string schema_name
        string table_name
        string column_name "NULL — описание таблицы"
        text description "два partial unique: для таблицы и для колонки"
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
        vector embedding "vector(1024) — bge-m3; смена эмбеддера = переиндексация"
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

- **`JoinPlan`**: `edges[]` (каждое — `edge_id`, стороны с колонками, `join_type`,
  `mandatory_predicates`), `tables[]`, `intent`, `candidates_ranked` (топ-5 с
  весами). Валидируется кодом при парсинге: таблицы ∈ scope, джойны ∈ активным
  `edge_id`, ≤ 4 таблиц, связность.
- **`QueryPlan`**: `steps[]` (каждый — `purpose`, таблицы, `key_column` (whitelist),
  шаблон SQL), инварианты ≤ 4 шагов / ≤ 3 таблиц / ацикличность / топологический
  порядок.
- **`ResultCompact`**: `row_count`, `sample` (≤ 20 строк), `aggregates` (по числовым
  колонкам), `truncated`, `approximate`.
- **`AgentState`** (состав, N3): `question`, `identity`/`scope`
  (allowed_tables/columns), **`graph_version`** (пин на прогон), `assumptions` /
  `clarification`, `join_plan`, `skeleton` + `skeleton_hash` (JOIN-скелет от кода),
  `query_plan`, `step_results`, `current_step`, `rows`/`row_count`, `compact`
  (ResultCompact), `diagnosis`, `retry_count` (по узлам), `route_flags`,
  `cost_accum` / дедлайны (`deadline 90 s`, `statement_timeout 30 s`,
  `max_sql_executions 4`), `flags` (`truncated`, `approximate`, `incomplete`),
  `final_answer`. Аудит (S8) и трейс пишутся **вне** state — агент не может их
  дописать или скрыть.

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
- **RLS на бизнес-схеме (рубеж 5, 0011/S35):** все 7 бизнес-таблиц `ENABLE ROW
  LEVEL SECURITY` (без `FORCE` — владелец/миграции не режутся), ровно одна политика
  на таблицу `FOR SELECT TO agent_ro`: `current_setting('app.user_id', true) IS NOT
  NULL AND '<таблица>' = ANY(string_to_array(current_setting('app.allowed_tables',
  true), ','))`. `app.allowed_tables` — проверенные права identity (`state.permissions`
  → `ctx.scope`), не таблицы SQL: при обходе валидатора чужая таблица возвращает
  0 строк (аудит E2). Политика 0004 (`agent_ro_requires_user_id`) снята и заменена —
  PERMISSIVE-политики складываются через ИЛИ, вторая рядом расширила бы доступ.
  `agent_planner` (SELECT-грант 0002) на бизнес-таблицах получает 0 строк —
  default-deny RLS, не поломка: реестр/права/`information_schema` (columns_catalog)
  RLS не фильтруются. GUC выставляются utility-`SET LOCAL` до запроса;
  `set_config` отозван у PUBLIC/`agent_ro` (0012, C1 ревью S35) — сырой SQL не
  перепишет GUC рубежа.
- **Плоскости и две истории Alembic (S73/BL-067 1.3):** схема ведётся двумя
  независимыми историями — control (`agent_*`, `settings_version`, `query_trace`/
  `agent_audit`, `agent_knowledge`, схема `auth`) и business (7 бизнес-таблиц,
  бизнес-гранты и RLS); version-таблицы `alembic_version_control`/
  `alembic_version_business`, legacy `alembic_version` (0001–0015) сохраняется как
  свидетельство применённой цепочки; runtime-приложение его не читает — только
  одноразовый конвертер `apps/db_migrate.py` (R3). До cutover
  `single` — обе истории на одном PG (co-located); `split` (S75) — те же истории
  на двух инстансах, различия только в карте DSN.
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
  только владелец через ревью, изменения — в аудит. С S84/BL-067 3.2–3.3 реестр
  защищён на уровне БД: CHECK `status <> 'active' OR join_operator = '='`,
  BEFORE INSERT/UPDATE триггер (переход в `active` — только по passing-отчёту v1 по
  текущему снимку; подмена `ci_report` не владельцем и правка проверяемых колонок
  active-ребра без понижения в `draft` отклоняются), SECURITY DEFINER
  `agent_activate_edge(edge_id)` (харденинг `ctrl_0008`: `search_path` — только
  `pg_catalog`, отношения квалифицированы); версия при активации не инкрементируется
  (ADR-013 §4a.10).
- **`agent_edge_proposals`:** «нет активного пути» — не только отказ: заявка
  владельцу (пара сущностей, пример вопроса, частота `hits`); подтвердит — следующий
  такой вопрос уже отвечается (ADR-006 §4.4). Runtime-запись (S09, миграция 0009):
  `agent_planner` — INSERT-only (UPDATE/DELETE/SELECT не выданы — append-only через
  гранты, приватность «question_sample — чужие вопросы» из 0002 не задета); `hits`
  агент не инкрементит — частота = COUNT(*) строк для владельца (ruling Q1, D-030).
- **`agent_data_sources` (v1.3):** каталог источников (ADR-011) — таблица → `ds_id` +
  `protocol` (`sql` — PG-путь: текст + sqlglot; `spec` — QuerySpec для внешних ручек);
источник вычисляет код, LLM о нём не знает. В v1 — 7 строк `pg/sql` (по строке на бизнес-таблицу); таблицу создаёт
первая миграция (feat-002), SAP добавляется после ДЗ-06 без правки схемы.
  v1.16 (S74/BL-067 1.2, `ctrl_0002_registry_connections`): `conn_ref` — имя
  env-переменной канала исполнения data plane (дефолт `AGENT_RO_DSN`), не DSN и не
  пароль (секреты в БД не хранятся); `schema_name` — схема мира таблицы. До волны 2
  реестр — декларация: runtime-истина схемы остаётся `Settings.world_schema`, читатель
  колонки (SourceCatalog) резолвит только через allowlist полей Settings (fail-closed).
- **`agent_source_*` (v1.17, S77/BL-067 2.1) — снимок каталога источника:** control
  plane, `ctrl_0003_source_snapshot`; метаданные (имена/типы/ключи/FK/комментарии) —
  без строк бизнес-таблиц, значений колонок и PII. `agent_source_snapshots` — одна
  строка на ingest: `revision` (fingerprint `CatalogRevision`), `status`
  (`complete|incomplete|error`), `reconciliation jsonb` (S82 — отчёт
  «объявлено/физика/гранты»), `is_current`
  (R2: partial unique на `(ds_id, schema_name)`, текущим может быть только `complete`;
  исторические `complete`-снимки хранятся — S82 сравнивает дрейф с предыдущим;
  служебные `incomplete`/`error` разрешаются успешным ingest, ADR-013 §4a.8 R5). `agent_source_tables/columns/
  constraints` — композитные FK на снимок с `ON DELETE CASCADE` (V2), `text[]`-колонки
  ключей сохраняют порядок; FK-строки — источник очереди кандидатов 2.4. Связь с
  `agent_data_sources` — логическая: у реестра ключа `(ds_id, schema_name)` нет (V3).
  `agent_source_descriptions` — кураторский слой без `snapshot_id`: переживает ingest,
  уникальность — два partial unique (NULL-колонка — описание таблицы). **S89/BL-100
  (v1.23, `ctrl_0009`):** `agent_source_columns` +`type_modifier` (`format_type(atttypid,
  atttypmod)` — тип с точностью/длиной; `data_type` остаётся базовым для CI-семейств),
  `is_identity`, `identity_generation` (`ALWAYS|BY DEFAULT`; CHECK — генерация ↔ флаг
  парой); `agent_source_constraints` +`definition` (`pg_get_constraintdef`, только
  `contype='c'`, CHECK). Колонки nullable — строки v1 читаются и рендерятся как раньше
  (D-028); ревизия снимка `v2:`, старый v1 — `revision_mismatch`/503 до ingest.
  Сид S80 (`ctrl_0006_desc_seed`) сохраняется для v1-строк: PII-пометки, значения
  CHECK, формат `'2026-Q4'`, typmod. Гранты (R4):
  `agent_planner` — SELECT на снимок/таблицы/колонки/описания; `agent_source_constraints`
  planner не грантована (офлайн-доки S80); запись — сервисный DSN.
- **Формат `reconciliation` (S82/BL-067 2.7, ADR-013 §4a.8):** версионированный JSONB
  `{version: 1, verdict: complete|incomplete, compared_with: {snapshot_id, revision}|null,
  classes: {declared_missing: [..], declared_without_select: [..],
  visible_outside_allowlist: [..], table_drift: [{table, change}],
  column_drift: [{table, added, removed, changed}], constraint_drift: [{table, added, removed}]},
  counts: {class: n}}`. Блокируют только `declared_missing` и `declared_without_select`;
  тогда ingest пишет строку `incomplete` без дочерних таблиц/колонок и не двигает
  `is_current` (предыдущий `complete` остаётся текущим), `revision` берётся из попытки.
  `visible_outside_allowlist` — предупреждение; дрейф — информационный класс новой
  ревизии. DDL не менялся: поле зарезервировано `ctrl_0003` (S77).
  Форма FK-строк уточнена ревью (`ctrl_0004_source_fk_check`): у `f` —
  `referenced_columns`/`on_delete`/`on_update` NOT NULL, у прочих типов — NULL.
- **`agent_fk_candidates` (v1.18, S79/BL-067 2.4) — очередь FK-кандидатов:** control
  plane, `ctrl_0005_fk_candidates`; FK источника — не ребро, а кандидат владельцу
  (ADR-006 §4.4). Колонки: `candidate_id`, `ds_id`, `schema_name`, `left_table`,
  `left_columns text[]`, `right_table`, `right_columns text[]`, `status`
  (`open|accepted|rejected`), `created_at`; `UNIQUE (ds_id, schema_name, left_table,
  left_columns, right_table, right_columns)` — идентичность по содержимому без
  `constraint_name`, массивы в порядке ключа (CHECK одномерности и равной непустой
  кардинальности). Генератор — FK-строки текущего снимка (`agent_source_constraints`);
  запись — сервисный DSN, INSERT-only (ingest), `status` меняет только владелец;
  агентным ролям грантов нет. `agent_edge_proposals` не меняется (`question_sample
  NOT NULL` не вмещает FK). Связь со снимком — логическая (по `ds_id`/схеме/именам).
- **`agent_fk_candidate_evidence` (v1.24, S90/BL-105) — evidence очереди:** control
  plane, `ctrl_0011_fk_candidate_evidence`; append-only (триггер UPDATE/DELETE).
  Колонки: `evidence_id`, `candidate_id` (FK на очередь, `ON DELETE NO ACTION`),
  `snapshot_revision`, `fingerprint`, `verdict` (`passing|failing|error`),
  `checks jsonb` (фикс. порядок: types/value_overlap/join_probe), `cost jsonb`,
  `errors jsonb`, `created_at`; `UNIQUE (candidate_id, snapshot_revision,
  fingerprint)` — идемпотентность повтора (ADR-013 §4a.14 R1/R2). Статус очереди
  не меняется, ребро не активируется; грантов агентным ролям нет.
- **`agent_source_suppressions` (v1.25, S90/BL-101) — политика комментариев:**
  control plane, `ctrl_0012_source_suppressions`; адрес комментария таблицы
  (`column_name IS NULL`) или колонки (`kind`), `content_sha256` — пин точного
  текста, `reason/decided_by/decided_at` — аудит решения. Уникальность — два
  partial index; default — пустая политика (fail-closed), грантов агентным ролям
  нет; читается снимком (`SourceSnapshot.suppressions`) для фильтра DDL-рендера
  (ADR-013 §4a.14 R6/R7).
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
  dense — HNSW по cosine; ключевая нога — `content_tsv tsvector GENERATED ALWAYS AS
  (to_tsvector('russian', content)) STORED` + GIN (миграция 0010; конфиг литералом —
  immutable; нормализация U+0301/ё→е — хелпером ДО записи); слияние — взвешенный RRF
  α_dense=0.9 в адаптере, кап глубины ноги; фильтр `model_version` (смена эмбеддера —
  BL-009 M3). **Фильтр прав — джойн в SQL ОБЕИХ ног по ВСЕМ таблицам документа ДО
  слияния** (`referenced_tables`, миграции 006+007 — инвариант ревью S06 Critical-1:
  кросс-табличный few-shot «orders+campaigns» скрыт от пользователя без прав на
  campaigns; ADR-005 «граница знаний = граница прав», NFR-4 ACL-leak = 0);
  `'{}'` — общий документ. Каналы (ruling W1 ARCH-GATE S06): чтение — роль
  `agent_planner` (гранты 0002/0005), запись — только офлайн-индексация под
  сервисным DSN (`make index-knowledge` — флаг knowledge_writer контейнера,
  ревью S06 I2), replace-семантика полной коллекции (upsert + транзакционное
  удаление устаревших `source_ref` её неймспейсов — BL-009 M3, ruling N1 S26);
  индексатор читает список бизнес-таблиц из каталога `agent_data_sources` (SoT —
  ADR-011, BL-009 M1), DDL-доки строит из текущего снимка `agent_source_*` (S80,
  ADR-013 §4a.6; файл миграции — не источник, FK-фрагменты не рендерятся) и
  guard-ом запрещает контент с необъявленными таблицами.
- **Чего в схеме нет сознательно:** таблицы пользователей/сессий (история диалога —
  не-цель v1), таблицы кэша (Valkey — не истина, ADR-003), per-user GRANT-ов в
  PostgreSQL (права живут здесь, в настройках — ADR-005).

---

## Трассировка

Ревизии: v1.25 (S90: `agent_fk_candidate_evidence` `ctrl_0011`, `agent_source_suppressions` `ctrl_0012`) · v1.23 (S89: точность DDL-снимка — typmod/identity/CHECK, `ctrl_0009/0010`) · v1.18 (S79: ingest-снимок и `agent_fk_candidates`, `ctrl_0005`, рулинги R1–R5) · v1.17 (S77: снимок каталога источника — `agent_source_*`, `ctrl_0003`, рулинги R1–R5) · v1.15 (S73: две истории Alembic — control/business, version-таблицы, `stamp` legacy-тома) · v1.12 (S35: RLS по списку прав) · v1.11 (S39/BL-050c: join_operator — контракт v1, только '=') · v1.10 (S26: гибридная память — content_tsv+GIN, CHECK doc_kind + 'noise', миграция 0010, D-026/BL-007; replace-семантика upsert — BL-009 M3) · v1.9 (S09: agent_planner — INSERT-only на agent_edge_proposals, миграция 0009, ruling Q1/D-030) · v1.8 (S07: ревизия v2 демо-ребра e_campaigns_orders — first-touch в usage_notes, миграция 008) · v1.7 (S06 fix-волна: referenced_tables — инвариант прав по всем таблицам, миграции 006+007 — content-based backfill 0007 закрывает окно апгрейда) · v1.6 (S06: agent_knowledge — векторная память, dense-only, ruling W1) · v1.5 (контракт ребра R1, agent_edge_proposals, graph_version, аудит S8, pydantic N3) · Связанные ADR: ADR-003, ADR-004, ADR-005, ADR-006, ADR-007, ADR-009, ADR-011 · Канон: hw-01/README.md §3.3, §3.5
