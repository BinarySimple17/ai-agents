"""Снимок каталога источника и кураторские описания (S77/BL-067 2.1, ADR-013 §4a.3).

Волна 2 `SourceCatalog`: рантайм читает метаданные источника из снимка в control
plane, а не живой интроспекцией на каждом запросе (ADR-011: импорт метаданных,
research §9 2.1). Эта ревизия создаёт только DDL; интроспекция, ingest, FK-очередь,
DDL-доки и reconciliation — S78–S82.

Рулинги ARCH-GATE S77 (ADR-013 §4a.3):

- R1 — плоскость control (``agent_``-объекты в control-истории), ``agent_ro``
  грантов не получает; связь с ``agent_data_sources`` — логическая (скоуп ingest),
  не FK: у реестра нет ключа ``(ds_id, schema_name)``.
- R2 — текущий снимок — флаг ``is_current`` + частичный уникальный индекс
  на ``(ds_id, schema_name)``; снимки хранятся все (append-only): S82 сравнивает
  дрейф с предыдущим, прунинг — не в V6.
- R3 — кураторские описания живут отдельно от снимка (без ``snapshot_id``) и
  переживают ingest; уникальность — два частичных индекса, потому что NULL
  в PostgreSQL не уникален (обычный PK/UNIQUE допустил бы дубли описаний таблицы).
- R4 — planner: только SELECT на снимок/таблицы/колонки/описания; ``constraints``
  planner не грантована (нужна офлайн-докам/ревью S80/S82); запись — сервисный
  DSN (владелец схемы, прецедент W1 S06).
- R5 — CHECK на статусы/типы/действия FK; ``text[]`` сохраняют порядок ключа;
  ``revision`` непустой fingerprint ``CatalogRevision``.
- V1 — уникальность ревизии — частичная (``WHERE status='complete'``): перезапуск
  после ``incomplete|error`` не блокируется, неудачные строки остаются для диагностики.

Бизнес-данные и PII в снимок не попадают — только метаданные (имена/типы/ключи/
комментарии). Применённые ревизии не правятся (D-028): изменения — новой ревизией.
"""

from alembic import op

revision = "ctrl_0003_source_snapshot"
down_revision = "ctrl_0002_registry_connections"
branch_labels = None
depends_on = None

_SOURCE_SNAPSHOT_DDL_SQL = r"""
-- === Снимок метаданных источника (control plane, SourceCatalog) ===
CREATE TABLE agent_source_snapshots (
    snapshot_id    bigserial PRIMARY KEY,
    ds_id          text NOT NULL,
    schema_name    text NOT NULL DEFAULT 'public',
    revision       text NOT NULL,
    taken_at       timestamptz NOT NULL DEFAULT now(),
    status         text NOT NULL,
    reconciliation jsonb,
    is_current     boolean NOT NULL DEFAULT false,
    CONSTRAINT ck_agent_source_snapshots_status
        CHECK (status IN ('complete', 'incomplete', 'error')),
    CONSTRAINT ck_agent_source_snapshots_revision_nonempty
        CHECK (revision <> ''),
    CONSTRAINT ck_agent_source_snapshots_schema_format
        CHECK (schema_name ~ '^[a-z_][a-z0-9_]*$'),
    -- Текущим может быть только успешный снимок: иначе читатели S80–S82
    -- получат неполный каталог под видом текущего (R2).
    CONSTRAINT ck_agent_source_snapshots_current_complete
        CHECK (NOT is_current OR status = 'complete')
);

-- Один текущий снимок на (ds_id, schema_name): второй «текущий» дал бы
-- недетерминированное чтение (R2).
CREATE UNIQUE INDEX uq_agent_source_snapshots_current
    ON agent_source_snapshots (ds_id, schema_name)
    WHERE is_current;

-- V1: перезапуск ingest после incomplete/error не блокируется — уникальна
-- только успешная ревизия (failed-строки остаются для диагностики).
CREATE UNIQUE INDEX uq_agent_source_snapshots_complete_revision
    ON agent_source_snapshots (ds_id, schema_name, revision)
    WHERE status = 'complete';

CREATE INDEX ix_agent_source_snapshots_ds_taken
    ON agent_source_snapshots (ds_id, schema_name, taken_at DESC);

CREATE TABLE agent_source_tables (
    snapshot_id bigint NOT NULL
        REFERENCES agent_source_snapshots (snapshot_id) ON DELETE CASCADE,
    table_name  text NOT NULL,
    comment     text,
    PRIMARY KEY (snapshot_id, table_name)
);

CREATE TABLE agent_source_columns (
    snapshot_id      bigint NOT NULL,
    table_name       text NOT NULL,
    column_name      text NOT NULL,
    ordinal_position integer NOT NULL,
    data_type        text NOT NULL,
    is_nullable      boolean NOT NULL,
    column_default   text,
    comment          text,
    PRIMARY KEY (snapshot_id, table_name, column_name),
    CONSTRAINT ck_agent_source_columns_ordinal CHECK (ordinal_position > 0),
    FOREIGN KEY (snapshot_id, table_name)
        REFERENCES agent_source_tables (snapshot_id, table_name) ON DELETE CASCADE
);

-- Ключи и FK источника — источник очереди FK-кандидатов (2.4, S79).
CREATE TABLE agent_source_constraints (
    snapshot_id        bigint NOT NULL,
    table_name         text NOT NULL,
    constraint_name    text NOT NULL,
    constraint_type    char(1) NOT NULL,
    columns            text[] NOT NULL,
    referenced_table   text,
    referenced_columns text[],
    on_delete          char(1),
    on_update          char(1),
    PRIMARY KEY (snapshot_id, table_name, constraint_name),
    CONSTRAINT ck_agent_source_constraints_type
        CHECK (constraint_type IN ('p', 'u', 'f', 'c')),
    -- Коды pg_catalog: a=NO ACTION, r=RESTRICT, c=CASCADE, n=SET NULL, d=SET DEFAULT.
    CONSTRAINT ck_agent_source_constraints_actions
        CHECK ((on_delete IS NULL OR on_delete IN ('a', 'r', 'c', 'n', 'd'))
           AND (on_update IS NULL OR on_update IN ('a', 'r', 'c', 'n', 'd'))),
    CONSTRAINT ck_agent_source_constraints_fk_refs
        CHECK ((constraint_type = 'f' AND referenced_table IS NOT NULL)
            OR (constraint_type <> 'f' AND referenced_table IS NULL
                AND referenced_columns IS NULL)),
    CONSTRAINT ck_agent_source_constraints_fk_actions
        CHECK (constraint_type <> 'f' OR (on_delete IS NOT NULL AND on_update IS NOT NULL)),
    FOREIGN KEY (snapshot_id, table_name)
        REFERENCES agent_source_tables (snapshot_id, table_name) ON DELETE CASCADE
);

-- === Кураторский слой описаний (R3): вне снимка, переживает ingest ===
-- column_name IS NULL — описание таблицы; иначе — описание колонки.
CREATE TABLE agent_source_descriptions (
    ds_id       text NOT NULL,
    schema_name text NOT NULL DEFAULT 'public',
    table_name  text NOT NULL,
    column_name text,
    description text NOT NULL,
    CONSTRAINT ck_agent_source_descriptions_schema_format
        CHECK (schema_name ~ '^[a-z_][a-z0-9_]*$'),
    CONSTRAINT ck_agent_source_descriptions_nonempty
        CHECK (description <> ''),
    CONSTRAINT ck_agent_source_descriptions_column_nonempty
        CHECK (column_name IS NULL OR column_name <> '')
);

CREATE UNIQUE INDEX uq_agent_source_descriptions_table
    ON agent_source_descriptions (ds_id, schema_name, table_name)
    WHERE column_name IS NULL;

CREATE UNIQUE INDEX uq_agent_source_descriptions_column
    ON agent_source_descriptions (ds_id, schema_name, table_name, column_name)
    WHERE column_name IS NOT NULL;
"""

_SOURCE_SNAPSHOT_GRANTS_SQL = r"""
-- Planner читает снимок (SourceCatalog); constraints — только офлайн-доки (R4).
GRANT SELECT ON agent_source_snapshots, agent_source_tables, agent_source_columns,
    agent_source_descriptions TO agent_planner;
"""

_SOURCE_SNAPSHOT_COMMENTS_SQL = r"""
COMMENT ON TABLE agent_source_snapshots IS
    'Снимок метаданных источника (control plane, SourceCatalog); бизнес-строк и PII нет';
COMMENT ON COLUMN agent_source_snapshots.revision IS
    'Fingerprint схемы (CatalogRevision); меняется при изменении схемы/GRANT-дрейфе';
COMMENT ON COLUMN agent_source_snapshots.is_current IS
    'Текущий снимок на (ds_id, schema_name); partial unique; только status=complete';
COMMENT ON COLUMN agent_source_snapshots.reconciliation IS
    'Отчёт reconciliation объявлено/физика/гранты (резерв 2.1, заполняет S82)';

COMMENT ON TABLE agent_source_tables IS
    'Таблицы в снимке источника (метаданные, не бизнес-данные)';
COMMENT ON TABLE agent_source_columns IS
    'Колонки в снимке источника: тип/порядок/nullable/default/COMMENT ON';
COMMENT ON TABLE agent_source_constraints IS
    'Ключи и FK источника; planner не грантована (офлайн-доки S80/S82)';

COMMENT ON TABLE agent_source_descriptions IS
    'Кураторские описания таблиц/колонок; без snapshot_id — переживают ingest';
COMMENT ON COLUMN agent_source_descriptions.column_name IS
    'NULL — описание таблицы; иначе описание колонки (два partial unique)';
"""

_DROP_SQL = r"""
DROP TABLE IF EXISTS agent_source_constraints;
DROP TABLE IF EXISTS agent_source_columns;
DROP TABLE IF EXISTS agent_source_tables;
DROP TABLE IF EXISTS agent_source_snapshots;
DROP TABLE IF EXISTS agent_source_descriptions;
"""


def upgrade() -> None:
    op.execute(_SOURCE_SNAPSHOT_DDL_SQL)
    op.execute(_SOURCE_SNAPSHOT_GRANTS_SQL)
    op.execute(_SOURCE_SNAPSHOT_COMMENTS_SQL)


def downgrade() -> None:
    op.execute(_DROP_SQL)
