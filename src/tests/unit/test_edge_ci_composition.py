"""Герметичные тесты gate runner: fail-closed-ветки без Docker (ревью S83 I3–I7).

Стабы повторяют контракты портов: свежесть, реестр прав, снимок, реестр рёбер.
Проверяем именно то, что нельзя увидеть в happy-path: сохранение `failing` при
опровергнутом allowlist, отдельные коды причин снимка, недоступный реестр прав,
несовпадение схемы и код ошибки пробы.
"""

from dataclasses import dataclass
from types import SimpleNamespace

import pytest

from apps.edge_ci_gate import _exit_code, main
from text_to_sql_agent.application.ports.permission_store import (
    RightsUnavailableError,
    SourceDeclaration,
)
from text_to_sql_agent.composition.edge_ci import (
    EdgeCiCandidateRunner,
    EdgeCiGateError,
    EdgeCiGateRunner,
)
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
    JoinProbeMeasurement,
    OverlapMeasurement,
    ProbeBundle,
    Verdict,
    check,
)
from text_to_sql_agent.domain.entities import Trace
from text_to_sql_agent.domain.fk_candidates import FkCandidateRow, FkCandidateRunReport
from text_to_sql_agent.infrastructure.persistence.pg_edge_ci_probe import (
    EdgeCiProbeError,
    EdgeCiProbeRoleError,
)
from text_to_sql_agent.infrastructure.persistence.pg_fk_candidate_evidence import (
    FkCandidateStoreError,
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


# --- S90/BL-105: режим очереди FK-кандидатов (герметично, без Docker) ---


class FakeCandidateStore:
    """Очередь/evidence без БД: повтор того же fingerprint — `unchanged` (R2)."""

    def __init__(
        self,
        rows: tuple[FkCandidateRow, ...] = (),
        error: Exception | None = None,
    ) -> None:
        self.rows = rows
        self.error = error
        self.written: list[object] = []
        self._fingerprints: set[str] = set()

    def read_open(self, ds_id: str, schema_name: str) -> tuple[FkCandidateRow, ...]:
        if self.error is not None:
            raise self.error
        return self.rows

    def write_evidence(self, evidence: object) -> str:
        self.written.append(evidence)
        fingerprint = evidence.fingerprint()  # type: ignore[attr-defined]
        if fingerprint in self._fingerprints:
            return "unchanged"
        self._fingerprints.add(fingerprint)
        return "written"


class FakeCandidateRegistry:
    def __init__(
        self,
        bundle: ProbeBundle | None = None,
        error: Exception | None = None,
    ) -> None:
        self.bundle = bundle or ProbeBundle(
            overlap=OverlapMeasurement(sampled=10, matched=10),
            join_probe=JoinProbeMeasurement(found=True, cast_retry=False),
            cost={"statements": 2, "elapsed_ms": 7},
        )
        self.error = error
        self.measured: list[dict[str, object]] = []

    def measure_candidate(self, **kwargs: object) -> ProbeBundle:
        self.measured.append(kwargs)
        if self.error is not None:
            raise self.error
        return self.bundle


def _candidate_row(candidate_id: int = 101) -> FkCandidateRow:
    return FkCandidateRow(
        candidate_id=candidate_id,
        ds_id="pg",
        schema_name="public",
        left_table="orders",
        left_columns=("customer_id",),
        right_table="customers",
        right_columns=("customer_id",),
    )


def _candidate_runner(
    *,
    rows: tuple[FkCandidateRow, ...] = (_candidate_row(),),
    store_error: Exception | None = None,
    freshness: SourceFreshnessStatus = SourceFreshnessStatus.OK,
    permissions: FakePermissions | None = None,
    reader: FakeSnapshotReader | None = None,
    registry: FakeCandidateRegistry | None = None,
    max_candidates: int = 50,
) -> tuple[EdgeCiCandidateRunner, FakeCandidateRegistry, FakeCandidateStore, FakeSnapshotReader]:
    registry = registry or FakeCandidateRegistry()
    store = FakeCandidateStore(rows=rows, error=store_error)
    snapshot_reader = reader or FakeSnapshotReader(snapshot=_snapshot())
    runner = EdgeCiCandidateRunner(
        registry=registry,  # type: ignore[arg-type]
        snapshot_reader=snapshot_reader,  # type: ignore[arg-type]
        freshness=FakeFreshness(freshness),  # type: ignore[arg-type]
        permissions=permissions or FakePermissions(_declarations()),  # type: ignore[arg-type]
        tracer=FakeTracer(),
        store=store,  # type: ignore[arg-type]
        world_schema="public",
        max_candidates_per_run=max_candidates,
    )
    return runner, registry, store, snapshot_reader


def test_candidate_empty_queue_is_passing_without_snapshot() -> None:
    """Пустая очередь — легитимный `passing`, снимок и пробы не нужны."""
    runner, registry, store, reader = _candidate_runner(rows=())
    report = runner.run()
    assert report.verdict is Verdict.PASSING
    assert report.ranking == ()
    assert report.writes == {"written": 0, "unchanged": 0}
    assert reader.calls == 0
    assert registry.measured == []
    assert store.written == []


def test_candidate_run_refuses_more_open_candidates_than_cost_guard_limit() -> None:
    """S90/R5: прогон сверх EDGE_CI_MAX_CANDIDATES_PER_RUN — отказ до проб."""
    rows = tuple(_candidate_row(candidate_id) for candidate_id in (1, 2, 3))
    runner, registry, store, reader = _candidate_runner(rows=rows, max_candidates=2)
    with pytest.raises(EdgeCiGateError, match="EDGE_CI_MAX_CANDIDATES_PER_RUN"):
        runner.run()
    assert reader.calls == 0
    assert registry.measured == []
    assert store.written == []


def test_candidate_rerun_writes_once_then_unchanged() -> None:
    """R2: повтор на неизменном снимке не плодит строк (fingerprint)."""
    runner, registry, store, _ = _candidate_runner()
    first = runner.run()
    assert first.verdict is Verdict.PASSING
    assert first.writes == {"written": 1, "unchanged": 0}
    assert len(registry.measured) == 1
    second = runner.run()
    assert second.writes == {"written": 0, "unchanged": 1}
    assert len(store.written) == 2  # одна и та же строка, вторая — unchanged


def test_candidate_queue_unavailable_is_gate_error() -> None:
    runner, registry, _, _ = _candidate_runner(
        store_error=FkCandidateStoreError("sqlstate=08006, OperationalError")
    )
    with pytest.raises(EdgeCiGateError, match="sqlstate=08006"):
        runner.run()
    assert registry.measured == []


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (SourceSnapshotMissingError("нет снимка"), CODE_SNAPSHOT_MISSING),
        (SourceSnapshotEmptyError("снимок пуст"), CODE_SNAPSHOT_INCOMPLETE),
        (SourceSnapshotReadError("снимок недоступен"), CODE_SNAPSHOT_UNAVAILABLE),
    ],
)
def test_candidate_snapshot_error_is_error_report(error: Exception, code: str) -> None:
    runner, registry, store, _ = _candidate_runner(reader=FakeSnapshotReader(error=error))
    report = runner.run()
    assert report.verdict is Verdict.ERROR
    assert report.errors[0]["code"] == code
    assert registry.measured == []
    assert store.written == []


def test_candidate_unavailable_permissions_is_error_without_probe() -> None:
    runner, registry, store, reader = _candidate_runner(
        permissions=FakePermissions(unavailable=True)
    )
    report = runner.run()
    assert report.verdict is Verdict.ERROR
    assert report.errors[0]["code"] == CODE_RIGHTS_UNAVAILABLE
    assert reader.calls == 0
    assert registry.measured == []
    assert store.written == []


def test_candidate_outside_allowlist_is_error_without_probe() -> None:
    permissions = FakePermissions(
        [SourceDeclaration(table_name="orders", schema_name="public", conn_ref="AGENT_RO_DSN")]
    )
    runner, registry, store, reader = _candidate_runner(permissions=permissions)
    report = runner.run()
    assert report.verdict is Verdict.ERROR
    assert report.errors[0]["code"] == CODE_TABLE_NOT_ALLOWLISTED
    assert reader.calls == 0
    assert registry.measured == []
    assert store.written == []


def test_candidate_probe_failure_is_recorded_as_error_evidence() -> None:
    """Сбой пробы — evidence `error` (fail-closed), а не «ок», и строка пишется."""
    runner, _, store, _ = _candidate_runner(
        registry=FakeCandidateRegistry(error=EdgeCiProbeError("сбой пробы"))
    )
    report = runner.run()
    assert report.verdict is Verdict.ERROR
    assert report.evidence[0].verdict is Verdict.ERROR
    assert all(item.status is CheckStatus.ERROR for item in report.evidence[0].checks[1:])
    assert report.writes == {"written": 1, "unchanged": 0}
    assert len(store.written) == 1  # статус кандидата/ребра не менялся: есть только evidence


def _stub_candidate_cli(monkeypatch: pytest.MonkeyPatch, verdict: Verdict) -> None:
    report = FkCandidateRunReport(snapshot_revision=None, verdict=verdict, evidence=(), ranking=())
    runner = SimpleNamespace(run=lambda: report)
    monkeypatch.setattr("apps.edge_ci_gate.build_fk_candidate_runner_from_env", lambda: runner)


@pytest.mark.parametrize(
    ("verdict", "expected"),
    [(Verdict.PASSING, 0), (Verdict.FAILING, 0), (Verdict.ERROR, 2)],
)
def test_cli_fk_candidates_exit_codes(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    verdict: Verdict,
    expected: int,
) -> None:
    """R5: `failing` — нормальный исход (0), только error/сбой тулзы — 2."""
    _stub_candidate_cli(monkeypatch, verdict)
    assert main(["--fk-candidates"]) == expected
    capsys.readouterr()


@pytest.mark.parametrize(
    "argv",
    [["--fk-candidates", "--edge", "e_comp"], ["--fk-candidates", "--dry-run"]],
)
def test_cli_fk_candidates_rejects_conflicting_flags(argv: list[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        main(argv)
    assert exc.value.code == 2
