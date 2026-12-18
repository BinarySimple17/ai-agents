"""Юнит-тесты проверки свежести снимка схемы (S11003, Task 3).

Обёртка `SchemaFreshnessRunner`: fresh → внутренний раннер вызван; stale /
нет снимка / источник недоступен → терминальный `fail` с `error.class` и
командой `make refresh-schema`, внутренний раннер не вызван, событие
`schema.freshness` записано; `resume` проверку не повторяет; сырая ошибка не
утекает в пользовательское сообщение.
"""

from __future__ import annotations

from text_to_sql_agent.application.ports.permission_store import RightsUnavailableError
from text_to_sql_agent.application.ports.schema_snapshot import SchemaSnapshot
from text_to_sql_agent.composition.schema_freshness_runner import (
    SCHEMA_SNAPSHOT_MISSING_CLASS,
    SCHEMA_SOURCE_UNAVAILABLE_CLASS,
    SCHEMA_STALE_CLASS,
    SchemaFreshnessRunner,
)
from text_to_sql_agent.domain.entities import Trace

_STATE = {"user_id": "u_analyst", "trace_id": "trace-1", "question": "q"}


class _FakeStore:
    def __init__(self, snapshot: SchemaSnapshot | None = None, error: Exception | None = None):
        self.snapshot = snapshot
        self.error = error

    def current(self, source_key: str = "pg") -> SchemaSnapshot | None:
        if self.error is not None:
            raise self.error
        return self.snapshot

    def upsert(self, snapshot: SchemaSnapshot) -> bool:
        return True


class _FakeRevision:
    def __init__(self, revision: str = "hash-1", error: Exception | None = None):
        self._revision = revision
        self.error = error
        self.calls = 0

    def revision(self) -> str:
        self.calls += 1
        if self.error is not None:
            raise self.error
        return self._revision


class _FakeRunner:
    def __init__(self) -> None:
        self.runs: list[dict] = []
        self.resumes: list[tuple] = []

    def run(self, state, *, thread_id=None):
        self.runs.append({"state": dict(state), "thread_id": thread_id})
        return {**state, "outcome": "done", "visited_nodes": []}

    def resume(self, answer, *, thread_id, question=None):
        self.resumes.append((answer, thread_id, question))
        return {"outcome": "done", "visited_nodes": []}


class _FakeTracer:
    def __init__(self) -> None:
        self.events: list[Trace] = []

    def record(self, trace: Trace) -> None:
        self.events.append(trace)


def _snapshot(revision_hash: str = "hash-1") -> SchemaSnapshot:
    return SchemaSnapshot("pg", "public", revision_hash, {"tables": []}, "")


def test_fresh_calls_inner_runner_and_records_event() -> None:
    runner = _FakeRunner()
    tracer = _FakeTracer()
    revision = _FakeRevision("hash-1")
    wrapper = SchemaFreshnessRunner(
        runner, _FakeStore(_snapshot("hash-1")), revision, tracer=tracer
    )

    result = wrapper.run(_STATE, thread_id="t-1")

    assert result["outcome"] == "done"
    assert len(runner.runs) == 1 and runner.runs[0]["thread_id"] == "t-1"
    assert revision.calls == 1
    assert len(tracer.events) == 1
    assert tracer.events[0].event == "schema.freshness"
    assert tracer.events[0].payload["action"] == "fresh"
    assert tracer.events[0].payload["revision_hash"] == "hash-1"


def test_stale_fails_closed_with_recovery_command_and_no_runner_call() -> None:
    runner = _FakeRunner()
    tracer = _FakeTracer()
    wrapper = SchemaFreshnessRunner(
        runner, _FakeStore(_snapshot("old")), _FakeRevision("new"), tracer=tracer
    )

    result = wrapper.run(_STATE, thread_id="t-1")

    assert result["outcome"] == "fail"
    assert result["error"]["class"] == SCHEMA_STALE_CLASS
    assert "make refresh-schema" in result["error"]["message"]
    assert runner.runs == []
    payload = tracer.events[0].payload
    assert payload["action"] == "stale"
    assert payload["snapshot_hash"] == "old" and payload["current_hash"] == "new"


def test_missing_snapshot_fails_closed() -> None:
    runner = _FakeRunner()
    tracer = _FakeTracer()
    wrapper = SchemaFreshnessRunner(
        runner, _FakeStore(None), _FakeRevision("hash-1"), tracer=tracer
    )

    result = wrapper.run(_STATE)

    assert result["outcome"] == "fail"
    assert result["error"]["class"] == SCHEMA_SNAPSHOT_MISSING_CLASS
    assert "make refresh-schema" in result["error"]["message"]
    assert runner.runs == []
    assert tracer.events[0].payload["action"] == "missing"


def test_unavailable_source_fails_closed_and_hides_detail_from_message() -> None:
    runner = _FakeRunner()
    tracer = _FakeTracer()
    revision = _FakeRevision(error=RightsUnavailableError("raw db detail super-secret"))
    wrapper = SchemaFreshnessRunner(runner, _FakeStore(_snapshot()), revision, tracer=tracer)

    result = wrapper.run(_STATE)

    assert result["outcome"] == "fail"
    assert result["error"]["class"] == SCHEMA_SOURCE_UNAVAILABLE_CLASS
    assert "make refresh-schema" in result["error"]["message"]
    assert "super-secret" not in result["error"]["message"]
    assert runner.runs == []
    assert tracer.events[0].payload["action"] == "unavailable"
    assert "super-secret" in tracer.events[0].payload["detail"]


def test_snapshot_store_unavailable_fails_closed() -> None:
    runner = _FakeRunner()
    store = _FakeStore(error=RightsUnavailableError("control down"))
    wrapper = SchemaFreshnessRunner(runner, store, _FakeRevision())

    result = wrapper.run(_STATE)

    assert result["outcome"] == "fail"
    assert result["error"]["class"] == SCHEMA_SOURCE_UNAVAILABLE_CLASS
    assert runner.runs == []


def test_resume_does_not_recheck_freshness() -> None:
    runner = _FakeRunner()
    store = _FakeStore(error=RightsUnavailableError("must not be called"))
    wrapper = SchemaFreshnessRunner(runner, store, _FakeRevision())

    result = wrapper.resume("answer", thread_id="t-1", question="q")

    assert result["outcome"] == "done"
    assert runner.resumes == [("answer", "t-1", "q")]


def test_protocol_conformance_of_wrapper() -> None:
    from text_to_sql_agent.application.ports.graph_runner import GraphRunner

    wrapper = SchemaFreshnessRunner(_FakeRunner(), _FakeStore(_snapshot()), _FakeRevision())
    assert isinstance(wrapper, GraphRunner)
