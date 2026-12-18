"""Интеграционные тесты ingest снимка схемы и freshness на split-инфре (S11003).

Проверяются на живых control+business PostgreSQL:
- `make ingest-schema` (composition-функция) создаёт одну текущую запись снимка
  в control-БД; повтор идемпотентен (`changed=False`, `taken_at` не меняется);
- `columns_catalog` под `agent_planner` отдаёт колонки из снимка, совпадающие с
  `information_schema.columns` под `agent_ro`; `revision_hash` совпадает с живым
  fingerprint;
- `ALTER TABLE … ADD COLUMN` в business → `schema_stale` fail-closed → повторный
  ingest → fresh (схема и снимок восстанавливаются в finally);
- `COMMENT ON COLUMN` (comment-only дрейф) меняет fingerprint → ingest переносит
  описание в `columns`/`ddl` (R8);
- `REVOKE SELECT` у `agent_ro` меняет fingerprint → stale → возврат гранта + ingest;
- отсутствие строки снимка → `schema_snapshot_missing` fail-closed;
- права на `agent_schema_snapshot`: `agent_planner` только SELECT, записи нет.
Скипаются без инфры с понятной причиной (conftest).
"""

from __future__ import annotations

from typing import Any

import psycopg
import pytest

from migrations.sql_safety import sql_string_literal
from text_to_sql_agent.application.ports.permission_store import (
    PermissionStore,
    RightsUnavailableError,
)
from text_to_sql_agent.composition.schema_freshness_runner import (
    SCHEMA_SNAPSHOT_MISSING_CLASS,
    SCHEMA_STALE_CLASS,
    SchemaFreshnessRunner,
)
from text_to_sql_agent.composition.schema_ingest import ingest_schema_snapshot
from text_to_sql_agent.config.settings import Settings, load_settings
from text_to_sql_agent.domain.entities import Trace
from text_to_sql_agent.infrastructure.persistence.pg_catalog_revision import PgCatalogRevision
from text_to_sql_agent.infrastructure.persistence.pg_permission_store import PgPermissionStore
from text_to_sql_agent.infrastructure.persistence.pg_schema_snapshot_store import (
    PgSchemaSnapshotStore,
)

_BUSINESS_TABLES = {
    "customers",
    "campaigns",
    "products",
    "orders",
    "order_items",
    "employees",
    "bonuses",
}
_PROBE_COLUMN = "__s11003_probe__"


@pytest.fixture(scope="module")
def settings(postgres_available, business_available) -> Settings:
    return load_settings()


@pytest.fixture()
def control_admin(settings):
    with psycopg.connect(settings.postgres_dsn.get_secret_value(), autocommit=True) as conn:
        yield conn


@pytest.fixture()
def business_admin(settings):
    with psycopg.connect(
        settings.business_postgres_dsn.get_secret_value(), autocommit=True
    ) as conn:
        yield conn


class _FakeRunner:
    def __init__(self) -> None:
        self.calls = 0

    def run(self, state, *, thread_id=None):
        self.calls += 1
        return {**state, "outcome": "done", "visited_nodes": []}

    def resume(self, answer, *, thread_id, question=None):
        return {"outcome": "done", "visited_nodes": []}


class _Tracer:
    def __init__(self) -> None:
        self.events: list[Trace] = []

    def record(self, trace: Trace) -> None:
        self.events.append(trace)


def _wrapper(settings: Settings) -> tuple[SchemaFreshnessRunner, _FakeRunner, _Tracer]:
    follower = _FakeRunner()
    tracer = _Tracer()
    wrapper = SchemaFreshnessRunner(
        follower,
        PgSchemaSnapshotStore(settings.agent_planner_dsn),
        PgCatalogRevision(settings.agent_ro_dsn.get_secret_value()),
        tracer=tracer,
    )
    return wrapper, follower, tracer


def _snapshot_row(control_admin) -> tuple[str, dict[str, Any], str]:
    row = control_admin.execute(
        "SELECT revision_hash, columns, ddl FROM agent_schema_snapshot WHERE source_key = 'pg'"
    ).fetchone()
    assert row is not None, "снимок схемы отсутствует после ingest"
    return row[0], row[1], row[2]


def test_ingest_snapshot_and_columns_catalog_match_source(
    settings, control_admin, schema_snapshot_seeded
) -> None:
    report = ingest_schema_snapshot(settings)
    assert report.source_key == "pg"
    assert report.schema_name == "public"
    assert len(report.revision_hash) == 64
    assert report.tables_count == len(_BUSINESS_TABLES)
    assert report.columns_count > 0

    revision_hash, columns_doc, ddl = _snapshot_row(control_admin)
    assert revision_hash == report.revision_hash
    tables = {entry["table"] for entry in columns_doc["tables"]}
    assert tables == _BUSINESS_TABLES
    assert "REFERENCES" not in ddl and "FOREIGN KEY" not in ddl
    assert len([line for line in ddl.splitlines() if line.startswith("CREATE TABLE ")]) == 7
    orders_entry = next(entry for entry in columns_doc["tables"] if entry["table"] == "orders")
    assert orders_entry["description"] == "Заказы клиентов (шапка заказа)"
    assert "-- Заказы клиентов (шапка заказа)\nCREATE TABLE orders (" in ddl
    assert "вне кампаний" in ddl and "PII-колонка" in ddl

    # Живой fingerprint и снимок совпадают (fresh).
    assert PgCatalogRevision(settings.agent_ro_dsn.get_secret_value()).revision() == revision_hash

    # columns_catalog под agent_planner = information_schema.columns под agent_ro.
    with psycopg.connect(settings.agent_ro_dsn.get_secret_value()) as ro_conn:
        rows = ro_conn.execute(
            "SELECT table_name, column_name FROM information_schema.columns "
            "WHERE table_schema = 'public' ORDER BY table_name, ordinal_position"
        ).fetchall()
    expected: dict[str, set[str]] = {}
    for table_name, column_name in rows:
        expected.setdefault(table_name.lower(), set()).add(column_name.lower())
    store: PermissionStore = PgPermissionStore(settings.agent_planner_dsn)
    world = store.data_catalog()
    catalog = store.columns_catalog(frozenset(world))
    assert set(catalog) == set(expected)
    for table in (t.lower() for t in world):
        assert catalog[table] == frozenset(expected[table])

    # Повторный ingest идемпотентен: changed=False и taken_at не изменился.
    taken_before = control_admin.execute(
        "SELECT taken_at FROM agent_schema_snapshot WHERE source_key = 'pg'"
    ).fetchone()[0]
    second = ingest_schema_snapshot(settings)
    taken_after = control_admin.execute(
        "SELECT taken_at FROM agent_schema_snapshot WHERE source_key = 'pg'"
    ).fetchone()[0]
    assert second.changed is False
    assert second.revision_hash == report.revision_hash
    assert taken_after == taken_before


def test_snapshot_grants_planner_select_only(
    settings, control_admin, schema_snapshot_seeded
) -> None:
    row = control_admin.execute(
        "SELECT "
        "has_table_privilege('agent_planner', 'agent_schema_snapshot', 'SELECT'), "
        "has_table_privilege('agent_planner', 'agent_schema_snapshot', 'INSERT'), "
        "has_table_privilege('agent_planner', 'agent_schema_snapshot', 'UPDATE'), "
        "has_table_privilege('agent_planner', 'agent_schema_snapshot', 'DELETE'), "
        "has_table_privilege('agent_trace', 'agent_schema_snapshot', 'SELECT')"
    ).fetchone()
    assert row == (True, False, False, False, False)


def test_planner_cannot_write_snapshot(settings, control_admin, schema_snapshot_seeded) -> None:
    row = control_admin.execute(
        "SELECT 1 FROM agent_schema_snapshot WHERE source_key = 'pg'"
    ).fetchone()
    assert row is not None
    with psycopg.connect(settings.agent_planner_dsn) as planner_conn:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            planner_conn.execute(
                "INSERT INTO agent_schema_snapshot "
                "(source_key, schema_name, revision_hash, columns, ddl) "
                "VALUES ('x', 'public', 'x', '{}'::jsonb, 'x')"
            )
        planner_conn.rollback()


def test_add_column_stale_then_ingest_fresh(
    settings, business_admin, schema_snapshot_seeded
) -> None:
    report_before = ingest_schema_snapshot(settings)
    wrapper, follower, tracer = _wrapper(settings)
    initial = wrapper.run({"user_id": "u_analyst", "trace_id": "trace-stale"})
    assert initial["outcome"] == "done" and follower.calls == 1

    try:
        business_admin.execute(f"ALTER TABLE products ADD COLUMN {_PROBE_COLUMN} text")
        stale = wrapper.run({"user_id": "u_analyst", "trace_id": "trace-stale-2"})
        assert stale["outcome"] == "fail"
        assert stale["error"]["class"] == SCHEMA_STALE_CLASS
        assert "make refresh-schema" in stale["error"]["message"]
        assert follower.calls == 1
        assert tracer.events[-1].payload["action"] == "stale"

        refreshed = ingest_schema_snapshot(settings)
        assert refreshed.changed is True
        assert refreshed.revision_hash != report_before.revision_hash
        fresh = wrapper.run({"user_id": "u_analyst", "trace_id": "trace-stale-3"})
        assert fresh["outcome"] == "done" and follower.calls == 2
        assert tracer.events[-1].payload["action"] == "fresh"
    finally:
        business_admin.execute(f"ALTER TABLE products DROP COLUMN IF EXISTS {_PROBE_COLUMN}")
        restored = ingest_schema_snapshot(settings)
        assert restored.revision_hash == report_before.revision_hash


def test_comment_drift_changes_revision_and_is_ingested(
    settings, business_admin, control_admin, schema_snapshot_seeded
) -> None:
    report_before = ingest_schema_snapshot(settings)
    original_table_comment = business_admin.execute(
        "SELECT obj_description('public.products'::regclass, 'pg_class')"
    ).fetchone()[0]
    assert original_table_comment
    probe_comment = "S11003 comment-only drift probe"
    probe_table_comment = "S11014 table-comment drift probe"
    try:
        business_admin.execute(f"COMMENT ON COLUMN products.name IS '{probe_comment}'")
        revision = PgCatalogRevision(settings.agent_ro_dsn.get_secret_value()).revision()
        assert revision != report_before.revision_hash
        refreshed = ingest_schema_snapshot(settings)
        assert refreshed.changed is True and refreshed.revision_hash == revision
        _hash, columns_doc, ddl = _snapshot_row(control_admin)
        products = next(entry for entry in columns_doc["tables"] if entry["table"] == "products")
        name_column = next(col for col in products["columns"] if col["name"] == "name")
        assert name_column["description"] == probe_comment
        assert f"name text NOT NULL -- {probe_comment}" in ddl

        business_admin.execute(
            f"COMMENT ON TABLE products IS {sql_string_literal(probe_table_comment)}"
        )
        table_revision = PgCatalogRevision(settings.agent_ro_dsn.get_secret_value()).revision()
        assert table_revision != revision
        table_refreshed = ingest_schema_snapshot(settings)
        assert table_refreshed.changed is True and table_refreshed.revision_hash == table_revision
        _hash, columns_doc, ddl = _snapshot_row(control_admin)
        products = next(entry for entry in columns_doc["tables"] if entry["table"] == "products")
        assert products["description"] == probe_table_comment
        assert f"-- {probe_table_comment}\nCREATE TABLE products (" in ddl
    finally:
        business_admin.execute("COMMENT ON COLUMN products.name IS NULL")
        business_admin.execute(
            "COMMENT ON TABLE products IS " + sql_string_literal(original_table_comment)
        )
        restored = ingest_schema_snapshot(settings)
        assert restored.revision_hash == report_before.revision_hash


def test_revoke_select_changes_revision_and_stale(
    settings, business_admin, schema_snapshot_seeded
) -> None:
    report_before = ingest_schema_snapshot(settings)
    wrapper, follower, _tracer = _wrapper(settings)
    assert wrapper.run({"user_id": "u_analyst", "trace_id": "trace-grant"})["outcome"] == "done"
    try:
        business_admin.execute("REVOKE SELECT ON TABLE bonuses FROM agent_ro")
        revision = PgCatalogRevision(settings.agent_ro_dsn.get_secret_value())
        assert revision.revision() != report_before.revision_hash
        stale = wrapper.run({"user_id": "u_analyst", "trace_id": "trace-grant-2"})
        assert stale["outcome"] == "fail"
        assert stale["error"]["class"] == SCHEMA_STALE_CLASS
        assert follower.calls == 1
    finally:
        business_admin.execute("GRANT SELECT ON TABLE bonuses TO agent_ro")
        restored = ingest_schema_snapshot(settings)
        assert restored.revision_hash == report_before.revision_hash


def test_missing_snapshot_fails_closed(settings, control_admin, schema_snapshot_seeded) -> None:
    report_before = ingest_schema_snapshot(settings)
    control_admin.execute("DELETE FROM agent_schema_snapshot WHERE source_key = 'pg'")
    try:
        wrapper, follower, tracer = _wrapper(settings)
        result = wrapper.run({"user_id": "u_analyst", "trace_id": "trace-missing"})
        assert result["outcome"] == "fail"
        assert result["error"]["class"] == SCHEMA_SNAPSHOT_MISSING_CLASS
        assert "make refresh-schema" in result["error"]["message"]
        assert follower.calls == 0
        assert tracer.events[-1].payload["action"] == "missing"
    finally:
        restored = ingest_schema_snapshot(settings)
        assert restored.revision_hash == report_before.revision_hash


def test_columns_catalog_missing_snapshot_is_rights_error(
    settings, control_admin, schema_snapshot_seeded
) -> None:
    report_before = ingest_schema_snapshot(settings)
    control_admin.execute("DELETE FROM agent_schema_snapshot WHERE source_key = 'pg'")
    try:
        store = PgPermissionStore(settings.agent_planner_dsn)
        with pytest.raises(RightsUnavailableError, match="make refresh-schema"):
            store.columns_catalog(frozenset({"orders"}))
    finally:
        ingest_schema_snapshot(settings)
        assert (
            control_admin.execute(
                "SELECT revision_hash FROM agent_schema_snapshot WHERE source_key = 'pg'"
            ).fetchone()[0]
            == report_before.revision_hash
        )
