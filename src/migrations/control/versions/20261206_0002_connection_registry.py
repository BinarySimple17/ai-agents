"""Реестр подключений: conn_ref и schema_name (S74/BL-067 1.2, ADR-013 §4a.2).

`agent_data_sources` получает декларацию подключения (ADR-011, план v6 §2.2):

- ``conn_ref`` — имя env-переменной канала исполнения data plane (например,
  ``AGENT_RO_DSN``), не DSN и не пароль: секреты в БД не хранятся (план §2.2:131).
  Форма — CHECK ``^[A-Z][A-Z0-9_]*$``: URI-DSN и key=value-DSN невозможны по
  построению, а не по denylist'у (рулинг R2/R4 ARCH-GATE S74).
- ``schema_name`` — схема мира таблицы; скаляр, как ``agent_permissions.schema_name``
  и ``Settings.world_schema`` (рулинг R1). До волны 2 реестр — декларация:
  runtime-истина схемы остаётся ``Settings.world_schema``; читатель колонки
  появится в SourceCatalog и резолвит имя только через allowlist полей Settings
  (fail-closed, рулинг R3).

Ревизия — новая, поверх control baseline S73 (D-028): применённая
``ctrl_0001_baseline`` не правится. PG 17: ``ADD COLUMN … NOT NULL DEFAULT`` не
переписывает таблицу — backfill не нужен (рулинг R4).
"""

from alembic import op

revision = "ctrl_0002_registry_connections"
down_revision = "ctrl_0001_baseline"
branch_labels = None
depends_on = None

_CONN_REF_CONSTRAINT = "agent_data_sources_conn_ref_env_name"
_SCHEMA_NAME_CONSTRAINT = "agent_data_sources_schema_name_format"

# Комментарии — константы модуля: подставляются в DDL как литерал без входа извне.
_CONN_REF_COMMENT = (
    "Имя env-переменной канала исполнения data plane (не DSN/пароль); "
    "значение читает composition (волна 2)"
)
_SCHEMA_NAME_COMMENT = (
    "Схема мира таблицы; до волны 2 runtime-истина — Settings.world_schema (ruling R3 S74)"
)


def upgrade() -> None:
    op.execute(
        "ALTER TABLE agent_data_sources "
        "ADD COLUMN conn_ref text NOT NULL DEFAULT 'AGENT_RO_DSN', "
        "ADD COLUMN schema_name text NOT NULL DEFAULT 'public'"
    )
    op.execute(
        f"ALTER TABLE agent_data_sources ADD CONSTRAINT {_CONN_REF_CONSTRAINT} "
        "CHECK (conn_ref ~ '^[A-Z][A-Z0-9_]*$')"
    )
    op.execute(
        f"ALTER TABLE agent_data_sources ADD CONSTRAINT {_SCHEMA_NAME_CONSTRAINT} "
        "CHECK (schema_name ~ '^[a-z_][a-z0-9_]*$')"
    )
    op.execute(f"COMMENT ON COLUMN agent_data_sources.conn_ref IS '{_CONN_REF_COMMENT}'")
    op.execute(f"COMMENT ON COLUMN agent_data_sources.schema_name IS '{_SCHEMA_NAME_COMMENT}'")


def downgrade() -> None:
    op.execute(
        "ALTER TABLE agent_data_sources "
        "DROP COLUMN IF EXISTS schema_name, "
        "DROP COLUMN IF EXISTS conn_ref"
    )
