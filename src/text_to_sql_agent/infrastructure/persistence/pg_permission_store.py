"""Адаптер `PermissionStore` — чтение прав из настроек PG под agent_planner (S05 Task 2).

Гранты — миграция 0002:80-83 (SELECT на agent_user_roles / agent_permissions /
settings_version; ruling R1 ARCH-GATE S05 — новых миграций не нужно). Соединение
на вызов (прецедент PgEdgeProposalStore): права читаются на КАЖДЫЙ запрос
(ADR-005 §4); кэш со сверкой версий — зона сервиса (resolve_access_service,
ruling R3), адаптер всегда отдаёт свежий снапшот одним соединением.

Нормализация колонок на границе (ruling R5, прецедент I4 S09): CSV-текст БД →
кортеж колонок, `'*'` литералом; повреждённая строка (пустая/пустые элементы
CSV) — `RightsUnavailableError` (отказ), не тихое сужение прав.
"""

import json
from typing import Any

import psycopg

from text_to_sql_agent.application.ports.permission_store import (
    RIGHTS_VERSION_KEYS,
    RightsUnavailableError,
    TableMetadata,
    UserRights,
)
from text_to_sql_agent.application.ports.schema_snapshot import (
    BUSINESS_SOURCE_KEY,
    DEFAULT_SCHEMA_NAME,
    SCHEMA_REFRESH_COMMAND,
)
from text_to_sql_agent.domain.text_matching import normalize_matching_text

_CONNECT_TIMEOUT_S = 10  # slow-фейл узла лучше висячего соединения (S00 правило 9)

_VERSIONS_SQL = "SELECT name, version FROM settings_version WHERE name = ANY(%s)"
_ROLES_SQL = "SELECT role FROM agent_user_roles WHERE user_id = %s ORDER BY role"
# schema_name = 'public' — defense-in-depth (ревью S05 Minor-3): мир агента —
# публичная схема (ключи карты прав — голые table_name, как agent_permissions.table_name
# в retrieval-фильтре S06); строка прав непубличной схемы молча не попадает в карту —
# deny-by-default («недоступная таблица не существует»), не слияние в чужой ключ
_PERMISSIONS_SQL = (
    "SELECT table_name, columns FROM agent_permissions "
    "WHERE schema_name = 'public' AND role = ANY(%s) ORDER BY table_name"
)
# SoT существования (BL-009): «что вообще есть в мире агента» — различение
# «не существует» (hallucination) от «вне прав» (denied) в валидаторе S11
_CATALOG_SQL = "SELECT table_name FROM agent_data_sources"
# Фактические колонки (S33 R2 — разворот '*' из прав): S11003 — чтение снимка
# business-схемы из control-БД (information_schema control бизнес-таблиц не видит;
# SELECT-грант agent_planner — control-миграция ctrl_0002). Таблица отсутствует
# в снимке → отсутствует в результате (сигнал GRANT-дрейфа, ruling R1 S33).
_COLUMNS_SQL = (
    "SELECT columns FROM agent_schema_snapshot WHERE source_key = %s AND schema_name = %s"
)
# Метаданные сущностей каталога (S99042): те же таблицы/грант, что и каталог
_METADATA_SQL = (
    "SELECT table_name, display_name, description, aliases "
    "FROM agent_data_sources ORDER BY table_name"
)


def _shorten(message: str) -> str:
    return " ".join(str(message).split())


def _normalize_columns(raw: str, table_name: str) -> tuple[str, ...]:
    """CSV-текст БД → кортеж колонок; '*' литералом (ruling R5, прецедент I4 S09)."""
    stripped = raw.strip()
    if not stripped:
        raise RightsUnavailableError(
            f"agent_permissions.columns пуст для '{table_name}' — отказ, не угадывание"
        )
    columns: list[str] = []
    for entry in stripped.split(","):
        name = entry.strip()
        if not name:
            raise RightsUnavailableError(
                f"agent_permissions.columns повреждён для '{table_name}' — отказ, не сужение"
            )
        columns.append(name)
    if "*" in columns:  # '*' = вся таблица — сильнее любого списка колонок
        return ("*",)
    return tuple(dict.fromkeys(columns))  # дедупликация с сохранением порядка


def _merge_columns(acc: dict[str, tuple[str, ...]], table: str, cols: tuple[str, ...]) -> None:
    """Слияние прав одной таблицы по ролям: '*' сильнее списка, остальное — объединение."""
    existing = acc.get(table)
    if existing is None:
        acc[table] = cols
    elif "*" in existing or "*" in cols:
        acc[table] = ("*",)
    else:
        acc[table] = tuple(dict.fromkeys([*existing, *cols]))


def _read_versions(conn: psycopg.Connection) -> dict[str, int]:
    """Счётчики RIGHTS_VERSION_KEYS одним SELECT; отсутствующая строка = 0."""
    rows = conn.execute(_VERSIONS_SQL, (list(RIGHTS_VERSION_KEYS),)).fetchall()
    versions = {key: 0 for key in RIGHTS_VERSION_KEYS}
    for name, version in rows:
        if name in versions:
            versions[name] = int(version)
    return versions


def _snapshot_columns(raw_columns: Any, requested: set[str]) -> dict[str, frozenset[str]]:
    """JSONB снимка → колонки запрошенных таблиц; повреждённый документ — отказ.

    Молчаливый `{}` на битом снимке означал бы тихое сужение мира агента
    (deny вместо починки снимка), поэтому структура проверяется fail-closed.
    """
    if isinstance(raw_columns, str):
        try:
            document = json.loads(raw_columns)
        except (TypeError, ValueError) as exc:
            raise RightsUnavailableError(
                f"снимок схемы повреждён (не JSON) — выполните {SCHEMA_REFRESH_COMMAND}"
            ) from exc
    else:
        document = raw_columns
    if not isinstance(document, dict) or not isinstance(document.get("tables"), list):
        raise RightsUnavailableError(
            f"снимок схемы повреждён (нет tables[]) — выполните {SCHEMA_REFRESH_COMMAND}"
        )
    columns: dict[str, set[str]] = {}
    for entry in document["tables"]:
        if not isinstance(entry, dict):
            raise RightsUnavailableError(
                f"снимок схемы повреждён (запись таблицы) — выполните {SCHEMA_REFRESH_COMMAND}"
            )
        raw_table = entry.get("table")
        raw_table_columns = entry.get("columns")
        if not isinstance(raw_table, str) or not isinstance(raw_table_columns, list):
            raise RightsUnavailableError(
                f"снимок схемы повреждён (таблица/колонки) — выполните {SCHEMA_REFRESH_COMMAND}"
            )
        table = raw_table.strip().lower()
        if not table:
            raise RightsUnavailableError(
                f"снимок схемы повреждён (пустое имя таблицы) — выполните {SCHEMA_REFRESH_COMMAND}"
            )
        if table not in requested:
            continue
        for column_entry in raw_table_columns:
            if not isinstance(column_entry, dict) or not isinstance(column_entry.get("name"), str):
                raise RightsUnavailableError(
                    f"снимок схемы повреждён (запись колонки) — выполните {SCHEMA_REFRESH_COMMAND}"
                )
            column = column_entry["name"].strip().lower()
            if column:
                columns.setdefault(table, set()).add(column)
    return {table: frozenset(cols) for table, cols in columns.items()}


def _metadata_from_rows(rows: list[tuple]) -> dict[str, TableMetadata]:
    """Строки каталога → TableMetadata; алиасы нормализуются на границе."""
    metadata: dict[str, TableMetadata] = {}
    for table_name, display_name, description, aliases in rows:
        name = str(table_name).strip().lower()
        if not name:
            continue
        normalized_aliases = tuple(
            cleaned
            for alias in (aliases or ())
            if alias is not None and (cleaned := normalize_matching_text(str(alias)).strip())
        )
        metadata[name] = TableMetadata(
            table_name=name,
            display_name=str(display_name).strip() if display_name else None,
            description=str(description).strip() if description else None,
            aliases=normalized_aliases,
        )
    return metadata


class PgPermissionStore:
    """Права из PostgreSQL под agent_planner; соединение на вызов (права — на каждый запрос)."""

    def __init__(self, planner_dsn: str) -> None:
        self._planner_dsn = planner_dsn

    def settings_versions(self) -> dict[str, int]:
        try:
            with psycopg.connect(self._planner_dsn, connect_timeout=_CONNECT_TIMEOUT_S) as conn:
                return _read_versions(conn)
        except psycopg.Error as exc:
            raise RightsUnavailableError(
                f"счётчики settings_version недоступны: {_shorten(exc)}"
            ) from exc

    def fetch_rights(self, user_id: str) -> UserRights:
        """Роли + слияние прав по ролям + версии одним соединением (снапшот)."""
        if not user_id or not user_id.strip():
            raise ValueError("user_id обязателен — identity приходит из проверенного токена")
        try:
            with psycopg.connect(self._planner_dsn, connect_timeout=_CONNECT_TIMEOUT_S) as conn:
                versions = _read_versions(conn)
                roles = [row[0] for row in conn.execute(_ROLES_SQL, (user_id,)).fetchall()]
                tables: dict[str, tuple[str, ...]] = {}
                if roles:
                    rows = conn.execute(_PERMISSIONS_SQL, (roles,)).fetchall()
                    for table_name, raw_columns in rows:
                        _merge_columns(
                            tables, table_name, _normalize_columns(raw_columns, table_name)
                        )
        except psycopg.Error as exc:
            raise RightsUnavailableError(
                f"таблицы настроек прав недоступны: {_shorten(exc)}"
            ) from exc
        return UserRights(
            user_id=user_id,
            user_known=bool(roles),
            roles=tuple(roles),
            tables=tables,
            versions=versions,
        )

    def data_catalog(self) -> frozenset[str]:
        """Каталог мира агента одним SELECT (bare-имена, нижний регистр — ключи
        сравнения валидатора S11 нормализуются так же)."""
        try:
            with psycopg.connect(self._planner_dsn, connect_timeout=_CONNECT_TIMEOUT_S) as conn:
                rows = conn.execute(_CATALOG_SQL).fetchall()
        except psycopg.Error as exc:
            raise RightsUnavailableError(
                f"каталог agent_data_sources недоступен: {_shorten(exc)}"
            ) from exc
        names = {str(row[0]).strip().lower() for row in rows}
        return frozenset(name for name in names if name)

    def columns_catalog(self, tables: frozenset[str]) -> dict[str, frozenset[str]]:
        """Фактические колонки запрошенных таблиц из снимка схемы (S11003).

        Источник — `agent_schema_snapshot` в control-БД (SELECT под agent_planner);
        нормализация имён — нижний регистр (как в IR валидатора). Запрошенная
        таблица, которой нет в снимке (GRANT-дрейф/новая таблица), отсутствует в
        результате — решение принимает вызывающий (ruling R1 S33). Пустой `tables`
        — пустой результат без соединения."""
        if not tables:
            return {}
        requested = {str(t).strip().lower() for t in tables if str(t).strip()}
        try:
            with psycopg.connect(self._planner_dsn, connect_timeout=_CONNECT_TIMEOUT_S) as conn:
                row = conn.execute(
                    _COLUMNS_SQL, (BUSINESS_SOURCE_KEY, DEFAULT_SCHEMA_NAME)
                ).fetchone()
        except psycopg.Error as exc:
            raise RightsUnavailableError(
                f"снимок схемы в control-БД недоступен: {_shorten(exc)}"
            ) from exc
        if row is None:
            raise RightsUnavailableError(
                f"снимок схемы отсутствует — выполните {SCHEMA_REFRESH_COMMAND}"
            )
        return _snapshot_columns(row[0], requested)

    def table_metadata(self) -> dict[str, TableMetadata]:
        """Метаданные сущностей каталога одним SELECT (S99042).

        Алиасы нормализуются на границе (lowercase, ё→е) и очищаются от пустых;
        отображение ключуется bare-именем таблицы, как `data_catalog`.
        """
        try:
            with psycopg.connect(self._planner_dsn, connect_timeout=_CONNECT_TIMEOUT_S) as conn:
                rows = conn.execute(_METADATA_SQL).fetchall()
        except psycopg.Error as exc:
            raise RightsUnavailableError(
                f"метаданные agent_data_sources недоступны: {_shorten(exc)}"
            ) from exc
        return _metadata_from_rows(rows)
