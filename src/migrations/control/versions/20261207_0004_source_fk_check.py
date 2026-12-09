"""Форма FK-строк снимка: уточнение CHECK по итогам ревью S77 (ADR-013 §4a.3).

Ревью S77 (Important): `ck_agent_source_constraints_fk_refs` из `ctrl_0003`
допускал FK-строку без `referenced_columns`, а actions не запрещались у не-FK.
Такие строки — вход очереди FK-кандидатов 2.4 (S79): битая FK-строка всплыла бы
уже в ingest/планировщике. Форма фиксируется DDL, а не дисциплиной ingest.

Применённая `ctrl_0003` не правится (D-028) — уточнение новой ревизией. Обе
композитные проверки заменяются одной `ck_agent_source_constraints_fk_shape`:

- `constraint_type = 'f'`: `referenced_table`, `referenced_columns`, `on_delete`,
  `on_update` — NOT NULL;
- прочие типы (`p|u|c`): все FK-поля и actions — NULL.

Downgrade возвращает прежние две проверки (`fk_refs`, `fk_actions`).
"""

from alembic import op

revision = "ctrl_0004_source_fk_check"
down_revision = "ctrl_0003_source_snapshot"
branch_labels = None
depends_on = None

_FK_SHAPE_CONSTRAINT = "ck_agent_source_constraints_fk_shape"

_OLD_FK_REFS_CONSTRAINT = "ck_agent_source_constraints_fk_refs"
_OLD_FK_ACTIONS_CONSTRAINT = "ck_agent_source_constraints_fk_actions"

_ADD_STRICT_SHAPE_SQL = r"""
ALTER TABLE agent_source_constraints
    DROP CONSTRAINT ck_agent_source_constraints_fk_refs,
    DROP CONSTRAINT ck_agent_source_constraints_fk_actions,
    ADD CONSTRAINT ck_agent_source_constraints_fk_shape CHECK (
        (constraint_type = 'f'
            AND referenced_table IS NOT NULL
            AND referenced_columns IS NOT NULL
            AND on_delete IS NOT NULL
            AND on_update IS NOT NULL)
        OR (constraint_type <> 'f'
            AND referenced_table IS NULL
            AND referenced_columns IS NULL
            AND on_delete IS NULL
            AND on_update IS NULL)
    )
"""

_RESTORE_OLD_SHAPE_SQL = r"""
ALTER TABLE agent_source_constraints
    DROP CONSTRAINT ck_agent_source_constraints_fk_shape,
    ADD CONSTRAINT ck_agent_source_constraints_fk_refs CHECK (
        (constraint_type = 'f' AND referenced_table IS NOT NULL)
        OR (constraint_type <> 'f' AND referenced_table IS NULL
            AND referenced_columns IS NULL)
    ),
    ADD CONSTRAINT ck_agent_source_constraints_fk_actions CHECK (
        constraint_type <> 'f' OR (on_delete IS NOT NULL AND on_update IS NOT NULL)
    )
"""


def upgrade() -> None:
    op.execute(_ADD_STRICT_SHAPE_SQL)
    op.execute(
        f"COMMENT ON CONSTRAINT {_FK_SHAPE_CONSTRAINT} ON agent_source_constraints IS "
        "'FK-строка требует referenced_columns/on_delete/on_update; не-FK — NULL (S77 review)'"
    )


def downgrade() -> None:
    op.execute(_RESTORE_OLD_SHAPE_SQL)
