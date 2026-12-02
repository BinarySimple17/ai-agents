"""Миграция 0013 (S49/feat-026, BL-021): грант аудита, append-only аудита, views метрик.

Канон:
- `agent_audit` — security-артефакт S8, append-only (er-data-model, блок
  AGENT_AUDIT). До этой миграции грантов на таблицу не было ни у одной роли:
  deny-by-default = нет записи. Грант `INSERT` выдаётся тому же INSERT-only
  каналу трейса `agent_trace` (security §2.2); триггер запрета UPDATE/DELETE —
  страховка от выдачи прав позже (образец `query_trace`, 0001:229-236).
- `v_metrics_daily` / `v_metrics_per_node` — аналитический слой над
  `query_trace` (observability §2.3): success rate, p95 latency, стоимость по
  дням и узлам. Читает отдельная read-only роль `agent_analytics`; грант —
  ТОЛЬКО на представления (SELECT на `query_trace` не выдаётся: views
  исполняются с правами владельца, PII базовой таблицы остаётся закрытой —
  ARCH-GATE S49 ruling 3).
- Права агентных ролей (`agent_ro`/`agent_planner`/`agent_trace` на чтение) не
  расширяются (AGENTS.md Constraints).

Пароль `agent_analytics` — из `.env` (S00 правило 4: секретов-дефолтов в коде
нет), прецедент ролей 0002.
"""

import os

from alembic import op

revision = "s49_0013_trace_audit_views"
down_revision = "s35_0012_revoke_set_config"
branch_labels = None
depends_on = None

_ANALYTICS_ROLE = "agent_analytics"
_ANALYTICS_PASSWORD_ENV = "AGENT_ANALYTICS_PASSWORD"

_APPEND_ONLY_SQL = """
CREATE FUNCTION forbid_agent_audit_mutation() RETURNS trigger AS $$
BEGIN
  RAISE EXCEPTION 'agent_audit append-only: % запрещён (security.md §2.2)', TG_OP;
END $$ LANGUAGE plpgsql;

CREATE TRIGGER agent_audit_append_only
BEFORE UPDATE OR DELETE ON agent_audit
FOR EACH ROW EXECUTE FUNCTION forbid_agent_audit_mutation();
"""

_VIEWS_SQL = """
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
"""


def _sql_literal(value: str) -> str:
    """Экранирование строкового литерала (пароль из .env, прецедент 0002)."""
    return "'" + value.replace("'", "''") + "'"


def upgrade() -> None:
    password = os.environ.get(_ANALYTICS_PASSWORD_ENV)
    if not password:
        raise RuntimeError(
            f"{_ANALYTICS_PASSWORD_ENV} не задан — скопируйте .env.example в .env "
            "(fail-fast: пароли ролей только из .env — S00 правило 4)."
        )
    # Роль — кластерный объект: условное создание (повтор на другом инстансе
    # кластера не падает DuplicateObject), пароль синхронизируется с .env.
    op.execute(
        f"DO $$ BEGIN "
        f"IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = '{_ANALYTICS_ROLE}') THEN "
        f"CREATE ROLE {_ANALYTICS_ROLE} LOGIN PASSWORD {_sql_literal(password)} "
        f"NOSUPERUSER NOINHERIT; "
        f"ELSE ALTER ROLE {_ANALYTICS_ROLE} WITH LOGIN PASSWORD {_sql_literal(password)}; "
        f"END IF; END $$;"
    )
    op.execute(f"GRANT USAGE ON SCHEMA public TO {_ANALYTICS_ROLE}")

    # Аудит: запись — каналу трейса (INSERT-only), append-only — триггером
    op.execute("GRANT INSERT ON agent_audit TO agent_trace")
    op.execute(_APPEND_ONLY_SQL)

    # Аналитический слой: views + SELECT только на них
    op.execute(_VIEWS_SQL)
    op.execute(f"GRANT SELECT ON v_metrics_daily, v_metrics_per_node TO {_ANALYTICS_ROLE}")


def downgrade() -> None:
    op.execute("DROP VIEW IF EXISTS v_metrics_per_node")
    op.execute("DROP VIEW IF EXISTS v_metrics_daily")
    op.execute("REVOKE INSERT ON agent_audit FROM agent_trace")
    op.execute("DROP TRIGGER IF EXISTS agent_audit_append_only ON agent_audit")
    op.execute("DROP FUNCTION IF EXISTS forbid_agent_audit_mutation()")
    # DROP OWNED снимает гранты в текущей БД, затем роль удаляется (прецедент 0002)
    op.execute(f"DROP OWNED BY {_ANALYTICS_ROLE}")
    op.execute(f"DROP ROLE IF EXISTS {_ANALYTICS_ROLE}")
