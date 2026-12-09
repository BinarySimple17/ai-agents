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

from collections.abc import Iterator
from contextlib import contextmanager

import psycopg

from text_to_sql_agent.application.ports.permission_store import (
    DEFAULT_DS_ID,
    RIGHTS_VERSION_KEYS,
    RightsUnavailableError,
    SourceDeclaration,
    UserRights,
    require_default_ds_id,
)

# Дефолт схемы мира — контракт домена (PUBLIC_SCHEMA); composition передаёт
# значение Settings явно, адаптер не читает env (граница слоёв S70).
from text_to_sql_agent.application.ports.sql_executor import CONNECT_TIMEOUT_S, STATEMENT_TIMEOUT_S
from text_to_sql_agent.domain.sql_validation import PUBLIC_SCHEMA

_VERSIONS_SQL = "SELECT name, version FROM settings_version WHERE name = ANY(%s)"
_ROLES_SQL = "SELECT role FROM agent_user_roles WHERE user_id = %s ORDER BY role"
# schema_name из Settings (S70/0.1) — SQL-параметр, не f-string: defense-in-depth
# (ревью S05 Minor-3) сохраняется, а имя схемы больше не хардкод. Ключи карты прав —
# голые table_name, как agent_permissions.table_name в retrieval-фильтре S06; строка
# прав чужой схемы молча не попадает в карту — deny-by-default («недоступная таблица
# не существует»), не слияние в чужой ключ
_PERMISSIONS_SQL = (
    "SELECT table_name, columns FROM agent_permissions "
    "WHERE schema_name = %s AND role = ANY(%s) ORDER BY table_name"
)
# SoT существования (BL-009): «что вообще есть в мире агента» — различение
# «не существует» (hallucination) от «вне прав» (denied) в валидаторе S11.
# Источник — SQL-параметр `ds_id` (0.2/S71): до волны 2 одно значение
# (DEFAULT_DS_ID, R9); чужой источник — ValueError в методе, не пустой мир.
_CATALOG_SQL = "SELECT table_name FROM agent_data_sources WHERE ds_id = %s"
# S78/R2: скоуп снимка — реестр полной строкой (схема-декларация + канал).
_SOURCES_SQL = (
    "SELECT table_name, schema_name, conn_ref FROM agent_data_sources "
    "WHERE ds_id = %s ORDER BY schema_name, table_name"
)


def _error_reason(exc: psycopg.Error) -> str:
    """Безопасный текст сбоя: sqlstate/класс, без host/port/user из `str(exc)`.

    S79 review (Important 1): текст этих отказов печатает CLI
    `make ingest-source-catalog`; контракт команды — без DSN/endpoint/user
    (прецедент `_error_reason` писателя/интроспектора S78/S79).
    """
    sqlstate = getattr(exc, "sqlstate", None) or "unknown"
    return f"sqlstate={sqlstate}, {type(exc).__name__}"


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


class PgPermissionStore:
    """Права из PostgreSQL под agent_planner; соединение на вызов (права — на каждый запрос)."""

    def __init__(self, planner_dsn: str, *, world_schema: str = PUBLIC_SCHEMA) -> None:
        self._planner_dsn = planner_dsn
        self._world_schema = world_schema

    @contextmanager
    def _connection(self) -> Iterator[psycopg.Connection]:
        """Соединение на вызов с bound'ом statement (BL-097(2)).

        Зависший реестровый SELECT (allowlist периодической пробы) иначе держит
        поток пробы и `close()`: bound канала исполнения — предел одного
        statement, как у остальных planner-чтений.
        """
        with psycopg.connect(self._planner_dsn, connect_timeout=CONNECT_TIMEOUT_S) as conn:
            conn.execute(f"SET LOCAL statement_timeout = '{STATEMENT_TIMEOUT_S}s'")
            yield conn

    def settings_versions(self) -> dict[str, int]:
        try:
            with self._connection() as conn:
                return _read_versions(conn)
        except psycopg.Error as exc:
            raise RightsUnavailableError(
                f"счётчики settings_version недоступны: {_error_reason(exc)}"
            ) from exc

    def fetch_rights(self, user_id: str) -> UserRights:
        """Роли + слияние прав по ролям + версии одним соединением (снапшот)."""
        if not user_id or not user_id.strip():
            raise ValueError("user_id обязателен — identity приходит из проверенного токена")
        try:
            with self._connection() as conn:
                versions = _read_versions(conn)
                roles = [row[0] for row in conn.execute(_ROLES_SQL, (user_id,)).fetchall()]
                tables: dict[str, tuple[str, ...]] = {}
                if roles:
                    rows = conn.execute(_PERMISSIONS_SQL, (self._world_schema, roles)).fetchall()
                    for table_name, raw_columns in rows:
                        _merge_columns(
                            tables, table_name, _normalize_columns(raw_columns, table_name)
                        )
        except psycopg.Error as exc:
            raise RightsUnavailableError(
                f"таблицы настроек прав недоступны: {_error_reason(exc)}"
            ) from exc
        return UserRights(
            user_id=user_id,
            user_known=bool(roles),
            roles=tuple(roles),
            tables=tables,
            versions=versions,
        )

    def data_sources(self, ds_id: str = DEFAULT_DS_ID) -> tuple[SourceDeclaration, ...]:
        """Объявленный мир полной строкой реестра (S78/R2): таблица, схема, канал.

        Скоуп интроспекции/снимка — реестр, не `Settings` (схема — декларация
        источника, S74/R3); порядок стабилен (`schema_name`, `table_name`) —
        снимок и тесты не зависят от порядка вставки.
        """
        require_default_ds_id(ds_id)
        try:
            with self._connection() as conn:
                rows = conn.execute(_SOURCES_SQL, (ds_id,)).fetchall()
        except psycopg.Error as exc:
            raise RightsUnavailableError(
                f"реестр agent_data_sources недоступен: {_error_reason(exc)}"
            ) from exc
        return tuple(
            SourceDeclaration(
                table_name=str(table_name).strip().lower(),
                schema_name=str(schema_name).strip().lower(),
                conn_ref=str(conn_ref).strip(),
            )
            for table_name, schema_name, conn_ref in rows
            if str(table_name).strip()
        )

    def data_catalog(self, ds_id: str = DEFAULT_DS_ID) -> frozenset[str]:
        """Каталог мира агента одним SELECT (bare-имена, нижний регистр — ключи
        сравнения валидатора S11 нормализуются так же). Чужой `ds_id` —
        ValueError (R9: единственный data plane до волны 2)."""
        require_default_ds_id(ds_id)
        try:
            with self._connection() as conn:
                rows = conn.execute(_CATALOG_SQL, (ds_id,)).fetchall()
        except psycopg.Error as exc:
            raise RightsUnavailableError(
                f"каталог agent_data_sources недоступен: {_error_reason(exc)}"
            ) from exc
        names = {str(row[0]).strip().lower() for row in rows}
        return frozenset(name for name in names if name)
