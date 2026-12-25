"""Сервис реестра связей `agent_relationships` (S11029, ADR-006 §4.1–4.2).

Слой `application/services`: координация и валидация без IO. Порты:
`AdminRelationships` (чтение всех статусов и запись под `registry_writer`),
`AdminCatalog` (каталог `agent_data_sources`), `SchemaSnapshotStore` (снимок
под `agent_planner`). Валидация полей ребра — `admin_relationship_rules`
(чистые правила, R4 canon-check).

Жизненный цикл (R2 canon-check):
- `draft`: правка на месте (`update_draft`); активация после повторной
  валидации по текущему снимку (`reviewed_at=now()`,
  `ci_report={"deferred":"BL-026"}`); `deprecate` из `draft` — discard (DELETE
  нет);
- `active`: `PUT` = замена (`replace_active`: новая версия `draft`,
  `version+1`, + старая `deprecated`/`replaced_by` одной транзакцией);
  `deprecate` — вывод из эксплуатации (опционально `replaced_by` на активное
  ребро); повторный `activate`/`deprecate` — 409;
- `deprecated`: неизменяемо (PUT/activate/deprecate — 409).

Авто-refresh (ADR-015 §4 п.7): активация, деактивация и замена ставят
`enqueue_refresh_in_tx` в транзакции адаптера (новый `running`-job или
`rerun_requested=true` на активном) — сервис возвращает `refresh_job_id`/
`rerun_requested` в результате мутации.
"""

from __future__ import annotations

from text_to_sql_agent.application.ports.admin import (
    ADMIN_RELATIONSHIP_STATUS_ACTIVE,
    ADMIN_RELATIONSHIP_STATUS_DRAFT,
    AdminCatalog,
    AdminConflictError,
    AdminRelationships,
    AdminUnavailableError,
    AdminValidationError,
    Relationship,
    RelationshipFields,
    RelationshipMutationResult,
)
from text_to_sql_agent.application.ports.permission_store import RightsUnavailableError
from text_to_sql_agent.application.ports.schema_snapshot import (
    SchemaSnapshotStore,
    SnapshotDocumentError,
    parse_snapshot_tables,
)
from text_to_sql_agent.application.services.admin_relationship_rules import (
    snapshot_table_columns,
    validate_domain_filter,
    validate_edge_id,
    validate_relationship_fields,
    validate_replaced_by,
    validate_status_filter,
    validate_table_filter,
)


class AdminRelationshipsService:
    """Валидация и операции реестра связей (ADR-006 §4.1–4.2)."""

    def __init__(
        self,
        *,
        relationships: AdminRelationships,
        catalog: AdminCatalog,
        snapshots: SchemaSnapshotStore,
    ) -> None:
        self._relationships = relationships
        self._catalog = catalog
        self._snapshots = snapshots

    # --- чтение ---

    def list_relationships(
        self,
        *,
        status: str | None = None,
        table: str | None = None,
        domain: str | None = None,
    ) -> list[Relationship]:
        return self._relationships.list_relationships(
            status=validate_status_filter(status),
            table=validate_table_filter(table),
            domain=validate_domain_filter(domain),
        )

    # --- мутации ---

    def create_draft(
        self,
        *,
        actor_user_id: str,
        edge_id: str,
        fields: RelationshipFields,
    ) -> RelationshipMutationResult:
        edge = validate_edge_id(edge_id)
        normalized = self._validate(fields)
        return self._relationships.create_draft(
            actor_user_id=actor_user_id,
            edge_id=edge,
            fields=normalized,
        )

    def update_relationship(
        self,
        *,
        actor_user_id: str,
        edge_id: str,
        fields: RelationshipFields,
        new_edge_id: str | None = None,
    ) -> RelationshipMutationResult:
        edge = validate_edge_id(edge_id)
        current = self._relationships.get_relationship(edge)
        if current.status == ADMIN_RELATIONSHIP_STATUS_DRAFT:
            if new_edge_id is not None:
                raise AdminValidationError("new_edge_id допустим только при замене активного ребра")
            normalized = self._validate(fields)
            return self._relationships.update_draft(
                actor_user_id=actor_user_id,
                edge_id=edge,
                fields=normalized,
            )
        if current.status == ADMIN_RELATIONSHIP_STATUS_ACTIVE:
            if new_edge_id is None:
                raise AdminValidationError("для правки активного ребра нужен new_edge_id")
            new_id = validate_edge_id(new_edge_id)
            if new_id == edge:
                raise AdminValidationError("new_edge_id должен отличаться от текущего edge_id")
            normalized = self._validate(fields)
            return self._relationships.replace_active(
                actor_user_id=actor_user_id,
                edge_id=edge,
                new_edge_id=new_id,
                fields=normalized,
            )
        raise AdminConflictError("нельзя редактировать выведенное из эксплуатации ребро")

    def activate(self, *, actor_user_id: str, edge_id: str) -> RelationshipMutationResult:
        edge = validate_edge_id(edge_id)
        current = self._relationships.get_relationship(edge)
        if current.status != ADMIN_RELATIONSHIP_STATUS_DRAFT:
            raise AdminConflictError("активировать можно только черновик")
        # Повторная валидация по текущему снимку: дрейф схемы после создания
        # черновика не должен пропустить неактуальное ребро в active-вьюху.
        self._validate(current.fields)
        return self._relationships.activate(actor_user_id=actor_user_id, edge_id=edge)

    def deprecate(
        self,
        *,
        actor_user_id: str,
        edge_id: str,
        replaced_by: str | None = None,
    ) -> RelationshipMutationResult:
        edge = validate_edge_id(edge_id)
        replacement = validate_replaced_by(replaced_by)
        if replacement is not None and replacement == edge:
            raise AdminValidationError("replaced_by не может указывать на само ребро")
        current = self._relationships.get_relationship(edge)
        if current.status not in (
            ADMIN_RELATIONSHIP_STATUS_DRAFT,
            ADMIN_RELATIONSHIP_STATUS_ACTIVE,
        ):
            raise AdminConflictError("ребро уже выведено из эксплуатации")
        return self._relationships.deprecate(
            actor_user_id=actor_user_id,
            edge_id=edge,
            replaced_by=replacement,
        )

    # --- валидация по каталогу/снимку ---

    def _validate(self, fields: RelationshipFields) -> RelationshipFields:
        catalog_tables = frozenset(
            entry.table_name.strip().lower() for entry in self._catalog.list_metadata()
        )
        snapshot_tables = self._snapshot_tables()
        return validate_relationship_fields(
            fields=fields,
            catalog_tables=catalog_tables,
            snapshot_tables=snapshot_tables,
        )

    def _snapshot_tables(self) -> dict[str, dict[str, str]]:
        try:
            snapshot = self._snapshots.current()
        except RightsUnavailableError as exc:
            raise AdminUnavailableError("снимок схемы недоступен") from exc
        if snapshot is None:
            raise AdminUnavailableError("снимок схемы отсутствует")
        try:
            raw_tables = parse_snapshot_tables(snapshot.columns)
        except SnapshotDocumentError as exc:
            raise AdminUnavailableError("снимок схемы повреждён") from exc
        return {table: snapshot_table_columns(entry) for table, entry in raw_tables.items()}


__all__ = ["AdminRelationshipsService"]
