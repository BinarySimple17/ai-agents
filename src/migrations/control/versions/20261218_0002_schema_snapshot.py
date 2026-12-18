"""Control-ревизия: текущий снимок business-схемы (S11003, ADR-013/ADR-014).

`agent_schema_snapshot` — одна текущая запись на источник (`source_key` PK):
`revision_hash` (sha256 канонизированного среза), `columns jsonb`, `ddl text`,
`schema_name`, `taken_at`. Пишет ingest под сервисным `POSTGRES_DSN`; runtime
читает под `agent_planner` (только SELECT — запись/UPDATE/DELETE не выдаются).
"""

from alembic import op

revision = "ctrl_0002_schema_snapshot"
down_revision = "ctrl_0001_baseline"
branch_labels = None
depends_on = None

_SNAPSHOT_DDL_SQL = r"""
CREATE TABLE agent_schema_snapshot (
    source_key    text PRIMARY KEY,
    schema_name   text NOT NULL DEFAULT 'public',
    revision_hash text NOT NULL,
    columns       jsonb NOT NULL,
    ddl           text NOT NULL,
    taken_at      timestamptz NOT NULL DEFAULT now()
);

-- Runtime-чтение снимка: только SELECT (запись — сервисный POSTGRES_DSN ingest-а).
GRANT SELECT ON agent_schema_snapshot TO agent_planner;
"""

_DOWNGRADE_SQL = "DROP TABLE IF EXISTS agent_schema_snapshot"


def upgrade() -> None:
    op.execute(_SNAPSHOT_DDL_SQL)


def downgrade() -> None:
    op.execute(_DOWNGRADE_SQL)
