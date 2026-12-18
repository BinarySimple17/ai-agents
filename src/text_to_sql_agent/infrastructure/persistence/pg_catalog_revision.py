"""Адаптер `CatalogRevision` — fingerprint живой business-схемы (S11003, ADR-013).

Проба и ingest читают **один и тот же срез** `information_schema.columns` по
`public` под read-only ролью `agent_ro` (AGENT_RO_DSN): GRANT-дрейфт меняет
видимый срез → fingerprint, поэтому отдельная привилегий-компонента не нужна
(R2 ARCH-GATE S11003). `format_type` даёт точный тип колонки (precision/scale
`numeric(12,2)` и длина `varchar(n)` входят в срез), `col_description` —
описание для DDL-документа (в хэш не входит, см. `domain.schema_fingerprint`).

Сбой подключения/пустой срез → `RightsUnavailableError` (fail-closed, S00-8);
сырой текст ошибки сокращается, DSN/пароли не печатаются.
"""

from __future__ import annotations

import psycopg

from text_to_sql_agent.application.ports.catalog_revision import (
    RightsUnavailableError,
)
from text_to_sql_agent.application.ports.sql_executor import CONNECT_TIMEOUT_S
from text_to_sql_agent.domain.schema_fingerprint import (
    SchemaColumn,
    canonical_columns,
    schema_fingerprint,
)

_ERROR_MESSAGE_MAX_CHARS = 300

# Срез колонок business-схемы: только то, что видит agent_ro (information_schema
# фильтруется привилегиями), public, базовые/видимые колонки (attnum > 0).
_SLICE_SQL = """
SELECT c.table_name,
       c.ordinal_position,
       c.column_name,
       pg_catalog.format_type(a.atttypid, a.atttypmod) AS data_type,
       (c.is_nullable = 'YES') AS nullable,
       pg_catalog.col_description(a.attrelid, a.attnum) AS description
FROM information_schema.columns c
JOIN pg_catalog.pg_class cls
  ON cls.relname = c.table_name
 AND cls.relnamespace = 'public'::regnamespace
JOIN pg_catalog.pg_attribute a
  ON a.attrelid = cls.oid
 AND a.attname = c.column_name
 AND a.attnum > 0
 AND NOT a.attisdropped
WHERE c.table_schema = 'public'
ORDER BY c.table_name, c.ordinal_position
"""


def _shorten(message: str) -> str:
    normalized = " ".join(message.split())
    if len(normalized) <= _ERROR_MESSAGE_MAX_CHARS:
        return normalized
    return normalized[: _ERROR_MESSAGE_MAX_CHARS - 1] + "…"


class PgCatalogRevision:
    """`CatalogRevision` поверх живого business-среза под `AGENT_RO_DSN`."""

    def __init__(self, agent_ro_dsn: str) -> None:
        self._agent_ro_dsn = agent_ro_dsn

    def collect(self) -> tuple[SchemaColumn, ...]:
        """Канонизированный срез для ingest-а и fingerprint-пробы."""
        try:
            with psycopg.connect(self._agent_ro_dsn, connect_timeout=CONNECT_TIMEOUT_S) as conn:
                rows = conn.execute(_SLICE_SQL).fetchall()
        except psycopg.Error as exc:
            raise RightsUnavailableError(
                f"business-схема недоступна для ревизии: {_shorten(str(exc))}"
            ) from exc
        columns = canonical_columns(
            SchemaColumn(
                table=str(row[0]),
                position=int(row[1]),
                name=str(row[2]),
                data_type=str(row[3]),
                nullable=bool(row[4]),
                description=str(row[5]) if row[5] is not None else None,
            )
            for row in rows
        )
        if not columns:
            raise RightsUnavailableError(
                "business-схема пуста: information_schema.columns под agent_ro не вернул колонок "
                "(проверьте GRANT SELECT на бизнес-таблицы)"
            )
        return columns

    def revision(self) -> str:
        return schema_fingerprint(self.collect())
