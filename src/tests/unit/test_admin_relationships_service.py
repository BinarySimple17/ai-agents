"""Юнит-тесты сервиса реестра связей (S11029) без IO.

Фейковые `AdminRelationships`/`AdminCatalog`/`SchemaSnapshotStore`: валидация
через каталог/снимок, матрица переходов (PUT draft/replace, activate, deprecate),
повторная валидация при активации, ошибки 422/409/503 и фильтры списка.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime

import pytest

from text_to_sql_agent.application.ports.admin import (
    AdminConflictError,
    AdminNotFoundError,
    AdminUnavailableError,
    AdminValidationError,
    CatalogMetadata,
    Relationship,
    RelationshipFields,
    RelationshipMutationResult,
)
from text_to_sql_agent.application.ports.permission_store import RightsUnavailableError
from text_to_sql_agent.application.ports.schema_snapshot import (
    BUSINESS_SOURCE_KEY,
    DEFAULT_SCHEMA_NAME,
    SchemaSnapshot,
)
from text_to_sql_agent.application.services.admin_relationships_service import (
    AdminRelationshipsService,
)

_NOW = datetime(2026, 12, 25, 10, 0, tzinfo=UTC)
_CATALOG = ("orders", "customers", "order_items", "invoices")
_SNAPSHOT_TABLES = [
    {
        "table": "orders",
        "columns": [
            {"name": "order_id", "type": "integer"},
            {"name": "customer_id", "type": "integer"},
            {"name": "status", "type": "text"},
        ],
    },
    {
        "table": "customers",
        "columns": [
            {"name": "customer_id", "type": "integer"},
            {"name": "email", "type": "text"},
        ],
    },
    {
        "table": "order_items",
        "columns": [
            {"name": "order_id", "type": "integer"},
            {"name": "product_id", "type": "integer"},
        ],
    },
    {
        "table": "invoices",
        "columns": [
            {"name": "invoice_id", "type": "integer"},
            {"name": "order_id", "type": "integer"},
        ],
    },
]


def _fields(**overrides: object) -> RelationshipFields:
    base: dict[str, object] = {
        "left_table": "orders",
        "left_columns": ("customer_id",),
        "right_table": "customers",
        "right_columns": ("customer_id",),
        "join_operator": "=",
        "join_type": "inner",
        "cardinality": "n:1",
        "fanout_guard": False,
        "mandatory_predicates": {"orders.status": "paid"},
        "temporal": None,
        "meaning": "заказ принадлежит клиенту",
        "intent_tags": ("buyer",),
        "usage_notes": None,
        "weight": 1.0,
        "domain": "sales",
        "owner": "curator",
    }
    base.update(overrides)
    return RelationshipFields(**base)  # type: ignore[arg-type]


def _relationship(
    edge_id: str = "e_new_customer",
    *,
    status: str = "draft",
    version: int = 1,
    replaced_by: str | None = None,
) -> Relationship:
    return Relationship(
        edge_id=edge_id,
        version=version,
        status=status,
        replaced_by=replaced_by,
        fields=_fields(left_columns=("customer_id",), right_columns=("customer_id",)),
        reviewed_at=_NOW if status == "active" else None,
        ci_report={"deferred": "BL-026"} if status == "active" else None,
        created_at=_NOW,
    )


class _FakeCatalog:
    def __init__(self, names: tuple[str, ...] = _CATALOG) -> None:
        self.names = names
        self.calls = 0

    def list_metadata(self) -> list[CatalogMetadata]:
        self.calls += 1
        return [
            CatalogMetadata(
                table_name=name,
                ds_id="pg",
                protocol="sql",
                display_name=None,
                description=None,
                aliases=(),
            )
            for name in self.names
        ]


class _FakeSnapshots:
    def __init__(self, snapshot: SchemaSnapshot | None | Exception) -> None:
        self._value = snapshot

    def current(self, source_key: str = BUSINESS_SOURCE_KEY) -> SchemaSnapshot | None:
        if isinstance(self._value, Exception):
            raise self._value
        return self._value

    def upsert(self, snapshot: SchemaSnapshot) -> bool:
        return True


def _snapshot(
    tables: list[dict[str, object]] | None = None,
    *,
    columns: object | None = None,
) -> SchemaSnapshot:
    return SchemaSnapshot(
        source_key=BUSINESS_SOURCE_KEY,
        schema_name=DEFAULT_SCHEMA_NAME,
        revision_hash="rev-1",
        columns={"tables": tables if tables is not None else _SNAPSHOT_TABLES}
        if columns is None
        else columns,
        ddl="",
        taken_at=_NOW,
    )


class _FakeRelationships:
    def __init__(self, existing: dict[str, Relationship] | None = None) -> None:
        self.items = dict(existing or {})
        self.calls: list[tuple[str, dict[str, object]]] = []
        self.list_args: tuple[object, ...] | None = None

    def list_relationships(
        self,
        *,
        status: str | None = None,
        table: str | None = None,
        domain: str | None = None,
    ) -> list[Relationship]:
        self.list_args = (status, table, domain)
        self.calls.append(("list", {"status": status, "table": table, "domain": domain}))
        return list(self.items.values())

    def get_relationship(self, edge_id: str) -> Relationship:
        self.calls.append(("get", {"edge_id": edge_id}))
        if edge_id not in self.items:
            raise AdminNotFoundError("связь не найдена")
        return self.items[edge_id]

    def create_draft(
        self, *, actor_user_id: str, edge_id: str, fields: RelationshipFields
    ) -> RelationshipMutationResult:
        self.calls.append(
            ("create", {"actor": actor_user_id, "edge_id": edge_id, "fields": fields})
        )
        rel = _relationship(edge_id, status="draft").__class__(
            edge_id=edge_id,
            version=1,
            status="draft",
            replaced_by=None,
            fields=fields,
            reviewed_at=None,
            ci_report=None,
            created_at=_NOW,
        )
        self.items[edge_id] = rel
        return RelationshipMutationResult(relationship=rel)

    def update_draft(
        self, *, actor_user_id: str, edge_id: str, fields: RelationshipFields
    ) -> RelationshipMutationResult:
        self.calls.append(
            ("update", {"actor": actor_user_id, "edge_id": edge_id, "fields": fields})
        )
        updated = replace(self.items[edge_id], fields=fields)
        self.items[edge_id] = updated
        return RelationshipMutationResult(relationship=updated)

    def replace_active(
        self,
        *,
        actor_user_id: str,
        edge_id: str,
        new_edge_id: str,
        fields: RelationshipFields,
    ) -> RelationshipMutationResult:
        self.calls.append(
            (
                "replace",
                {
                    "actor": actor_user_id,
                    "edge_id": edge_id,
                    "new_edge_id": new_edge_id,
                    "fields": fields,
                },
            )
        )
        old = self.items[edge_id]
        new = Relationship(
            edge_id=new_edge_id,
            version=old.version + 1,
            status="draft",
            replaced_by=None,
            fields=fields,
            reviewed_at=None,
            ci_report=None,
            created_at=_NOW,
        )
        self.items[edge_id] = replace(old, status="deprecated", replaced_by=new_edge_id)
        self.items[new_edge_id] = new
        return RelationshipMutationResult(
            relationship=new,
            replaced_edge_id=edge_id,
            refresh_job_id=7,
            rerun_requested=False,
        )

    def activate(self, *, actor_user_id: str, edge_id: str) -> RelationshipMutationResult:
        self.calls.append(("activate", {"actor": actor_user_id, "edge_id": edge_id}))
        current = self.items[edge_id]
        active = replace(
            current,
            status="active",
            reviewed_at=_NOW,
            ci_report={"deferred": "BL-026"},
        )
        self.items[edge_id] = active
        return RelationshipMutationResult(
            relationship=active, refresh_job_id=8, rerun_requested=False
        )

    def deprecate(
        self,
        *,
        actor_user_id: str,
        edge_id: str,
        replaced_by: str | None = None,
    ) -> RelationshipMutationResult:
        self.calls.append(
            (
                "deprecate",
                {"actor": actor_user_id, "edge_id": edge_id, "replaced_by": replaced_by},
            )
        )
        current = self.items[edge_id]
        updated = replace(current, status="deprecated", replaced_by=replaced_by)
        self.items[edge_id] = updated
        was_active = current.status == "active"
        return RelationshipMutationResult(
            relationship=updated,
            refresh_job_id=9 if was_active else None,
            rerun_requested=not was_active,
        )


def _service(
    relationships: _FakeRelationships,
    *,
    snapshots: _FakeSnapshots | None = None,
    catalog: _FakeCatalog | None = None,
) -> AdminRelationshipsService:
    return AdminRelationshipsService(
        relationships=relationships,
        catalog=catalog or _FakeCatalog(),
        snapshots=snapshots or _FakeSnapshots(_snapshot()),
    )


def test_list_normalizes_filters_and_validates_status() -> None:
    relationships = _FakeRelationships()
    service = _service(relationships)
    assert service.list_relationships(status=" ACTIVE ", table=" Orders ", domain=" sales ") == []
    assert relationships.list_args == ("active", "orders", "sales")
    assert service.list_relationships(status=None, table=" ", domain="  ") == []
    assert relationships.list_args == (None, None, None)
    with pytest.raises(AdminValidationError):
        service.list_relationships(status="archived")


def test_create_draft_validates_and_normalizes_fields() -> None:
    relationships = _FakeRelationships()
    service = _service(relationships)
    result = service.create_draft(
        actor_user_id="u_admin",
        edge_id="e_new_customer",
        fields=_fields(left_table="Orders", right_table="Customers"),
    )
    assert result.relationship.status == "draft"
    assert result.relationship.fields.left_table == "orders"
    assert result.relationship.fields.right_table == "customers"
    assert result.refresh_job_id is None
    assert relationships.calls[-1][0] == "create"
    assert relationships.calls[-1][1]["edge_id"] == "e_new_customer"


def test_create_draft_rejects_unknown_column_and_self_join_without_adapter_call() -> None:
    relationships = _FakeRelationships()
    service = _service(relationships)
    with pytest.raises(AdminValidationError):
        service.create_draft(
            actor_user_id="u_admin",
            edge_id="e_bad",
            fields=_fields(right_columns=("missing",)),
        )
    with pytest.raises(AdminValidationError):
        service.create_draft(
            actor_user_id="u_admin",
            edge_id="e_self",
            fields=_fields(right_table="orders"),
        )
    assert relationships.calls == []


def test_update_draft_and_active_rules() -> None:
    relationships = _FakeRelationships({"e_new_customer": _relationship()})
    service = _service(relationships)
    updated = service.update_relationship(
        actor_user_id="u_admin",
        edge_id="e_new_customer",
        fields=_fields(meaning="новый смысл"),
    )
    assert updated.relationship.fields.meaning == "новый смысл"
    assert relationships.calls[-1][0] == "update"
    with pytest.raises(AdminValidationError, match="new_edge_id"):
        service.update_relationship(
            actor_user_id="u_admin",
            edge_id="e_new_customer",
            fields=_fields(),
            new_edge_id="e_v2",
        )

    relationships.items["e_new_customer"] = _relationship(status="active")
    with pytest.raises(AdminValidationError, match="new_edge_id"):
        service.update_relationship(
            actor_user_id="u_admin",
            edge_id="e_new_customer",
            fields=_fields(),
        )
    with pytest.raises(AdminValidationError, match="отличаться"):
        service.update_relationship(
            actor_user_id="u_admin",
            edge_id="e_new_customer",
            fields=_fields(),
            new_edge_id="e_new_customer",
        )
    replaced = service.update_relationship(
        actor_user_id="u_admin",
        edge_id="e_new_customer",
        fields=_fields(meaning="версия 2"),
        new_edge_id="e_new_customer_v2",
    )
    assert replaced.replaced_edge_id == "e_new_customer"
    assert replaced.relationship.edge_id == "e_new_customer_v2"
    assert replaced.relationship.version == 2
    assert replaced.refresh_job_id == 7
    assert relationships.calls[-1][0] == "replace"

    relationships.items["e_new_customer_v2"] = replace(
        relationships.items["e_new_customer_v2"], status="deprecated"
    )
    with pytest.raises(AdminConflictError):
        service.update_relationship(
            actor_user_id="u_admin",
            edge_id="e_new_customer_v2",
            fields=_fields(),
        )


def test_update_missing_returns_not_found() -> None:
    service = _service(_FakeRelationships())
    with pytest.raises(AdminNotFoundError):
        service.update_relationship(actor_user_id="u_admin", edge_id="e_missing", fields=_fields())


def test_activate_only_draft_and_revalidates_against_current_snapshot() -> None:
    relationships = _FakeRelationships({"e_new_customer": _relationship()})
    service = _service(relationships)
    result = service.activate(actor_user_id="u_admin", edge_id="e_new_customer")
    assert result.relationship.status == "active"
    assert result.refresh_job_id == 8
    assert relationships.calls[-1][0] == "activate"

    relationships.items["e_active"] = _relationship("e_active", status="active")
    with pytest.raises(AdminConflictError):
        service.activate(actor_user_id="u_admin", edge_id="e_active")

    relationships.items["e_draft_drift"] = Relationship(
        edge_id="e_draft_drift",
        version=1,
        status="draft",
        replaced_by=None,
        fields=_fields(mandatory_predicates={"status": "paid"}),
        reviewed_at=None,
        ci_report=None,
        created_at=_NOW,
    )
    drifted = _FakeSnapshots(
        _snapshot([{"table": "orders", "columns": [{"name": "order_id", "type": "integer"}]}])
    )
    drift_service = _service(relationships, snapshots=drifted)
    with pytest.raises(AdminValidationError):
        drift_service.activate(actor_user_id="u_admin", edge_id="e_draft_drift")


def test_missing_or_broken_snapshot_is_503() -> None:
    relationships = _FakeRelationships({"e_new_customer": _relationship()})
    for snapshot in (
        None,
        RightsUnavailableError("db down postgresql://u:p@host/db"),
        _snapshot(columns={"tables": "bad"}),
        _snapshot(columns={"tables": [{"table": "", "columns": []}]}),
    ):
        service = _service(relationships, snapshots=_FakeSnapshots(snapshot))
        with pytest.raises(AdminUnavailableError):
            service.create_draft(
                actor_user_id="u_admin", edge_id="e_new_customer", fields=_fields()
            )


def test_catalog_table_missing_is_422_and_catalog_failure_propagates() -> None:
    relationships = _FakeRelationships()
    service = _service(relationships, catalog=_FakeCatalog(("orders",)))
    with pytest.raises(AdminValidationError, match="каталоге"):
        service.create_draft(actor_user_id="u_admin", edge_id="e_new_customer", fields=_fields())

    class _DownCatalog(_FakeCatalog):
        def list_metadata(self) -> list[CatalogMetadata]:
            raise AdminUnavailableError("каталог недоступен")

    broken_service = _service(relationships, catalog=_DownCatalog())
    with pytest.raises(AdminUnavailableError):
        broken_service.create_draft(
            actor_user_id="u_admin", edge_id="e_new_customer", fields=_fields()
        )


def test_deprecate_active_draft_and_invariants() -> None:
    relationships = _FakeRelationships(
        {
            "e_active": _relationship("e_active", status="active"),
            "e_draft": _relationship("e_draft", status="draft"),
            "e_deprecated": _relationship("e_deprecated", status="deprecated"),
        }
    )
    service = _service(relationships)

    active_result = service.deprecate(
        actor_user_id="u_admin", edge_id="e_active", replaced_by="e_other_active"
    )
    assert active_result.relationship.status == "deprecated"
    assert active_result.relationship.replaced_by == "e_other_active"
    assert relationships.calls[-1][1]["replaced_by"] == "e_other_active"
    assert active_result.refresh_job_id == 9

    draft_result = service.deprecate(actor_user_id="u_admin", edge_id="e_draft")
    assert draft_result.relationship.status == "deprecated"
    assert draft_result.refresh_job_id is None

    with pytest.raises(AdminValidationError, match="само ребро"):
        service.deprecate(
            actor_user_id="u_admin", edge_id="e_deprecated", replaced_by="e_deprecated"
        )
    with pytest.raises(AdminValidationError, match="edge_id"):
        service.deprecate(actor_user_id="u_admin", edge_id="e_deprecated", replaced_by="Bad-ID")
    with pytest.raises(AdminConflictError):
        service.deprecate(actor_user_id="u_admin", edge_id="e_deprecated")


def test_deprecate_missing_returns_not_found() -> None:
    service = _service(_FakeRelationships())
    with pytest.raises(AdminNotFoundError):
        service.deprecate(actor_user_id="u_admin", edge_id="e_missing")
