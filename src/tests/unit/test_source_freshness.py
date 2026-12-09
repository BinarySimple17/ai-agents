"""Свежесть снимка каталога: проба и монитор (S82/BL-067 2.8, R1/R2/R6/R7).

Пины ARCH-GATE S82:
- R1: две причины stale — возраст и `revision_mismatch` живой ревизии;
- R2: заголовок/реестр недоступны — fail-closed (`unavailable` блокирует),
  сбой самой живой пробы — fail-open (`UNKNOWN`, `probe_failed`);
- R5/R6: `newer_incomplete` служебной строки и блокирующие классы отчёта текущего
  снимка блокируют прогон; событие эмитится по смене вердикта, не каждый цикл.
"""

from tests.unit.fakes import RecordingTracer
from text_to_sql_agent.application.ports.permission_store import SourceDeclaration
from text_to_sql_agent.application.ports.tracer import (
    EVENT_SOURCE_CATALOG_INCOMPLETE,
    EVENT_SOURCE_CATALOG_PROBE_ERROR,
    EVENT_SOURCE_CATALOG_REFUSED,
    EVENT_SOURCE_CATALOG_STALE,
    EVENT_SOURCE_CATALOG_UNAVAILABLE,
    PAYLOAD_REASON,
    PAYLOAD_STATUS,
)
from text_to_sql_agent.composition.source_freshness import (
    REASON_AGE,
    REASON_DECLARED_MISSING,
    REASON_HEADER_UNAVAILABLE,
    REASON_INCOMPLETE_ATTEMPT,
    REASON_NO_CURRENT,
    REASON_PROBE_ERROR,
    REASON_RECONCILIATION,
    REASON_REGISTRY_EMPTY,
    REASON_REVISION_MISMATCH,
    PgSourceFreshnessProbe,
    SourceFreshnessMonitor,
    SourceFreshnessReport,
    SourceFreshnessStatus,
)
from text_to_sql_agent.infrastructure.persistence.snapshot_columns_catalog import SnapshotState
from text_to_sql_agent.infrastructure.persistence.source_introspector import (
    SourceColumn,
    SourceGrantDrift,
    SourceIntrospection,
    SourceTable,
    snapshot_revision,
)


class _Store:
    def __init__(self, tables: tuple[str, ...] = ("orders",)) -> None:
        self.tables = tables
        self.fail = False

    def data_sources(self, ds_id: str) -> tuple[SourceDeclaration, ...]:
        if self.fail:
            raise RuntimeError("registry down")
        return tuple(
            SourceDeclaration(table_name=table, schema_name="public", conn_ref="AGENT_RO_DSN")
            for table in self.tables
        )


def _introspection(tables: tuple[str, ...] = ("orders",)) -> SourceIntrospection:
    return SourceIntrospection(
        schema_name="public",
        tables=tuple(
            SourceTable(
                name=table,
                comment=None,
                columns=(
                    SourceColumn(
                        name="id",
                        ordinal_position=1,
                        data_type="integer",
                        is_nullable=False,
                        column_default=None,
                        comment=None,
                    ),
                ),
                constraints=(),
            )
            for table in tables
        ),
        grants=SourceGrantDrift(),
    )


class _Reader:
    def __init__(self, state: SnapshotState | None) -> None:
        self.state = state
        self.fail = False

    def current_state(self) -> SnapshotState | None:
        if self.fail:
            raise RuntimeError("header down")
        return self.state


class _Introspector:
    def __init__(self, introspection: SourceIntrospection | None = None) -> None:
        self.introspection = introspection or _introspection()
        self.fail = False
        self.calls = 0

    def introspect(self, schema_name: str, tables: object) -> SourceIntrospection:
        self.calls += 1
        if self.fail:
            raise RuntimeError("source down")
        return self.introspection


def _probe(store, reader, introspector, *, max_age_s: int = 86400) -> PgSourceFreshnessProbe:
    return PgSourceFreshnessProbe(
        store=store,
        reader=reader,
        introspector=introspector,
        world_schema="public",
        max_age_s=max_age_s,
    )


def _state(**overrides: object) -> SnapshotState:
    values: dict[str, object] = {
        "snapshot_id": 1,
        "revision": snapshot_revision(_introspection()),
        "status": "complete",
        "age_s": 10.0,
        "reconciliation": None,
        "tables": frozenset({"orders"}),
        "newer_incomplete": False,
    }
    values.update(overrides)
    return SnapshotState(**values)  # type: ignore[arg-type]


def test_fresh_snapshot_is_ok() -> None:
    report = _probe(_Store(), _Reader(_state()), _Introspector()).probe()
    assert report.status is SourceFreshnessStatus.OK
    assert report.reason is None
    assert not report.blocks_run()


def test_old_snapshot_is_stale_by_age() -> None:
    report = _probe(_Store(), _Reader(_state(age_s=90000.0)), _Introspector()).probe()
    assert report.status is SourceFreshnessStatus.STALE
    assert report.reason == REASON_AGE
    assert report.blocks_run()


def test_live_revision_mismatch_is_stale() -> None:
    # Живая физика изменилась (data_type), снимок свежий по возрасту.
    changed = SourceIntrospection(
        schema_name="public",
        tables=(
            SourceTable(
                "orders",
                None,
                (
                    SourceColumn(
                        name="id",
                        ordinal_position=1,
                        data_type="bigint",
                        is_nullable=False,
                        column_default=None,
                        comment=None,
                    ),
                ),
                (),
            ),
        ),
        grants=SourceGrantDrift(),
    )
    report = _probe(_Store(), _Reader(_state()), _Introspector(changed)).probe()
    assert report.status is SourceFreshnessStatus.STALE
    assert report.reason == REASON_REVISION_MISMATCH


def test_missing_snapshot_blocks_without_live_probe() -> None:
    introspector = _Introspector()
    report = _probe(_Store(), _Reader(None), introspector).probe()
    assert report.status is SourceFreshnessStatus.MISSING
    assert report.reason == REASON_NO_CURRENT
    assert introspector.calls == 0


def test_declared_table_not_in_snapshot_is_incomplete() -> None:
    report = _probe(_Store(("orders", "ghost")), _Reader(_state()), _Introspector()).probe()
    assert report.status is SourceFreshnessStatus.INCOMPLETE
    assert report.reason == REASON_DECLARED_MISSING
    assert report.classes == {REASON_DECLARED_MISSING: 1}


def test_newer_incomplete_attempt_blocks() -> None:
    report = _probe(_Store(), _Reader(_state(newer_incomplete=True)), _Introspector()).probe()
    assert report.status is SourceFreshnessStatus.INCOMPLETE
    assert report.reason == REASON_INCOMPLETE_ATTEMPT


def test_blocking_reconciliation_classes_block() -> None:
    state = _state(
        reconciliation={
            "verdict": "incomplete",
            "classes": {"declared_missing": ["ghost"], "declared_without_select": []},
        }
    )
    report = _probe(_Store(), _Reader(state), _Introspector()).probe()
    assert report.status is SourceFreshnessStatus.INCOMPLETE
    assert report.reason == REASON_RECONCILIATION
    assert report.classes == {"declared_missing": 1}


def test_header_failure_is_fail_closed() -> None:
    reader = _Reader(_state())
    reader.fail = True
    report = _probe(_Store(), reader, _Introspector()).probe()
    assert report.status is SourceFreshnessStatus.UNAVAILABLE
    assert report.reason == REASON_HEADER_UNAVAILABLE
    assert report.blocks_run()


def test_live_probe_failure_is_fail_open() -> None:
    introspector = _Introspector()
    introspector.fail = True
    report = _probe(_Store(), _Reader(_state()), introspector).probe()
    assert report.status is SourceFreshnessStatus.UNKNOWN
    assert report.reason == REASON_PROBE_ERROR
    assert report.probe_failed is True
    assert not report.blocks_run()


def test_empty_registry_is_incomplete() -> None:
    report = _probe(_Store(()), _Reader(_state()), _Introspector())
    result = report.probe()
    assert result.status is SourceFreshnessStatus.INCOMPLETE
    assert result.reason == REASON_REGISTRY_EMPTY


class _SequenceProbe:
    def __init__(self, reports: list[SourceFreshnessReport]) -> None:
        self.reports = reports
        self.calls = 0

    def probe(self) -> SourceFreshnessReport:
        report = self.reports[min(self.calls, len(self.reports) - 1)]
        self.calls += 1
        return report


def _stale() -> SourceFreshnessReport:
    return SourceFreshnessReport(status=SourceFreshnessStatus.STALE, reason=REASON_AGE, age_s=1.0)


def _ok() -> SourceFreshnessReport:
    return SourceFreshnessReport(status=SourceFreshnessStatus.OK)


def test_monitor_publishes_on_verdict_change_only() -> None:
    tracer = RecordingTracer()
    monitor = SourceFreshnessMonitor(
        _SequenceProbe([_stale(), _stale(), _ok()]), tracer, interval_s=60
    )
    monitor.refresh()
    monitor.refresh()
    assert [trace.event for trace in tracer.events] == [EVENT_SOURCE_CATALOG_STALE]
    monitor.refresh()
    assert [trace.event for trace in tracer.events] == [EVENT_SOURCE_CATALOG_STALE]


def test_monitor_blocks_and_records_refusal() -> None:
    tracer = RecordingTracer()
    monitor = SourceFreshnessMonitor(_SequenceProbe([_stale()]), tracer, interval_s=60)
    assert monitor.refresh().blocks_run()
    assert monitor.blocks_run()
    monitor.record_refusal()
    refusal = tracer.events[-1]
    assert refusal.event == EVENT_SOURCE_CATALOG_REFUSED
    assert refusal.payload[PAYLOAD_STATUS] == "stale"
    assert refusal.payload[PAYLOAD_REASON] == REASON_AGE


def test_monitor_incomplete_and_unavailable_events() -> None:
    tracer = RecordingTracer()
    reports = [
        SourceFreshnessReport(
            status=SourceFreshnessStatus.INCOMPLETE,
            reason=REASON_RECONCILIATION,
            classes={"declared_without_select": 2},
        ),
        SourceFreshnessReport(
            status=SourceFreshnessStatus.UNAVAILABLE, reason=REASON_HEADER_UNAVAILABLE
        ),
    ]
    monitor = SourceFreshnessMonitor(_SequenceProbe(reports), tracer, interval_s=60)
    monitor.refresh()
    monitor.refresh()
    assert [trace.event for trace in tracer.events] == [
        EVENT_SOURCE_CATALOG_INCOMPLETE,
        EVENT_SOURCE_CATALOG_UNAVAILABLE,
    ]
    assert tracer.events[0].payload["classes"] == {"declared_without_select": 2}


def test_readyz_recheck_is_throttled() -> None:
    """BL-104(1): в окне throttle проба не повторяется, отдаётся последний вердикт."""
    tracer = RecordingTracer()
    probe = _SequenceProbe(
        [SourceFreshnessReport(status=SourceFreshnessStatus.STALE, reason=REASON_AGE)]
    )
    monitor = SourceFreshnessMonitor(probe, tracer, interval_s=60, probe_throttle_s=60)
    first = monitor.refresh_throttled()
    second = monitor.refresh_throttled()
    assert first is not None and second is not None
    assert probe.calls == 1, "в окне throttle второй пробы быть не должно"
    assert second.blocks_run() is True


def test_throttle_window_expires_and_probe_runs_again(monkeypatch) -> None:
    """BL-104(1), review S87: в окне — вердикт без пробы, после окна — проба."""
    clock = {"now": 1000.0}
    monkeypatch.setattr(
        "text_to_sql_agent.composition.source_freshness.time.monotonic",
        lambda: clock["now"],
    )
    tracer = RecordingTracer()
    probe = _SequenceProbe([_stale(), _stale()])
    monitor = SourceFreshnessMonitor(probe, tracer, interval_s=60, probe_throttle_s=60)
    monitor.refresh_throttled()
    monitor.refresh_throttled()
    assert probe.calls == 1, "внутри окна вторая проба не выполняется"
    clock["now"] += 61
    monitor.refresh_throttled()
    assert probe.calls == 2, "после окна проба выполняется снова"


def test_monitor_probe_failure_is_unknown_warning() -> None:
    tracer = RecordingTracer()
    report = SourceFreshnessReport(
        status=SourceFreshnessStatus.UNKNOWN,
        reason=REASON_PROBE_ERROR,
        probe_failed=True,
    )
    monitor = SourceFreshnessMonitor(_SequenceProbe([report]), tracer, interval_s=60)
    monitor.refresh()
    assert monitor.blocks_run() is False
    # BL-104(3): fail-open UNKNOWN — отдельное событие, не «каталог не готов».
    assert [trace.event for trace in tracer.events] == [EVENT_SOURCE_CATALOG_PROBE_ERROR]
    assert tracer.events[0].payload[PAYLOAD_REASON] == REASON_PROBE_ERROR
