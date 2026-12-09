"""Отзыв унаследованных грантов планёра на бизнес-таблицы (S81/BL-067 2.6).

До 2.6 каталог колонок читался живым `information_schema` под ролью
`agent_planner`, поэтому business-baseline выдал ей SELECT на 7 бизнес-таблиц.
С S81 runtime читает снимок control plane (`SnapshotCatalogCache`), интроспекция
ingest — под ролью исполнителя `agent_ro`; грант планёра на бизнес-таблицы стал
лишним (ADR-013 §4a.7, security §2.1, R3/R4 canon-check S81).

- Отзывается только SELECT; `USAGE ON SCHEMA public` и сама роль остаются: в
  single это planner того же кластера, control-гранты (права, снимок, очередь
  заявок) не затрагиваются. Роль не дропается — кластерный объект (D-028).
- `downgrade` возвращает прежние табличные гранты (прецедент S74 R4): откат
  ревизии не оставляет бизнес-роль в промежуточном состоянии.
"""

from alembic import op

revision = "biz_0002_revoke_planner_grants"
down_revision = "biz_0001_baseline"
branch_labels = None
depends_on = None

# Список — бизнес-мир стенда (business baseline 0001: _BUSINESS_GRANTS_SQL).
_BUSINESS_TABLES_SQL = "customers, campaigns, orders, order_items, products, employees, bonuses"

_REVOKE_SQL = f"REVOKE SELECT ON {_BUSINESS_TABLES_SQL} FROM agent_planner"
_GRANT_SQL = f"GRANT SELECT ON {_BUSINESS_TABLES_SQL} TO agent_planner"


def upgrade() -> None:
    op.execute(_REVOKE_SQL)


def downgrade() -> None:
    op.execute(_GRANT_SQL)
