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

    def run(self, state: Mapping[str, Any], *, thread_id: str | None = None) -> dict[str, Any]:
        started = time.monotonic()
        result = self._runner.run(state, thread_id=thread_id)
        self._finalize(result, started)
        return result

    def resume(self, answer: str, *, thread_id: str, question: str | None = None) -> dict[str, Any]:
        started = time.monotonic()
        result = self._runner.resume(answer, thread_id=thread_id, question=question)
        self._finalize(result, started)
        return result

    def _finalize(self, result: dict[str, Any], started: float) -> None:
        # Пауза — не терминал: строка пишется завершением того же прогона (resume).
        if result.get("interrupted") or result.get("outcome") is None:
            return
        latency_ms = round((time.monotonic() - started) * _MS_PER_S)
        self._writer.write_run(result, latency_ms=latency_ms)
