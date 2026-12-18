"""Детерминированный fingerprint и рендер снимка business-схемы (S11003, ADR-013).

Чистый домен без IO: одна канонизация среза используется и ingest-ом
(`make ingest-schema`), и runtime-пробой свежести (`PgCatalogRevision`), поэтому
одинаковый набор колонок даёт одинаковый `revision_hash` и одинаковый DDL
независимо от порядка строк SQL и момента времени.

В хэш входят `(table, position, column, type, nullable, description)` — имена,
типы и описания нормализуются; `description` (из `COMMENT ON`/`col_description`)
входит, чтобы изменение только комментария обновляло снимок (уточнение R8
ревью S11003). `taken_at`/FK/PK не входят. Точная форма `columns` JSONB и DDL —
канон снимка (R1): без `REFERENCES`, чтобы DDL-док не проносил имена чужих
таблиц мимо ACL-фильтра.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

# Формат JSONB-снимка: {"tables": [{"table": str, "columns": [...]}]}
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
        description = (
            " ".join(column.description.split()) if column.description is not None else None
        )
        normalized.append(
            SchemaColumn(
                table=table,
                position=int(column.position),
                name=name,
                data_type=column.data_type.strip(),
                nullable=bool(column.nullable),
                description=description or None,
            )
        )
    normalized.sort(key=lambda column: (column.table, column.position, column.name))
    return tuple(normalized)


def schema_fingerprint(columns: Iterable[SchemaColumn]) -> str:
    """sha256 среза: кортежи `(table, position, column, type, nullable, description)`."""
    canonical = canonical_columns(columns)
    payload = [
        [
            column.table,
            column.position,
            column.name,
            column.data_type,
            column.nullable,
            column.description,
        ]
        for column in canonical
    ]
    encoded = json.dumps(payload, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def columns_document(columns: Iterable[SchemaColumn]) -> dict[str, list[dict]]:
    """JSONB-документ снимка `{"tables": [{"table", "columns": [...]}]}`."""
    canonical = canonical_columns(columns)
    grouped: dict[str, list[dict]] = {}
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
    return {
        _TABLES_KEY: [
            {_TABLE_KEY: table, _COLUMNS_KEY: table_columns}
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
    """Детерминированный DDL-рендер из среза: без FK/REFERENCES, с описаниями."""
    document = columns_document(columns)
    blocks: list[str] = []
    for entry in document[_TABLES_KEY]:
        table = entry[_TABLE_KEY]
        lines = [_ddl_column_line(column) for column in entry[_COLUMNS_KEY]]
        body = ",\n".join(lines)
        blocks.append(f"CREATE TABLE {table} (\n{body}\n);")
    return "\n\n".join(blocks)


def table_names(columns: Sequence[SchemaColumn]) -> tuple[str, ...]:
    """Отсортированные канонические имена таблиц среза (для сводки ingest)."""
    return tuple(sorted({column.table for column in canonical_columns(columns)}))
