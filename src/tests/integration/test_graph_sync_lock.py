"""Integration-тесты advisory lock синка графа (S11028, ADR-015 §4 п.7).

Без Neo4j: сериализация проверяется на реальном PostgreSQL (`agent_planner_dsn`)
между двумя экземплярами `Neo4jGraphStore` (как у `/ask` и refresh-job), а
ограниченное ожидание `ensure_synced` — при удерживаемом локе. Скипаются без
инфры.
"""

from __future__ import annotations

import threading
import time

import pytest

from text_to_sql_agent.application.ports.schema_graph_store import SchemaGraphError
from text_to_sql_agent.config.settings import load_settings
from text_to_sql_agent.infrastructure.graph import neo4j_graph_store
from text_to_sql_agent.infrastructure.graph.neo4j_graph_store import Neo4jGraphStore


def _store() -> Neo4jGraphStore:
    settings = load_settings()
    return Neo4jGraphStore(
        settings.neo4j_uri,
        settings.neo4j_user,
        settings.neo4j_password.get_secret_value(),
        planner_dsn=settings.agent_planner_dsn,
    )


def test_sync_lock_serializes_two_store_instances(postgres_available) -> None:
    first = _store()
    second = _store()
    sentinel = object()
    started = threading.Event()
    finished = threading.Event()
    result: list[object] = []

    def _locked() -> object:
        started.set()
        return sentinel

    second._sync_locked = _locked  # type: ignore[method-assign]

    def _worker() -> None:
        result.append(second.sync())
        finished.set()

    with first._sync_lock(wait_s=None):
        thread = threading.Thread(target=_worker, daemon=True)
        thread.start()
        assert not started.wait(timeout=0.3), "второй sync не должен войти под чужим локом"
    assert finished.wait(timeout=3.0), "после освобождения лока sync должен завершиться"
    thread.join(timeout=1.0)
    assert result == [sentinel]
    first.close()
    second.close()


def test_sync_lock_bounded_wait_raises_schema_graph_error(postgres_available) -> None:
    holder = _store()
    contender = _store()
    with holder._sync_lock(wait_s=None):
        started = time.monotonic()
        with pytest.raises(SchemaGraphError, match="другим процессом"):
            with contender._sync_lock(wait_s=0.15):
                raise AssertionError("лок не должен был достаться")
        assert time.monotonic() - started >= 0.1
    # после освобождения лок снова берётся
    with contender._sync_lock(wait_s=1.0):
        pass
    holder.close()
    contender.close()


def test_ensure_synced_waits_bounded_for_lock(postgres_available, monkeypatch) -> None:
    holder = _store()
    contender = _store()
    monkeypatch.setattr(neo4j_graph_store, "GRAPH_SYNC_LOCK_TIMEOUT_S", 0.15)
    monkeypatch.setattr(neo4j_graph_store, "GRAPH_SYNC_LOCK_POLL_S", 0.02)
    monkeypatch.setattr(contender, "_read_registry_version", lambda: 7)
    monkeypatch.setattr(contender, "graph_version", lambda: 5)

    with holder._sync_lock(wait_s=None):
        with pytest.raises(SchemaGraphError, match="другим процессом"):
            contender.ensure_synced()

    sentinel = object()
    monkeypatch.setattr(contender, "_sync_locked", lambda: sentinel)
    assert contender.ensure_synced() is sentinel
    holder.close()
    contender.close()
