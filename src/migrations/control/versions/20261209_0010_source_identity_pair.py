"""Уточнение пары identity в снимке: `is_identity IS NULL` + генерация (S89, ревью I-1).

`ctrl_0009` добавил CHECK-и формы identity, но их композиция пропускала
противоречивую строку `is_identity IS NULL AND identity_generation = 'ALWAYS'`:
`NULL IS NOT FALSE` в PostgreSQL = TRUE, поэтому проверка
`is_identity IS NOT FALSE OR identity_generation IS NULL` её не ловила. Строка
v1-снимка — это `NULL/NULL` (обе колонки), а не «NULL-флаг + генерация»;
рендер такую строку молча игнорировал бы (генерация без флага identity).
Применённая `ctrl_0009` не правится (D-028) — уточнение новой ревизией.

Новая пара CHECK (значения форм остаются в
`ck_agent_source_columns_identity_generation`):

- `is_identity IS TRUE` → `identity_generation NOT NULL`;
- `is_identity` FALSE или NULL (строка v1) → `identity_generation IS NULL`.

Downgrade возвращает две проверки `ctrl_0009` (историческая форма).
"""

from alembic import op

revision = "ctrl_0010_source_identity_pair"
down_revision = "ctrl_0009_snapshot_ddl_fidelity"
branch_labels = None
depends_on = None

_STRICT_PAIR_SQL = r"""
ALTER TABLE agent_source_columns
    DROP CONSTRAINT ck_agent_source_columns_identity_requires_generation,
    DROP CONSTRAINT ck_agent_source_columns_generation_requires_identity,
    ADD CONSTRAINT ck_agent_source_columns_identity_pair CHECK (
        (is_identity IS TRUE AND identity_generation IS NOT NULL)
        OR (is_identity IS NOT TRUE AND identity_generation IS NULL)
    )
"""

_COMMENT_SQL = r"""
COMMENT ON CONSTRAINT ck_agent_source_columns_identity_pair ON agent_source_columns IS
    'Флаг identity и форма генерации — строго парой; NULL/NULL — строка снимка v1 (S89)'
"""

_RESTORE_CTRL_0009_SQL = r"""
ALTER TABLE agent_source_columns
    DROP CONSTRAINT ck_agent_source_columns_identity_pair,
    ADD CONSTRAINT ck_agent_source_columns_identity_requires_generation CHECK (
        is_identity IS NOT TRUE OR identity_generation IS NOT NULL
    ),
    ADD CONSTRAINT ck_agent_source_columns_generation_requires_identity CHECK (
        is_identity IS NOT FALSE OR identity_generation IS NULL
    )
"""


def upgrade() -> None:
    op.execute(_STRICT_PAIR_SQL)
    op.execute(_COMMENT_SQL)


def downgrade() -> None:
    op.execute(_RESTORE_CTRL_0009_SQL)
