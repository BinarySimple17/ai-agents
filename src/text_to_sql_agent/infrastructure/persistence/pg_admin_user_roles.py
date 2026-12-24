"""Адаптер `AdminUserRoles` на PostgreSQL control-плоскости (S11026, ADR-015 v1.1).

Чтение/запись `agent_user_roles` и проверка роли по `agent_permissions` под
`registry_writer` (гранты `ctrl_0003`: CRUD на `agent_user_roles`/
`agent_permissions`, INSERT в `agent_admin_audit_log`). Каждая мутация и запись
аудита — в одной транзакции на одном соединении (`append_audit`); сбой БД —
`AdminUnavailableError` с безопасным сообщением. Существование `user_id` в
схеме `auth` не проверяется (граница ADR-015 §4 п.3).
"""

from __future__ import annotations

import psycopg

from text_to_sql_agent.application.ports.admin import (
    ADMIN_ROLE_MAX_CHARS,
    ADMIN_USER_ID_MAX_CHARS,
    AdminConflictError,
    AdminNotFoundError,
    AdminUnavailableError,
    AdminValidationError,
)
from text_to_sql_agent.application.ports.sql_executor import CONNECT_TIMEOUT_S
from text_to_sql_agent.infrastructure.memory.errors import shorten_error_message
from text_to_sql_agent.infrastructure.persistence.pg_admin_audit_log import append_audit

_ACTION_ASSIGN = "user_role.assign"
_ACTION_UNASSIGN = "user_role.unassign"
_OBJECT_TYPE = "user_role"


def _validate_user_id(user_id: str) -> str:
    if not user_id or not user_id.strip() or len(user_id) > ADMIN_USER_ID_MAX_CHARS:
        raise AdminValidationError("некорректный идентификатор пользователя")
    return user_id


def _validate_role(role: str) -> str:
    if not role or not role.strip() or len(role) > ADMIN_ROLE_MAX_CHARS:
        raise AdminValidationError("некорректная роль")
    return role


def _roles(conn: psycopg.Connection, user_id: str) -> list[str]:
    rows = conn.execute(
        "SELECT role FROM agent_user_roles WHERE user_id = %s ORDER BY role",
        (user_id,),
    ).fetchall()
    return [str(row[0]) for row in rows]


class PgAdminUserRoles:
    """Привязка бизнес-ролей пользователям (control-БД, `registry_writer`)."""

    def __init__(self, dsn: str) -> None:
        self._dsn = dsn

    def list_roles(self) -> list[str]:
        try:
            with psycopg.connect(self._dsn, connect_timeout=CONNECT_TIMEOUT_S) as conn:
                rows = conn.execute(
                    "SELECT role FROM agent_permissions "
                    "UNION SELECT role FROM agent_user_roles ORDER BY role"
                ).fetchall()
        except psycopg.Error as exc:
            raise AdminUnavailableError(
                f"список ролей недоступен: {shorten_error_message(str(exc))}"
            ) from exc
        return [str(row[0]) for row in rows]

    def list_user_roles(self, user_id: str) -> list[str]:
        _validate_user_id(user_id)
        try:
            with psycopg.connect(self._dsn, connect_timeout=CONNECT_TIMEOUT_S) as conn:
                return _roles(conn, user_id)
        except psycopg.Error as exc:
            raise AdminUnavailableError(
                f"роли пользователя недоступны: {shorten_error_message(str(exc))}"
            ) from exc

    def assign_role(self, *, actor_user_id: str, user_id: str, role: str) -> list[str]:
        _validate_user_id(user_id)
        _validate_role(role)
        try:
            with psycopg.connect(self._dsn, connect_timeout=CONNECT_TIMEOUT_S) as conn:
                with conn.transaction():
                    known = conn.execute(
                        "SELECT 1 FROM agent_permissions WHERE role = %s LIMIT 1",
                        (role,),
                    ).fetchone()
                    if known is None:
                        raise AdminValidationError("роль отсутствует в agent_permissions")
                    exists = conn.execute(
                        "SELECT 1 FROM agent_user_roles WHERE user_id = %s AND role = %s",
                        (user_id, role),
                    ).fetchone()
                    if exists is not None:
                        raise AdminConflictError("роль уже назначена пользователю")
                    conn.execute(
                        "INSERT INTO agent_user_roles (user_id, role, granted_by, granted_at) "
                        "VALUES (%s, %s, %s, now())",
                        (user_id, role, actor_user_id),
                    )
                    remaining = _roles(conn, user_id)
                    append_audit(
                        conn,
                        actor_user_id=actor_user_id,
                        action=_ACTION_ASSIGN,
                        object_type=_OBJECT_TYPE,
                        object_id=user_id,
                        before={"role": role, "assigned": False},
                        after={
                            "role": role,
                            "assigned": True,
                            "granted_by": actor_user_id,
                        },
                    )
                    return remaining
        except psycopg.Error as exc:
            raise AdminUnavailableError(
                f"назначение роли недоступно: {shorten_error_message(str(exc))}"
            ) from exc

    def unassign_role(self, *, actor_user_id: str, user_id: str, role: str) -> list[str]:
        _validate_user_id(user_id)
        _validate_role(role)
        try:
            with psycopg.connect(self._dsn, connect_timeout=CONNECT_TIMEOUT_S) as conn:
                with conn.transaction():
                    deleted = conn.execute(
                        "DELETE FROM agent_user_roles WHERE user_id = %s AND role = %s",
                        (user_id, role),
                    ).rowcount
                    if not deleted:
                        raise AdminNotFoundError("роль не назначена пользователю")
                    remaining = _roles(conn, user_id)
                    append_audit(
                        conn,
                        actor_user_id=actor_user_id,
                        action=_ACTION_UNASSIGN,
                        object_type=_OBJECT_TYPE,
                        object_id=user_id,
                        before={"role": role, "assigned": True},
                        after={"role": role, "assigned": False},
                    )
                    return remaining
        except psycopg.Error as exc:
            raise AdminUnavailableError(
                f"снятие роли недоступно: {shorten_error_message(str(exc))}"
            ) from exc

    def unassign_all_roles(self, *, actor_user_id: str, user_id: str) -> list[str]:
        _validate_user_id(user_id)
        try:
            with psycopg.connect(self._dsn, connect_timeout=CONNECT_TIMEOUT_S) as conn:
                with conn.transaction():
                    before = _roles(conn, user_id)
                    if not before:
                        return []
                    conn.execute("DELETE FROM agent_user_roles WHERE user_id = %s", (user_id,))
                    append_audit(
                        conn,
                        actor_user_id=actor_user_id,
                        action=_ACTION_UNASSIGN,
                        object_type=_OBJECT_TYPE,
                        object_id=user_id,
                        before={"roles": before},
                        after={"roles": []},
                    )
                    return []
        except psycopg.Error as exc:
            raise AdminUnavailableError(
                f"снятие ролей недоступно: {shorten_error_message(str(exc))}"
            ) from exc


__all__ = ["PgAdminUserRoles"]
