"""Сборка админ-контура (S11025–S11028, ADR-015).

Composition — единственное место сборки: `apps` видит только этот объект и не
импортирует `infrastructure`/`config` напрямую (import-linter). Адаптеры ходят в
control-плоскость под `registry_writer` (единая роль записи, гранты `ctrl_0003`).

Fail-fast: пустой `REGISTRY_WRITER_PASSWORD` → отказ сборки (S00 правило 4).
S11028: каталог (`AdminCatalogService`: снимок `agent_planner`, живой
fingerprint `agent_ro`, метаданные `registry_writer`) и фоновый refresh-job
(`RefreshJobService` с шагами `composition.refresh_steps`; события — через
инъецированный `record_event` резидентного рантайма).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from text_to_sql_agent.application.ports.admin import (
    ADMIN_AUDIT_LIMIT_DEFAULT,
    ADMIN_PROPOSALS_LIMIT_DEFAULT,
    AdminAuditLog,
    AdminDirectory,
    AdminProposal,
    AdminProposals,
    AdminUnavailableError,
    AdminUserRoles,
    AuditEntry,
    CatalogMutationResult,
    CatalogView,
    PermissionEntry,
    RefreshJob,
    RefreshJobStore,
    Relationship,
    RelationshipFields,
    RelationshipMutationResult,
    SchemaStatus,
)
from text_to_sql_agent.application.ports.tracer import Tracer
from text_to_sql_agent.application.services.admin_catalog_service import AdminCatalogService
from text_to_sql_agent.application.services.admin_permissions_service import (
    AdminPermissionsService,
)
from text_to_sql_agent.application.services.admin_relationships_service import (
    AdminRelationshipsService,
)
from text_to_sql_agent.application.services.refresh_job_service import (
    EventRecorder,
    RefreshJobService,
)
from text_to_sql_agent.composition.refresh_steps import build_refresh_steps
from text_to_sql_agent.config.settings import Settings, load_settings
from text_to_sql_agent.infrastructure.persistence.permission_columns import (
    _normalize_columns,
    serialize_columns,
)
from text_to_sql_agent.infrastructure.persistence.pg_admin_audit_log import PgAdminAuditLog
from text_to_sql_agent.infrastructure.persistence.pg_admin_catalog import PgAdminCatalog
from text_to_sql_agent.infrastructure.persistence.pg_admin_directory import PgAdminDirectory
from text_to_sql_agent.infrastructure.persistence.pg_admin_permissions import PgAdminPermissions
from text_to_sql_agent.infrastructure.persistence.pg_admin_proposals import PgAdminProposals
from text_to_sql_agent.infrastructure.persistence.pg_admin_relationships import (
    PgAdminRelationships,
)
from text_to_sql_agent.infrastructure.persistence.pg_admin_user_roles import PgAdminUserRoles
from text_to_sql_agent.infrastructure.persistence.pg_catalog_revision import PgCatalogRevision
from text_to_sql_agent.infrastructure.persistence.pg_refresh_jobs import PgRefreshJobs
from text_to_sql_agent.infrastructure.persistence.pg_schema_snapshot_store import (
    PgSchemaSnapshotStore,
)


@dataclass(slots=True)
class AdminRuntime:
    """Собранный админ-контур: членство, аудит, роли, права, каталог и refresh-job."""

    settings: Settings
    directory: AdminDirectory
    audit: AdminAuditLog
    user_roles: AdminUserRoles | None = None
    permissions: AdminPermissionsService | None = None
    catalog: AdminCatalogService | None = None
    refresh: RefreshJobService | None = None
    refresh_jobs: RefreshJobStore | None = None
    relationships: AdminRelationshipsService | None = None
    proposals: AdminProposals | None = None

    @classmethod
    def build(
        cls,
        settings: Settings | None = None,
        *,
        tracer_sinks: Sequence[Tracer] = (),
        record_event: EventRecorder | None = None,
    ) -> AdminRuntime:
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
        refresh_jobs = PgRefreshJobs(dsn)
        catalog_adapter = PgAdminCatalog(dsn)
        snapshots = PgSchemaSnapshotStore(read_dsn=settings.agent_planner_dsn)
        catalog = AdminCatalogService(
            catalog=catalog_adapter,
            snapshots=snapshots,
            revision=PgCatalogRevision(settings.agent_ro_dsn.get_secret_value()),
            refresh_jobs=refresh_jobs,
        )
        relationships = AdminRelationshipsService(
            relationships=PgAdminRelationships(dsn),
            catalog=catalog_adapter,
            snapshots=PgSchemaSnapshotStore(read_dsn=settings.agent_planner_dsn),
        )
        refresh = RefreshJobService(
            store=refresh_jobs,
            steps=build_refresh_steps(
                settings,
                tracer_sinks=tracer_sinks,
            ),
            record_event=record_event,
        )
        return cls(
            settings=settings,
            directory=PgAdminDirectory(dsn),
            audit=PgAdminAuditLog(dsn),
            user_roles=PgAdminUserRoles(dsn),
            permissions=permissions,
            catalog=catalog,
            refresh=refresh,
            refresh_jobs=refresh_jobs,
            relationships=relationships,
            proposals=PgAdminProposals(dsn),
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

    # --- каталог и статус свежести (S11028) ---

    def _require_catalog(self) -> AdminCatalogService:
        if self.catalog is None:
            raise AdminUnavailableError("сервис каталога админ-контура не собран")
        return self.catalog

    def list_catalog(self) -> CatalogView:
        return self._require_catalog().list_catalog()

    def schema_status(self) -> SchemaStatus:
        return self._require_catalog().schema_status()

    def update_catalog_table(
        self,
        *,
        actor_user_id: str,
        table_name: str,
        display_name: str | None,
        description: str | None,
        aliases: list[str] | tuple[str, ...] | None,
    ) -> CatalogMutationResult:
        return self._require_catalog().update_metadata(
            actor_user_id=actor_user_id,
            table_name=table_name,
            display_name=display_name,
            description=description,
            aliases=aliases,
        )

    def add_catalog_table(
        self,
        *,
        actor_user_id: str,
        table_name: str,
        ds_id: str | None = None,
        protocol: str | None = None,
        display_name: str | None = None,
        description: str | None = None,
        aliases: list[str] | tuple[str, ...] | None = None,
    ) -> CatalogMutationResult:
        return self._require_catalog().add_table(
            actor_user_id=actor_user_id,
            table_name=table_name,
            ds_id=ds_id,
            protocol=protocol,
            display_name=display_name,
            description=description,
            aliases=aliases,
        )

    def delete_catalog_table(self, *, actor_user_id: str, table_name: str) -> CatalogMutationResult:
        return self._require_catalog().delete_table(
            actor_user_id=actor_user_id, table_name=table_name
        )

    # --- реестр связей (S11029) ---

    def _require_relationships(self) -> AdminRelationshipsService:
        if self.relationships is None:
            raise AdminUnavailableError("сервис реестра связей админ-контура не собран")
        return self.relationships

    def list_relationships(
        self,
        *,
        status: str | None = None,
        table: str | None = None,
        domain: str | None = None,
    ) -> list[Relationship]:
        return self._require_relationships().list_relationships(
            status=status, table=table, domain=domain
        )

    def create_relationship(
        self,
        *,
        actor_user_id: str,
        edge_id: str,
        fields: RelationshipFields,
    ) -> RelationshipMutationResult:
        return self._require_relationships().create_draft(
            actor_user_id=actor_user_id, edge_id=edge_id, fields=fields
        )

    def update_relationship(
        self,
        *,
        actor_user_id: str,
        edge_id: str,
        fields: RelationshipFields,
        new_edge_id: str | None = None,
    ) -> RelationshipMutationResult:
        return self._require_relationships().update_relationship(
            actor_user_id=actor_user_id,
            edge_id=edge_id,
            fields=fields,
            new_edge_id=new_edge_id,
        )

    def activate_relationship(
        self, *, actor_user_id: str, edge_id: str
    ) -> RelationshipMutationResult:
        return self._require_relationships().activate(actor_user_id=actor_user_id, edge_id=edge_id)

    def deprecate_relationship(
        self,
        *,
        actor_user_id: str,
        edge_id: str,
        replaced_by: str | None = None,
    ) -> RelationshipMutationResult:
        return self._require_relationships().deprecate(
            actor_user_id=actor_user_id, edge_id=edge_id, replaced_by=replaced_by
        )

    # --- очередь заявок (S11030) ---

    def _require_proposals(self) -> AdminProposals:
        if self.proposals is None:
            raise AdminUnavailableError("очередь заявок админ-контура не собрана")
        return self.proposals

    def list_proposals(self, limit: int = ADMIN_PROPOSALS_LIMIT_DEFAULT) -> list[AdminProposal]:
        return self._require_proposals().list_open(limit=limit)

    def dismiss_proposal(self, *, actor_user_id: str, proposal_id: int) -> None:
        self._require_proposals().dismiss(actor_user_id=actor_user_id, proposal_id=proposal_id)

    # --- refresh-job (S11028) ---

    def _require_refresh(self) -> RefreshJobService:
        if self.refresh is None:
            raise AdminUnavailableError("сервис refresh-job админ-контура не собран")
        return self.refresh

    def list_refresh_jobs(self, limit: int) -> list[RefreshJob]:
        return self._require_refresh().list_jobs(limit)

    def get_refresh_job(self, job_id: int) -> RefreshJob:
        return self._require_refresh().get_job(job_id)

    def start_refresh(self, *, actor_user_id: str) -> RefreshJob:
        return self._require_refresh().start_manual(actor_user_id=actor_user_id)

    def process_refresh_job(self, job_id: int) -> None:
        self._require_refresh().process_job(job_id)

    def fail_refresh_start(self, job_id: int) -> None:
        self._require_refresh().fail_started(job_id)

    def mark_refresh_interrupted(self) -> int:
        return self._require_refresh().mark_interrupted()
