"""Координатор capability-check источника (S76/BL-067 1.5; R1/R2/R3/R11).

Проба — инфраструктурный адаптер (`PgCapabilityProbe`), координатор — здесь:
последний отчёт, периодический поток `agent-api` и события трейса. Нового порта
нет (R1): потребителей два (readiness/гейт прогона и CLI/eval), но оба —
composition/презентационный слой над одним адаптером; port — при появлении
потребителя в application.

Правила:
- первый прогон синхронный (`start`), изолирован `connect_timeout`/statement
  bound; исключение пробы — UNKNOWN, старт процесса не роняет (R3);
- поток один на процесс, daemon, `Event.wait(interval)`; `stop()` — в `close()`
  до `telemetry.shutdown()`;
- события: `capability.check` — на старте и при смене снимка (имя, статус,
  причина; не каждый цикл, R11), `capability.fail` — при появлении нового FAIL
  любой проверки (RLS — сигнал дрейфа, гейт — по overall), `capability.unavailable` —
  при сбое пробы. Payload — статусы/коды/числа, без DSN (R8).
"""

import threading
from typing import Protocol

from text_to_sql_agent.application.ports.tracer import (
    EVENT_CAPABILITY_CHECK,
    EVENT_CAPABILITY_FAIL,
    EVENT_CAPABILITY_UNAVAILABLE,
    PAYLOAD_DETAILS,
    PAYLOAD_FAILED,
    PAYLOAD_REASONS,
    Tracer,
)
from text_to_sql_agent.domain.entities import Trace
from text_to_sql_agent.infrastructure.persistence.pg_capability_probe import (
    CapabilityReport,
    CapabilityStatus,
)

__all__ = ["CapabilityMonitor", "CapabilityProbe"]

# stop() ждёт поток не дольше, чем самый медленный проход пробы: connect_timeout
# 10 s + statement bound (Settings, ≤ 30 s) — берём запас, чтобы close() не
# зависал на дефекте адаптера. Это деградационный порог, а не гарантия остановки:
# поток daemon, процесс завершится и с живым потоком.
_SHUTDOWN_JOIN_TIMEOUT_S = 40.0


class CapabilityProbe(Protocol):
    """Шов адаптера пробы (R1): один потребитель — монитор в composition."""

    def probe(self) -> CapabilityReport: ...


class CapabilityMonitor:
    """Последний отчёт пробы + фоновый цикл + события (composition, R1/R2)."""

    def __init__(
        self,
        probe: CapabilityProbe,
        tracer: Tracer,
        *,
        enabled: bool = True,
        interval_s: float = 1800.0,  # 30 мин — дефолт Settings (владелец 2026-12-07)
    ) -> None:
        self._probe = probe
        self._tracer = tracer
        self._enabled = enabled
        self._interval_s = float(interval_s)
        self._latest: CapabilityReport | None = None
        self._last_signature: tuple[tuple[str, str, str], ...] | None = None
        self._last_failed: tuple[str, ...] = ()
        self._last_probe_failed = False
        self._state_lock = threading.Lock()
        self._refresh_lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # --- состояние ---

    @property
    def enabled(self) -> bool:
        return self._enabled

    @property
    def latest(self) -> CapabilityReport | None:
        """Последний отчёт (None — проба ещё не выполнялась/выключена)."""
        with self._state_lock:
            return self._latest

    def blocks_run(self) -> bool:
        """Гейт прогона (R3): FAIL обязательной проверки — отказ до LLM/SQL."""
        report = self.latest
        return report is not None and report.overall is CapabilityStatus.FAIL

    # --- прогон пробы ---

    def refresh(self) -> CapabilityReport:
        """Выполнить пробу и опубликовать отчёт; сбой пробы — UNKNOWN-отчёт."""
        with self._refresh_lock:
            try:
                report = self._probe.probe()
            except Exception:
                report = CapabilityReport.unavailable()
            signature = _signature(report)
            failed = report.failed_checks()
            with self._state_lock:
                previous_signature = self._last_signature
                previous_failed = self._last_failed
                previous_probe_failed = self._last_probe_failed
                self._latest = report
                self._last_signature = signature
                self._last_failed = failed
                self._last_probe_failed = report.probe_failed
            self._publish(report, signature, previous_signature, failed, previous_failed)
            if report.probe_failed and not previous_probe_failed:
                self._tracer.record(Trace(event=EVENT_CAPABILITY_UNAVAILABLE, payload={}))
        return report

    def _publish(
        self,
        report: CapabilityReport,
        signature: tuple[tuple[str, str, str], ...],
        previous_signature: tuple[tuple[str, str, str], ...] | None,
        failed: tuple[str, ...],
        previous_failed: tuple[str, ...],
    ) -> None:
        """События по смене полного снимка, а не только `overall` (R11).

        RLS вне `overall` (R7), но её дрейф — операторский сигнал: снимок и
        `capability.fail` эмитятся по изменению статусов/причин, гейт — по overall.
        """
        if signature != previous_signature:
            self._tracer.record(Trace(event=EVENT_CAPABILITY_CHECK, payload=report.payload()))
        if failed and failed != previous_failed:
            self._tracer.record(
                Trace(
                    event=EVENT_CAPABILITY_FAIL,
                    payload={
                        PAYLOAD_FAILED: list(failed),
                        PAYLOAD_REASONS: {
                            check.name: check.reason
                            for check in report.checks
                            if check.name in failed
                        },
                        PAYLOAD_DETAILS: {
                            check.name: check.detail
                            for check in report.checks
                            if check.name in failed and check.detail
                        },
                    },
                )
            )
        return report

    def refresh_if_enabled(self) -> CapabilityReport | None:
        """Один прогон для CLI/eval (без потока, R2); выключено — None."""
        if not self._enabled:
            return None
        return self.refresh()

    # --- периодика ---

    def start(self) -> None:
        """Синхронный первый прогон + daemon-цикл (AppRuntime.build, R2)."""
        if not self._enabled or self._thread is not None:
            return
        self.refresh()
        thread = threading.Thread(target=self._loop, name="capability-check", daemon=True)
        self._thread = thread
        thread.start()

    def stop(self) -> None:
        """Остановить цикл (close() до telemetry.shutdown)."""
        self._stop.set()
        thread = self._thread
        if thread is not None:
            thread.join(timeout=_SHUTDOWN_JOIN_TIMEOUT_S)

    def _loop(self) -> None:
        while not self._stop.wait(self._interval_s):
            try:
                self.refresh()
            except Exception:  # pragma: no cover - дефект координатора, не пробы
                # refresh сам публикует UNKNOWN при сбое пробы; исключение здесь —
                # дефект координатора, и молчаливая смерть цикла хуже пропуска.
                continue


def _signature(report: CapabilityReport) -> tuple[tuple[str, str, str], ...]:
    """Полный снимок отчёта (имя, статус, причина) — база сравнения событий."""
    return tuple(sorted((check.name, check.status.value, check.reason) for check in report.checks))
