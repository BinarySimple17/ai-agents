"""Юнит-тесты сервиса каталога и статуса свежести (S11028).

Без инфры: фейковые `AdminCatalog`, `SchemaSnapshotStore`, `CatalogRevision`,
`RefreshJobStore`. Проверяются: union таблиц снимка/каталога с флагами,
валидация метаданных и таблицы по снимку, дефолты `ds_id`/`protocol`,
статусы свежести fresh/stale/missing/unavailable и безопасный текст ошибки.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime

import pytest

from text_to_sql_agent.application.ports.admin import (
    AdminConflictError,
    AdminUnavailableError,
    AdminValidationError,
    CatalogMetadata,
    CatalogMutationResult,
    RefreshJob,
)
from text_to_sql_agent.application.ports.permission_store import RightsUnavailableError
from text_to_sql_agent.application.ports.schema_snapshot import (
    BUSINESS_SOURCE_KEY,
    DEFAULT_SCHEMA_NAME,
    SchemaSnapshot,
)
from text_to_sql_agent.application.services.admin_catalog_service import (
    SCHEMA_STATUS_FRESH,
    SCHEMA_STATUS_MISSING,
    SCHEMA_STATUS_STALE,
    SCHEMA_STATUS_UNAVAILABLE,
    AdminCatalogService,
)

_NOW = datetime(2026, 12, 24, 12, 0, tzinfo=UTC)
_SNAPSHOT_COLUMNS = {
    "tables": [
        {
            "table": "orders",
            "description": "Заказы клиентов",
            "columns": [
                {
                    "name": "order_id",
                    "type": "integer",
                    "nullable": False,
                    "position": 1,
                    "description": "ID заказа",
                },
                {
                    "name": "customer_id",
                    "type": "integer",
                    "nullable": False,
                    "position": 2,
                    "description": None,
                },
            ],
        },
        {
            "table": "employees",
            "description": None,
            "columns": [{"name": "employee_id", "type": "integer", "nullable": False}],
        },
    ]
}


@dataclass
class _FakeCatalog:
    metadata: list[CatalogMetadata] = field(
        default_factory=lambda: [
            CatalogMetadata(
                table_name="orders",
                ds_id="pg",
                protocol="sql",
                display_name="Заказы",
                description="Заказы",
                aliases=("заказ",),
            ),
            CatalogMetadata(
                table_name="legacy",
                ds_id="pg",
                protocol="sql",
                display_name=None,
                description=None,
                aliases=(),
            ),
        ]
    )
    calls: list[tuple[str, object]] = field(default_factory=list)
    delete_error: Exception | None = None

    def list_metadata(self) -> list[CatalogMetadata]:
        return list(self.metadata)

    def update_metadata(
        self,
        *,
        actor_user_id: str,
        table_name: str,
        display_name: str | None,
        description: str | None,
        aliases: tuple[str, ...],
    ) -> CatalogMutationResult:
        self.calls.append(
            ("update", (actor_user_id, table_name, display_name, description, aliases))
        )
        meta = CatalogMetadata(
            table_name=table_name,
            ds_id="pg",
            protocol="sql",
            display_name=display_name,
            description=description,
            aliases=aliases,
        )
        return CatalogMutationResult(metadata=meta, refresh_job_id=7, rerun_requested=False)

    def add_table(
        self,
        *,
        actor_user_id: str,
        table_name: str,
        ds_id: str,
        protocol: str,
        display_name: str | None,
        description: str | None,
        aliases: tuple[str, ...],
    ) -> CatalogMutationResult:
        self.calls.append(
            (
                "add",
                (actor_user_id, table_name, ds_id, protocol, display_name, description, aliases),
            )
        )
        meta = CatalogMetadata(
            table_name=table_name,
            ds_id=ds_id,
            protocol=protocol,
            display_name=display_name,
            description=description,
            aliases=aliases,
        )
        return CatalogMutationResult(metadata=meta, refresh_job_id=None, rerun_requested=True)

    def delete_table(self, *, actor_user_id: str, table_name: str) -> CatalogMutationResult:
        if self.delete_error is not None:
            raise self.delete_error
        self.calls.append(("delete", (actor_user_id, table_name)))
        meta = CatalogMetadata(table_name, "pg", "sql", "x", "x", ())
        return CatalogMutationResult(metadata=meta, refresh_job_id=8, rerun_requested=False)


class _FakeSnapshots:
    def __init__(self, snapshot: SchemaSnapshot | None | Exception) -> None:
        self._snapshot = snapshot

    def current(self, source_key: str = BUSINESS_SOURCE_KEY) -> SchemaSnapshot | None:
        if isinstance(self._snapshot, Exception):
            raise self._snapshot
        return self._snapshot

    def upsert(self, snapshot: SchemaSnapshot) -> bool:
        raise AssertionError("upsert не должен вызываться сервисом каталога")


class _FakeRevision:
    def __init__(self, value: str | Exception) -> None:
        self._value = value

    def revision(self) -> str:
        if isinstance(self._value, Exception):
            raise self._value
        return self._value


class _FakeJobs:
    def __init__(self, latest: RefreshJob | None | Exception = None) -> None:
        self._latest = latest

    def latest_job(self) -> RefreshJob | None:
        if isinstance(self._latest, Exception):
            raise self._latest
        return self._latest


def _snapshot(revision_hash: str = "rev-1") -> SchemaSnapshot:
    return SchemaSnapshot(
        source_key=BUSINESS_SOURCE_KEY,
        schema_name=DEFAULT_SCHEMA_NAME,
        revision_hash=revision_hash,
        columns=_SNAPSHOT_COLUMNS,
        ddl="",
        taken_at=_NOW,
    )


def _job(job_id: int = 3) -> RefreshJob:
    return RefreshJob(
        job_id=job_id,
        status="done",
        steps=[{"name": "ingest_schema_snapshot", "status": "done"}],
        error=None,
        started_by="u_admin",
        started_at=_NOW,
        finished_at=_NOW,
        rerun_requested=False,
    )


def _service(
    *,
    catalog: _FakeCatalog | None = None,
    snapshot: SchemaSnapshot | None | Exception = None,
    revision: str | Exception | None = "rev-1",
    jobs: RefreshJob | None | Exception = None,
) -> tuple[AdminCatalogService, _FakeCatalog]:
    fake_catalog = catalog or _FakeCatalog()
    return (
        AdminCatalogService(
            catalog=fake_catalog,
            snapshots=_FakeSnapshots(snapshot if snapshot is not None else _snapshot()),
            revision=_FakeRevision(revision) if revision is not None else None,
            refresh_jobs=_FakeJobs(jobs),
        ),
        fake_catalog,
    )


def test_list_catalog_unions_snapshot_and_catalog_with_flags() -> None:
    service, _ = _service()
    view = service.list_catalog()

    assert view.snapshot_present is True
    assert view.revision_hash == "rev-1"
    assert view.taken_at == _NOW
    by_name = {table.table_name: table for table in view.tables}
    assert list(by_name) == ["employees", "legacy", "orders"]

    orders = by_name["orders"]
    assert (orders.in_snapshot, orders.in_catalog) == (True, True)
    assert orders.snapshot_description == "Заказы клиентов"
    assert [c.name for c in orders.columns] == ["order_id", "customer_id"]
    assert orders.columns[0].data_type == "integer"
    assert orders.columns[0].nullable is False
    assert orders.columns[0].description == "ID заказа"
    assert orders.metadata is not None and orders.metadata.display_name == "Заказы"

    employees = by_name["employees"]
    assert (employees.in_snapshot, employees.in_catalog) == (True, False)
    assert employees.metadata is None

    legacy = by_name["legacy"]
    assert (legacy.in_snapshot, legacy.in_catalog) == (False, True)
    assert legacy.columns == ()
    assert legacy.metadata is not None


def test_list_catalog_missing_snapshot_marks_catalog_only() -> None:
    service = AdminCatalogService(
        catalog=_FakeCatalog(),
        snapshots=_FakeSnapshots(None),
    )
    view = service.list_catalog()
    assert view.snapshot_present is False
    assert view.revision_hash is None
    assert {table.table_name for table in view.tables} == {"orders", "legacy"}
    assert all(table.in_snapshot is False for table in view.tables)


def test_list_catalog_snapshot_unavailable_or_corrupt_is_503() -> None:
    service = AdminCatalogService(
        catalog=_FakeCatalog(),
        snapshots=_FakeSnapshots(RightsUnavailableError("db down: postgresql://u:p@h/x")),
    )
    with pytest.raises(AdminUnavailableError, match="снимок схемы недоступен"):
        service.list_catalog()

    broken = SchemaSnapshot("pg", "public", "rev", {"bad": "shape"}, "", _NOW)
    service = AdminCatalogService(catalog=_FakeCatalog(), snapshots=_FakeSnapshots(broken))
    with pytest.raises(AdminUnavailableError, match="снимок схемы повреждён"):
        service.list_catalog()


def test_update_metadata_validates_and_normalizes() -> None:
    service, catalog = _service()
    result = service.update_metadata(
        actor_user_id="u_admin",
        table_name="Orders",
        display_name="  Заказы  ",
        description="  Описание  ",
        aliases=["заказ", " заказ ", " order "],
    )
    assert result.refresh_job_id == 7
    assert catalog.calls == [
        ("update", ("u_admin", "orders", "Заказы", "Описание", ("заказ", "order")))
    ]

    base_kwargs = {"display_name": None, "description": None, "aliases": []}
    for overrides in (
        {"table_name": "bad name"},
        {"table_name": "orders", "display_name": "x" * 257},
        {"table_name": "orders", "description": "x" * 2049},
        {"table_name": "orders", "aliases": [""]},
        {"table_name": "orders", "aliases": ["x" * 129]},
        {"table_name": "orders", "aliases": ["a"] * 65},
    ):
        with pytest.raises(AdminValidationError):
            service.update_metadata(actor_user_id="u_admin", **{**base_kwargs, **overrides})
    assert len(catalog.calls) == 1


def test_add_table_requires_snapshot_table_and_defaults_source() -> None:
    service, catalog = _service()
    result = service.add_table(actor_user_id="u_admin", table_name="Employees")
    assert result.rerun_requested is True and result.refresh_job_id is None
    assert catalog.calls[-1] == (
        "add",
        ("u_admin", "employees", "pg", "sql", None, None, ()),
    )

    service.add_table(
        actor_user_id="u_admin",
        table_name="orders",
        ds_id="PG",
        protocol="SQL",
        display_name="Заказы",
        aliases=["заказ"],
    )
    assert catalog.calls[-1] == (
        "add",
        ("u_admin", "orders", "pg", "sql", "Заказы", None, ("заказ",)),
    )

    with pytest.raises(AdminValidationError, match="отсутствует в снимке"):
        service.add_table(actor_user_id="u_admin", table_name="ghost")


def test_add_table_without_or_broken_snapshot_is_503() -> None:
    service = AdminCatalogService(
        catalog=_FakeCatalog(),
        snapshots=_FakeSnapshots(None),
    )
    with pytest.raises(AdminUnavailableError, match="снимок схемы отсутствует"):
        service.add_table(actor_user_id="u_admin", table_name="orders")

    service = AdminCatalogService(
        catalog=_FakeCatalog(),
        snapshots=_FakeSnapshots(RightsUnavailableError("down")),
    )
    with pytest.raises(AdminUnavailableError, match="снимок схемы недоступен"):
        service.add_table(actor_user_id="u_admin", table_name="orders")


def test_delete_table_delegates_and_propagates_conflict() -> None:
    service, catalog = _service()
    result = service.delete_table(actor_user_id="u_admin", table_name="LEGACY")
    assert result.refresh_job_id == 8
    assert catalog.calls[-1] == ("delete", ("u_admin", "legacy"))

    conflict = _FakeCatalog(delete_error=AdminConflictError("таблица используется"))
    service = AdminCatalogService(catalog=conflict, snapshots=_FakeSnapshots(_snapshot()))
    with pytest.raises(AdminConflictError):
        service.delete_table(actor_user_id="u_admin", table_name="orders")


def test_schema_status_fresh_and_stale() -> None:
    service, _ = _service(revision="rev-1", jobs=_job(5))
    status = service.schema_status()
    assert status.status == SCHEMA_STATUS_FRESH
    assert status.fresh is True
    assert status.snapshot_revision_hash == "rev-1"
    assert status.live_revision_hash == "rev-1"
    assert status.tables_count == 2
    assert status.columns_count == 3
    assert status.taken_at == _NOW
    assert status.live_error is None
    assert status.last_job is not None and status.last_job.job_id == 5

    service, _ = _service(revision="rev-2")
    status = service.schema_status()
    assert status.status == SCHEMA_STATUS_STALE
    assert status.fresh is False
    assert status.live_revision_hash == "rev-2"
    assert status.last_job is None


def test_schema_status_missing_unavailable_and_safe_error() -> None:
    service = AdminCatalogService(catalog=_FakeCatalog(), snapshots=_FakeSnapshots(None))
    status = service.schema_status()
    assert status.status == SCHEMA_STATUS_MISSING
    assert status.fresh is None
    assert status.snapshot_revision_hash is None

    service, _ = _service(
        revision=RightsUnavailableError("business down: postgresql://user:secret@host/db"),
    )
    status = service.schema_status()
    assert status.status == SCHEMA_STATUS_UNAVAILABLE
    assert status.fresh is None
    assert status.live_error == "business down: postgresql://***@host/db"
    assert "secret" not in (status.live_error or "")

    service = AdminCatalogService(
        catalog=_FakeCatalog(),
        snapshots=_FakeSnapshots(RightsUnavailableError("снимок недоступен")),
    )
    status = service.schema_status()
    assert status.status == SCHEMA_STATUS_UNAVAILABLE
    assert status.live_error == "снимок недоступен"

    corrupted = SchemaSnapshot("pg", "public", "rev", {"bad": 1}, "", _NOW)
    service = AdminCatalogService(
        catalog=_FakeCatalog(),
        snapshots=_FakeSnapshots(corrupted),
        revision=_FakeRevision("rev"),
    )
    status = service.schema_status()
    assert status.status == SCHEMA_STATUS_UNAVAILABLE
    assert status.snapshot_revision_hash == "rev"


def test_schema_status_survives_unavailable_job_store() -> None:
    service, _ = _service(jobs=AdminUnavailableError("jobs down"))
    status = service.schema_status()
    assert status.status == SCHEMA_STATUS_FRESH
    assert status.last_job is None
