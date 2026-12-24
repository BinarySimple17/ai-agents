"""Порты админ-контура (S11025, ADR-015).

`AdminDirectory` — членство в `agent_admins` (platform_admin — не бизнес-роль);
проверяется на каждый админ-запрос по verified `user_id`, fail-closed (сбой БД —
`AdminUnavailableError`, не тихий `False`).

`AdminAuditLog` — append-only журнал административных действий
(`agent_admin_audit_log`): запись `record(...)` и чтение последних записей
`list_recent(limit)` (просмотр в `/admin/audit`). Секреты, пароли/хэши и DSN в
аудит не передаются — ответственность вызывающего кода.

Ошибки стыка типизированы (прецедент `EdgeProposalError`/`VectorStoreError`):
`AdminUnavailableError` — сбой control-БД (соединение/права/запрос) с коротким
безопасным сообщением; нарушение контракта вызова — `ValueError`.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol, runtime_checkable

# Лимит просмотра журнала действий: 50 — рабочий экран, 200 — потолок запроса
# (защита от вытягивания всей таблицы одним GET; ADR-015 §4 п.5).
ADMIN_AUDIT_LIMIT_DEFAULT = 50
ADMIN_AUDIT_LIMIT_MAX = 200

# Валидация полей админ-контура (S11026): длины — как у входа (RFC 5321 для
# user_id/email, парольная фраза 1024); роль — имя в agent_permissions.
ADMIN_USER_ID_MAX_CHARS = 320
ADMIN_PASSWORD_MAX_CHARS = 1024
ADMIN_ROLE_MAX_CHARS = 128
ADMIN_TABLE_NAME_MAX_CHARS = 128
ADMIN_PERMISSION_COLUMNS_MAX_CHARS = 4096

# Литералы audit/event actions админ-контура (единый источник для адаптеров и
# apps; SoT имён — observability.md v1.29).
ADMIN_ACTION_USER_ROLE_ASSIGN = "user_role.assign"
ADMIN_ACTION_USER_ROLE_UNASSIGN = "user_role.unassign"
ADMIN_ACTION_PERMISSION_UPSERT = "permission.upsert"
ADMIN_ACTION_PERMISSION_DELETE = "permission.delete"
ADMIN_OBJECT_TYPE_PERMISSION = "permission"
# Ключ pg_advisory_xact_lock для сериализации проверки «последний админ»
# при деактивации администратора (ASCII 'ADMI' = 0x41444D49; константа, не
# литерал в SQL — правка ключа должна быть осознанной).
ADMIN_ADMINS_LOCK_KEY = 0x41444D49


class AdminUnavailableError(Exception):
    """Сбой control-БД админ-контура: человекочитаемое безопасное сообщение."""


class AdminActionError(Exception):
    """Бизнес-отказ админ-действия (безопасный текст для 4xx)."""


class AdminValidationError(AdminActionError):
    """Невалидные входные данные/роль/пользователь (422)."""


class AdminNotFoundError(AdminActionError):
    """Объект админ-действия не найден (404)."""


class AdminConflictError(AdminActionError):
    """Конфликт состояния (дубль/повтор, 409)."""


class AdminLastAdminError(AdminConflictError):
    """Нельзя деактивировать последнего активного администратора (409 last_admin)."""


@dataclass(frozen=True, slots=True)
class AdminUser:
    """Пользователь `auth.auth_users` в админ-API (без хэша/пароля)."""

    user_id: str
    is_active: bool
    is_admin: bool = False


@dataclass(frozen=True, slots=True)
class PermissionEntry:
    """Право роли на таблицу (`agent_permissions`, schema `public`, S11027)."""

    role: str
    table_name: str
    columns: str
    updated_by: str | None
    updated_at: datetime | None


@dataclass(frozen=True, slots=True)
class AuditEntry:
    """Запись `agent_admin_audit_log` для чтения/API."""

    log_id: int
    actor_user_id: str
    action: str
    object_type: str
    object_id: str | None
    before: Any
    after: Any
    created_at: datetime | None


@runtime_checkable
class AdminDirectory(Protocol):
    """Членство в `agent_admins` (platform_admin)."""

    def is_admin(self, user_id: str) -> bool:
        """True — пользователь администратор; сбой БД → `AdminUnavailableError`."""
        ...


@runtime_checkable
class AdminUserRoles(Protocol):
    """Привязка бизнес-ролей пользователям (`agent_user_roles`, S11026).

    Запись и аудит — в одной транзакции на одном соединении; роль обязана
    существовать в `agent_permissions` (таблица `agent_user_roles` без FK).
    Существование `user_id` в `auth` здесь не проверяется — `agent-api` не
    читает схему `auth` (граница ADR-015 §4 п.3).
    """

    def list_roles(self) -> list[str]: ...

    def list_user_roles(self, user_id: str) -> list[str]: ...

    def assign_role(self, *, actor_user_id: str, user_id: str, role: str) -> list[str]: ...

    def unassign_role(self, *, actor_user_id: str, user_id: str, role: str) -> list[str]: ...

    def unassign_all_roles(self, *, actor_user_id: str, user_id: str) -> list[str]: ...


@runtime_checkable
class AdminPermissions(Protocol):
    """Матрица прав `agent_permissions` (`registry_writer`, S11027).

    Адаптер читает каталог `agent_data_sources` и пишет строки прав/аудит в
    одной транзакции на одном соединении. Валидация значений по снимку —
    зона `AdminPermissionsService` (снимок читает `SchemaSnapshotStore`).
    """

    def list_permissions(self, role: str | None = None) -> list[PermissionEntry]: ...

    def catalog_tables(self) -> frozenset[str]: ...

    def upsert_permission(
        self,
        *,
        actor_user_id: str,
        role: str,
        table_name: str,
        columns: str,
    ) -> PermissionEntry: ...

    def delete_permission(
        self,
        *,
        actor_user_id: str,
        role: str,
        table_name: str,
    ) -> PermissionEntry: ...


@runtime_checkable
class AdminAuditLog(Protocol):
    """Append-only журнал действий администраторов."""

    def record(
        self,
        *,
        actor_user_id: str,
        action: str,
        object_type: str,
        object_id: str | None = None,
        before: Any = None,
        after: Any = None,
    ) -> None:
        """INSERT записи аудита; пустой return — успех."""
        ...

    def list_recent(self, limit: int = ADMIN_AUDIT_LIMIT_DEFAULT) -> list[AuditEntry]:
        """Последние записи по `created_at DESC` (новые первыми)."""
        ...
