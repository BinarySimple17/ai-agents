"""Детерминированный fingerprint и рендер снимка business-схемы (S11003, ADR-013).

Чистый домен без IO: одна канонизация среза используется и ingest-ом
(`make ingest-schema`), и runtime-пробой свежести (`PgCatalogRevision`), поэтому
одинаковый набор колонок даёт одинаковый `revision_hash` и одинаковый DDL
независимо от порядка строк SQL и момента времени.

В хэш входят `(table, position, column, type, nullable, description, table_description)` —
имена, типы и описания (колонок и таблицы) нормализуются; `description` из
`col_description`, `table_description` из `obj_description` входят, чтобы
изменение только комментария обновляло снимок (R8 S11003, R3 S11014).
`taken_at`/FK/PK не входят. Точная форма `columns` JSONB — канон снимка (R1/R4):
`{"tables":[{"table", "description", "columns":[...]}]}`; DDL без `REFERENCES`,
табличное описание — строка `-- <описание>` перед `CREATE TABLE`.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

# Формат JSONB-снимка: {"tables": [{"table": str, "description": str|None, "columns": [...]}]}
_TABLES_KEY = "tables"
_TABLE_KEY = "table"
_COLUMNS_KEY = "columns"
_NAME_KEY = "name"
_TYPE_KEY = "type"
_NULLABLE_KEY = "nullable"
_POSITION_KEY = "position"
_DESCRIPTION_KEY = "description"


@dataclass(frozen=True, slots=True)
class SchemaColumn:
    """Колонка business-схемы в каноническом виде (без привязки к каталогу БД)."""

    table: str
    position: int
    name: str
    data_type: str
    nullable: bool
    description: str | None = None
    table_description: str | None = None


def _normalize_description(value: str | None) -> str | None:
    if value is None:
        return None
    normalized = " ".join(value.split())
    return normalized or None


def canonical_columns(columns: Iterable[SchemaColumn]) -> tuple[SchemaColumn, ...]:
    """Нормализация и детерминированная сортировка среза.

    Имена таблиц/колонок — `strip().lower()`; сортировка `(table, position, name)`;
    пустые имена отбрасываются (повреждённый срез не должен давать «пустой хэш» —
    пустой результат проверяет вызывающий адаптер).
    """
    normalized: list[SchemaColumn] = []
    for column in columns:
        table = column.table.strip().lower()
        name = column.name.strip().lower()
        if not table or not name:
            continue
        normalized.append(
            SchemaColumn(
                table=table,
                position=int(column.position),
                name=name,
                data_type=column.data_type.strip(),
                nullable=bool(column.nullable),
                description=_normalize_description(column.description),
                table_description=_normalize_description(column.table_description),
            )
        )
    normalized.sort(key=lambda column: (column.table, column.position, column.name))
    return tuple(normalized)


def schema_fingerprint(columns: Iterable[SchemaColumn]) -> str:
    """sha256 среза: `(table, position, column, type, nullable, description, table_description)`."""
    canonical = canonical_columns(columns)
    payload = [
        [
            column.table,
            column.position,
            column.name,
            column.data_type,
            column.nullable,
            column.description,
            column.table_description,
        ]
        for column in canonical
    ]
    encoded = json.dumps(payload, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def columns_document(columns: Iterable[SchemaColumn]) -> dict[str, list[dict]]:
    """JSONB-документ снимка `{"tables": [{"table", "description", "columns": [...]}]}`."""
    canonical = canonical_columns(columns)
    grouped: dict[str, list[dict]] = {}
    descriptions: dict[str, str | None] = {}
    for column in canonical:
        grouped.setdefault(column.table, []).append(
            {
                _NAME_KEY: column.name,
                _TYPE_KEY: column.data_type,
                _NULLABLE_KEY: column.nullable,
                _POSITION_KEY: column.position,
                _DESCRIPTION_KEY: column.description,
            }
        )
        if column.table not in descriptions or (
            descriptions[column.table] is None and column.table_description is not None
        ):
            descriptions[column.table] = column.table_description
    return {
        _TABLES_KEY: [
            {
                _TABLE_KEY: table,
                _DESCRIPTION_KEY: descriptions.get(table),
                _COLUMNS_KEY: table_columns,
            }
            for table, table_columns in sorted(grouped.items())
        ]
    }


def _ddl_column_line(column: dict) -> str:
    line = f"    {column[_NAME_KEY]} {column[_TYPE_KEY]}"
    if not column[_NULLABLE_KEY]:
        line += " NOT NULL"
    description = column.get(_DESCRIPTION_KEY)
    if description:
        line += f" -- {description}"
    return line


def render_ddl(columns: Iterable[SchemaColumn]) -> str:
    """Детерминированный DDL-рендер из среза: без FK/REFERENCES, с описаниями.

    Табличное описание — строка `-- <описание>` перед `CREATE TABLE` (R4 S11014);
    формат блока `CREATE TABLE T (\n...\n);` не меняется.
    """
    document = columns_document(columns)
    blocks: list[str] = []
    for entry in document[_TABLES_KEY]:
        table = entry[_TABLE_KEY]
        lines = [_ddl_column_line(column) for column in entry[_COLUMNS_KEY]]
        body = ",\n".join(lines)
        description = entry.get(_DESCRIPTION_KEY)
        prefix = f"-- {description}\n" if description else ""
        blocks.append(f"{prefix}CREATE TABLE {table} (\n{body}\n);")
    return "\n\n".join(blocks)


def table_names(columns: Sequence[SchemaColumn]) -> tuple[str, ...]:
    """Отсортированные канонические имена таблиц среза (для сводки ingest)."""
    return tuple(sorted({column.table for column in canonical_columns(columns)}))
