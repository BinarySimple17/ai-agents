"""Политика подавления source-комментариев (S90/BL-101; ADR-013 §4a.14).

Комментарий источника может упомянуть таблицу вне allowlist — guard
`check_declared_references` падает fail-closed на индексации, а строки снимка не
правятся (D-028). Ручная правка комментария на внешнем источнике может быть
недоступна. Политика — **control-таблица**, не Settings (адресация по данным
источника, прецеденты ADR-005/§4a.3 R3):

- одна строка = один подавляемый комментарий: таблица (`column_name IS NULL`,
  `kind='table_comment'`) или колонка (`kind='column_comment'`);
- `content_sha256` — пин точного текста: политика совпадает, только пока
  комментарий источника не изменился; смена текста возвращает fail-closed
  («подавляется конкретный комментарий, не таблица»);
- `reason`/`decided_by`/`decided_at` — аудит решения владельца (в индексаторе
  Tracer нет; evidence решения — поля строки + счётчик подавлений в выводе);
- уникальность — два partial index (таблица/колонка): повторная строка на тот же
  адрес запрещена, таблица и колонка не конфликтуют.

Default — fail-closed: пустая политика ничего не подавляет. Грантов агентным
ролям нет; пишет владелец (data-миграцией/сервисным DSN). Downgrade снимает
объект целиком (политика — конфигурация, не история).
"""

from alembic import op

revision = "ctrl_0012_source_suppressions"
down_revision = "ctrl_0011_fk_candidate_evidence"
branch_labels = None
depends_on = None

_CREATE_SQL = r"""
CREATE TABLE agent_source_suppressions (
    suppression_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    ds_id          text NOT NULL,
    schema_name    text NOT NULL DEFAULT 'public',
    table_name     text NOT NULL,
    column_name    text,
    kind           text NOT NULL,
    content_sha256 text NOT NULL,
    reason         text NOT NULL,
    decided_by     text NOT NULL,
    decided_at     timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT ck_agent_source_suppressions_kind CHECK (
        kind IN ('table_comment', 'column_comment')
    ),
    CONSTRAINT ck_agent_source_suppressions_target CHECK (
        (kind = 'table_comment' AND column_name IS NULL)
        OR (kind = 'column_comment' AND column_name IS NOT NULL)
    ),
    CONSTRAINT ck_agent_source_suppressions_digest CHECK (
        content_sha256 ~ '^[0-9a-f]{64}$'
    ),
    CONSTRAINT ck_agent_source_suppressions_schema_format CHECK (
        schema_name ~ '^[a-z_][a-z0-9_]*$'
    ),
    CONSTRAINT ck_agent_source_suppressions_identity_text CHECK (
        ds_id <> '' AND table_name <> '' AND reason <> '' AND decided_by <> ''
    )
);

-- Один подавляемый комментарий на адрес: таблица и колонка — независимые
-- пространства (partial index: NULL в уникальности иначе не ловится).
CREATE UNIQUE INDEX uq_agent_source_suppressions_table
    ON agent_source_suppressions (ds_id, schema_name, table_name)
    WHERE column_name IS NULL;

CREATE UNIQUE INDEX uq_agent_source_suppressions_column
    ON agent_source_suppressions (ds_id, schema_name, table_name, column_name)
    WHERE column_name IS NOT NULL;
"""

_DROP_SQL = r"""
DROP TABLE IF EXISTS agent_source_suppressions;
"""

_COMMENT_SQL = r"""
COMMENT ON TABLE agent_source_suppressions IS
    'Политика подавления source-комментариев (BL-101): конкретный текст, default fail-closed';
COMMENT ON COLUMN agent_source_suppressions.content_sha256 IS
    'sha256 точного текста комментария: смена текста источника снимает подавление';
"""


def upgrade() -> None:
    op.execute(_CREATE_SQL)
    op.execute(_COMMENT_SQL)


def downgrade() -> None:
    op.execute(_DROP_SQL)
