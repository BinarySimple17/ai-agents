"""Сервис каталога и статуса свежести схемы (S11028, ADR-015 §4 п.7).

Слой `application/services`: координация и валидация без IO. Порты:
`AdminCatalog` (`agent_data_sources` под `registry_writer`), `SchemaSnapshotStore`
(снимок под `agent_planner`), `CatalogRevision` (живой fingerprint business-схемы
под `agent_ro`), `RefreshJobStore` (последний refresh-job). Снимок и каталог —
два источника, которые различаются в ответе (`in_snapshot`/`in_catalog`):
таблица из каталога без снимка и таблица снимка без каталога видны раздельно.

Ошибки: снимок недоступен/повреждён — `AdminUnavailableError` (503), нет в
снимке/невалидные поля — `AdminValidationError` (422), дубль/ссылки — `409`
(`AdminConflictError`), нет строки — `404` (`AdminNotFoundError`).
"""

from __future__ import annotations

from typing import Any

from text_to_sql_agent.application.ports.admin import (
    AdminCatalog,
    AdminUnavailableError,
    AdminValidationError,
    CatalogColumn,
    CatalogMutationResult,
    CatalogTable,
    CatalogView,
    RefreshJobStore,
    SchemaStatus,
)
from text_to_sql_agent.application.ports.catalog_revision import CatalogRevision
from text_to_sql_agent.application.ports.permission_store import RightsUnavailableError
from text_to_sql_agent.application.ports.schema_snapshot import (
    BUSINESS_SOURCE_KEY,
    SchemaSnapshot,
    SchemaSnapshotStore,
    SnapshotDocumentError,
    parse_snapshot_tables,
)
from text_to_sql_agent.application.services.admin_safety import (
    normalize_aliases,
    normalize_description,
    normalize_display_name,
    safe_error_text,
    validate_source_identifier,
    validate_table_name,
)

# Дефолт протокола бизнес-источника (контракт agent_data_sources: ds_id='pg', protocol='sql').
DEFAULT_SOURCE_PROTOCOL = "sql"

# Значения статуса свежести (S11028): снимок есть и совпадает с живой схемой;
# снимок устарел; снимка нет; снимок/живой срез недоступен или повреждён.
SCHEMA_STATUS_FRESH = "fresh"
SCHEMA_STATUS_STALE = "stale"
SCHEMA_STATUS_MISSING = "missing"
SCHEMA_STATUS_UNAVAILABLE = "unavailable"


class AdminCatalogService:
    """Каталог `agent_data_sources` + статус свежести снимка схемы."""

    def __init__(
        self,
        *,
        catalog: AdminCatalog,
        snapshots: SchemaSnapshotStore,
        revision: CatalogRevision | None = None,
        refresh_jobs: RefreshJobStore | None = None,
    ) -> None:
        self._catalog = catalog
        self._snapshots = snapshots
        self._revision = revision
        self._refresh_jobs = refresh_jobs

    # --- чтение ---

    def list_catalog(self) -> CatalogView:
        metadata = {entry.table_name: entry for entry in self._catalog.list_metadata()}
        snapshot = self._read_snapshot()
        snapshot_tables: dict[str, dict[str, Any]] = {}
        if snapshot is not None:
            snapshot_tables = self._parse_snapshot(snapshot)
        names = sorted(set(metadata) | set(snapshot_tables))
        tables: list[CatalogTable] = []
        for name in names:
            entry = snapshot_tables.get(name)
            meta = metadata.get(name)
            tables.append(
                CatalogTable(
                    table_name=name,
                    in_snapshot=entry is not None,
                    in_catalog=meta is not None,
                    snapshot_description=(
                        str(entry["description"])
                        if entry is not None and entry.get("description") is not None
                        else None
                    ),
                    columns=_snapshot_columns(entry),
                    metadata=meta,
                )
            )
        return CatalogView(
            tables=tables,
            snapshot_present=snapshot is not None,
            revision_hash=snapshot.revision_hash if snapshot is not None else None,
            taken_at=snapshot.taken_at if snapshot is not None else None,
        )

    def schema_status(self) -> SchemaStatus:
        last_job = self._latest_job()
        try:
            snapshot = self._snapshots.current()
        except RightsUnavailableError as exc:
            return SchemaStatus(
                status=SCHEMA_STATUS_UNAVAILABLE,
                fresh=None,
                snapshot_revision_hash=None,
                live_revision_hash=None,
                tables_count=0,
                columns_count=0,
                taken_at=None,
                live_error=safe_error_text(exc),
                last_job=last_job,
            )
        if snapshot is None:
            return SchemaStatus(
                status=SCHEMA_STATUS_MISSING,
                fresh=None,
                snapshot_revision_hash=None,
                live_revision_hash=None,
                tables_count=0,
                columns_count=0,
                taken_at=None,
                live_error=None,
                last_job=last_job,
            )
        try:
            tables = self._parse_snapshot(snapshot)
        except AdminUnavailableError as exc:
            return SchemaStatus(
                status=SCHEMA_STATUS_UNAVAILABLE,
                fresh=None,
                snapshot_revision_hash=snapshot.revision_hash,
                live_revision_hash=None,
                tables_count=0,
                columns_count=0,
                taken_at=snapshot.taken_at,
                live_error=safe_error_text(exc),
                last_job=last_job,
            )
        tables_count = len(tables)
        columns_count = sum(len(entry["columns"]) for entry in tables.values())
        live_hash: str | None = None
        live_error: str | None = None
        if self._revision is not None:
            try:
                live_hash = self._revision.revision()
            except RightsUnavailableError as exc:
                live_error = safe_error_text(exc)
        if live_error is not None:
            status = SCHEMA_STATUS_UNAVAILABLE
            fresh: bool | None = None
        elif live_hash is None:
            status = SCHEMA_STATUS_UNAVAILABLE
            fresh = None
        else:
            fresh = live_hash == snapshot.revision_hash
            status = SCHEMA_STATUS_FRESH if fresh else SCHEMA_STATUS_STALE
        return SchemaStatus(
            status=status,
            fresh=fresh,
            snapshot_revision_hash=snapshot.revision_hash,
            live_revision_hash=live_hash,
            tables_count=tables_count,
            columns_count=columns_count,
            taken_at=snapshot.taken_at,
            live_error=live_error,
            last_job=last_job,
        )

    # --- мутации ---

    def update_metadata(
        self,
        *,
        actor_user_id: str,
        table_name: str,
        display_name: str | None,
        description: str | None,
        aliases: list[str] | tuple[str, ...] | None,
    ) -> CatalogMutationResult:
        table = validate_table_name(table_name)
        return self._catalog.update_metadata(
            actor_user_id=actor_user_id,
            table_name=table,
            display_name=normalize_display_name(display_name),
            description=normalize_description(description),
            aliases=normalize_aliases(aliases),
        )

    def add_table(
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
        table = validate_table_name(table_name)
        snapshot = self._read_snapshot()
        if snapshot is None:
            raise AdminUnavailableError("снимок схемы отсутствует")
        tables = self._parse_snapshot(snapshot)
        if table not in tables:
            raise AdminValidationError("таблица отсутствует в снимке схемы")
        source = validate_source_identifier(
            ds_id if ds_id is not None and ds_id.strip() else BUSINESS_SOURCE_KEY,
            field="ds_id",
        )
        protocol_value = validate_source_identifier(
            protocol if protocol is not None and protocol.strip() else DEFAULT_SOURCE_PROTOCOL,
            field="protocol",
        )
        return self._catalog.add_table(
            actor_user_id=actor_user_id,
            table_name=table,
            ds_id=source,
            protocol=protocol_value,
            display_name=normalize_display_name(display_name),
            description=normalize_description(description),
            aliases=normalize_aliases(aliases),
        )

    def delete_table(self, *, actor_user_id: str, table_name: str) -> CatalogMutationResult:
        table = validate_table_name(table_name)
        return self._catalog.delete_table(actor_user_id=actor_user_id, table_name=table)

    # --- внутреннее ---

    def _read_snapshot(self) -> SchemaSnapshot | None:
        try:
            return self._snapshots.current()
        except RightsUnavailableError as exc:
            raise AdminUnavailableError("снимок схемы недоступен") from exc

    def _parse_snapshot(self, snapshot: SchemaSnapshot) -> dict[str, dict[str, Any]]:
        try:
            return parse_snapshot_tables(snapshot.columns)
        except SnapshotDocumentError as exc:
            raise AdminUnavailableError("снимок схемы повреждён") from exc

    def _latest_job(self) -> Any:
        if self._refresh_jobs is None:
            return None
        try:
            return self._refresh_jobs.latest_job()
        except AdminUnavailableError:
            return None


def _snapshot_columns(entry: dict[str, Any] | None) -> tuple[CatalogColumn, ...]:
    if entry is None:
        return ()
    columns: list[CatalogColumn] = []
    for raw in entry.get("columns", []):
        if not isinstance(raw, dict):
            continue
        name = raw.get("name")
        if not isinstance(name, str) or not name.strip():
            continue
        nullable_raw = raw.get("nullable")
        description_raw = raw.get("description")
        type_raw = raw.get("type")
        columns.append(
            CatalogColumn(
                name=name.strip(),
                data_type=type_raw if isinstance(type_raw, str) else "",
                nullable=nullable_raw if isinstance(nullable_raw, bool) else None,
                description=(
                    str(description_raw)
                    if isinstance(description_raw, str) and description_raw
                    else None
                ),
            )
        )
    return tuple(columns)


__all__ = [
    "DEFAULT_SOURCE_PROTOCOL",
    "SCHEMA_STATUS_FRESH",
    "SCHEMA_STATUS_MISSING",
    "SCHEMA_STATUS_STALE",
    "SCHEMA_STATUS_UNAVAILABLE",
    "AdminCatalogService",
]
