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
    AuditEntry,
)
from text_to_sql_agent.config.settings import Settings, load_settings
from text_to_sql_agent.infrastructure.persistence.pg_admin_audit_log import PgAdminAuditLog
from text_to_sql_agent.infrastructure.persistence.pg_admin_directory import PgAdminDirectory


@dataclass(slots=True)
class AdminRuntime:
    """Собранный админ-контур: членство администратора и append-only аудит."""

    settings: Settings
    directory: AdminDirectory
    audit: AdminAuditLog

    @classmethod
    def build(cls, settings: Settings | None = None) -> AdminRuntime:
        settings = settings or load_settings()
        if not settings.registry_writer_password.get_secret_value().strip():
            raise ValueError(
                "REGISTRY_WRITER_PASSWORD не задан — админ-контур не собирается "
                "(пароль роли — только из .env, S00 правило 4)"
            )
        dsn = settings.registry_writer_dsn
        return cls(
            settings=settings,
            directory=PgAdminDirectory(dsn),
            audit=PgAdminAuditLog(dsn),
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
