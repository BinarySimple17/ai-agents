"""Очередь FK-кандидатов `agent_fk_candidates` (S79/BL-067 2.4, ADR-013 §4a.5).

FK источника — не ребро, а кандидат владельцу (ADR-006 §4.4, v1.3): контракт
`agent_edge_proposals` рождён из «нет активного пути» и требует непустой
`question_sample`, поэтому FK идут в **отдельную** очередь (R4 research §9).

Рулинги ARCH-GATE S79:

- R3: идентичность кандидата — содержимое `(ds_id, schema_name, left_table,
  left_columns, right_table, right_columns)` без `constraint_name`: переименование
  или дублирующий FK не сбрасывают решение владельца; массивы ключа хранят
  исходный порядок (порядок составного ключа), CHECK — одномерность и равная
  непустая длина сторон; `status` меняет только владелец, `last_seen_at` нет —
  запись ingest остаётся буквальным INSERT-only;
- R4: писатель — сервисный `POSTGRES_DSN` (владелец control-объектов), грантов
  агентным ролям нет; читатель — владелец/сервисный DSN.

Порядок истории: `ctrl_0005` ← `ctrl_0004_source_fk_check` (номер `ctrl_0004`
занят уточнением формы FK-строк S77). Downgrade снимает объект целиком.
"""

from alembic import op

revision = "ctrl_0005_fk_candidates"
down_revision = "ctrl_0004_source_fk_check"
branch_labels = None
depends_on = None

_CREATE_SQL = r"""
CREATE TABLE agent_fk_candidates (
    candidate_id  bigserial PRIMARY KEY,
    ds_id         text NOT NULL,
    schema_name   text NOT NULL DEFAULT 'public',
    left_table    text NOT NULL,
    left_columns  text[] NOT NULL,
    right_table   text NOT NULL,
    right_columns text[] NOT NULL,
    status        text NOT NULL DEFAULT 'open',
    created_at    timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT uq_agent_fk_candidates_identity UNIQUE (
        ds_id, schema_name, left_table, left_columns, right_table, right_columns
    ),
    CONSTRAINT ck_agent_fk_candidates_schema_format
        CHECK (schema_name ~ '^[a-z_][a-z0-9_]*$'),
    CONSTRAINT ck_agent_fk_candidates_status
        CHECK (status IN ('open', 'accepted', 'rejected')),
    CONSTRAINT ck_agent_fk_candidates_columns_shape CHECK (
        array_ndims(left_columns) = 1
        AND array_ndims(right_columns) = 1
        AND cardinality(left_columns) = cardinality(right_columns)
        AND cardinality(left_columns) > 0
    )
);

-- Очередь владельца: открытые кандидаты по источнику, новые сверху.
CREATE INDEX ix_agent_fk_candidates_open
    ON agent_fk_candidates (ds_id, schema_name, created_at DESC)
    WHERE status = 'open';
"""

_DROP_SQL = r"""
DROP TABLE agent_fk_candidates;
"""

_COMMENT_SQL = r"""
COMMENT ON TABLE agent_fk_candidates IS
    'FK-кандидаты источника (BL-067 2.4): очередь владельцу, не ребро; ingest — INSERT-only';
COMMENT ON COLUMN agent_fk_candidates.left_columns IS
    'Колонки ссылающейся стороны в порядке ключа (порядок = идентичность кандидата)';
COMMENT ON COLUMN agent_fk_candidates.right_columns IS
    'Колонки referenced-стороны в порядке ключа; кардинальность равна left_columns';
"""


def upgrade() -> None:
    op.execute(_CREATE_SQL)
    op.execute(_COMMENT_SQL)


def downgrade() -> None:
    op.execute(_DROP_SQL)
