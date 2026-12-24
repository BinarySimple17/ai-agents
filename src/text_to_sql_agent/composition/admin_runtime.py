"""Сборка админ-контура (S11025, ADR-015).

Composition — единственное место сборки: `apps` видит только этот объект и не
импортирует `infrastructure`/`config` напрямую (import-linter). Адаптеры ходят в
control-плоскость под `registry_writer` (единая роль записи, гранты `ctrl_0003`).

Fail-fast: пустой `REGISTRY_WRITER_PASSWORD` → отказ сборки (S00 правило 4).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from text_to_sql_agent.application.ports.admin import (
    ADMIN_AUDIT_LIMIT_DEFAULT,
    AdminAuditLog,
    AdminDirectory,
    AdminUnavailableError,
    AdminUserRoles,
    AuditEntry,
    PermissionEntry,
)
from text_to_sql_agent.application.services.admin_permissions_service import (
    AdminPermissionsService,
)
from text_to_sql_agent.config.settings import Settings, load_settings
from text_to_sql_agent.infrastructure.persistence.permission_columns import (
    _normalize_columns,
    serialize_columns,
)
from text_to_sql_agent.infrastructure.persistence.pg_admin_audit_log import PgAdminAuditLog
from text_to_sql_agent.infrastructure.persistence.pg_admin_directory import PgAdminDirectory
from text_to_sql_agent.infrastructure.persistence.pg_admin_permissions import PgAdminPermissions
from text_to_sql_agent.infrastructure.persistence.pg_admin_user_roles import PgAdminUserRoles
from text_to_sql_agent.infrastructure.persistence.pg_schema_snapshot_store import (
    PgSchemaSnapshotStore,
)


@dataclass(slots=True)
class AdminRuntime:
    """Собранный админ-контур: членство, аудит, бизнес-роли пользователей."""

    settings: Settings
    directory: AdminDirectory
    audit: AdminAuditLog
    user_roles: AdminUserRoles | None = None
    permissions: AdminPermissionsService | None = None

    @classmethod
    def build(cls, settings: Settings | None = None) -> AdminRuntime:
        settings = settings or load_settings()
        if not settings.registry_writer_password.get_secret_value().strip():
            raise ValueError(
                "REGISTRY_WRITER_PASSWORD не задан — админ-контур не собирается "
                "(пароль роли — только из .env, S00 правило 4)"
            )
        dsn = settings.registry_writer_dsn
        permissions = AdminPermissionsService(
            permissions=PgAdminPermissions(dsn),
            snapshots=PgSchemaSnapshotStore(read_dsn=settings.agent_planner_dsn),
            normalize_columns=_normalize_columns,
            serialize_columns=serialize_columns,
        )
        return cls(
            settings=settings,
            directory=PgAdminDirectory(dsn),
            audit=PgAdminAuditLog(dsn),
            user_roles=PgAdminUserRoles(dsn),
            permissions=permissions,
        )

    # --- шов для apps (без импорта infrastructure) ---

    def is_admin(self, user_id: str) -> bool:
        return self.directory.is_admin(user_id)

    def audit_recent(self, limit: int = ADMIN_AUDIT_LIMIT_DEFAULT) -> list[AuditEntry]:
        return self.audit.list_recent(limit)

    def record_audit(
        self,
        *,
        actor_user_id: str,
        action: str,
        object_type: str,
        object_id: str | None = None,
        before: Any = None,
        after: Any = None,
    ) -> None:
        self.audit.record(
            actor_user_id=actor_user_id,
            action=action,
            object_type=object_type,
            object_id=object_id,
            before=before,
            after=after,
        )

    # --- бизнес-роли пользователей (S11026) ---

    def _require_user_roles(self) -> AdminUserRoles:
        if self.user_roles is None:
            raise AdminUnavailableError("хранилище ролей админ-контура не собрано")
        return self.user_roles

    def list_roles(self) -> list[str]:
        return self._require_user_roles().list_roles()

    def list_user_roles(self, user_id: str) -> list[str]:
        return self._require_user_roles().list_user_roles(user_id)

    def assign_role(self, *, actor_user_id: str, user_id: str, role: str) -> list[str]:
        return self._require_user_roles().assign_role(
            actor_user_id=actor_user_id, user_id=user_id, role=role
        )

    def unassign_role(self, *, actor_user_id: str, user_id: str, role: str) -> list[str]:
        return self._require_user_roles().unassign_role(
            actor_user_id=actor_user_id, user_id=user_id, role=role
        )

    def unassign_all_roles(self, *, actor_user_id: str, user_id: str) -> list[str]:
        return self._require_user_roles().unassign_all_roles(
            actor_user_id=actor_user_id, user_id=user_id
        )

    # --- матрица прав (S11027) ---

    def _require_permissions(self) -> AdminPermissionsService:
        if self.permissions is None:
            raise AdminUnavailableError("сервис матрицы прав админ-контура не собран")
        return self.permissions

    def list_permissions(self, role: str | None = None) -> list[PermissionEntry]:
        return self._require_permissions().list_permissions(role)

    def upsert_permission(
        self,
        *,
        actor_user_id: str,
        role: str,
        table_name: str,
        columns: str,
    ) -> PermissionEntry:
        return self._require_permissions().upsert_permission(
            actor_user_id=actor_user_id,
            role=role,
            table_name=table_name,
            columns=columns,
        )

    def delete_permission(
        self,
        *,
        actor_user_id: str,
        role: str,
        table_name: str,
    ) -> PermissionEntry:
        return self._require_permissions().delete_permission(
            actor_user_id=actor_user_id,
            role=role,
            table_name=table_name,
        )
