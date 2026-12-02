"""Юнит-тесты обёртки GraphSyncRunner (S35): автосинк на старте прогона.

Сверка ревизий живёт в адаптере SchemaGraphStore.ensure_synced; обёртка в
composition только вызывает её и переводит сбой в честный fail-исход (S00-8),
чтобы прогон не начался по устаревшему снимку молча. Внутренний раннер и
хранилище — двойники (без Neo4j/PG).
"""

from typing import Any

from tests.unit.fakes import RecordingTracer
from text_to_sql_agent.application.ports.schema_graph_store import (
    SchemaGraphError,
    SyncReport,
)
from text_to_sql_agent.composition.graph_sync_runner import (
    GRAPH_SYNC_UNAVAILABLE_CLASS,
    GraphSyncRunner,
)


class _InnerRunner:
    def __init__(self) -> None:
        self.runs: list[tuple[dict[str, Any], str | None]] = []
        self.resumes: list[tuple[str, str, str | None]] = []

    def run(self, state: dict[str, Any], *, thread_id: str | None = None) -> dict[str, Any]:
        self.runs.append((state, thread_id))
        return {**state, "outcome": "done"}

    def resume(self, answer: str, *, thread_id: str, question: str | None = None) -> dict[str, Any]:
        self.resumes.append((answer, thread_id, question))
        return {"outcome": "done"}


class _Store:
    def __init__(self, *, report: SyncReport | None = None, error: str | None = None) -> None:
        self.report = report
        self.error = error
        self.calls = 0

    def ensure_synced(self) -> SyncReport | None:
        self.calls += 1
        if self.error:
            raise SchemaGraphError(self.error)
        return self.report


def test_fresh_snapshot_delegates_without_sync_event() -> None:
    inner, store, tracer = _InnerRunner(), _Store(report=None), RecordingTracer()
    state = {"question": "q"}
    result = GraphSyncRunner(inner, store, tracer=tracer).run(state, thread_id="t1")
    assert result["outcome"] == "done"
    assert store.calls == 1
    assert inner.runs == [(state, "t1")]
    assert tracer.events[-1].event == "graph.sync"
    assert tracer.events[-1].payload == {
        "user_id": None,
        "trace_id": None,
        "action": "fresh",
    }


def test_synced_reports_action_synced() -> None:
    inner, tracer = _InnerRunner(), RecordingTracer()
    report = SyncReport(nodes=7, edges=6, graph_version=42)
    GraphSyncRunner(inner, _Store(report=report), tracer=tracer).run({})
    assert tracer.events[-1].payload["action"] == "synced"


def test_event_carries_run_correlation() -> None:
    # M5 ревью S35: событие связано с прогоном (user_id/trace_id), как соседние.
    inner, tracer = _InnerRunner(), RecordingTracer()
    GraphSyncRunner(inner, _Store(), tracer=tracer).run({"user_id": "u_logist", "trace_id": "tr-1"})
    payload = tracer.events[-1].payload
    assert payload["user_id"] == "u_logist"
    assert payload["trace_id"] == "tr-1"


def test_sync_failure_is_honest_fail_not_stale_run() -> None:
    # Сбой синка → прогон не начинается: fail-исход + деталь в трейс (S00-8)
    inner, tracer = _InnerRunner(), RecordingTracer()
    runner = GraphSyncRunner(inner, _Store(error="Neo4j недоступен"), tracer=tracer)
    result = runner.run({"question": "q"}, thread_id="t1")
    assert result["outcome"] == "fail"
    assert result["error"]["class"] == GRAPH_SYNC_UNAVAILABLE_CLASS
    assert inner.runs == []  # внутренний раннер не вызывался
    event = tracer.events[-1]
    assert event.event == "graph.sync"
    assert event.payload["action"] == "unavailable"
    assert "Neo4j недоступен" in event.payload["detail"]


def test_resume_does_not_recheck_snapshot() -> None:
    inner, store = _InnerRunner(), _Store()
    runner = GraphSyncRunner(inner, store)
    result = runner.resume("ответ", thread_id="t1", question="q")
    assert result["outcome"] == "done"
    assert store.calls == 0  # прогон уже стартовал — сверка не повторяется
    assert inner.resumes == [("ответ", "t1", "q")]
