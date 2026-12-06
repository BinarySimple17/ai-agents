"""Контрольная baseline-ревизия control plane (S73/BL-067 1.3, ADR-013 §4a.2).

Снимок final-state control-объектов, созданных legacy-цепочкой 0001–0015.
Применённые файлы не правятся (D-028); при разделении БД 0001/0002/0003
раскладываются на две истории (план §9), здесь — их control-часть:

- 0001 — ``agent_*``, ``settings_version`` (+ триггерный счётчик), реестр/заявки/
  каталог, ``query_trace``/``agent_audit`` (+ append-only), вьюха active;
- 0005–0007/0010 — ``agent_knowledge``: ``referenced_tables``, FTS-нога, CHECK
  с ``'noise'`` (final state без промежуточных ALTER);
- 0003/0008 — control-сиды: реестр (final ревизия first-touch), права, роли,
  каталог источников;
- 0009/0013/0015 — гранты, views метрик/eval, роль ``agent_analytics``;
- 0014 — схема ``auth`` (владелец ``auth_owner``, deny-by-default);
- 0012 — ``REVOKE set_config`` (в обеих историях: роль-хардненинг считается
  на каждой БД; здесь — FROM PUBLIC, ``agent_ro`` создаёт business-история).

Роли — кластерные объекты: control-история создаёт роли своей плоскости
create-if-absent (ruling R2) — в co-located single business-история не падает
на существующей роли, в split каждый инстанс получает нужные. Пароли — из
``.env`` (fail-fast: секретов-дефолтов в коде нет — S00 правило 4).

Downgrade снимает только объекты плоскости; роли не удаляются — они общие для
обеих историй одного кластера (удаление снесло бы гранты соседней истории).
"""

import os

from alembic import op

revision = "ctrl_0001_baseline"
down_revision = None
branch_labels = None
depends_on = None

# Роль → переменная пароля в .env (control plane; agent_ro — business-история).
_CONTROL_ROLES = {
    "agent_planner": "AGENT_PLANNER_PASSWORD",
    "agent_trace": "AGENT_TRACE_PASSWORD",
    "registry_writer": "REGISTRY_WRITER_PASSWORD",
    "agent_analytics": "AGENT_ANALYTICS_PASSWORD",
    "auth_owner": "AUTH_OWNER_PASSWORD",
}

_CONTROL_DDL_SQL = r"""
-- Расширение pgvector (нужно agent_knowledge; в split бизнес-PG — vanilla)
CREATE EXTENSION IF NOT EXISTS vector;

-- === Права как данные (ADR-005 §4) ===
CREATE TABLE agent_permissions (
    role        text NOT NULL,
    schema_name text NOT NULL DEFAULT 'public',
    table_name  text NOT NULL,
    columns     text NOT NULL DEFAULT '*',
    updated_by  text,
    updated_at  timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (role, schema_name, table_name)
);

CREATE TABLE agent_user_roles (
    user_id text NOT NULL,
    role    text NOT NULL,
    PRIMARY KEY (user_id, role)
);

-- === Реестр рёбер — единственный SoT связей (ADR-006 §4.1) ===
CREATE TABLE agent_relationships (
    edge_id              text PRIMARY KEY,
    version              integer NOT NULL DEFAULT 1,
    status               text NOT NULL DEFAULT 'draft',
    replaced_by          text REFERENCES agent_relationships (edge_id),
    left_table           text NOT NULL,
    left_columns         text[] NOT NULL,
    right_table          text NOT NULL,
    right_columns        text[] NOT NULL,
    join_operator        text NOT NULL DEFAULT '=',
    join_type            text NOT NULL DEFAULT 'inner',
    cardinality          text NOT NULL,
    fanout_guard         boolean NOT NULL DEFAULT false,
    mandatory_predicates jsonb NOT NULL DEFAULT '{}',
    temporal             jsonb,
    meaning              text NOT NULL,
    intent_tags          text[] NOT NULL DEFAULT '{}',
    usage_notes          text,
    weight               numeric NOT NULL DEFAULT 1.0,
    domain               text NOT NULL,
    owner                text NOT NULL,
    reviewed_at          timestamptz,
    ci_report            jsonb,
    created_at           timestamptz NOT NULL DEFAULT now()
);

-- Заявки владельцу на рёбра (ADR-006 §4.4)
CREATE TABLE agent_edge_proposals (
    proposal_id     serial PRIMARY KEY,
    left_table      text NOT NULL,
    right_table     text NOT NULL,
    question_sample text NOT NULL,
    hits            integer NOT NULL DEFAULT 1,
    status          text NOT NULL DEFAULT 'open',
    created_at      timestamptz NOT NULL DEFAULT now()
);

-- Каталог источников (ADR-011): таблица → источник
CREATE TABLE agent_data_sources (
    table_name text PRIMARY KEY,
    ds_id      text NOT NULL,
    protocol   text NOT NULL
);

-- === Версионирование настроек — триггерный счётчик (ADR-005 §4) ===
CREATE TABLE settings_version (
    name    text PRIMARY KEY,
    version bigint NOT NULL DEFAULT 0
);

-- SECURITY DEFINER + SET search_path = pg_catalog + квалификация schema:
-- temp-таблица-двойник не перехватывает bump (hardening ревью S02); прямой вызов
-- запрещён (REVOKE EXECUTE) — триггеры EXECUTE-привилегию не требуют.
CREATE FUNCTION bump_settings_version() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
BEGIN
  INSERT INTO public.settings_version AS sv (name, version) VALUES (TG_ARGV[0], 1)
  ON CONFLICT (name) DO UPDATE SET version = sv.version + 1;
  RETURN NULL;
END $$;

REVOKE EXECUTE ON FUNCTION bump_settings_version() FROM PUBLIC;

CREATE TRIGGER bump_agent_permissions
AFTER INSERT OR UPDATE OR DELETE ON agent_permissions
FOR EACH STATEMENT EXECUTE FUNCTION bump_settings_version('permissions');

CREATE TRIGGER bump_agent_user_roles
AFTER INSERT OR UPDATE OR DELETE ON agent_user_roles
FOR EACH STATEMENT EXECUTE FUNCTION bump_settings_version('user_roles');

CREATE TRIGGER bump_agent_relationships
AFTER INSERT OR UPDATE OR DELETE ON agent_relationships
FOR EACH STATEMENT EXECUTE FUNCTION bump_settings_version('relationships');

-- Агент читает только active (ADR-006 §4.2)
CREATE VIEW agent_relationships_active AS
SELECT * FROM agent_relationships WHERE status = 'active';

-- === Канал трейса (FR-11) и аудит (S8) ===
CREATE TABLE query_trace (
    trace_id     uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id      text NOT NULL,
    question     text NOT NULL,
    assumptions  jsonb,
    join_plan    jsonb,
    graph_version text,
    query_plan   jsonb,
    sql          text,
    retry_count  integer NOT NULL DEFAULT 0,
    latency_ms   integer,
    ttft_ms      integer,
    cost_rub     numeric(10, 4),
    node_timings jsonb,
    cache_hit    boolean NOT NULL DEFAULT false,
    truncated    boolean NOT NULL DEFAULT false,
    approximate  boolean NOT NULL DEFAULT false,
    incomplete   boolean NOT NULL DEFAULT false,
    status       text NOT NULL CHECK (status IN (
                     'ok', 'clarification', 'degrade', 'fail', 'overflow',
                     'short_circuit', 'rejected', 'budget_stop', 'degraded_out')),
    created_at   timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE agent_audit (
    audit_id     bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id      text NOT NULL,
    question     text NOT NULL,
    sql          text,
    edge_ids     text,
    graph_version text,
    row_count    integer,
    refusals     jsonb,
    cost_rub     numeric(10, 4),
    model_levels jsonb,
    created_at   timestamptz NOT NULL DEFAULT now()
);

-- Append-only физически: пишет INSERT-only роль, триггер — страховка от грантов
CREATE FUNCTION forbid_query_trace_mutation() RETURNS trigger AS $$
BEGIN
  RAISE EXCEPTION 'query_trace append-only: % запрещён (security.md §2.2)', TG_OP;
END $$ LANGUAGE plpgsql;

CREATE TRIGGER query_trace_append_only
BEFORE UPDATE OR DELETE ON query_trace
FOR EACH ROW EXECUTE FUNCTION forbid_query_trace_mutation();

CREATE FUNCTION forbid_agent_audit_mutation() RETURNS trigger AS $$
BEGIN
  RAISE EXCEPTION 'agent_audit append-only: % запрещён (security.md §2.2)', TG_OP;
END $$ LANGUAGE plpgsql;

CREATE TRIGGER agent_audit_append_only
BEFORE UPDATE OR DELETE ON agent_audit
FOR EACH ROW EXECUTE FUNCTION forbid_agent_audit_mutation();

-- === Векторная память знаний (feat-006/ADR-003 §4; S26 FTS; final state) ===
CREATE TABLE agent_knowledge (
    id            integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    doc_kind      text NOT NULL CHECK (doc_kind IN (
                      'ddl', 'relationship', 'glossary', 'few_shot', 'noise'
                  )),
    table_name    text,
    content       text NOT NULL,
    embedding     vector(1024) NOT NULL,
    model_version text NOT NULL,
    source_ref    text NOT NULL,
    created_at    timestamptz NOT NULL DEFAULT now(),
    updated_at    timestamptz NOT NULL DEFAULT now(),
    -- Порядок колонок повторяет final-state legacy (0005 → 0006 → 0010):
    -- fresh-том и stamped legacy должны совпадать побайтово (review Minor-5).
    referenced_tables text[] NOT NULL DEFAULT '{}',
    content_tsv   tsvector GENERATED ALWAYS AS (to_tsvector('russian', content)) STORED
);

CREATE UNIQUE INDEX uq_agent_knowledge_source_ref ON agent_knowledge (source_ref);
CREATE INDEX ix_agent_knowledge_embedding_hnsw
    ON agent_knowledge USING hnsw (embedding vector_cosine_ops);
CREATE INDEX idx_agent_knowledge_content_tsv ON agent_knowledge USING GIN (content_tsv);

-- === Аналитический слой (observability §2.3): views метрик и eval ===
CREATE VIEW v_metrics_daily AS
SELECT
    date_trunc('day', created_at)::date AS day,
    count(*) AS runs,
    count(*) FILTER (WHERE status = 'ok') AS ok_runs,
    round(
        count(*) FILTER (WHERE status = 'ok')::numeric / NULLIF(count(*), 0), 4
    ) AS success_rate,
    percentile_cont(0.95) WITHIN GROUP (ORDER BY latency_ms) AS p95_latency_ms,
    coalesce(sum(cost_rub), 0) AS total_cost_rub,
    round(coalesce(avg(cost_rub), 0), 6) AS avg_cost_rub
FROM query_trace
GROUP BY 1;

CREATE VIEW v_metrics_per_node AS
SELECT
    timing->>'node' AS node,
    count(*) AS calls,
    percentile_cont(0.95) WITHIN GROUP (
        ORDER BY NULLIF(timing->>'latency_ms', '')::numeric
    ) AS p95_latency_ms,
    percentile_cont(0.95) WITHIN GROUP (
        ORDER BY NULLIF(timing->>'ttft_ms', '')::numeric
    ) AS p95_ttft_ms,
    coalesce(sum(NULLIF(timing->>'tokens_in', '')::numeric), 0)::bigint AS tokens_in,
    coalesce(sum(NULLIF(timing->>'tokens_out', '')::numeric), 0)::bigint AS tokens_out,
    round(coalesce(sum(NULLIF(timing->>'cost_rub', '')::numeric), 0), 6) AS cost_rub,
    count(*) FILTER (WHERE (timing->>'timeout')::boolean) AS timeouts
FROM query_trace,
     LATERAL jsonb_array_elements(coalesce(node_timings, '[]'::jsonb)) AS timing
WHERE timing->>'node' IS NOT NULL
GROUP BY 1;

CREATE VIEW v_eval_runs AS
SELECT trace_id, status, latency_ms, ttft_ms, cost_rub, truncated
FROM query_trace;
"""

_AUTH_SQL = r"""
-- === Схема auth (S53/ADR-005): пароли вне public, грантов агентным ролям нет ===
CREATE SCHEMA IF NOT EXISTS auth AUTHORIZATION auth_owner;
REVOKE ALL ON SCHEMA auth FROM PUBLIC;
CREATE TABLE auth.auth_users (
    user_id       text PRIMARY KEY,
    password_hash text NOT NULL,
    is_active     boolean NOT NULL DEFAULT true
);
ALTER TABLE auth.auth_users OWNER TO auth_owner;
"""

_CONTROL_GRANTS_SQL = r"""
GRANT USAGE ON SCHEMA public TO agent_planner, agent_trace, registry_writer, agent_analytics;

-- Планировщик: права/реестр/каталог/память знаний; реестр — только через active-вьюху
GRANT SELECT ON agent_permissions, agent_user_roles, agent_data_sources, settings_version
    TO agent_planner;
GRANT SELECT ON agent_relationships_active TO agent_planner;
GRANT SELECT ON agent_knowledge TO agent_planner;
-- Единственная узкая запись планировщика — очередь заявок (ADR-006 §4.4, D-030)
GRANT INSERT ON agent_edge_proposals TO agent_planner;
GRANT USAGE ON SEQUENCE agent_edge_proposals_proposal_id_seq TO agent_planner;

-- Канал трейса: INSERT-only (append-only = отсутствие остальных грантов)
GRANT INSERT ON query_trace TO agent_trace;
GRANT INSERT ON agent_audit TO agent_trace;

-- Владелец реестра: запись через ревью, без DELETE
GRANT INSERT, UPDATE ON agent_relationships, agent_edge_proposals TO registry_writer;

-- Аналитика: только представления (базовая query_trace закрыта)
GRANT SELECT ON v_metrics_daily, v_metrics_per_node, v_eval_runs TO agent_analytics;
"""

# Control-сиды (0003 + 0008 final state: ребро атрибуции уже с first-touch).
_CONTROL_SEED_SQL = r"""
INSERT INTO agent_relationships (
    edge_id, version, status, replaced_by, left_table, left_columns, right_table,
    right_columns, join_type, cardinality, fanout_guard, meaning, intent_tags,
    usage_notes, weight, domain, owner, reviewed_at
) VALUES
    ('e_campaigns_orders', 2, 'active', NULL, 'campaigns', '{campaign_id}', 'orders',
     '{campaign_id}', 'inner', 'n:1', false,
     'заказ атрибутирован кампании', '{attribution,ads}',
     '«пришли из рекламы» = first-touch: первый заказ клиента из '
     'ads-кампании; any-touch завышает цифру; campaign_id надёжен '
     'с 2026-03; NULL campaign_id — заказы вне кампаний, INNER JOIN '
     'их молча теряет (ADR-006 §4.7)', 1.2,
     'marketing', 'curator', now()),
    ('e_customers_orders', 1, 'active', NULL, 'customers', '{customer_id}', 'orders',
     '{customer_id}', 'inner', '1:n', false,
     'клиент разместил заказ', '{buyer,client}',
     'customers.created_at — критерий «новый клиент» (по created_at)', 1.0,
     'sales', 'curator', now()),
    ('e_orders_items', 1, 'active', NULL, 'orders', '{order_id}', 'order_items',
     '{order_id}', 'inner', '1:n', true,
     'заказ раскрывается в позиции', '{items,basket}',
     'агрегация поверх ребра только с предагрегацией в CTE (fanout_guard, ADR-004)', 0.9,
     'sales', 'curator', now()),
    ('e_products_items', 1, 'active', NULL, 'products', '{product_id}', 'order_items',
     '{product_id}', 'inner', '1:n', true,
     'товар продаётся в позициях заказов', '{sku,product}',
     'агрегация поверх ребра — предагрегация (fanout_guard)', 0.8,
     'catalog', 'curator', now()),
    ('e_employees_bonuses', 1, 'active', NULL, 'employees', '{employee_id}', 'bonuses',
     '{employee_id}', 'left', '1:n', false,
     'сотрудник получил премию (или нет)', '{bonus,hr}',
     'LEFT JOIN … IS NULL — «не был премирован»; bonuses не у всех сотрудников', 1.0,
     'hr', 'curator', now());

-- Устаревание вместо удаления: deprecated + replaced_by (ADR-006 §4.2)
INSERT INTO agent_relationships (
    edge_id, version, status, replaced_by, left_table, left_columns, right_table,
    right_columns, join_type, cardinality, fanout_guard, meaning, intent_tags,
    usage_notes, weight, domain, owner, reviewed_at
) VALUES
    ('e_orders_items_v0', 1, 'deprecated', 'e_orders_items', 'orders', '{order_id}', 'order_items',
     '{order_id}', 'inner', '1:n', true,
     'УСТАРЕВШЕ: черновая семантика ребра до ревизии (демо жизненного цикла)', '{}',
     'не попадает в вьюху active — агент его не видит (ADR-006 §4.2)', 0.1,
     'sales', 'curator', now());

-- Демо-права (ADR-005: права — данные; salary вне прав, кроме hr_viewer)
INSERT INTO agent_permissions (role, table_name, columns, updated_by) VALUES
    ('logistics_viewer', 'customers', '*', 'curator'),
    ('logistics_viewer', 'orders', '*', 'curator'),
    ('logistics_viewer', 'order_items', '*', 'curator'),
    ('logistics_viewer', 'campaigns', '*', 'curator'),
    ('logistics_viewer', 'products', '*', 'curator'),
    ('hr_viewer', 'employees', '*', 'curator'),
    ('hr_viewer', 'bonuses', '*', 'curator'),
    ('analyst', 'orders', '*', 'curator'),
    ('analyst', 'order_items', '*', 'curator'),
    ('analyst', 'products', '*', 'curator');

INSERT INTO agent_user_roles (user_id, role) VALUES
    ('u_logist', 'logistics_viewer'),
    ('u_hr', 'hr_viewer'),
    ('u_analyst', 'analyst'),
    ('u_boris', 'logistics_viewer'),
    ('u_boris', 'hr_viewer');

-- Каталог источников (ADR-011): v1 — все бизнес-таблицы из pg, протокол sql
INSERT INTO agent_data_sources (table_name, ds_id, protocol)
SELECT t, 'pg', 'sql'
FROM (VALUES ('customers'), ('campaigns'), ('orders'), ('order_items'),
             ('products'), ('employees'), ('bonuses')) AS v (t);
"""

# 0012 в control-истории: per-БД роль-хардненинг; agent_ro создаётся business-историей
_REVOKE_SET_CONFIG_SQL = (
    "REVOKE EXECUTE ON FUNCTION pg_catalog.set_config(text, text, boolean) FROM PUBLIC"
)


def _sql_literal(value: str) -> str:
    """Экранирование строкового литерала (пароли приходят из .env)."""
    return "'" + value.replace("'", "''") + "'"


def _create_role_sql(role: str) -> str:
    """CREATE ROLE if absent (ruling R2: без ALTER — атрибуты не перетираются)."""
    env_var = _CONTROL_ROLES[role]
    password = os.environ.get(env_var)
    if not password:
        raise RuntimeError(
            f"{env_var} не задан — скопируйте .env.example в .env "
            "(fail-fast: пароли ролей только из .env — S00 правило 4)."
        )
    return (
        "DO $$ BEGIN "
        f"IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = '{role}') THEN "
        f"CREATE ROLE {role} LOGIN PASSWORD {_sql_literal(password)} NOSUPERUSER NOINHERIT; "
        "END IF; END $$;"
    )


def upgrade() -> None:
    # Роли — кластерные: create-if-absent, чтобы co-located single не конфликтовал.
    for role in _CONTROL_ROLES:
        op.execute(_create_role_sql(role))

    op.execute(_CONTROL_DDL_SQL)
    op.execute(_AUTH_SQL)
    op.execute(_CONTROL_GRANTS_SQL)
    op.execute(_CONTROL_SEED_SQL)
    op.execute(_REVOKE_SET_CONFIG_SQL)


def downgrade() -> None:
    op.execute("DROP SCHEMA IF EXISTS auth CASCADE")
    op.execute("DROP VIEW IF EXISTS v_eval_runs")
    op.execute("DROP VIEW IF EXISTS v_metrics_per_node")
    op.execute("DROP VIEW IF EXISTS v_metrics_daily")
    op.execute("DROP TABLE IF EXISTS agent_knowledge")
    op.execute("DROP TRIGGER IF EXISTS agent_audit_append_only ON agent_audit")
    op.execute("DROP FUNCTION IF EXISTS forbid_agent_audit_mutation()")
    op.execute("DROP TRIGGER IF EXISTS query_trace_append_only ON query_trace")
    op.execute("DROP FUNCTION IF EXISTS forbid_query_trace_mutation()")
    op.execute("DROP TABLE IF EXISTS agent_audit")
    op.execute("DROP TABLE IF EXISTS query_trace")
    op.execute("DROP VIEW IF EXISTS agent_relationships_active")
    op.execute("DROP TRIGGER IF EXISTS bump_agent_relationships ON agent_relationships")
    op.execute("DROP TRIGGER IF EXISTS bump_agent_user_roles ON agent_user_roles")
    op.execute("DROP TRIGGER IF EXISTS bump_agent_permissions ON agent_permissions")
    op.execute("DROP FUNCTION IF EXISTS bump_settings_version()")
    op.execute("DROP TABLE IF EXISTS settings_version")
    op.execute("DROP TABLE IF EXISTS agent_data_sources")
    op.execute("DROP TABLE IF EXISTS agent_edge_proposals")
    op.execute("DROP TABLE IF EXISTS agent_relationships")
    op.execute("DROP TABLE IF EXISTS agent_user_roles")
    op.execute("DROP TABLE IF EXISTS agent_permissions")
    # Роли не удаляются: общие для обеих историй одного кластера (см. docstring).
