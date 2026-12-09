"""Capability-check источника (S76/BL-067 1.5) — матрица статусов и монитор, без БД.

Адаптер ходит в data-канал, поэтому его SQL проверяется интеграционно
(`tests/integration/test_capability_check.py`); здесь — чистые оценки наблюдений
(R4–R7, R11), семантика `overall` (RLS необязателен), payload без секретов и
координатор (события/гейт/поток) на фейках (S00 правило 7).
"""

import threading
import time

from tests.unit.fakes import RecordingTracer
from text_to_sql_agent.application.ports.tracer import (
    EVENT_CAPABILITY_CHECK,
    EVENT_CAPABILITY_FAIL,
    EVENT_CAPABILITY_UNAVAILABLE,
)
from text_to_sql_agent.composition.capability import CapabilityMonitor
from text_to_sql_agent.infrastructure.persistence.pg_capability_probe import (
    ALL_CHECKS,
    CHECK_GRANTS,
    CHECK_READ_ONLY,
    CHECK_RLS,
    REASON_ALLOWLIST_UNAVAILABLE,
    REASON_GRANT_EXTRA,
    REASON_GRANT_MISSING,
    REASON_PROBE_ERROR,
    REASON_RLS_NO_APPLICABLE_POLICY,
    REASON_RLS_NOT_DECLARED,
    REASON_RLS_PARTIAL,
    REASON_ROLE_ATTRIBUTE_SET,
    REASON_ROLE_DEFAULT_OFF,
    REASON_SEARCH_PATH_MISMATCH,
    REASON_TIMEOUT_ABOVE_CANON,
    REASON_TIMEOUT_DISABLED,
    REASON_TIMEOUT_UNPARSABLE,
    REASON_WRITE_PRIVILEGE_PRESENT,
    CapabilityCheck,
    CapabilityReport,
    CapabilityStatus,
    evaluate_extra_grants,
    evaluate_grants,
    evaluate_read_only,
    evaluate_rls,
    evaluate_role_attributes,
    evaluate_search_path,
    evaluate_timeout,
    evaluate_write_privileges,
)

_PASS = CapabilityStatus.PASS
_FAIL = CapabilityStatus.FAIL
_UNKNOWN = CapabilityStatus.UNKNOWN


def _report(
    statuses: dict[str, CapabilityStatus] | None = None,
    *,
    default: CapabilityStatus = _PASS,
) -> CapabilityReport:
    """Отчёт со всеми проверками; RLS по умолчанию UNKNOWN (внешний источник)."""
    values = statuses or {}
    return CapabilityReport(
        tuple(
            CapabilityCheck(
                name,
                values.get(name, _UNKNOWN if name == CHECK_RLS else default),
                "ok",
            )
            for name in ALL_CHECKS
        )
    )


class _FakeProbe:
    def __init__(self, report: CapabilityReport | None = None, error: Exception | None = None):
        self.report = report or _report()
        self.error = error
        self.calls = 0
        self.called = threading.Event()

    def probe(self) -> CapabilityReport:
        self.calls += 1
        self.called.set()
        if self.error is not None:
            raise self.error
        return self.report


# --- read_only (R4) ---


def test_read_only_on_passes() -> None:
    assert evaluate_read_only("on")[:2] == (_PASS, "ok")


def test_read_only_off_fails_with_reason_and_detail() -> None:
    status, reason, detail = evaluate_read_only("OFF")
    assert (status, reason, detail) == (_FAIL, REASON_ROLE_DEFAULT_OFF, "off")


# --- timeout (R5) ---


def test_timeout_within_canon_passes() -> None:
    status, _, detail = evaluate_timeout("30000", "ms")
    assert (status, detail) == (_PASS, "30s")


def test_timeout_disabled_fails() -> None:
    assert evaluate_timeout("0", "ms")[:2] == (_FAIL, REASON_TIMEOUT_DISABLED)


def test_timeout_above_canon_fails() -> None:
    assert evaluate_timeout("60000", "ms")[:2] == (_FAIL, REASON_TIMEOUT_ABOVE_CANON)


def test_timeout_parses_units_and_garbage() -> None:
    # 30 s в текстовой форме и 1 min (выше канона) — разбор единиц, не литерала
    assert evaluate_timeout("30s", "")[0] is _PASS
    assert evaluate_timeout("1min", "s")[:2] == (_FAIL, REASON_TIMEOUT_ABOVE_CANON)
    assert evaluate_timeout("not-a-number", "ms")[:2] == (_UNKNOWN, REASON_TIMEOUT_UNPARSABLE)


# --- grants (R6) ---


def test_grants_all_present_passes() -> None:
    allowlist = frozenset({"orders", "customers"})
    status, _, detail = evaluate_grants(
        allowlist, [("orders", True, True), ("customers", True, True)]
    )
    assert (status, detail) == (_PASS, "allowlist=2")


def test_grants_missing_table_fails() -> None:
    status, reason, detail = evaluate_grants(
        frozenset({"orders", "customers"}), [("orders", True, True), ("customers", False, False)]
    )
    assert (status, reason, detail) == (_FAIL, REASON_GRANT_MISSING, "missing=1")


def test_grants_extra_tables_fail() -> None:
    status, reason, detail = evaluate_extra_grants(frozenset({"orders"}), ["orders", "secrets"])
    assert (status, reason, detail) == (_FAIL, REASON_GRANT_EXTRA, "extra=1")


def test_grants_exact_allowlist_passes() -> None:
    assert evaluate_extra_grants(frozenset({"orders"}), ["ORDERS"])[0] is _PASS


# --- write privileges (R4) ---


def test_write_privileges_present_fails() -> None:
    status, reason, detail = evaluate_write_privileges([("orders", True), ("customers", False)])
    assert (status, reason, detail) == (_FAIL, REASON_WRITE_PRIVILEGE_PRESENT, "writable=1")


def test_write_privileges_absent_passes() -> None:
    assert evaluate_write_privileges([("orders", False)])[0] is _PASS


# --- RLS (R7) ---


def test_rls_all_enabled_with_policy_passes() -> None:
    assert evaluate_rls([("orders", True, True), ("customers", True, True)])[0] is _PASS


def test_rls_not_declared_is_unknown_not_pass() -> None:
    status, reason, detail = evaluate_rls([("orders", False, False), ("customers", False, False)])
    assert (status, reason, detail) == (_UNKNOWN, REASON_RLS_NOT_DECLARED, "0/2")


def test_rls_enabled_without_applicable_policy_fails() -> None:
    status, reason, _ = evaluate_rls([("orders", True, False)])
    assert (status, reason) == (_FAIL, REASON_RLS_NO_APPLICABLE_POLICY)


def test_rls_partial_is_unknown() -> None:
    status, reason, detail = evaluate_rls([("orders", True, True), ("customers", False, False)])
    assert (status, reason, detail) == (_UNKNOWN, REASON_RLS_PARTIAL, "1/2")


# --- role attributes / search_path (R11) ---


def test_role_attributes_clean_passes() -> None:
    assert evaluate_role_attributes((False, False, False, False, False))[0] is _PASS


def test_role_attributes_bypassrls_fails() -> None:
    status, reason, _ = evaluate_role_attributes((False, True, False, False, False))
    assert (status, reason) == (_FAIL, REASON_ROLE_ATTRIBUTE_SET)


def test_role_attributes_missing_row_is_unknown() -> None:
    assert evaluate_role_attributes(None)[0] is _UNKNOWN


def test_search_path_must_match_world_schema() -> None:
    assert evaluate_search_path("public", "public")[0] is _PASS
    status, reason, _ = evaluate_search_path("other", "public")
    assert (status, reason) == (_FAIL, REASON_SEARCH_PATH_MISMATCH)


# --- отчёт ---


def test_overall_ignores_rls_status() -> None:
    # R7: RLS — единственная необязательная проверка; её FAIL/UNKNOWN не гейтят.
    assert _report({CHECK_RLS: _UNKNOWN}).overall is _PASS
    assert _report({CHECK_RLS: _FAIL}).overall is _PASS


def test_overall_fail_on_mandatory_failure() -> None:
    assert _report({CHECK_READ_ONLY: _FAIL}).overall is _FAIL


def test_overall_unknown_when_mandatory_unknown() -> None:
    assert _report({CHECK_GRANTS: _UNKNOWN}).overall is _UNKNOWN


def test_unavailable_report_is_unknown_everywhere() -> None:
    report = CapabilityReport.unavailable()
    assert {check.name for check in report.checks} == set(ALL_CHECKS)
    assert all(check.status is _UNKNOWN for check in report.checks)
    assert report.overall is _UNKNOWN
    assert report.probe_failed is True


def test_payload_has_no_probe_text_only_codes_and_counts() -> None:
    report = CapabilityReport(
        (
            CapabilityCheck(CHECK_READ_ONLY, _FAIL, REASON_ROLE_DEFAULT_OFF, "off"),
            CapabilityCheck(CHECK_RLS, _UNKNOWN, REASON_RLS_NOT_DECLARED, "0/7"),
        )
    )
    payload = report.payload()
    assert payload["overall"] == "fail"
    assert payload["checks"][CHECK_READ_ONLY] == "fail"
    assert payload["reasons"][CHECK_READ_ONLY] == REASON_ROLE_DEFAULT_OFF
    # Сентинел: ни DSN, ни пароля, ни текста исключения в payload нет.
    assert "postgresql://" not in repr(payload)
    assert "password" not in repr(payload).lower()


# --- монитор: события/гейт/поток (R2/R3/R11) ---


def test_refresh_records_snapshot_only_on_change() -> None:
    tracer = RecordingTracer()
    monitor = CapabilityMonitor(_FakeProbe(), tracer, interval_s=60)
    monitor.refresh()
    monitor.refresh()
    assert tracer.names().count(EVENT_CAPABILITY_CHECK) == 1


def test_fail_blocks_run_and_emits_warning() -> None:
    tracer = RecordingTracer()
    report = _report({CHECK_READ_ONLY: _FAIL})
    monitor = CapabilityMonitor(_FakeProbe(report), tracer, interval_s=60)
    assert monitor.refresh().overall is _FAIL
    assert monitor.blocks_run() is True
    assert EVENT_CAPABILITY_CHECK in tracer.names()
    assert EVENT_CAPABILITY_FAIL in tracer.names()


def test_rls_fail_is_visible_in_trace_without_blocking() -> None:
    # Important ревью S76: RLS вне overall (R7), но её дрейф не должен быть тихим.
    tracer = RecordingTracer()
    monitor = CapabilityMonitor(_FakeProbe(_report({CHECK_RLS: _FAIL})), tracer, interval_s=60)
    report = monitor.refresh()
    assert report.overall is _PASS
    assert monitor.blocks_run() is False
    assert EVENT_CAPABILITY_CHECK in tracer.names()
    assert EVENT_CAPABILITY_FAIL in tracer.names()
    fail_event = next(trace for trace in tracer.events if trace.event == EVENT_CAPABILITY_FAIL)
    assert CHECK_RLS in fail_event.payload["failed"]


def test_unavailable_report_emits_warning_once_per_episode() -> None:
    # Important ревью S76: сбой соединения адаптер отдаёт отчётом, не исключением.
    # Второй прогон в том же эпизоде молчит; после восстановления — новый WARNING.
    probe = _FakeProbe(CapabilityReport.unavailable())
    tracer = RecordingTracer()
    monitor = CapabilityMonitor(probe, tracer, interval_s=60)
    monitor.refresh()
    monitor.refresh()
    probe.report = _report()
    monitor.refresh()
    probe.report = CapabilityReport.unavailable()
    monitor.refresh()
    assert tracer.names().count(EVENT_CAPABILITY_UNAVAILABLE) == 2
    assert monitor.blocks_run() is False


def test_probe_exception_is_unknown_and_does_not_block() -> None:
    tracer = RecordingTracer()
    monitor = CapabilityMonitor(_FakeProbe(error=RuntimeError("down")), tracer, interval_s=60)
    report = monitor.refresh()
    assert report.overall is _UNKNOWN
    assert monitor.blocks_run() is False
    assert EVENT_CAPABILITY_UNAVAILABLE in tracer.names()


def test_disabled_monitor_does_not_probe() -> None:
    probe = _FakeProbe()
    monitor = CapabilityMonitor(probe, RecordingTracer(), enabled=False)
    assert monitor.refresh_if_enabled() is None
    assert probe.calls == 0
    assert monitor.latest is None


def test_start_probes_synchronously_and_periodically_then_stops() -> None:
    probe = _FakeProbe()
    monitor = CapabilityMonitor(probe, RecordingTracer(), interval_s=0.01)
    monitor.start()
    assert probe.calls >= 1  # первый прогон — синхронный, до трафика
    deadline = time.monotonic() + 2.0
    while probe.calls < 2 and time.monotonic() < deadline:
        time.sleep(0.01)
    monitor.stop()
    assert probe.calls >= 2
    thread = monitor._thread  # noqa: SLF001 — инвариант остановки потока
    assert thread is not None and not thread.is_alive()


def test_allowlist_unavailable_reason_is_safe() -> None:
    report = _report({CHECK_GRANTS: _UNKNOWN, CHECK_RLS: _UNKNOWN})
    report = CapabilityReport(
        tuple(
            CapabilityCheck(check.name, check.status, REASON_ALLOWLIST_UNAVAILABLE)
            if check.name in (CHECK_GRANTS, CHECK_RLS)
            else check
            for check in report.checks
        )
    )
    assert report.overall is _UNKNOWN
    assert REASON_PROBE_ERROR not in report.payload()["reasons"].values()
