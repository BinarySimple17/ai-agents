"""Герметичные тесты gate runner: fail-closed-ветки без Docker (ревью S83 I3–I7).

Стабы повторяют контракты портов: свежесть, реестр прав, снимок, реестр рёбер.
Проверяем именно то, что нельзя увидеть в happy-path: сохранение `failing` при
опровергнутом allowlist, отдельные коды причин снимка, недоступный реестр прав,
несовпадение схемы и код ошибки пробы.
"""

from dataclasses import dataclass
from types import SimpleNamespace

import pytest

from apps.edge_ci_gate import _exit_code
from text_to_sql_agent.application.ports.permission_store import (
    RightsUnavailableError,
    SourceDeclaration,
)
from text_to_sql_agent.composition.edge_ci import EdgeCiGateRunner
from text_to_sql_agent.composition.source_freshness import (
    SourceFreshnessReport,
    SourceFreshnessStatus,
)
from text_to_sql_agent.domain.edge_ci import (
    CHECK_ALLOWLIST,
    CHECK_COLUMNS,
    CHECK_OPERATOR,
    CHECK_SNAPSHOT_FRESHNESS,
    CHECK_TYPES,
    CODE_COST_GUARD,
    CODE_OK,
    CODE_PROBE_ROLE_MISMATCH,
    CODE_RIGHTS_UNAVAILABLE,
    CODE_SCHEMA_MISMATCH,
    CODE_SNAPSHOT_INCOMPLETE,
    CODE_SNAPSHOT_MISSING,
    CODE_SNAPSHOT_STALE,
    CODE_SNAPSHOT_UNAVAILABLE,
    CODE_SNAPSHOT_UNKNOWN,
    CODE_TABLE_NOT_ALLOWLISTED,
    CODE_TYPE_INCOMPATIBLE,
    CODE_TYPES_CAST_REQUIRED,
    CheckStatus,
    EdgeDefinition,
    ProbeBundle,
    Verdict,
    check,
)
from text_to_sql_agent.domain.entities import Trace
from text_to_sql_agent.infrastructure.persistence.pg_edge_ci_probe import (
    EdgeCiProbeRoleError,
)
from text_to_sql_agent.infrastructure.persistence.source_introspector import (
    SourceColumn,
    SourceConstraint,
    SourceTable,
)
from text_to_sql_agent.infrastructure.persistence.source_snapshot_reader import (
    SourceSnapshot,
    SourceSnapshotEmptyError,
    SourceSnapshotMissingError,
    SourceSnapshotReadError,
)


class FakeTracer:
    def __init__(self) -> None:
        self.events: list[Trace] = []

    def record(self, trace: Trace) -> None:
        self.events.append(trace)


@dataclass
class FakeFreshness:
    status: SourceFreshnessStatus = SourceFreshnessStatus.OK

    def probe(self) -> SourceFreshnessReport:
        return SourceFreshnessReport(status=self.status)


@dataclass
class FakePermissions:
    declarations: list[SourceDeclaration] | None = None
    unavailable: bool = False

    def data_sources(self, ds_id: str) -> list[SourceDeclaration]:
        if self.unavailable:
            raise RightsUnavailableError("control недоступен")
        return list(self.declarations or [])


@dataclass
class FakeSnapshotReader:
    snapshot: SourceSnapshot | None = None
    error: Exception | None = None
    calls: int = 0

    def read_current(self, ds_id: str, schema_name: str, tables: tuple[str, ...]) -> SourceSnapshot:
        self.calls += 1
        if self.error is not None:
            raise self.error
        assert self.snapshot is not None
        return self.snapshot


class FakeRegistry:
    def __init__(
        self,
        edge: EdgeDefinition,
        error: Exception | None = None,
        bundle: ProbeBundle | None = None,
    ) -> None:
        self.edge = edge
        self.error = error
        self.bundle = bundle
        self.measured: list[str] = []
        self.written: list[tuple[str, int, dict[str, object]]] = []

    def read_draft(self, edge_id: str | None = None) -> tuple[EdgeDefinition, ...]:
        return (self.edge,)

    def measure(self, edge: EdgeDefinition, **kwargs: object) -> ProbeBundle:
        self.measured.append(edge.edge_id)
        if self.error is not None:
            raise self.error
        assert self.bundle is not None
        return self.bundle

    def write_report(self, edge_id: str, expected_version: int, report: dict[str, object]) -> str:
        self.written.append((edge_id, expected_version, report))
        return "written"


def _edge(**overrides: object) -> EdgeDefinition:
    values: dict[str, object] = {
        "edge_id": "e_comp",
        "version": 1,
        "status": "draft",
        "left_table": "customers",
        "left_columns": ("customer_id",),
        "right_table": "orders",
        "right_columns": ("customer_id",),
        "join_operator": "=",
        "join_type": "inner",
        "cardinality": "1:n",
    }
    values.update(overrides)
    return EdgeDefinition(**values)  # type: ignore[arg-type]


def _snapshot() -> SourceSnapshot:
    return SourceSnapshot(
        ds_id="pg",
        schema_name="public",
        snapshot_id=1,
        revision="v1:abc",
        tables=(
            SourceTable(
                name="customers",
                comment=None,
                columns=(
                    SourceColumn(
                        name="customer_id",
                        ordinal_position=1,
                        data_type="integer",
                        is_nullable=False,
                        column_default=None,
                        comment=None,
                    ),
                ),
                constraints=(
                    SourceConstraint(name="customers_pkey", kind="p", columns=("customer_id",)),
                ),
            ),
            SourceTable(
                name="orders",
                comment=None,
                columns=(
                    SourceColumn(
                        name="customer_id",
                        ordinal_position=1,
                        data_type="integer",
                        is_nullable=False,
                        column_default=None,
                        comment=None,
                    ),
                ),
                constraints=(),
            ),
        ),
        descriptions=(),
    )


def _declarations(schema_name: str = "public") -> list[SourceDeclaration]:
    return [
        SourceDeclaration(table_name="customers", schema_name=schema_name, conn_ref="AGENT_RO_DSN"),
        SourceDeclaration(table_name="orders", schema_name=schema_name, conn_ref="AGENT_RO_DSN"),
    ]


def _run(
    *,
    edge: EdgeDefinition | None = None,
    freshness: SourceFreshnessStatus = SourceFreshnessStatus.OK,
    permissions: FakePermissions | None = None,
    reader: FakeSnapshotReader | None = None,
    registry_error: Exception | None = None,
    bundle: ProbeBundle | None = None,
    world_schema: str = "public",
) -> tuple[object, FakeRegistry, FakeSnapshotReader]:
    edge = edge or _edge()
    registry = FakeRegistry(edge, error=registry_error, bundle=bundle)
    snapshot_reader = reader or FakeSnapshotReader(snapshot=_snapshot())
    runner = EdgeCiGateRunner(
        registry=registry,  # type: ignore[arg-type]
        snapshot_reader=snapshot_reader,  # type: ignore[arg-type]
        freshness=FakeFreshness(freshness),  # type: ignore[arg-type]
        permissions=permissions or FakePermissions(_declarations()),  # type: ignore[arg-type]
        tracer=FakeTracer(),
        world_schema=world_schema,
        max_edges_per_run=50,
    )
    return runner.run()[0], registry, snapshot_reader


def _check(report: object, name: str) -> object:
    return next(item for item in report.checks if item.name == name)  # type: ignore[attr-defined]


def test_stale_freshness_errors_everything_with_reason() -> None:
    report, registry, reader = _run(freshness=SourceFreshnessStatus.STALE)
    assert report.verdict is Verdict.ERROR
    assert _check(report, CHECK_SNAPSHOT_FRESHNESS).status.value == "error"
    assert _check(report, CHECK_ALLOWLIST).code == CODE_SNAPSHOT_STALE
    assert _check(report, CHECK_COLUMNS).code == CODE_SNAPSHOT_STALE
    assert reader.calls == 0
    assert registry.measured == []


def test_all_freshness_failures_map_to_distinct_codes() -> None:
    for status, code in (
        (SourceFreshnessStatus.INCOMPLETE, CODE_SNAPSHOT_INCOMPLETE),
        (SourceFreshnessStatus.MISSING, CODE_SNAPSHOT_MISSING),
        (SourceFreshnessStatus.UNAVAILABLE, CODE_SNAPSHOT_UNAVAILABLE),
        (SourceFreshnessStatus.UNKNOWN, CODE_SNAPSHOT_UNKNOWN),
    ):
        report, _, _ = _run(freshness=status)
        assert _check(report, CHECK_ALLOWLIST).code == code


def test_permissions_unavailable_is_error_not_allowlist_failure() -> None:
    """I5: сбой реестра прав — error инфраструктуры, а не «таблицы нет в allowlist»."""
    report, registry, _ = _run(permissions=FakePermissions(unavailable=True))
    assert report.verdict is Verdict.ERROR
    allowlist = _check(report, CHECK_ALLOWLIST)
    assert allowlist.status.value == "error"
    assert allowlist.code == CODE_RIGHTS_UNAVAILABLE
    assert allowlist.code != CODE_TABLE_NOT_ALLOWLISTED
    assert registry.measured == []


def test_missing_declaration_keeps_failing_and_freshness() -> None:
    """I3: опровергнутый allowlist — failing; снимок не читается, freshness цела."""
    permissions = FakePermissions(
        [SourceDeclaration(table_name="customers", schema_name="public", conn_ref="AGENT_RO_DSN")]
    )
    reader = FakeSnapshotReader(snapshot=_snapshot())
    report, registry, _ = _run(permissions=permissions, reader=reader)
    assert report.verdict is Verdict.FAILING, report.as_json()
    assert _check(report, CHECK_ALLOWLIST).code == CODE_TABLE_NOT_ALLOWLISTED
    assert _check(report, CHECK_SNAPSHOT_FRESHNESS).status.value == "passing"
    assert _check(report, CHECK_COLUMNS).status.value == "skipped"
    assert reader.calls == 0
    assert registry.measured == []


def test_declared_schema_mismatch_is_error() -> None:
    """I6: снимок/пробы читаются не по объявленной схеме — измерять нельзя."""
    report, registry, _ = _run(
        permissions=FakePermissions(_declarations(schema_name="other")),
    )
    assert report.verdict is Verdict.ERROR
    allowlist = _check(report, CHECK_ALLOWLIST)
    assert allowlist.code == CODE_SCHEMA_MISMATCH
    assert allowlist.evidence == {"declared": "other", "expected": "public"}
    assert registry.measured == []


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (SourceSnapshotMissingError("нет снимка"), CODE_SNAPSHOT_MISSING),
        (SourceSnapshotEmptyError("снимок пуст"), CODE_SNAPSHOT_INCOMPLETE),
        (SourceSnapshotReadError("снимок недоступен"), CODE_SNAPSHOT_UNAVAILABLE),
    ],
)
def test_snapshot_read_error_has_own_code(error: Exception, code: str) -> None:
    """I4: причина чтения снимка не схлопывается в один `snapshot_missing`."""
    report, _, _ = _run(reader=FakeSnapshotReader(error=error))
    assert report.verdict is Verdict.ERROR
    assert _check(report, CHECK_SNAPSHOT_FRESHNESS).status.value == "passing"
    assert _check(report, CHECK_COLUMNS).code == code


def test_probe_role_mismatch_code_propagates() -> None:
    """I7: ошибка роли канала — отдельный код и в checks, и в errors[]."""
    report, _, _ = _run(
        edge=_edge(
            left_columns=("customer_id",),
            right_columns=("customer_id",),
        ),
        registry_error=EdgeCiProbeRoleError("роль чужая"),
    )
    assert report.verdict is Verdict.ERROR
    assert _check(report, CHECK_COLUMNS).status.value == "passing"
    assert _check(report, "fanout").code == CODE_PROBE_ROLE_MISMATCH
    assert report.errors[0]["code"] == CODE_PROBE_ROLE_MISMATCH


def test_cost_guard_error_keeps_reason_in_errors() -> None:
    """I9: cost-guard — `error`, причина `cost_guard_refused` сохранена в `errors[]`."""
    bundle = ProbeBundle(
        errors=(
            {
                "check": "uniqueness:left",
                "code": CODE_COST_GUARD,
                "sqlstate": "unknown",
            },
        ),
        role="agent_ci_probe",
    )
    report, _, _ = _run(bundle=bundle)
    assert report.verdict is Verdict.ERROR
    assert report.errors[0]["code"] == CODE_COST_GUARD
    assert _check(report, CHECK_COLUMNS).status.value == "passing"


def test_can_probe_allows_cast_required_and_blocks_incompatible_types() -> None:
    """Регресс S85: cast-пара не скипает пробы, несовместимые типы — скипают.

    `types_check` возвращает `passing` с кодом `cast_required` для int↔text —
    `_can_probe` обязан пропустить; `failing/type_incompatible` — отказ статики,
    проба `int = date` превратила бы `failing` в `error`.
    """
    allowlist = check(CHECK_ALLOWLIST, CheckStatus.PASSING, CODE_OK)
    checks = {
        CHECK_OPERATOR: check(CHECK_OPERATOR, CheckStatus.PASSING, CODE_OK),
        CHECK_COLUMNS: check(CHECK_COLUMNS, CheckStatus.PASSING, CODE_OK),
        CHECK_TYPES: check(CHECK_TYPES, CheckStatus.PASSING, CODE_TYPES_CAST_REQUIRED),
    }
    assert EdgeCiGateRunner._can_probe(checks, allowlist) is True
    checks[CHECK_TYPES] = check(CHECK_TYPES, CheckStatus.FAILING, CODE_TYPE_INCOMPATIBLE)
    assert EdgeCiGateRunner._can_probe(checks, allowlist) is False


def test_cli_exit_codes_by_verdict() -> None:
    for verdict, expected in (
        (Verdict.PASSING, 0),
        (Verdict.FAILING, 1),
        (Verdict.ERROR, 2),
    ):
        reports = (SimpleNamespace(verdict=verdict),)
        assert _exit_code(reports, dry_run=False) == expected


def test_run_refuses_more_draft_edges_than_cost_guard_limit() -> None:
    """S84/R4: прогон без EDGE по реестру сверх предела — отказ до проб."""
    from text_to_sql_agent.composition.edge_ci import EdgeCiGateError

    class ManyRegistry(FakeRegistry):
        def read_draft(self, edge_id: str | None = None) -> tuple[EdgeDefinition, ...]:
            return tuple(_edge() for _ in range(3))

    registry = ManyRegistry(_edge())
    runner = EdgeCiGateRunner(
        registry=registry,  # type: ignore[arg-type]
        snapshot_reader=FakeSnapshotReader(snapshot=_snapshot()),  # type: ignore[arg-type]
        freshness=FakeFreshness(SourceFreshnessStatus.OK),  # type: ignore[arg-type]
        permissions=FakePermissions(_declarations()),  # type: ignore[arg-type]
        tracer=FakeTracer(),
        world_schema="public",
        max_edges_per_run=2,
    )
    with pytest.raises(EdgeCiGateError, match="EDGE_CI_MAX_EDGES_PER_RUN"):
        runner.run()
    assert registry.measured == []  # ни одной пробы: cost-guard до соединений
