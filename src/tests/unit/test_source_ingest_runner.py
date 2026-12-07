"""Оркестрация ingest (S79/R5): все интроспекции до записи, один вызов писателя.

Швы `SourceIngestRunner` — фейковые интроспекторы/писатель; живая сквозная
проверка — `test_source_catalog.py` (обе топологии).
"""

from text_to_sql_agent.application.ports.permission_store import DEFAULT_DS_ID
from text_to_sql_agent.composition.source_catalog import SourceIngestRunner, SourceScope


class _FakeIntrospector:
    def __init__(self, name: str, events: list[str], result: object) -> None:
        self._name = name
        self._events = events
        self._result = result
        self.calls: list[tuple[str, tuple[str, ...]]] = []

    def introspect(self, schema_name: str, tables: frozenset[str]) -> object:
        self._events.append(f"introspect:{self._name}")
        self.calls.append((schema_name, tuple(sorted(tables))))
        return self._result


class _FakeWriter:
    def __init__(self, events: list[str]) -> None:
        self._events = events
        self.calls: list[tuple[str, tuple[object, ...]]] = []

    def write(self, ds_id: str, introspections):
        self._events.append("write")
        self.calls.append((ds_id, tuple(introspections)))
        return ("result",)


def test_runner_introspects_all_scopes_before_single_write() -> None:
    events: list[str] = []
    scope_a = SourceScope(
        conn_ref="AGENT_RO_DSN",
        schema_name="public",
        tables=frozenset({"orders", "customers"}),
    )
    scope_b = SourceScope(
        conn_ref="AGENT_CATALOG_DSN",
        schema_name="public",
        tables=frozenset({"products"}),
    )
    introspection_a = object()
    introspection_b = object()
    introspector_a = _FakeIntrospector("a", events, introspection_a)
    introspector_b = _FakeIntrospector("b", events, introspection_b)
    writer = _FakeWriter(events)
    runner = SourceIngestRunner(
        writer=writer,
        introspectors={"AGENT_RO_DSN": introspector_a, "AGENT_CATALOG_DSN": introspector_b},
        scopes=(scope_a, scope_b),
    )

    outcome = runner.run()

    # R5: источник не держит транзакцию control — интроспекции завершены до записи.
    assert events == ["introspect:a", "introspect:b", "write"]
    assert introspector_a.calls == [("public", ("customers", "orders"))]
    assert introspector_b.calls == [("public", ("products",))]
    assert writer.calls == [(DEFAULT_DS_ID, (introspection_a, introspection_b))]
    assert outcome.results == ("result",)
