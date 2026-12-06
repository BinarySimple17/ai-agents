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
- события: `capability.check` — на старте и при смене вердикта (не каждый цикл,
  R11), `capability.fail` — при переходе в FAIL, `capability.unavailable` —
  при сбое пробы. Payload — статусы/коды/числа, без DSN (R8).
"""

import threading
from typing import Any

from text_to_sql_agent.application.ports.tracer import (
    EVENT_CAPABILITY_CHECK,
    EVENT_CAPABILITY_FAIL,
    EVENT_CAPABILITY_UNAVAILABLE,
    PAYLOAD_FAILED,
    Tracer,
)
from text_to_sql_agent.domain.entities import Trace
from text_to_sql_agent.infrastructure.persistence.pg_capability_probe import (
    CapabilityReport,
    CapabilityStatus,
)

__all__ = ["CapabilityMonitor"]

# stop() ждёт поток не дольше, чем самый медленный проход пробы: connect_timeout
# 10 s + statement bound (Settings, ≤ 30 s) — берём запас, чтобы close() не
# зависал на дефекте адаптера.
_SHUTDOWN_JOIN_TIMEOUT_S = 40.0


class CapabilityMonitor:
    """Последний отчёт пробы + фоновый цикл + события (composition, R1/R2)."""

    def __init__(
        self,
        probe: Any,
        tracer: Tracer,
        *,
        enabled: bool = True,
        interval_s: float = 60.0,
    ) -> None:
        self._probe = probe
        self._tracer = tracer
        self._enabled = enabled
        self._interval_s = float(interval_s)
        self._latest: CapabilityReport | None = None
        self._last_overall: CapabilityStatus | None = None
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
            probe_failed = False
            try:
                report = self._probe.probe()
            except Exception:
                report = CapabilityReport.unavailable()
                probe_failed = True
            with self._state_lock:
                previous = self._last_overall
                self._latest = report
                self._last_overall = report.overall
            changed = previous != report.overall
        if changed:
            self._tracer.record(Trace(event=EVENT_CAPABILITY_CHECK, payload=report.payload()))
            if report.overall is CapabilityStatus.FAIL:
                self._tracer.record(
                    Trace(
                        event=EVENT_CAPABILITY_FAIL,
                        payload={PAYLOAD_FAILED: list(report.failed_checks())},
                    )
                )
            elif probe_failed:
                self._tracer.record(Trace(event=EVENT_CAPABILITY_UNAVAILABLE, payload={}))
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
            self.refresh()
