"""Адаптер интроспекции источника — физика каталога под каналом каталога (S78).

BL-067 2.2: чтение метаданных объявленного мира (`agent_data_sources`) для
снимка S79 и DDL-доков S80. Никакого чтения бизнес-строк: только `information_schema.columns`,
комментарии/ограничения из `pg_catalog` и пробы привилегий — PII не читается.

Пин режима видимости (research §7, A′): базовое множество — `information_schema`
под ролью исполнителя `agent_ro` (S81/R3: гранты планёра на бизнес-таблицы
отозваны; видимость интроспекции = видимость исполнителя, drift R4). `pg_catalog`
привилегиями не фильтруется, поэтому каждый запрос к нему ограничен тем же
allowlist'ом из реестра (NFR-4, ACL-leak = 0).

Рулинги ARCH-GATE S78 (R1/R4/R5/R6):
- DTO — frozen/slots, поля 1:1 колонкам `ctrl_0003/ctrl_0004` (+ аддитивные
  `ctrl_0009`: `type_modifier`/`is_identity`/`identity_generation`/`definition`;
  ingest S79 пишет
  снимок без переименований); DSN/секретов в DTO нет;
- дрейф — явный `SourceGrantDrift(missing_select, extra_visible)`: объявленная
  таблица без SELECT/без видимых колонок — missing; отношение схемы мира с SELECT
  вне allowlist — extra; пустой allowlist — `EmptySourceScopeError`, не «пустой мир»;
- адаптер только возвращает данные: запись снимка (S79), кэш (S81) и ingest сюда
  не входят; текст комментариев в события/логи не уходит;
- соединение на вызов, `connect_timeout` + локальный `statement_timeout`
  (прецедент S76/R5): повисший источник не блокирует ingest S79.
"""

import hashlib
import json
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

import psycopg
from psycopg import sql as pgsql

from text_to_sql_agent.application.ports.permission_store import (
    EmptySourceScopeError,
    RightsUnavailableError,
)
from text_to_sql_agent.application.ports.sql_executor import (
    CONNECT_TIMEOUT_S,
    STATEMENT_TIMEOUT_S,
)
from text_to_sql_agent.infrastructure.persistence._source_scope_sql import (
    SELECT_PRIVILEGE_SQL,
    VISIBLE_RELATIONS_SQL,
)

# Предел самой интроспекции (Settings в S79 сможет сузить): каталог источника —
# не пользовательский SQL, но повисший внешний PG не должен держать ingest.
_DEFAULT_INTROSPECTION_TIMEOUT_S = float(STATEMENT_TIMEOUT_S)
_MS_PER_SECOND = 1000

# Типы ограничений снимка (ctrl_0003): p/u/f/c. Exclusion ('x') и trigger ('t')
# снимок не представляет — пропускаем с явным комментарием, не падаем.
_SNAPSHOT_CONSTRAINT_TYPES = frozenset({"p", "u", "f", "c"})

# Контроль-объекты агента живут в той же схеме в single (co-located): они не
# «источник», а собственный control plane — в отчёт «лишних» не входят (R4).
# В split business-PG этих объектов нет; правило одинаково для обеих топологий.
_EXCLUDED_RELATION_PREFIXES = ("agent_", "alembic_version")
_EXCLUDED_RELATIONS = ("settings_version",)


# --- DTO (R1: поля 1:1 колонкам снимка) ---


@dataclass(frozen=True, slots=True)
class SourceColumn:
    """Колонка источника (`information_schema.columns` + `pg_attribute`).

    S89/BL-100: `type_modifier` — `format_type(atttypid, atttypmod)` (тип с
    точностью/длиной); `data_type` остаётся базовым типом `information_schema`
    (вход семейств `types_compatible`, ADR-006 §4.2) и не подменяется.
    `is_identity`/`identity_generation` — `attidentity` (`ALWAYS`/`BY DEFAULT`).
    Старые строки снимка v1 читаются с `None`/`False` (колонки nullable, D-028).
    """

    name: str
    ordinal_position: int
    data_type: str
    is_nullable: bool
    column_default: str | None
    comment: str | None
    type_modifier: str | None = None
    is_identity: bool = False
    identity_generation: str | None = None


@dataclass(frozen=True, slots=True)
class SourceConstraint:
    """Ограничение источника (`pg_constraint`); FK-поля — только для `kind='f'`.

    `definition` — `pg_get_constraintdef` только у CHECK (`kind='c'`, S89/BL-100);
    у остальных типов `None` (PK/UNIQUE рендерятся из ключевых колонок, FK
    не отдаётся — §4a.13 R4).
    """

    name: str
    kind: str
    columns: tuple[str, ...]
    referenced_table: str | None = None
    referenced_columns: tuple[str, ...] | None = None
    on_delete: str | None = None
    on_update: str | None = None
    definition: str | None = None


@dataclass(frozen=True, slots=True)
class SourceTable:
    """Видимая таблица объявленного мира: колонки по порядку, ограничения по имени."""

    name: str
    comment: str | None
    columns: tuple[SourceColumn, ...]
    constraints: tuple[SourceConstraint, ...]


@dataclass(frozen=True, slots=True)
class SourceGrantDrift:
    """Явный GRANT-дрейф (R4): недостающие и лишние видимые отношения.

    `missing_select` — объявленные таблицы без `has_table_privilege(SELECT)`
    или без видимых колонок; `extra_visible` — отношения схемы мира с SELECT
    вне allowlist (контроль-объекты агента исключены). Пустые кортежи — дрейфа нет.

    S82 (ADR-013 §4a.8, R5) добавляет детализацию уже полученных строк пробы —
    без нового SQL и без изменения контракта ревизии (`snapshot_revision`
    по-прежнему сериализует только `missing_select`/`extra_visible`):
    `absent` — объявленные отношения, которых нет в источнике; `no_select` —
    отношения есть, но без `SELECT`. `missing_select` остаётся объединением —
    потребители S78/S79 не меняются; reconciliation различает причины.
    """

    missing_select: tuple[str, ...] = ()
    extra_visible: tuple[str, ...] = ()
    absent: tuple[str, ...] = ()
    no_select: tuple[str, ...] = ()

    @property
    def has_drift(self) -> bool:
        return bool(self.missing_select or self.extra_visible)


@dataclass(frozen=True, slots=True)
class SourceIntrospection:
    """Результат чтения физики: видимые таблицы + отчёт дрейфа (без записи снимка)."""

    schema_name: str
    tables: tuple[SourceTable, ...]
    grants: SourceGrantDrift

    @property
    def table_names(self) -> tuple[str, ...]:
        return tuple(table.name for table in self.tables)


def evaluate_grant_drift(
    declared: frozenset[str],
    privilege_rows: Iterable[tuple[str, bool, bool]],
    visible_tables: Iterable[str],
    extra_relations: Iterable[str],
) -> SourceGrantDrift:
    """Чистая оценка дрейфа (unit-матрица без БД, R4).

    `privilege_rows` — `(table, present, can_select)` по allowlist; отсутствующее
    отношение (`present=False`) — тоже недостающее, а не «лишнее». Таблица с
    SELECT, но без видимых колонок (information_schema фильтрует по привилегиям)
    также попадает в `missing_select` — иначе снимок молча терял бы колонки.
    """
    rows = [
        (str(table).strip().lower(), bool(present), bool(can_select))
        for table, present, can_select in privilege_rows
    ]
    missing = {table for table, present, can_select in rows if not (present and can_select)}
    visible = {str(table).strip().lower() for table in visible_tables}
    missing |= {table for table in declared if table not in visible}
    extras = {
        str(relation).strip().lower() for relation in extra_relations if str(relation).strip()
    }
    # S82/R5: детализация по тем же строкам — причина «нет в источнике» vs
    # «нет SELECT» различима для reconciliation; missing_select не меняется.
    absent = {table for table, present, _ in rows if not present}
    no_select = {table for table, present, can_select in rows if present and not can_select}
    return SourceGrantDrift(
        missing_select=tuple(sorted(name for name in missing if name)),
        extra_visible=tuple(sorted(extras - set(declared))),
        absent=tuple(sorted(name for name in absent if name)),
        no_select=tuple(sorted(name for name in no_select if name)),
    )


# Ревизия снимка (R1 ARCH-GATE S79): префикс версии схемы канонического JSON —
# смена состава hash-контракта = новая ревизия у того же мира, а не тихое
# сравнение разных форм. `v2:` (S89/BL-100) — в hash-контракт добавлены
# type_modifier/is_identity/identity_generation и CHECK-предикат (definition):
# старый v1-снимок даёт `revision_mismatch` → 503 (ADR-013 §4a.8 R6) до ingest.
_REVISION_PREFIX = "v2:"

# `pg_attribute.attidentity`: пустая строка — не identity; `a` — GENERATED
# ALWAYS, `d` — GENERATED BY DEFAULT. Иных форм PostgreSQL не имеет.
# S89: значения — общий словарь с DDL-рендером (не дублировать вокабулу).
IDENTITY_ALWAYS = "ALWAYS"
IDENTITY_BY_DEFAULT = "BY DEFAULT"
_IDENTITY_GENERATION = {"a": IDENTITY_ALWAYS, "d": IDENTITY_BY_DEFAULT}


def snapshot_revision(introspection: SourceIntrospection) -> str:
    """Fingerprint снимка: `v2:` + sha256 канонического JSON (R1 S79, S89).

    Состав hash-контракта `v2:` (S89/BL-100): всё, что ingest сохраняет в
    `agent_source_*` (поля DTO 1:1 колонкам `ctrl_0003/ctrl_0004` + `ctrl_0009`:
    `type_modifier`, `is_identity`, `identity_generation`, CHECK-`definition`),
    плюс отчёт GRANT-дрейфа: ревизия обязана меняться при отзыве/выдаче SELECT,
    хотя сами гранты в снимке не хранятся (обещание feat-037 behavior). Не
    входят `snapshot_id`/`taken_at`/`status`/`is_current`/`reconciliation` — это
    состояние очереди снимков, а не мира.

    Нормализация: коллекции сортируются в Python (кодовые точки, независимо от
    SQL-коллации); массивы ключей — в исходном порядке (порядок = часть
    идентичности, ADR-006 §4.1); `None` и `''` различаются. Функция чистая —
    её же зовёт проба устаревания S82; runtime-каталог (`SnapshotCatalogCache`)
    ключуется этой ревизией снимка, а не живым `information_schema`.
    """
    payload = {
        "schema_name": introspection.schema_name,
        "tables": [
            {
                "name": table.name,
                "comment": table.comment,
                "columns": [
                    {
                        "name": column.name,
                        "ordinal_position": column.ordinal_position,
                        "data_type": column.data_type,
                        "is_nullable": column.is_nullable,
                        "column_default": column.column_default,
                        "comment": column.comment,
                        "type_modifier": column.type_modifier,
                        "is_identity": column.is_identity,
                        "identity_generation": column.identity_generation,
                    }
                    for column in sorted(table.columns, key=lambda item: item.name)
                ],
                "constraints": [
                    {
                        "name": constraint.name,
                        "kind": constraint.kind,
                        "columns": list(constraint.columns),
                        "referenced_table": constraint.referenced_table,
                        "referenced_columns": (
                            None
                            if constraint.referenced_columns is None
                            else list(constraint.referenced_columns)
                        ),
                        "on_delete": constraint.on_delete,
                        "on_update": constraint.on_update,
                        "definition": constraint.definition,
                    }
                    for constraint in sorted(table.constraints, key=lambda item: item.name)
                ],
            }
            for table in sorted(introspection.tables, key=lambda item: item.name)
        ],
        "grants": {
            "missing_select": sorted(introspection.grants.missing_select),
            "extra_visible": sorted(introspection.grants.extra_visible),
        },
    }
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return _REVISION_PREFIX + hashlib.sha256(canonical.encode("utf-8")).hexdigest()


# --- SQL чтения (скоуп — allowlist реестра; см. модуль _source_scope_sql) ---

# Снимок каталога: одна read-only REPEATABLE READ транзакция на вызов (R6) —
# метаданные колонок/ограничений/дрейфа берутся из одного состояния схемы.
_SNAPSHOT_SQL = "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"

# Колонки и типы: базовое множество каталога, фильтруется привилегиями роли.
_COLUMNS_SQL = (
    "SELECT table_name, column_name, ordinal_position, data_type, is_nullable, "
    "column_default FROM information_schema.columns "
    "WHERE table_schema = %s AND table_name = ANY(%s) "
    "ORDER BY table_name, ordinal_position"
)

# Комментарии — pg_catalog: привилегиями НЕ фильтруется, поэтому join к allowlist
# обязателен (ловушка 1: col_description по чужому OID отдал бы чужой комментарий).
_COLUMN_COMMENTS_SQL = (
    "SELECT c.relname, a.attname, col_description(c.oid, a.attnum) "
    "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
    "JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped "
    "WHERE n.nspname = %s AND c.relname = ANY(%s) ORDER BY c.relname, a.attnum"
)

# S89/BL-100: точность типа и identity — только pg_catalog (`atttypmod` и
# `attidentity` в information_schema не представлены обобщённо). Как и
# комментарии, pg_catalog привилегиями не фильтруется — фильтр allowlist
# обязателен, страховка `_require_declared_scope` ниже.
_COLUMN_TYPE_ATTRIBUTES_SQL = (
    "SELECT c.relname, a.attname, format_type(a.atttypid, a.atttypmod), "
    "a.attidentity::text "
    "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
    "JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped "
    "WHERE n.nspname = %s AND c.relname = ANY(%s) ORDER BY c.relname, a.attnum"
)

_TABLE_COMMENTS_SQL = (
    "SELECT c.relname, obj_description(c.oid, 'pg_class') "
    "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
    "WHERE n.nspname = %s AND c.relname = ANY(%s) ORDER BY c.relname"
)

# Ограничения: conkey/confkey разворачиваются в имена с сохранением порядка
# (text[] снимка хранит порядок ключа — S79 валидирует). Только объявленные
# таблицы схемы мира. FK, ссылающийся на таблицу вне allowlist, НЕ отдаётся:
# `pg_catalog` привилегиями не фильтруется, и `referenced_table`/`referenced_columns`
# были бы утечкой чужого объекта (NFR-4, R4); не-FK фильтр не затрагивает.
_CONSTRAINTS_SQL = (
    "SELECT c.relname, con.conname, con.contype::text, "
    "COALESCE((SELECT array_agg(a.attname ORDER BY k.ord) "
    "FROM unnest(con.conkey) WITH ORDINALITY AS k(attnum, ord) "
    "JOIN pg_attribute a ON a.attrelid = con.conrelid AND a.attnum = k.attnum), "
    "ARRAY[]::text[]) AS columns, "
    "f.relname AS referenced_table, "
    "CASE WHEN con.contype = 'f' THEN "
    "(SELECT array_agg(a.attname ORDER BY k.ord) "
    "FROM unnest(con.confkey) WITH ORDINALITY AS k(attnum, ord) "
    "JOIN pg_attribute a ON a.attrelid = con.confrelid AND a.attnum = k.attnum) END "
    "AS referenced_columns, "
    "CASE WHEN con.contype = 'f' THEN con.confdeltype::text END AS on_delete, "
    "CASE WHEN con.contype = 'f' THEN con.confupdtype::text END AS on_update, "
    # S89/BL-100: предикат CHECK — только для contype='c'; у прочих типов NULL
    # (PK/UNIQUE рендерятся из ключевых колонок, FK не отдаётся — §4a.13 R4).
    "CASE WHEN con.contype = 'c' THEN pg_get_constraintdef(con.oid) END AS definition "
    "FROM pg_constraint con "
    "JOIN pg_class c ON c.oid = con.conrelid "
    "JOIN pg_namespace n ON n.oid = c.relnamespace "
    "LEFT JOIN pg_class f ON f.oid = con.confrelid "
    "WHERE n.nspname = %s AND c.relname = ANY(%s) "
    "AND (con.contype <> 'f' OR (f.relnamespace = n.oid AND f.relname = ANY(%s))) "
    "ORDER BY c.relname, con.conname"
)

# «Лишние» — отношения схемы мира с SELECT (таблица или колонка) вне allowlist;
# исключения контроль-объектов агента в single (R4) передаются параметрами:
# иначе co-located стенд давал бы ложный дрейф на agent_*/settings_version.
_EXTRA_VISIBLE_SQL = VISIBLE_RELATIONS_SQL


# Паттерны LIKE — из тех же констант, что исключение (один источник правила R4):
# `_`/`%` внутри самого префикса экранируются (иначе `agent_` = "agent" + wildcard),
# затем добавляется `%` — «имена, начинающиеся с префикса».
def _prefix_like_pattern(prefix: str) -> str:
    return prefix.replace("\\", "\\\\").replace("_", "\\_").replace("%", "\\%") + "%"


_EXCLUDED_LIKE_PATTERNS = tuple(
    _prefix_like_pattern(prefix) for prefix in _EXCLUDED_RELATION_PREFIXES
)


def _error_reason(exc: psycopg.Error) -> str:
    """Безопасная причина сбоя: sqlstate (код), без текста исключения/host/user."""
    sqlstate = getattr(exc, "sqlstate", None)
    return f"sqlstate={sqlstate}" if sqlstate else "connection_error"


def _require_declared_scope(
    rows: Iterable[tuple[Any, ...]], declared: frozenset[str], kind: str
) -> None:
    """Страховка NFR-4: прочитанные строки не выходят за allowlist (R5).

    Сообщение — только счётчик, без имён чужих объектов. Срабатывает, если
    SQL-фильтр скоупа потерян: отказ вместо тихой утечки метаданных.
    """
    leaked = {str(row[0]).strip().lower() for row in rows} - declared
    if leaked:
        raise RightsUnavailableError(
            f"интроспекция: {kind} вне allowlist ({len(leaked)}) — отказ, не утечка"
        )


def _text_or_none(value: Any) -> str | None:
    text = str(value) if value is not None else ""
    return text if text else None


class PgSourceIntrospector:
    """Интроспекция объявленного мира под ролью исполнителя (S78/BL-067 2.2).

    `catalog_dsn` — DSN data plane (composition: `AGENT_RO_DSN` в обеих
    топологиях, S81/R3; роль исполнителя, не сервисный DSN). Схема приходит из
    реестра (декларация), не из `Settings` (R2).
    """

    def __init__(
        self,
        catalog_dsn: str,
        *,
        connect_timeout_s: float = CONNECT_TIMEOUT_S,
        statement_timeout_s: float = _DEFAULT_INTROSPECTION_TIMEOUT_S,
    ) -> None:
        self._catalog_dsn = catalog_dsn
        self._connect_timeout_s = connect_timeout_s
        self._statement_timeout_s = statement_timeout_s

    def introspect(self, schema_name: str, tables: Iterable[str]) -> SourceIntrospection:
        """Прочитать видимую физику скоупа и отчёт дрейфа (R1/R4).

        Пустой скоуп — `EmptySourceScopeError` (не «пустой мир»); сбой соединения/
        чтения — `RightsUnavailableError` (fail-closed). Таблица без видимых
        колонок в `tables` не попадает — она в `grants.missing_select`.
        """
        schema = str(schema_name).strip().lower()
        if not schema:
            raise EmptySourceScopeError("схема источника не задана — снимок не строится")
        declared = frozenset({str(table).strip().lower() for table in tables if str(table).strip()})
        if not declared:
            raise EmptySourceScopeError(
                f"скоуп схемы {schema!r} пуст — отказ, не «пустой мир» (S78/R4)"
            )
        requested = sorted(declared)
        try:
            # Один снимок каталога (R6): REPEATABLE READ + READ ONLY — семь
            # SELECT не должны видеть разные состояния схемы; read-only —
            # второй замок (S45-прецедент): интроспекция не пишет в источник.
            with psycopg.connect(
                self._catalog_dsn, connect_timeout=self._connect_timeout_s
            ) as conn:
                conn.execute(_SNAPSHOT_SQL)
                self._bound_statement_timeout(conn)
                column_rows = conn.execute(_COLUMNS_SQL, (schema, requested)).fetchall()
                column_comments = conn.execute(_COLUMN_COMMENTS_SQL, (schema, requested)).fetchall()
                column_types = conn.execute(
                    _COLUMN_TYPE_ATTRIBUTES_SQL, (schema, requested)
                ).fetchall()
                table_comments = conn.execute(_TABLE_COMMENTS_SQL, (schema, requested)).fetchall()
                constraint_rows = conn.execute(
                    _CONSTRAINTS_SQL, (schema, requested, requested)
                ).fetchall()
                privilege_rows = conn.execute(SELECT_PRIVILEGE_SQL, (requested, schema)).fetchall()
                extra_rows = conn.execute(
                    _EXTRA_VISIBLE_SQL,
                    (schema, list(_EXCLUDED_LIKE_PATTERNS), list(_EXCLUDED_RELATIONS)),
                ).fetchall()
        except psycopg.Error as exc:
            # Правило 4 плана: без str(exc) — текст psycopg содержит host/port/user
            # (пароля нет). В сообщение уходит только sqlstate/класс сбоя.
            raise RightsUnavailableError(
                f"интроспекция источника недоступна ({_error_reason(exc)})"
            ) from exc
        # R5/NFR-4: страховка скоупа. Если SQL-фильтр комментариев/ограничений
        # потеряет allowlist, строки чужих объектов не попадут даже в map —
        # отказ вместо тихой утечки (делает регресс-тест bite-способным).
        _require_declared_scope(column_comments, declared, "комментарии колонок")
        _require_declared_scope(column_types, declared, "типы колонок")
        _require_declared_scope(table_comments, declared, "комментарии таблиц")
        _require_declared_scope(constraint_rows, declared, "ограничения")

        columns_by_table: dict[str, list[SourceColumn]] = {}
        column_comment_map = {
            (str(table).strip().lower(), str(column).strip().lower()): _text_or_none(comment)
            for table, column, comment in column_comments
        }
        column_type_map = {
            (str(table).strip().lower(), str(column).strip().lower()): (
                _text_or_none(type_modifier),
                _identity_generation(attidentity),
            )
            for table, column, type_modifier, attidentity in column_types
        }
        for table_name, column_name, ordinal, data_type, is_nullable, default in column_rows:
            table = str(table_name).strip().lower()
            column = str(column_name).strip().lower()
            if not table or not column:
                continue
            type_modifier, identity_generation = column_type_map.get((table, column), (None, None))
            columns_by_table.setdefault(table, []).append(
                SourceColumn(
                    name=column,
                    ordinal_position=int(ordinal),
                    data_type=str(data_type),
                    is_nullable=str(is_nullable).strip().upper() == "YES",
                    column_default=_text_or_none(default),
                    comment=column_comment_map.get((table, column)),
                    type_modifier=type_modifier,
                    is_identity=identity_generation is not None,
                    identity_generation=identity_generation,
                )
            )
        table_comment_map = {
            str(table).strip().lower(): _text_or_none(comment) for table, comment in table_comments
        }
        constraints_by_table = _group_constraints(constraint_rows)

        visible = frozenset(columns_by_table)
        grants = evaluate_grant_drift(
            declared,
            [
                (str(table), bool(present), bool(can_select))
                for table, present, can_select in privilege_rows
            ],
            visible,
            [str(row[0]) for row in extra_rows],
        )
        tables_out = tuple(
            SourceTable(
                name=table,
                comment=table_comment_map.get(table),
                columns=tuple(columns_by_table.get(table, ())),
                constraints=constraints_by_table.get(table, ()),
            )
            for table in requested
            if table in visible
        )
        return SourceIntrospection(schema_name=schema, tables=tables_out, grants=grants)

    def _bound_statement_timeout(self, conn: psycopg.Connection) -> None:
        """`SET LOCAL` внутри read-only транзакции снимка (R6, security §2.1)."""
        milliseconds = max(1, int(self._statement_timeout_s * _MS_PER_SECOND))
        conn.execute(
            pgsql.SQL("SET LOCAL statement_timeout = {}").format(pgsql.Literal(f"{milliseconds}ms"))
        )


def _group_constraints(
    rows: Iterable[tuple[Any, ...]],
) -> dict[str, tuple[SourceConstraint, ...]]:
    """Строки `pg_constraint` → ограничения по таблицам (порядок — имя)."""
    grouped: dict[str, list[SourceConstraint]] = {}
    for row in rows:
        (
            table,
            name,
            kind,
            columns,
            ref_table,
            ref_columns,
            on_delete,
            on_update,
            definition,
        ) = row
        constraint_type = str(kind).strip()
        if constraint_type not in _SNAPSHOT_CONSTRAINT_TYPES:
            continue  # exclusion/trigger — снимок не представляет (см. константу)
        table_name = str(table).strip().lower()
        grouped.setdefault(table_name, []).append(
            SourceConstraint(
                name=str(name),
                kind=constraint_type,
                # R3 S79: имена приводятся к той же форме, что таблицы/колонки
                # снимка (strip+lower в Python; quoted-идентификаторы PostgreSQL
                # сохраняет, поэтому выравниваем сами). Порядок массива сохраняется.
                columns=_lower_tuple(columns),
                referenced_table=_lower_or_none(ref_table),
                referenced_columns=(_lower_tuple(ref_columns) if ref_columns is not None else None),
                on_delete=_text_or_none(on_delete),
                on_update=_text_or_none(on_update),
                # S89: предикат CHECK — как отдал pg_catalog (только contype='c');
                # это текст источника, не нормализуется.
                definition=_text_or_none(definition) if constraint_type == "c" else None,
            )
        )
    return {
        table: tuple(sorted(constraints, key=lambda item: item.name))
        for table, constraints in grouped.items()
    }


def _lower_tuple(value: Any) -> tuple[str, ...]:
    """Идентификаторы ключа — как в снимке колонок: strip + lower (R3 S79)."""
    if not value:
        return ()
    return tuple(str(item).strip().lower() for item in value)


def _lower_or_none(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip().lower()
    return text or None


def _identity_generation(value: Any) -> str | None:
    """`pg_attribute.attidentity` → форма GENERATED; пусто/неизвестно — None."""
    text = str(value).strip().lower() if value is not None else ""
    return _IDENTITY_GENERATION.get(text)


__all__ = [
    "IDENTITY_ALWAYS",
    "IDENTITY_BY_DEFAULT",
    "PgSourceIntrospector",
    "SourceColumn",
    "SourceConstraint",
    "SourceGrantDrift",
    "SourceIntrospection",
    "SourceTable",
    "evaluate_grant_drift",
    "snapshot_revision",
]
