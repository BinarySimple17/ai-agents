"""Админ-методы пользователей сервиса `auth` (S11026, ADR-015 v1.1).

Владелец паролей/хэшей — только `auth` (схема `auth` под `auth_owner`).
Пользовательские изменения и аудит `agent_admin_audit_log` выполняются в одной
транзакции на одном соединении (`append_audit`, INSERT без `RETURNING`).
Хэши/пароли не возвращаются, не логируются и не попадают в аудит.

Деактивация администратора удаляет его строку `agent_admins` в той же
транзакции (иначе стателесс-JWT сохраняет админ-доступ до TTL), а деактивация
последнего активного администратора запрещена (`AdminLastAdminError` → 409
`last_admin`; проверка и удаление под `pg_advisory_xact_lock`).
"""

from __future__ import annotations

import psycopg
from argon2 import PasswordHasher

from text_to_sql_agent.application.ports.admin import (
    ADMIN_ADMINS_LOCK_KEY,
    ADMIN_PASSWORD_MAX_CHARS,
    ADMIN_USER_ID_MAX_CHARS,
    AdminConflictError,
    AdminLastAdminError,
    AdminNotFoundError,
    AdminUnavailableError,
    AdminUser,
    AdminValidationError,
)
from text_to_sql_agent.application.ports.sql_executor import CONNECT_TIMEOUT_S
from text_to_sql_agent.infrastructure.memory.errors import shorten_error_message
from text_to_sql_agent.infrastructure.persistence.pg_admin_audit_log import append_audit

_USERS_TABLE = "auth.auth_users"
_ACTION_CREATE = "user.create"
_ACTION_PASSWORD = "user.password_reset"
_ACTION_DEACTIVATE = "user.deactivate"
_ACTION_ACTIVATE = "user.activate"
_OBJECT_TYPE = "user"


def _validate_user_id(user_id: str) -> str:
    if not user_id or not user_id.strip() or len(user_id) > ADMIN_USER_ID_MAX_CHARS:
        raise AdminValidationError("некорректный идентификатор пользователя")
    return user_id


def _validate_password(password: str) -> str:
    if not password or len(password) > ADMIN_PASSWORD_MAX_CHARS:
        raise AdminValidationError("некорректный пароль")
    return password


class AuthAdminService:
    """Управление пользователями `auth.auth_users` для админ-контура."""

    def __init__(self, *, dsn: str) -> None:
        self._dsn = dsn
        self._hasher = PasswordHasher()

    def list_users(self) -> list[AdminUser]:
        try:
            with psycopg.connect(self._dsn, connect_timeout=CONNECT_TIMEOUT_S) as conn:
                rows = conn.execute(
                    "SELECT u.user_id, u.is_active, "
                    "EXISTS (SELECT 1 FROM agent_admins a WHERE a.user_id = u.user_id) "
                    f"FROM {_USERS_TABLE} u ORDER BY u.user_id"
                ).fetchall()
        except psycopg.Error as exc:
            raise AdminUnavailableError(
                f"список пользователей недоступен: {shorten_error_message(str(exc))}"
            ) from exc
        return [
            AdminUser(user_id=str(row[0]), is_active=bool(row[1]), is_admin=bool(row[2]))
            for row in rows
        ]

    def create_user(self, *, actor_user_id: str, user_id: str, password: str) -> AdminUser:
        _validate_user_id(user_id)
        _validate_password(password)
        password_hash = self._hasher.hash(password)
        try:
            with psycopg.connect(self._dsn, connect_timeout=CONNECT_TIMEOUT_S) as conn:
                with conn.transaction():
                    inserted = conn.execute(
                        f"INSERT INTO {_USERS_TABLE} (user_id, password_hash) "
                        "VALUES (%s, %s) ON CONFLICT (user_id) DO NOTHING RETURNING user_id",
                        (user_id, password_hash),
                    ).fetchone()
                    if inserted is None:
                        raise AdminConflictError("пользователь уже существует")
                    append_audit(
                        conn,
                        actor_user_id=actor_user_id,
                        action=_ACTION_CREATE,
                        object_type=_OBJECT_TYPE,
                        object_id=user_id,
                        before=None,
                        after={"is_active": True, "is_admin": False},
                    )
        except psycopg.Error as exc:
            raise AdminUnavailableError(
                f"создание пользователя недоступно: {shorten_error_message(str(exc))}"
            ) from exc
        return AdminUser(user_id=user_id, is_active=True, is_admin=False)

    def set_password(self, *, actor_user_id: str, user_id: str, password: str) -> None:
        _validate_user_id(user_id)
        _validate_password(password)
        password_hash = self._hasher.hash(password)
        try:
            with psycopg.connect(self._dsn, connect_timeout=CONNECT_TIMEOUT_S) as conn:
                with conn.transaction():
                    updated = conn.execute(
                        f"UPDATE {_USERS_TABLE} SET password_hash = %s "
                        "WHERE user_id = %s RETURNING user_id",
                        (password_hash, user_id),
                    ).fetchone()
                    if updated is None:
                        raise AdminNotFoundError("пользователь не найден")
                    append_audit(
                        conn,
                        actor_user_id=actor_user_id,
                        action=_ACTION_PASSWORD,
                        object_type=_OBJECT_TYPE,
                        object_id=user_id,
                        before={"password_changed": False},
                        after={"password_changed": True},
                    )
        except psycopg.Error as exc:
            raise AdminUnavailableError(
                f"смена пароля недоступна: {shorten_error_message(str(exc))}"
            ) from exc

    def set_active(self, *, actor_user_id: str, user_id: str, active: bool) -> AdminUser:
        _validate_user_id(user_id)
        try:
            with psycopg.connect(self._dsn, connect_timeout=CONNECT_TIMEOUT_S) as conn:
                with conn.transaction():
                    row = conn.execute(
                        f"SELECT is_active FROM {_USERS_TABLE} WHERE user_id = %s FOR UPDATE",
                        (user_id,),
                    ).fetchone()
                    if row is None:
                        raise AdminNotFoundError("пользователь не найден")
                    old_active = bool(row[0])
                    if active:
                        conn.execute(
                            f"UPDATE {_USERS_TABLE} SET is_active = true WHERE user_id = %s",
                            (user_id,),
                        )
                        is_admin = bool(
                            conn.execute(
                                "SELECT EXISTS (SELECT 1 FROM agent_admins WHERE user_id = %s)",
                                (user_id,),
                            ).fetchone()[0]
                        )
                        append_audit(
                            conn,
                            actor_user_id=actor_user_id,
                            action=_ACTION_ACTIVATE,
                            object_type=_OBJECT_TYPE,
                            object_id=user_id,
                            before={"is_active": old_active, "is_admin": is_admin},
                            after={"is_active": True, "is_admin": is_admin},
                        )
                        return AdminUser(user_id=user_id, is_active=True, is_admin=is_admin)

                    # Деактивация: сериализуем проверку «последний админ».
                    conn.execute(
                        "SELECT pg_advisory_xact_lock(%s)",
                        (ADMIN_ADMINS_LOCK_KEY,),
                    )
                    was_admin = bool(
                        conn.execute(
                            "SELECT EXISTS (SELECT 1 FROM agent_admins WHERE user_id = %s)",
                            (user_id,),
                        ).fetchone()[0]
                    )
                    if was_admin:
                        conn.execute("DELETE FROM agent_admins WHERE user_id = %s", (user_id,))
                        if old_active:
                            another_active_admin = bool(
                                conn.execute(
                                    "SELECT EXISTS ("
                                    "SELECT 1 FROM agent_admins a "
                                    "JOIN auth.auth_users u ON u.user_id = a.user_id "
                                    "WHERE u.is_active)"
                                ).fetchone()[0]
                            )
                            if not another_active_admin:
                                raise AdminLastAdminError(
                                    "нельзя деактивировать последнего администратора"
                                )
                    conn.execute(
                        f"UPDATE {_USERS_TABLE} SET is_active = false WHERE user_id = %s",
                        (user_id,),
                    )
                    append_audit(
                        conn,
                        actor_user_id=actor_user_id,
                        action=_ACTION_DEACTIVATE,
                        object_type=_OBJECT_TYPE,
                        object_id=user_id,
                        before={"is_active": old_active, "is_admin": was_admin},
                        after={"is_active": False, "is_admin": False},
                    )
                    # На деактивации строка agent_admins удалена (если была),
                    # поэтому пользователь гарантированно не администратор.
                    return AdminUser(user_id=user_id, is_active=False, is_admin=False)
        except psycopg.Error as exc:
            raise AdminUnavailableError(
                f"изменение активности недоступно: {shorten_error_message(str(exc))}"
            ) from exc
