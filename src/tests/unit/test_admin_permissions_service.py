"""Юнит-тесты сервиса матрицы прав `AdminPermissionsService` (S11027, ADR-015)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

from text_to_sql_agent.application.ports.admin import (
    AdminUnavailableError,
    AdminValidationError,
    PermissionEntry,
)
from text_to_sql_agent.application.ports.permission_store import RightsUnavailableError
from text_to_sql_agent.application.ports.schema_snapshot import SchemaSnapshot
from text_to_sql_agent.application.services.admin_permissions_service import (
    AdminPermissionsService,
)
from text_to_sql_agent.infrastructure.persistence.permission_columns import (
    _normalize_columns,
    serialize_columns,
)

_NOW = datetime(2026, 12, 24, 12, 0, tzinfo=UTC)
_SNAPSHOT = SchemaSnapshot(
    source_key="pg",
    schema_name="public",
    revision_hash="rev-1",
    columns={
        "tables": [
            {"table": "orders", "columns": [{"name": "ID"}, {"name": "Name"}]},
            {"table": "products", "columns": [{"name": "product_id"}]},
        ]
    },
    ddl="",
)


class _FakeSnapshots:
    def __init__(
        self,
        snapshot: SchemaSnapshot | None = _SNAPSHOT,
        error: Exception | None = None,
    ) -> None:
        self.snapshot = snapshot
        self.error = error
        self.calls = 0

    def current(self, source_key: str = "pg") -> SchemaSnapshot | None:
        self.calls += 1
        if self.error is not None:
            raise self.error
        return self.snapshot

    def upsert(self, snapshot: SchemaSnapshot) -> bool:
        raise AssertionError("upsert not used")


class _FakePermissions:
    def __init__(
        self,
        *,
        catalog: frozenset[str] = frozenset({"orders", "products"}),
    ) -> None:
        self.catalog = catalog
        self.calls: list[tuple[str, Any]] = []

    def list_permissions(self, role: str | None = None) -> list[PermissionEntry]:
        self.calls.append(("list", role))
        return [
            PermissionEntry("analyst", "orders", "*", "u_admin", _NOW),
        ]

    def catalog_tables(self) -> frozenset[str]:
        self.calls.append(("catalog", None))
        return self.catalog

    def upsert_permission(
        self,
        *,
        actor_user_id: str,
        role: str,
        table_name: str,
        columns: str,
    ) -> PermissionEntry:
        self.calls.append(("upsert", (actor_user_id, role, table_name, columns)))
        return PermissionEntry(role, table_name, columns, actor_user_id, _NOW)

    def delete_permission(
        self,
        *,
        actor_user_id: str,
        role: str,
        table_name: str,
    ) -> PermissionEntry:
        self.calls.append(("delete", (actor_user_id, role, table_name)))
        return PermissionEntry(role, table_name, "*", "curator", _NOW)


def _service(
    permissions: _FakePermissions | None = None,
    snapshots: _FakeSnapshots | None = None,
) -> tuple[AdminPermissionsService, _FakePermissions, _FakeSnapshots]:
    perm = permissions or _FakePermissions()
    snap = snapshots or _FakeSnapshots()
    service = AdminPermissionsService(
        permissions=perm,
        snapshots=snap,
        normalize_columns=_normalize_columns,
        serialize_columns=serialize_columns,
    )
    return service, perm, snap


def test_list_permissions_filters_and_validates_role() -> None:
    service, perm, _ = _service()
    entries = service.list_permissions("analyst")
    assert entries[0].table_name == "orders"
    assert perm.calls == [("list", "analyst")]
    assert service.list_permissions(None) == entries
    assert perm.calls[-1] == ("list", None)
    for bad in ("", "bad role", "a/b", "a:b", "x" * 129):
        with pytest.raises(AdminValidationError):
            service.list_permissions(bad)


def test_upsert_canonicalizes_table_and_columns() -> None:
    service, perm, snap = _service()
    entry = service.upsert_permission(
        actor_user_id="u_admin",
        role="analyst",
        table_name="Orders",
        columns="ID, Name,id",
    )
    assert (entry.table_name, entry.columns) == ("orders", "id,name")
    assert perm.calls == [
        ("catalog", None),
        ("upsert", ("u_admin", "analyst", "orders", "id,name")),
    ]
    assert snap.calls == 1

    starred = service.upsert_permission(
        actor_user_id="u_admin",
        role="analyst",
        table_name="orders",
        columns="*,id",
    )
    assert starred.columns == "*"


def test_upsert_validates_table_catalog_snapshot_and_columns() -> None:
    service, perm, _ = _service()
    for table, columns in (
        ("no_such", "*"),  # вне agent_data_sources
        ("orders", "missing_column"),
        ("orders", "id,,name"),
        ("orders", "   "),
        ("orders", "x" * 4097),
        ("bad/table", "*"),
        ("bad:table", "*"),
    ):
        with pytest.raises(AdminValidationError):
            service.upsert_permission(
                actor_user_id="u_admin",
                role="analyst",
                table_name=table,
                columns=columns,
            )

    # products есть в снимке; проверим отдельный сервис с урезанным снимком.
    no_products = SchemaSnapshot(
        source_key="pg",
        schema_name="public",
        revision_hash="rev-2",
        columns={"tables": [{"table": "orders", "columns": [{"name": "id"}]}]},
        ddl="",
    )
    service2, perm2, _ = _service(snapshots=_FakeSnapshots(no_products))
    with pytest.raises(AdminValidationError, match="снимк"):
        service2.upsert_permission(
            actor_user_id="u_admin", role="analyst", table_name="products", columns="*"
        )
    assert perm2.calls == [("catalog", None)]


def test_snapshot_missing_corrupt_or_unavailable_is_503() -> None:
    for snapshots in (
        _FakeSnapshots(snapshot=None),
        _FakeSnapshots(error=RightsUnavailableError("db down")),
        _FakeSnapshots(
            snapshot=SchemaSnapshot(
                source_key="pg",
                schema_name="public",
                revision_hash="bad",
                columns={"tables": "not-a-list"},
                ddl="",
            )
        ),
    ):
        service, perm, _ = _service(snapshots=snapshots)
        with pytest.raises(AdminUnavailableError):
            service.upsert_permission(
                actor_user_id="u_admin",
                role="analyst",
                table_name="orders",
                columns="id",
            )
        assert perm.calls == [("catalog", None)]


def test_delete_validates_format_without_catalog_or_snapshot() -> None:
    service, perm, snap = _service()
    entry = service.delete_permission(actor_user_id="u_admin", role="analyst", table_name="Orders")
    assert entry.table_name == "orders"
    assert perm.calls == [("delete", ("u_admin", "analyst", "orders"))]
    assert snap.calls == 0
    for role, table in (("bad role", "orders"), ("analyst", "bad/table")):
        with pytest.raises(AdminValidationError):
            service.delete_permission(actor_user_id="u_admin", role=role, table_name=table)
    assert len(perm.calls) == 1
