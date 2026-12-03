"""Миграция 0015 (S55/feat-032): представление метрик eval-отчёта + демо-пользователь Boris.

Канон:
- `v_eval_runs` — не-PII подмножество `query_trace` для eval-отчёта ДЗ-06
  (observability §2.3: аналитический слой — представления; security §2.2:
  базовая таблица ролям аналитики не выдаётся). Поля: trace_id, status,
  latency_ms, ttft_ms, cost_rub, truncated — p95 latency/TTFT и стоимость
  берутся из system of record (FR-11), а вопрос/SQL/допущения (PII) остаются
  в `query_trace` за операторским доступом. Грант — только `agent_analytics`.
- `u_boris` — пользователь с двумя ролями (logistics_viewer + hr_viewer):
  сцена RBAC-допуска prd §6 (кросс-доменный вопрос получает ответ, а не отказ).
  Сид идемпотентен (`ON CONFLICT DO NOTHING`); токен — `AGENT_DEV_TOKENS` в .env.
"""

from alembic import op

revision = "s55_0015_eval_views"
down_revision = "s53_0014_auth_users"
branch_labels = None
depends_on = None

_ANALYTICS_ROLE = "agent_analytics"

_VIEW_SQL = """
CREATE VIEW v_eval_runs AS
SELECT trace_id, status, latency_ms, ttft_ms, cost_rub, truncated
FROM query_trace;
"""

_BORIS_SQL = """
INSERT INTO agent_user_roles (user_id, role) VALUES
    ('u_boris', 'logistics_viewer'),
    ('u_boris', 'hr_viewer')
ON CONFLICT (user_id, role) DO NOTHING;
"""


def upgrade() -> None:
    op.execute(_VIEW_SQL)
    op.execute(f"GRANT SELECT ON v_eval_runs TO {_ANALYTICS_ROLE}")
    op.execute(_BORIS_SQL)


def downgrade() -> None:
    op.execute("DELETE FROM agent_user_roles WHERE user_id = 'u_boris'")
    op.execute(f"REVOKE SELECT ON v_eval_runs FROM {_ANALYTICS_ROLE}")
    op.execute("DROP VIEW IF EXISTS v_eval_runs")
