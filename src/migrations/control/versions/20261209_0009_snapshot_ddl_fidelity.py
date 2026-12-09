"""Точность DDL-снимка: typmod, identity и CHECK-предикаты (S89/BL-100/098).

Снимок `ctrl_0003` хранил `information_schema.columns.data_type` без typmod
(`numeric` вместо `numeric(12,2)`), не хранил identity и предикаты CHECK —
DDL-доки честно теряли точность (S80/R1, BL-100). Ревизия расширяет снимок
**аддитивно** (D-028: применённая `ctrl_0003` не правится):

- `agent_source_columns.type_modifier` — `pg_catalog.format_type(atttypid,
  atttypmod)`: тип с точностью/длиной (`numeric(12,2)`, `character varying(64)`);
  `data_type` НЕ подменяется — это вход семейств типов CI-гейта
  (`types_compatible`, ADR-006 §4.2);
- `is_identity`/`identity_generation` — `attidentity` (`a` → `ALWAYS`,
  `d` → `BY DEFAULT`), для рендера `GENERATED … AS IDENTITY`;
- `agent_source_constraints.definition` — `pg_get_constraintdef` только для
  `contype='c'` (CHECK); FK/UNIQUE рендерятся иначе (§4a.13 R4).

Все колонки nullable: строки старых снимков читаются как раньше (D-028),
ревизия снимка меняется (`v1:` → `v2:`), ingest обязателен в той же волне.
Гранты не меняются: SELECT у planner табличный — новые колонки наследуются.

Downgrade снимает колонки с их CHECK; строки снимка не переписываются.
"""

from alembic import op

revision = "ctrl_0009_snapshot_ddl_fidelity"
# Родитель усечён до ≤32 символов (varchar alembic_version) — как в ctrl_0008.
down_revision = "ctrl_0008_edge_activation_hard"
branch_labels = None
depends_on = None

_ADD_FIDELITY_SQL = r"""
-- type_modifier — format_type(atttypid, atttypmod): полный тип с типмодом.
-- NULL — строка старого снимка (v1) или тип без модификатора при дефекте.
ALTER TABLE agent_source_columns
    ADD COLUMN type_modifier text,
    ADD COLUMN is_identity boolean,
    ADD COLUMN identity_generation text;

-- identity-форма: генерация только со флагом; ALWAYS/BY DEFAULT — две формы PG.
ALTER TABLE agent_source_columns
    ADD CONSTRAINT ck_agent_source_columns_identity_generation CHECK (
        identity_generation IS NULL
        OR identity_generation IN ('ALWAYS', 'BY DEFAULT')
    ),
    ADD CONSTRAINT ck_agent_source_columns_identity_requires_generation CHECK (
        is_identity IS NOT TRUE OR identity_generation IS NOT NULL
    ),
    ADD CONSTRAINT ck_agent_source_columns_generation_requires_identity CHECK (
        is_identity IS NOT FALSE OR identity_generation IS NULL
    );

-- Предикат CHECK-ограничения источника (pg_get_constraintdef) — только для
-- contype='c'; прочие типы рендерятся из ключевых колонок/не отдаются (R4).
ALTER TABLE agent_source_constraints
    ADD COLUMN definition text;

ALTER TABLE agent_source_constraints
    ADD CONSTRAINT ck_agent_source_constraints_definition_check CHECK (
        definition IS NULL OR constraint_type = 'c'
    );
"""

_COMMENTS_SQL = r"""
COMMENT ON COLUMN agent_source_columns.type_modifier IS
    'Тип с typmod (pg_catalog.format_type); data_type остаётся базовым — вход CI-семейств';
COMMENT ON COLUMN agent_source_columns.is_identity IS
    'Колонка GENERATED … AS IDENTITY (pg_attribute.attidentity непуст); NULL — старый снимок v1';
COMMENT ON COLUMN agent_source_columns.identity_generation IS
    'ALWAYS | BY DEFAULT; NULL — не identity или старый снимок v1';
COMMENT ON COLUMN agent_source_constraints.definition IS
    'pg_get_constraintdef для CHECK (contype=c); недоверенный текст источника, не FK';
"""

_DROP_FIDELITY_SQL = r"""
ALTER TABLE agent_source_constraints
    DROP CONSTRAINT IF EXISTS ck_agent_source_constraints_definition_check,
    DROP COLUMN IF EXISTS definition;

ALTER TABLE agent_source_columns
    DROP CONSTRAINT IF EXISTS ck_agent_source_columns_generation_requires_identity,
    DROP CONSTRAINT IF EXISTS ck_agent_source_columns_identity_requires_generation,
    DROP CONSTRAINT IF EXISTS ck_agent_source_columns_identity_generation,
    DROP COLUMN IF EXISTS type_modifier,
    DROP COLUMN IF EXISTS is_identity,
    DROP COLUMN IF EXISTS identity_generation;
"""


def upgrade() -> None:
    op.execute(_ADD_FIDELITY_SQL)
    op.execute(_COMMENTS_SQL)


def downgrade() -> None:
    op.execute(_DROP_FIDELITY_SQL)
