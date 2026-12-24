"""Адаптер `AdminPermissions` на PostgreSQL control-плоскости (S11027, ADR-015).

Чтение/запись `agent_permissions` и каталог `agent_data_sources` под
`registry_writer` (гранты `ctrl_0003`: CRUD `agent_permissions`/`agent_data_sources`,
INSERT в `agent_admin_audit_log`). Мутация и запись аудита — в одной транзакции
на одном соединении (`append_audit`); сбой БД — `AdminUnavailableError` с
безопасным сообщением. Валидация значений по снимку — в
`AdminPermissionsService` (снимок читается под `agent_planner`).
"""

from __future__ import annotations

from datetime import datetime

import psycopg

from text_to_sql_agent.application.ports.admin import (
    ADMIN_ACTION_PERMISSION_DELETE,
    ADMIN_ACTION_PERMISSION_UPSERT,
    ADMIN_OBJECT_TYPE_PERMISSION,
    AdminNotFoundError,
    AdminUnavailableError,
    PermissionEntry,
)
from text_to_sql_agent.application.ports.sql_executor import CONNECT_TIMEOUT_S
from text_to_sql_agent.infrastructure.memory.errors import shorten_error_message
from text_to_sql_agent.infrastructure.persistence.pg_admin_audit_log import append_audit

_LIST_SQL = (
    "SELECT role, table_name, columns, updated_by, updated_at "
    "FROM agent_permissions WHERE schema_name = 'public' "
    "ORDER BY role, table_name"
)
_LIST_ROLE_SQL = (
    "SELECT role, table_name, columns, updated_by, updated_at "
    "FROM agent_permissions WHERE schema_name = 'public' AND role = %s "
    "ORDER BY role, table_name"
)
_BEFORE_SQL = (
    "SELECT role, table_name, columns, updated_by, updated_at "
    "FROM agent_permissions "
    "WHERE role = %s AND schema_name = 'public' AND table_name = %s FOR UPDATE"
)
_UPSERT_SQL = (
    "INSERT INTO agent_permissions (role, schema_name, table_name, columns, updated_by) "
    "VALUES (%s, 'public', %s, %s, %s) "
    "ON CONFLICT (role, schema_name, table_name) DO UPDATE "
    "SET columns = EXCLUDED.columns, updated_by = EXCLUDED.updated_by, updated_at = now() "
    "RETURNING role, table_name, columns, updated_by, updated_at"
)
_DELETE_SQL = (
    "DELETE FROM agent_permissions WHERE role = %s AND schema_name = 'public' AND table_name = %s"
)
_CATALOG_SQL = "SELECT table_name FROM agent_data_sources"


def _entry(row: tuple[object, ...]) -> PermissionEntry:
    role, table_name, columns, updated_by, updated_at = row
    return PermissionEntry(
        role=str(role),
        table_name=str(table_name),
        columns=str(columns),
        updated_by=str(updated_by) if updated_by is not None else None,
        updated_at=updated_at if isinstance(updated_at, datetime) else None,
    )


def _state(entry: PermissionEntry | None) -> dict[str, object] | None:
    if entry is None:
        return None
    return {"columns": entry.columns, "updated_by": entry.updated_by}


class PgAdminPermissions:
    """Матрица прав `agent_permissions` (control-БД, роль `registry_writer`)."""

    def __init__(self, dsn: str) -> None:
        self._dsn = dsn

    def list_permissions(self, role: str | None = None) -> list[PermissionEntry]:
        try:
            with psycopg.connect(self._dsn, connect_timeout=CONNECT_TIMEOUT_S) as conn:
                if role is None:
                    rows = conn.execute(_LIST_SQL).fetchall()
                else:
                    rows = conn.execute(_LIST_ROLE_SQL, (role,)).fetchall()
        except psycopg.Error as exc:
            raise AdminUnavailableError(
                f"матрица прав недоступна: {shorten_error_message(str(exc))}"
            ) from exc
        return [_entry(row) for row in rows]

    def catalog_tables(self) -> frozenset[str]:
        try:
            with psycopg.connect(self._dsn, connect_timeout=CONNECT_TIMEOUT_S) as conn:
                rows = conn.execute(_CATALOG_SQL).fetchall()
        except psycopg.Error as exc:
            raise AdminUnavailableError(
                f"каталог agent_data_sources недоступен: {shorten_error_message(str(exc))}"
            ) from exc
        names = {str(row[0]).strip().lower() for row in rows}
        return frozenset(name for name in names if name)

    def upsert_permission(
        self,
        *,
        actor_user_id: str,
        role: str,
        table_name: str,
        columns: str,
    ) -> PermissionEntry:
        try:
            with psycopg.connect(self._dsn, connect_timeout=CONNECT_TIMEOUT_S) as conn:
                with conn.transaction():
                    before_row = conn.execute(_BEFORE_SQL, (role, table_name)).fetchone()
                    before = _entry(before_row) if before_row is not None else None
                    row = conn.execute(
                        _UPSERT_SQL, (role, table_name, columns, actor_user_id)
                    ).fetchone()
                    if row is None:
                        raise AdminUnavailableError("запись права не вернула строку")
                    entry = _entry(row)
                    append_audit(
                        conn,
                        actor_user_id=actor_user_id,
                        action=ADMIN_ACTION_PERMISSION_UPSERT,
                        object_type=ADMIN_OBJECT_TYPE_PERMISSION,
                        object_id=f"{entry.role}:{entry.table_name}",
                        before=_state(before),
                        after=_state(entry),
                    )
                    return entry
        except psycopg.Error as exc:
            raise AdminUnavailableError(
                f"запись права недоступна: {shorten_error_message(str(exc))}"
            ) from exc

    def delete_permission(
        self,
        *,
        actor_user_id: str,
        role: str,
        table_name: str,
    ) -> PermissionEntry:
        try:
            with psycopg.connect(self._dsn, connect_timeout=CONNECT_TIMEOUT_S) as conn:
                with conn.transaction():
                    before_row = conn.execute(_BEFORE_SQL, (role, table_name)).fetchone()
                    if before_row is None:
                        raise AdminNotFoundError("право не найдено")
                    before = _entry(before_row)
                    conn.execute(_DELETE_SQL, (role, table_name))
                    append_audit(
                        conn,
                        actor_user_id=actor_user_id,
                        action=ADMIN_ACTION_PERMISSION_DELETE,
                        object_type=ADMIN_OBJECT_TYPE_PERMISSION,
                        object_id=f"{before.role}:{before.table_name}",
                        before=_state(before),
                        after=None,
                    )
                    return before
        except psycopg.Error as exc:
            raise AdminUnavailableError(
                f"удаление права недоступно: {shorten_error_message(str(exc))}"
            ) from exc


__all__ = ["PgAdminPermissions"]
