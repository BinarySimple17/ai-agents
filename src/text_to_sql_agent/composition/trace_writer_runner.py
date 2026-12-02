"""GraphRunner-обёртка: запись трейса прогона в БД (S49/feat-026, BL-021).

PII-поля `query_trace` (вопрос, SQL, допущения, план) по дизайну отсутствуют в
потоке порта `Tracer` (observability §2.2) — их даёт снимок терминального state.
Обёртка в composition — прецедент `graph_sync_runner.py`: `domain`,
`application/services` и `orchestration` не правятся, тексты в JSONL/консоль не
попадают.

Одна строка на прогон: пишет `PgTraceWriter` только на терминальном исходе.
Interrupt-пауза (clarify) строку не пишет — пишет завершение того же прогона
(resume; буфер событий живёт в писателе до финализации).

Fail-open (security §2.2): сбой записи не меняет result прогона — ответ
пользователю возвращается как есть, событие `trace_write_failed` уходит в
fallback-трейсер внутри писателя.
"""

import time
from collections.abc import Mapping
from typing import Any

from text_to_sql_agent.application.ports.graph_runner import GraphRunner
from text_to_sql_agent.infrastructure.observability.pg_trace_writer import PgTraceWriter

_MS_PER_S = 1000.0


class TraceWriterRunner:
    """GraphRunner-обёртка: финализация строки трейса на терминальном исходе."""

    def __init__(self, runner: GraphRunner, writer: PgTraceWriter) -> None:
        self._runner = runner
        self._writer = writer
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
        self._finalize(result, started)
        if thread_id:
            self._paused_runs.pop(thread_id, None)

    def _finalize(self, result: dict[str, Any], started: float) -> None:
        # Пауза — не терминал: строка пишется завершением того же прогона (resume).
        if result.get("interrupted") or result.get("outcome") is None:
            return
        latency_ms = round((time.monotonic() - started) * _MS_PER_S)
        self._writer.write_run(result, latency_ms=latency_ms)
