"""Оркестрация ingest (S79/R5, S82/R5): интроспекции → reconciliation → одна запись.

Швы `SourceIngestRunner` — фейковые интроспекторы/писатель/прошлый снимок;
живая сквозная проверка — `test_source_catalog.py` (обе топологии).
"""

from text_to_sql_agent.application.ports.permission_store import DEFAULT_DS_ID
from text_to_sql_agent.composition.source_catalog import SourceIngestRunner, SourceScope
from text_to_sql_agent.infrastructure.persistence.source_introspector import (
    SourceColumn,
    SourceGrantDrift,
    SourceIntrospection,
    SourceTable,
)


def _introspection(schema: str) -> SourceIntrospection:
    return SourceIntrospection(
        schema_name=schema,
        tables=(
            SourceTable(
                name="orders",
                comment=None,
                columns=(
                    SourceColumn(
                        name="id",
                        ordinal_position=1,
                        data_type="integer",
                        is_nullable=False,
                        column_default=None,
                        comment=None,
                    ),
                ),
                constraints=(),
            ),
        ),
        grants=SourceGrantDrift(),
    )


class _FakeIntrospector:
    def __init__(
        self, name: str, events: list[str], results: dict[str, SourceIntrospection]
    ) -> None:
        self._name = name
        self._events = events
        self._results = results
        self.calls: list[tuple[str, tuple[str, ...]]] = []

    def introspect(self, schema_name: str, tables: frozenset[str]) -> SourceIntrospection:
        self._events.append(f"introspect:{self._name}")
        self.calls.append((schema_name, tuple(sorted(tables))))
        return self._results[schema_name]


class _FakePreviousReader:
    def __init__(self, events: list[str]) -> None:
        self._events = events
        self.calls: list[tuple[str, str]] = []

    def read_current_any(self, ds_id: str, schema_name: str):
        self._events.append("previous")
        self.calls.append((ds_id, schema_name))
        return None


class _FakeWriter:
    def __init__(self, events: list[str]) -> None:
        self._events = events
        self.calls: list[tuple[str, tuple[object, ...]]] = []

    def write(self, ds_id: str, candidates):
        self._events.append("write")
        self.calls.append((ds_id, tuple(candidates)))
        return ("result",)


def test_runner_introspects_all_scopes_before_single_write() -> None:
    events: list[str] = []
    scope_a = SourceScope(
        conn_ref="AGENT_RO_DSN",
        schema_name="public",
        tables=frozenset({"orders"}),
    )
    scope_b = SourceScope(
        conn_ref="AGENT_RO_DSN",
        schema_name="analytics",
        tables=frozenset({"orders"}),
    )
    introspector_a = _FakeIntrospector(
        "a",
        events,
        {"public": _introspection("public"), "analytics": _introspection("analytics")},
    )
    previous_reader = _FakePreviousReader(events)
    writer = _FakeWriter(events)
    runner = SourceIngestRunner(
        writer=writer,
        introspectors={"AGENT_RO_DSN": introspector_a},
        scopes=(scope_a, scope_b),
        previous_reader=previous_reader,
    )

    outcome = runner.run()

    # R5: источник не держит транзакцию control — интроспекции и чтение прошлого
    # снимка завершены до записи; писатель получает кандидатов с отчётом.
    assert events == ["introspect:a", "previous", "introspect:a", "previous", "write"]
    assert previous_reader.calls == [
        (DEFAULT_DS_ID, "public"),
        (DEFAULT_DS_ID, "analytics"),
    ]
    assert [candidate.introspection.schema_name for candidate in writer.calls[0][1]] == [
        "public",
        "analytics",
    ]
    assert all(candidate.reconciliation is not None for candidate in writer.calls[0][1])
    assert outcome.results == ("result",)
