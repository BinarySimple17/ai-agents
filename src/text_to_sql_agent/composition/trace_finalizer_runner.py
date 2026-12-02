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

Interrupt-пауза (clarify) финализаторы не зовёт — финализирует завершение того же
прогона (resume; буферы событий живут в финализаторах до терминала).

Fail-open (security §2.2): сбой финализатора не меняет result прогона — ответ
пользователю возвращается как есть; `PgTraceWriter` сам шлёт `trace_write_failed`
в fallback-трейсер.
"""

import time
from collections.abc import Mapping
from typing import Any, Protocol, runtime_checkable

from text_to_sql_agent.application.ports.graph_runner import GraphRunner

_MS_PER_S = 1000.0


@runtime_checkable
class RunFinalizer(Protocol):
    """Приёмник снимка терминального state (строка трейса, закрытие спана)."""

    def write_run(self, result: dict[str, Any], *, latency_ms: int | None = None) -> None: ...


class TraceFinalizerRunner:
    """GraphRunner-обёртка: финализаторы получают снимок на терминальном исходе."""

    def __init__(self, runner: GraphRunner, *finalizers: RunFinalizer) -> None:
        self._runner = runner
        self._finalizers = finalizers
        # Пауза → терминал: TTL-ветка resume синтезирует state только из question
        # (чекпоинта нет), теряя identity прогона — помним её по thread_id, чтобы
        # строка clarification осталась в том же trace_id/user_id (S49 review I2).
        self._paused_runs: dict[str, tuple[str, str]] = {}

    def run(self, state: Mapping[str, Any], *, thread_id: str | None = None) -> dict[str, Any]:
        started = time.monotonic()
        result = self._runner.run(state, thread_id=thread_id)
        self._track_and_finalize(result, started, thread_id)
        return result

    def resume(self, answer: str, *, thread_id: str, question: str | None = None) -> dict[str, Any]:
        started = time.monotonic()
        result = self._runner.resume(answer, thread_id=thread_id, question=question)
        if result.get("trace_id") is None:
            remembered = self._paused_runs.get(thread_id)
            if remembered is not None:
                result["trace_id"], result["user_id"] = remembered
        self._track_and_finalize(result, started, thread_id)
        return result

    def _track_and_finalize(
        self, result: dict[str, Any], started: float, thread_id: str | None
    ) -> None:
        paused = result.get("interrupted") or result.get("outcome") is None
        if paused:
            trace_id = result.get("trace_id")
            if thread_id and trace_id:
                self._paused_runs[thread_id] = (trace_id, result.get("user_id") or "")
            return
        if not result.get("trace_id"):
            # Терминал без identity прогона (TTL-resume в другом процессе: чекпоинта
            # уже нет, память паузы пуста). Строка под случайным uuid не связана с
            # прогоном — честнее не писать (ревью S49 I2: «либо исходный id, либо нет»).
            return
        latency_ms = round((time.monotonic() - started) * _MS_PER_S)
        for finalizer in self._finalizers:
            finalizer.write_run(result, latency_ms=latency_ms)
        if thread_id:
            self._paused_runs.pop(thread_id, None)
