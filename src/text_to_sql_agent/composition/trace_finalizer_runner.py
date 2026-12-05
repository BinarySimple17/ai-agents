"""GraphRunner-обёртка: финализация прогона на терминальном исходе (S49 → S18).

Два потребителя терминального state (ruling R1 ARCH-GATE S18):
- `PgTraceWriter` — строка `query_trace`/`agent_audit` (S49/feat-026, BL-021);
- `OtelTelemetry` — закрытие корневого спана и `agent_runs_total` (S18).
Обёртка ставится при наличии ХОТЯ БЫ одного финализатора: терминального события
в порту `Tracer` нет, момент терминала знает только раннер.

PII-поля `query_trace` (вопрос, SQL, допущения, план) по дизайну отсутствуют в
потоке порта `Tracer` (observability §2.2) — их даёт снимок терминального state.
Обёртка в composition — прецедент `graph_sync_runner.py`: `domain`,
`application/services` и `orchestration` не правятся, тексты в JSONL/консоль не
попадают.

Interrupt-пауза (clarify): `write_run` финализаторы не зовут (терминала нет), но
необязательные хуки жизненного цикла `pause_run`/`resume_run` получают момент
паузы/продолжения — финализатор OTel перепривязывает спаны (ревью S18 I6).

Fail-open (security §2.2): сбой финализатора не меняет result прогона — ответ
пользователю возвращается как есть; `PgTraceWriter` сам шлёт `trace_write_failed`
в fallback-трейсер.
"""

import time
import warnings
from collections.abc import Mapping
from typing import Any, Protocol, runtime_checkable

from text_to_sql_agent.application.ports.graph_runner import GraphRunner

_MS_PER_S = 1000.0
# Память паузы живёт ДОЛЬШЕ TTL чекпоинта: она нужна именно для resume ПОСЛЕ
# истечения чекпоинта (S49 I2 — TTL-ветка синтезирует state без trace_id).
# Двукратный запас покрывает окно позднего resume; рост памяти ограничен 2×TTL.
_PAUSE_RETENTION_FACTOR = 2.0
# Хуки жизненного цикла (pause/resume) — необязательные методы финализатора
# (ревью S18 I6): `OtelTelemetry` перепривязывает спаны к прогону.
_HOOK_PAUSE = "pause_run"
_HOOK_RESUME = "resume_run"


@runtime_checkable
class RunFinalizer(Protocol):
    """Приёмник снимка терминального state (строка трейса, закрытие спана)."""

    def write_run(self, result: dict[str, Any], *, latency_ms: int | None = None) -> None: ...


class TraceFinalizerRunner:
    """GraphRunner-обёртка: финализаторы получают снимок на терминальном исходе."""

    def __init__(
        self,
        runner: GraphRunner,
        *finalizers: RunFinalizer,
        checkpoint_ttl_s: float | None = None,
    ) -> None:
        self._runner = runner
        self._finalizers = finalizers
        # Пауза → терминал: TTL-ветка resume синтезирует state только из question
        # (чекпоинта нет), теряя identity прогона — помним её по thread_id, чтобы
        # строка clarification осталась в том же trace_id/user_id (S49 review I2).
        # BL-073.4/S63 I-1: retention строго больше TTL чекпоинта — иначе sweep
        # снимает identity ровно в окне позднего resume, ради которого память и
        # заведена; брошенные сессии всё равно не копятся (2×TTL — верхняя граница).
        self._paused_runs: dict[str, tuple[str, str, float]] = {}
        self._pause_retention_s = (
            checkpoint_ttl_s * _PAUSE_RETENTION_FACTOR if checkpoint_ttl_s is not None else None
        )

    def run(self, state: Mapping[str, Any], *, thread_id: str | None = None) -> dict[str, Any]:
        self._sweep_paused(time.monotonic())
        started = time.monotonic()
        result = self._runner.run(state, thread_id=thread_id)
        self._track_and_finalize(result, started, thread_id)
        return result

    def resume(self, answer: str, *, thread_id: str, question: str | None = None) -> dict[str, Any]:
        self._sweep_paused(time.monotonic())
        remembered = self._paused_runs.get(thread_id)
        if remembered is not None:
            # До первых событий resume: финализаторы (OTel) возвращают прогон
            # активным, иначе waterfall продолжения теряется (ревью S18 I6).
            self._notify(_HOOK_RESUME, remembered[0])
        started = time.monotonic()
        result = self._runner.resume(answer, thread_id=thread_id, question=question)
        if result.get("trace_id") is None:
            if remembered is not None:
                result["trace_id"], result["user_id"], _paused_at = remembered
        self._track_and_finalize(result, started, thread_id)
        return result

    def _sweep_paused(self, now: float) -> None:
        """Снять память брошенных пауз старше retention (2×TTL чекпоинта; None — выкл.)."""
        if self._pause_retention_s is None:
            return
        expired = [
            thread_id
            for thread_id, (_, _, paused_at) in self._paused_runs.items()
            if now - paused_at >= self._pause_retention_s
        ]
        for thread_id in expired:
            self._paused_runs.pop(thread_id, None)

    def _track_and_finalize(
        self, result: dict[str, Any], started: float, thread_id: str | None
    ) -> None:
        paused = result.get("interrupted") or result.get("outcome") is None
        if paused:
            trace_id = result.get("trace_id")
            if thread_id and trace_id:
                self._paused_runs[thread_id] = (
                    trace_id,
                    result.get("user_id") or "",
                    time.monotonic(),
                )
                self._notify(_HOOK_PAUSE, trace_id)
            return
        if not result.get("trace_id"):
            # Терминал без identity прогона (TTL-resume в другом процессе: чекпоинта
            # уже нет, память паузы пуста). Строка под случайным uuid не связана с
            # прогоном — честнее не писать (ревью S49 I2: «либо исходный id, либо нет»).
            return
        latency_ms = round((time.monotonic() - started) * _MS_PER_S)
        for finalizer in self._finalizers:
            try:
                finalizer.write_run(result, latency_ms=latency_ms)
            except Exception as exc:  # noqa: BLE001 — fail-open канон (security §2.2)
                warnings.warn(
                    f"{type(finalizer).__name__}.write_run упал ({exc}) — "
                    "телеметрия потеряна, прогон продолжается",
                    RuntimeWarning,
                    stacklevel=2,
                )
        if thread_id:
            self._paused_runs.pop(thread_id, None)

    def _notify(self, hook: str, trace_id: str) -> None:
        """Позвать необязательный хук финализатора; сбой хука прогон не рвёт."""
        for finalizer in self._finalizers:
            callback = getattr(finalizer, hook, None)
            if not callable(callback):
                continue
            try:
                callback(trace_id)
            except Exception as exc:  # noqa: BLE001 — fail-open канон
                warnings.warn(
                    f"{type(finalizer).__name__}.{hook} упал ({exc}) — "
                    "корреляция эпизода теряется, прогон продолжается",
                    RuntimeWarning,
                    stacklevel=2,
                )
