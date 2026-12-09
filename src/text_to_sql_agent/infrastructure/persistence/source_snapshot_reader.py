"""Читатель текущего снимка каталога источника (S80/BL-067 2.5).

DDL-доки индексатора строятся по снимку control plane, а не по файлу миграции
(ADR-013 §4a.6): на внешнем источнике файла миграции нет, а «две истины» схемы
разъедутся. Читатель — рядом с писателем S79; соединение — сервисный
`POSTGRES_DSN` (владелец control-объектов), в обеих топологиях контрольная
плоскость одна (ADR-013 §4.1). Runtime-каталог (S81) читает тот же снимок
под planner-DSN, снимка на data plane нет.

Рулинги ARCH-GATE S80 (R5/R6):

- **R5 — слои.** SQL и скобка read-only транзакции — здесь; DSN — в composition;
  вывод и коды выхода — в `apps/index_knowledge.py`. Нового порта нет
  (прецеденты S76/R1, S78/R2). DTO снимка — те же, что у писателя/интроспектора
  (`source_introspector`): поле в поле колонкам `ctrl_0003` (+ аддитивные
  `ctrl_0009`: typmod/identity/CHECK; строки v1 читаются с NULL/False).
- **R6 — fail-closed.** «Нет текущего снимка», «снимок без таблиц/колонок» и
  «таблица реестра отсутствует в снимке» — разные ошибки с подсказкой
  `make ingest-source-catalog`; пустой мир под них не маскируется.
- **Транзакция.** Одна `READ ONLY REPEATABLE READ` на чтение: `snapshot_id`
  резолвится отдельным запросом до детей, чтобы «нет строки» не смешивалось
  с «пустым снимком». Сбой — только sqlstate/класс, без host/user из `str(exc)`.
"""

from collections.abc import Iterable
from dataclasses import dataclass

import psycopg
from psycopg import sql as pgsql

from text_to_sql_agent.application.ports.sql_executor import CONNECT_TIMEOUT_S, STATEMENT_TIMEOUT_S
from text_to_sql_agent.infrastructure.persistence.source_introspector import (
    SourceColumn,
    SourceConstraint,
    SourceTable,
)

_SNAPSHOT_SQL = "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"

_CURRENT_SNAPSHOT_SQL = (
    "SELECT snapshot_id, revision FROM agent_source_snapshots "
    "WHERE ds_id = %s AND schema_name = %s AND is_current"
)

_TABLES_SQL = (
    "SELECT table_name, comment FROM agent_source_tables WHERE snapshot_id = %s ORDER BY table_name"
)

_COLUMNS_SQL = (
    "SELECT table_name, column_name, ordinal_position, data_type, is_nullable, "
    "column_default, comment, type_modifier, is_identity, identity_generation "
    "FROM agent_source_columns "
    "WHERE snapshot_id = %s ORDER BY table_name, ordinal_position"
)

_CONSTRAINTS_SQL = (
    "SELECT table_name, constraint_name, constraint_type, columns, referenced_table, "
    "referenced_columns, on_delete, on_update, definition FROM agent_source_constraints "
    "WHERE snapshot_id = %s ORDER BY table_name, constraint_name"
)

# Описания — вне снимка (R3 ctrl_0003): читаются по реестровому ключу
# `(ds_id, schema_name)`, переживают ingest; column_name NULL — таблица.
_DESCRIPTIONS_SQL = (
    "SELECT table_name, column_name, description FROM agent_source_descriptions "
    "WHERE ds_id = %s AND schema_name = %s ORDER BY table_name, column_name NULLS FIRST"
)

# Политика подавления source-комментариев (S90/BL-101): control-таблица, читается
# в той же транзакции, что описания; default fail-closed — пустая политика.
_SUPPRESSIONS_SQL = (
    "SELECT table_name, column_name, kind, content_sha256 FROM agent_source_suppressions "
    "WHERE ds_id = %s AND schema_name = %s ORDER BY table_name, column_name NULLS FIRST"
)

_MS_PER_SECOND = 1000


class SourceSnapshotReadError(RuntimeError):
    """Текущий снимок не прочитан; текст безопасен (без DSN/host/user)."""


class SourceSnapshotMissingError(SourceSnapshotReadError):
    """На объявленный скоуп нет текущего снимка — нужен ingest."""


class SourceSnapshotEmptyError(SourceSnapshotReadError):
    """Снимок пуст/неполон или отстал от реестра — дефект ingest/стыка."""


@dataclass(frozen=True, slots=True)
class SourceDescription:
    """Кураторское описание: `column_name is None` — описание таблицы."""

    table_name: str
    column_name: str | None
    description: str


@dataclass(frozen=True, slots=True)
class SourceSuppression:
    """Подавление source-комментария (S90/BL-101): адрес + `kind` + sha256 текста."""

    table_name: str
    column_name: str | None
    kind: str
    content_sha256: str


@dataclass(frozen=True, slots=True)
class SourceSnapshot:
    """Текущий снимок одного скоупа + описания и политика комментариев (вне снимка)."""

    ds_id: str
    schema_name: str
    snapshot_id: int
    revision: str
    tables: tuple[SourceTable, ...]
    descriptions: tuple[SourceDescription, ...]
    suppressions: tuple[SourceSuppression, ...] = ()

    def table(self, name: str) -> SourceTable | None:
        for table in self.tables:
            if table.name == name:
                return table
        return None

    def suppression_for(
        self, table_name: str, column_name: str | None = None
    ) -> SourceSuppression | None:
        """Политика для комментария таблицы (`column_name=None`) или колонки."""
        kind = "table_comment" if column_name is None else "column_comment"
        for item in self.suppressions:
            if (
                item.table_name == table_name
                and item.column_name == column_name
                and item.kind == kind
            ):
                return item
        return None

    def description_for(self, table_name: str, column_name: str | None = None) -> str | None:
        """Описание таблицы (`column_name=None`) или колонки; partial unique — единственное."""
        for item in self.descriptions:
            if item.table_name == table_name and item.column_name == column_name:
                return item.description
        return None


def _error_reason(exc: psycopg.Error) -> str:
    """Безопасная причина сбоя: sqlstate/класс, без host/user из `str(exc)`."""
    sqlstate = getattr(exc, "sqlstate", None) or "unknown"
    return f"sqlstate={sqlstate}, {type(exc).__name__}"


def _text_or_none(value: object) -> str | None:
    text = str(value) if value is not None else ""
    return text if text else None


def _columns_tuple(value: Iterable[object] | None) -> tuple[str, ...] | None:
    if value is None:
        return None
    return tuple(str(item) for item in value)


class PgSourceSnapshotReader:
    """Читает текущий снимок скоупа из control plane одной read-only транзакцией."""

    def __init__(
        self,
        dsn: str,
        *,
        connect_timeout_s: float = CONNECT_TIMEOUT_S,
        statement_timeout_s: float = STATEMENT_TIMEOUT_S,
    ) -> None:
        self._dsn = dsn
        self._connect_timeout_s = connect_timeout_s
        self._statement_timeout_s = statement_timeout_s

    def read_current(self, ds_id: str, schema_name: str, tables: Iterable[str]) -> SourceSnapshot:
        """Снимок объявленного скоупа; отсутствие/пустота/отставание — отказ (R6)."""
        schema = str(schema_name).strip().lower()
        requested = tuple(sorted({str(table).strip().lower() for table in tables if str(table)}))
        if not schema or not requested:
            raise SourceSnapshotEmptyError(
                "скоуп снимка пуст (schema/таблицы не заданы) — дефект стыка, не пустой мир"
            )
        try:
            with psycopg.connect(self._dsn, connect_timeout=self._connect_timeout_s) as conn:
                conn.execute(_SNAPSHOT_SQL)
                self._bound_statement_timeout(conn)
                header = conn.execute(_CURRENT_SNAPSHOT_SQL, (ds_id, schema)).fetchone()
                if header is None:
                    raise SourceSnapshotMissingError(
                        f"нет текущего снимка источника (ds_id={ds_id!r}, схема={schema!r}); "
                        "выполните `make ingest-source-catalog` — fallback на файл миграции снят"
                    )
                snapshot_id = int(header[0])
                revision = str(header[1])
                table_rows = conn.execute(_TABLES_SQL, (snapshot_id,)).fetchall()
                column_rows = conn.execute(_COLUMNS_SQL, (snapshot_id,)).fetchall()
                constraint_rows = conn.execute(_CONSTRAINTS_SQL, (snapshot_id,)).fetchall()
                description_rows = conn.execute(_DESCRIPTIONS_SQL, (ds_id, schema)).fetchall()
                suppression_rows = conn.execute(_SUPPRESSIONS_SQL, (ds_id, schema)).fetchall()
        except psycopg.Error as exc:
            raise SourceSnapshotReadError(
                f"снимок источника недоступен ({_error_reason(exc)})"
            ) from exc
        if not table_rows:
            raise SourceSnapshotEmptyError(
                f"текущий снимок {snapshot_id} не содержит таблиц — дефект ingest/стыка, "
                "не пустой мир; выполните `make ingest-source-catalog`"
            )
        tables_by_name = self._tables(table_rows, column_rows, constraint_rows)
        missing = [table for table in requested if table not in tables_by_name]
        if missing:
            raise SourceSnapshotEmptyError(
                f"снимок {snapshot_id} устарел относительно реестра: нет таблиц "
                f"{', '.join(missing)}; выполните `make ingest-source-catalog`"
            )
        for table_name in requested:
            if not tables_by_name[table_name].columns:
                raise SourceSnapshotEmptyError(
                    f"таблица {table_name!r} в снимке {snapshot_id} без колонок — "
                    "дефект ingest/стыка, не «пустая таблица»"
                )
        descriptions = tuple(
            SourceDescription(
                table_name=str(row[0]).strip().lower(),
                column_name=None if row[1] is None else str(row[1]).strip().lower(),
                description=str(row[2]),
            )
            for row in description_rows
        )
        suppressions = tuple(
            SourceSuppression(
                table_name=str(row[0]).strip().lower(),
                column_name=None if row[1] is None else str(row[1]).strip().lower(),
                kind=str(row[2]),
                content_sha256=str(row[3]),
            )
            for row in suppression_rows
        )
        return SourceSnapshot(
            ds_id=ds_id,
            schema_name=schema,
            snapshot_id=snapshot_id,
            revision=revision,
            tables=tuple(tables_by_name[table] for table in requested),
            descriptions=descriptions,
            suppressions=suppressions,
        )

    def read_current_any(self, ds_id: str, schema_name: str) -> SourceSnapshot | None:
        """Текущий снимок без требования полноты объявленного скоупа.

        Для reconciliation S82/R5: дрейф строится против предыдущего
        **complete**-снимка, в том числе если таблица реестра в нём отсутствует
        (это и есть дрейф). `descriptions` не читаются — кураторские описания
        вне снимка и к дрейфу схемы не относятся. `None` — текущего снимка нет.
        """
        schema = str(schema_name).strip().lower()
        if not schema:
            raise SourceSnapshotEmptyError("схема снимка не задана — дефект стыка")
        try:
            with psycopg.connect(self._dsn, connect_timeout=self._connect_timeout_s) as conn:
                conn.execute(_SNAPSHOT_SQL)
                self._bound_statement_timeout(conn)
                header = conn.execute(_CURRENT_SNAPSHOT_SQL, (ds_id, schema)).fetchone()
                if header is None:
                    return None
                snapshot_id = int(header[0])
                revision = str(header[1])
                table_rows = conn.execute(_TABLES_SQL, (snapshot_id,)).fetchall()
                column_rows = conn.execute(_COLUMNS_SQL, (snapshot_id,)).fetchall()
                constraint_rows = conn.execute(_CONSTRAINTS_SQL, (snapshot_id,)).fetchall()
        except psycopg.Error as exc:
            raise SourceSnapshotReadError(
                f"снимок источника недоступен ({_error_reason(exc)})"
            ) from exc
        tables_by_name = self._tables(table_rows, column_rows, constraint_rows)
        return SourceSnapshot(
            ds_id=ds_id,
            schema_name=schema,
            snapshot_id=snapshot_id,
            revision=revision,
            tables=tuple(tables_by_name[name] for name in sorted(tables_by_name)),
            descriptions=(),
            suppressions=(),
        )

    @staticmethod
    def _tables(
        table_rows: Iterable[tuple[object, ...]],
        column_rows: Iterable[tuple[object, ...]],
        constraint_rows: Iterable[tuple[object, ...]],
    ) -> dict[str, SourceTable]:
        comments = {str(row[0]).strip().lower(): _text_or_none(row[1]) for row in table_rows}
        columns: dict[str, list[SourceColumn]] = {}
        for row in column_rows:
            (
                table_name,
                column_name,
                ordinal,
                data_type,
                is_nullable,
                default,
                comment,
                type_modifier,
                is_identity,
                identity_generation,
            ) = row
            columns.setdefault(str(table_name).strip().lower(), []).append(
                SourceColumn(
                    name=str(column_name).strip().lower(),
                    ordinal_position=int(ordinal),
                    data_type=str(data_type),
                    is_nullable=bool(is_nullable),
                    column_default=_text_or_none(default),
                    comment=_text_or_none(comment),
                    # S89: у строк v1 колонки NULL — рендер откатывается на data_type.
                    type_modifier=_text_or_none(type_modifier),
                    is_identity=bool(is_identity) if is_identity is not None else False,
                    identity_generation=_text_or_none(identity_generation),
                )
            )
        constraints: dict[str, list[SourceConstraint]] = {}
        for row in constraint_rows:
            (
                table_name,
                name,
                kind,
                key_columns,
                ref_table,
                ref_columns,
                on_delete,
                on_update,
                definition,
            ) = row
            constraints.setdefault(str(table_name).strip().lower(), []).append(
                SourceConstraint(
                    name=str(name),
                    kind=str(kind).strip(),
                    columns=_columns_tuple(key_columns) or (),
                    referenced_table=None if ref_table is None else str(ref_table),
                    referenced_columns=_columns_tuple(ref_columns),
                    on_delete=None if on_delete is None else str(on_delete),
                    on_update=None if on_update is None else str(on_update),
                    definition=None if definition is None else str(definition),
                )
            )
        return {
            name: SourceTable(
                name=name,
                comment=comment,
                columns=tuple(sorted(columns.get(name, ()), key=lambda c: c.ordinal_position)),
                constraints=tuple(sorted(constraints.get(name, ()), key=lambda c: c.name)),
            )
            for name, comment in comments.items()
        }

    def _bound_statement_timeout(self, conn: psycopg.Connection) -> None:
        """`SET LOCAL` внутри read-only транзакции снимка (security §2.1)."""
        milliseconds = max(1, int(self._statement_timeout_s * _MS_PER_SECOND))
        conn.execute(
            pgsql.SQL("SET LOCAL statement_timeout = {}").format(pgsql.Literal(f"{milliseconds}ms"))
        )
