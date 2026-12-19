"""Юнит-тесты порта и адаптера текущего снимка схемы (S11003, Task 1).

Без БД: подменяем `psycopg.connect` лёгким фейком и проверяем контракт
`PgSchemaSnapshotStore` — чтение текущего снимка, отсутствие снимка, upsert с
идемпотентным `WHERE revision_hash IS DISTINCT FROM`, ошибки стыка и запрет
записи без сервисного DSN.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime

import psycopg
import pytest

from text_to_sql_agent.application.ports.permission_store import RightsUnavailableError
from text_to_sql_agent.application.ports.schema_snapshot import (
    BUSINESS_SOURCE_KEY,
    SchemaSnapshot,
)
from text_to_sql_agent.infrastructure.persistence.pg_schema_snapshot_store import (
    PgSchemaSnapshotStore,
)


class _FakeResult:
    def __init__(self, row) -> None:
        self._row = row

    def fetchone(self):
        return self._row


class _FakeConn:
    def __init__(self, row=None, *, error: Exception | None = None) -> None:
        self.row = row
        self.error = error
        self.calls: list[tuple[str, tuple | None]] = []

    def __enter__(self) -> _FakeConn:
        return self

    def __exit__(self, *_args) -> bool:
        return False

    def execute(self, sql: str, params=None) -> _FakeResult:
        self.calls.append((sql, params))
        if self.error is not None:
            raise self.error
        return _FakeResult(self.row)


def _patch_connect(monkeypatch: pytest.MonkeyPatch, conn: _FakeConn) -> list[tuple[str, int]]:
    calls: list[tuple[str, int]] = []

    def fake_connect(dsn: str, connect_timeout: int):
        calls.append((dsn, connect_timeout))
        return conn

    monkeypatch.setattr(
        "text_to_sql_agent.infrastructure.persistence.pg_schema_snapshot_store.psycopg.connect",
        fake_connect,
    )
    return calls


def _snapshot() -> SchemaSnapshot:
    return SchemaSnapshot(
        source_key=BUSINESS_SOURCE_KEY,
        schema_name="public",
        revision_hash="abc123",
        columns={"tables": [{"table": "orders", "columns": [{"name": "order_id"}]}]},
        ddl="CREATE TABLE orders (\n    order_id integer NOT NULL\n);",
    )


def test_current_returns_snapshot(monkeypatch: pytest.MonkeyPatch) -> None:
    taken_at = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)
    conn = _FakeConn(
        (
            "pg",
            "public",
            "abc123",
            json.dumps(_snapshot().columns),
            "CREATE TABLE orders (\n    order_id integer NOT NULL\n);",
            taken_at,
        )
    )
    dsn_calls = _patch_connect(monkeypatch, conn)

    snapshot = PgSchemaSnapshotStore("postgresql://planner@control/db").current()

    assert snapshot is not None
    assert snapshot.source_key == "pg"
    assert snapshot.schema_name == "public"
    assert snapshot.revision_hash == "abc123"
    assert snapshot.columns == _snapshot().columns
    assert snapshot.ddl.startswith("CREATE TABLE orders")
    assert snapshot.taken_at == taken_at
    assert dsn_calls == [("postgresql://planner@control/db", 10)]


def test_current_missing_snapshot_is_none(monkeypatch: pytest.MonkeyPatch) -> None:
    conn = _FakeConn(None)
    _patch_connect(monkeypatch, conn)

    assert PgSchemaSnapshotStore("postgresql://planner@control/db").current() is None


def test_current_db_error_is_rights_unavailable(monkeypatch: pytest.MonkeyPatch) -> None:
    conn = _FakeConn(error=psycopg.OperationalError("db down"))
    _patch_connect(monkeypatch, conn)

    with pytest.raises(RightsUnavailableError, match="снимок схемы недоступен"):
        PgSchemaSnapshotStore("postgresql://planner@control/db").current()


def test_current_corrupt_columns_json_is_rights_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    conn = _FakeConn(("pg", "public", "abc123", "not-json", "CREATE TABLE ...", None))
    _patch_connect(monkeypatch, conn)

    with pytest.raises(RightsUnavailableError, match="снимок схемы повреждён"):
        PgSchemaSnapshotStore("postgresql://planner@control/db").current()


def test_current_non_object_columns_is_rights_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    conn = _FakeConn(("pg", "public", "abc123", "[1, 2]", "CREATE TABLE ...", None))
    _patch_connect(monkeypatch, conn)

    with pytest.raises(RightsUnavailableError, match="снимок схемы повреждён"):
        PgSchemaSnapshotStore("postgresql://planner@control/db").current()


def test_upsert_changed_returns_true_and_sends_jsonb(monkeypatch: pytest.MonkeyPatch) -> None:
    conn = _FakeConn(("pg",))
    dsn_calls = _patch_connect(monkeypatch, conn)
    snapshot = _snapshot()

    changed = PgSchemaSnapshotStore(
        "postgresql://planner@control/db", write_dsn="postgresql://service@control/db"
    ).upsert(snapshot)

    assert changed is True
    assert dsn_calls == [("postgresql://service@control/db", 10)]
    sql, params = conn.calls[0]
    assert "ON CONFLICT (source_key) DO UPDATE" in sql
    assert "revision_hash IS DISTINCT FROM EXCLUDED.revision_hash" in sql
    assert params is not None
    assert params[:3] == ("pg", "public", "abc123")
    assert json.loads(params[3]) == snapshot.columns
    assert params[4] == snapshot.ddl


def test_upsert_same_hash_is_noop(monkeypatch: pytest.MonkeyPatch) -> None:
    conn = _FakeConn(None)  # RETURNING не вернул строку — конфликт отфильтрован WHERE
    _patch_connect(monkeypatch, conn)

    changed = PgSchemaSnapshotStore(
        "postgresql://planner@control/db", write_dsn="postgresql://service@control/db"
    ).upsert(_snapshot())

    assert changed is False


def test_upsert_requires_write_dsn() -> None:
    with pytest.raises(RuntimeError, match="write_dsn"):
        PgSchemaSnapshotStore("postgresql://planner@control/db").upsert(_snapshot())


def test_upsert_db_error_is_rights_unavailable(monkeypatch: pytest.MonkeyPatch) -> None:
    conn = _FakeConn(error=psycopg.OperationalError("write down"))
    _patch_connect(monkeypatch, conn)

    with pytest.raises(RightsUnavailableError, match="запись снимка схемы недоступна"):
        PgSchemaSnapshotStore(
            "postgresql://planner@control/db", write_dsn="postgresql://service@control/db"
        ).upsert(_snapshot())


def test_parse_snapshot_tables_validates_shape_fail_closed() -> None:
    from text_to_sql_agent.application.ports.schema_snapshot import (
        SnapshotDocumentError,
        parse_snapshot_tables,
    )

    parsed = parse_snapshot_tables(
        '{"tables": [{"table": " Orders ", "columns": [{"name": "id"}]}]}'
    )
    assert set(parsed) == {"orders"}
    bad_documents = (
        "not-json",
        "[1, 2]",
        {},
        {"tables": "broken"},
        {"tables": [{"table": " ", "columns": []}]},
        {"tables": [{"table": "orders", "columns": [{"name": " "}]}]},
        {"tables": [{"table": "orders", "columns": ["id"]}]},
    )
    for bad in bad_documents:
        with pytest.raises(SnapshotDocumentError):
            parse_snapshot_tables(bad)


def test_permission_store_snapshot_columns_empty_column_name_fails_closed() -> None:
    from text_to_sql_agent.infrastructure.persistence.pg_permission_store import (
        _snapshot_columns,
    )

    with pytest.raises(RightsUnavailableError, match="снимок схемы повреждён"):
        _snapshot_columns({"tables": [{"table": "orders", "columns": [{"name": ""}]}]}, {"orders"})
