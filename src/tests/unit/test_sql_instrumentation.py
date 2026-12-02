"""Unit-тесты обёртки SQLExecutor (S18/feat-018): событие `sql.query` без текста.

Обёртка — единственный механизм SQL-спана (R1/R2 S18): авто-инструментация
psycopg запрещена, поэтому факт исполнения идёт событием порта `Tracer`.
Проверяем: успех/сбой дают событие с числами, текста SQL в payload нет,
`ping` и прочие методы адаптера делегируются (readiness S50).
"""

from __future__ import annotations

from text_to_sql_agent.application.ports.sql_executor import (
    QueryRequest,
    QueryResult,
    SQLExecutionError,
    SQLFailureClass,
)
from text_to_sql_agent.domain.entities import RunContext, Trace
from text_to_sql_agent.infrastructure.observability.executor import InstrumentedSQLExecutor

_SQL = "SELECT * FROM orders"
_CTX = RunContext(trace_id="a" * 32, user_id="u_analyst")


class _Recorder:
    def __init__(self) -> None:
        self.events: list[Trace] = []

    def record(self, trace: Trace) -> None:
        self.events.append(trace)


class _FakeExecutor:
    def __init__(self, *, error: SQLExecutionError | None = None) -> None:
        self._error = error
        self.ping_called = False

    def execute(self, request: QueryRequest, *, ctx: RunContext) -> QueryResult:
        if self._error is not None:
            raise self._error
        return QueryResult(columns=["n"], rows=[{"n": 1}], row_count=1, truncated=False)

    def ping(self) -> None:
        self.ping_called = True


def test_success_emits_sql_event_without_text() -> None:
    recorder = _Recorder()
    executor = InstrumentedSQLExecutor(_FakeExecutor(), tracer=recorder)
    result = executor.execute(QueryRequest(sql=_SQL), ctx=_CTX)
    assert result.row_count == 1
    assert len(recorder.events) == 1
    event = recorder.events[0]
    assert event.event == "sql.query"
    assert event.payload["datasource"] == "postgres"
    assert event.payload["outcome"] == "ok"
    assert event.payload["row_count"] == 1
    assert event.payload["truncated"] is False
    assert isinstance(event.payload["latency_ms"], int)
    assert _SQL not in (event.payload.get("sql") or "")


def test_failure_event_carries_class_only() -> None:
    recorder = _Recorder()
    error = SQLExecutionError("boom", SQLFailureClass.TIMEOUT)
    executor = InstrumentedSQLExecutor(_FakeExecutor(error=error), tracer=recorder)
    try:
        executor.execute(QueryRequest(sql=_SQL), ctx=_CTX)
    except SQLExecutionError:
        pass
    else:  # pragma: no cover — сбой должен пробрасываться
        raise AssertionError("ожидался SQLExecutionError")
    assert recorder.events[0].payload["outcome"] == "error"
    assert recorder.events[0].payload["error_class"] == "timeout"
    assert all("sql" not in key for key in recorder.events[0].payload)


def test_other_methods_delegate() -> None:
    fake = _FakeExecutor()
    executor = InstrumentedSQLExecutor(fake, tracer=_Recorder())
    executor.ping()  # type: ignore[attr-defined]
    assert fake.ping_called
