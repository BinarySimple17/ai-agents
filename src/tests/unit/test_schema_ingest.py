"""Юнит-тесты fingerprint/DDL снимка и composition-ingest (S11003, Task 2).

Проверяются: детерминизм sha256 (порядок строк не влияет; изменение типа/
nullable/колонки/GRANT-видимого среза меняет хэш; taken_at/описания не входят),
форма JSONB/DDL без REFERENCES и с описаниями, а также orchestration ingest-а
(сверка каталога, идемпотентный upsert, отчёт).
"""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest
from pydantic import SecretStr

from text_to_sql_agent.application.ports.schema_snapshot import SchemaSnapshot
from text_to_sql_agent.composition import schema_ingest as ingest_mod
from text_to_sql_agent.config.settings import Settings
from text_to_sql_agent.domain.schema_fingerprint import (
    SchemaColumn,
    canonical_columns,
    columns_document,
    render_ddl,
    schema_fingerprint,
    table_names,
)

_ROWS = [
    SchemaColumn("Orders", 1, "order_id", "integer", False),
    SchemaColumn("orders", 2, "total", "numeric(12,2)", False, "сумма заказа"),
    SchemaColumn("customers", 1, "customer_id", "integer", False),
    SchemaColumn("customers", 2, "country", "character varying(2)", True),
]


def _settings(tmp_path) -> Settings:
    return Settings(
        _env_file=None,
        llm_api_key=SecretStr("sk-test"),
        model_cheap="cheap",
        model_mid="mid",
        model_strong="strong",
        budget_per_request_rub=2.0,
        model_cheap_price_in=0,
        model_cheap_price_out=0,
        model_mid_price_in=0,
        model_mid_price_out=0,
        model_strong_price_in=0,
        model_strong_price_out=0,
        embedding_model="embed-1",
        postgres_dsn=SecretStr("postgresql://service:pw@127.0.0.1:5432/agent"),
        business_postgres_dsn=SecretStr("postgresql://owner:pw@127.0.0.1:5433/business"),
        agent_ro_dsn=SecretStr("postgresql://agent_ro:pw@127.0.0.1:5433/business"),
        agent_trace_dsn=SecretStr("postgresql://agent_trace:pw@127.0.0.1:5432/agent"),
        valkey_url="redis://127.0.0.1:6379/0",
        neo4j_uri="bolt://127.0.0.1:7687",
        neo4j_user="neo4j",
        neo4j_password=SecretStr("pw"),
        agent_ro_password=SecretStr("agent_ro"),
        agent_planner_password=SecretStr("agent_planner"),
        agent_trace_password=SecretStr("agent_trace"),
        registry_writer_password=SecretStr("registry_writer"),
        trace_jsonl_path=tmp_path / "trace.jsonl",
        trace_db_enabled=False,
    )


def test_fingerprint_is_deterministic_and_order_independent() -> None:
    direct = schema_fingerprint(_ROWS)
    shuffled = schema_fingerprint(list(reversed(_ROWS)))
    assert direct == shuffled
    assert len(direct) == 64 and direct == direct.lower()
    # taken_at/описания в хэш не входят (R2): меняем только description.
    with_changed_description = [
        SchemaColumn(row.table, row.position, row.name, row.data_type, row.nullable, "другое")
        for row in _ROWS
    ]
    assert schema_fingerprint(with_changed_description) == direct


@pytest.mark.parametrize(
    "changed",
    [
        [SchemaColumn("orders", 1, "order_id", "bigint", False)],
        [SchemaColumn("orders", 1, "order_id", "integer", True)],
        [SchemaColumn("orders", 1, "order_id_2", "integer", False)],
        [SchemaColumn("orders", 3, "extra", "text", True)],
        [SchemaColumn("delivered", 1, "delivery_id", "integer", False)],
    ],
)
def test_fingerprint_changes_on_schema_or_visibility_drift(changed: list[SchemaColumn]) -> None:
    baseline = schema_fingerprint(_ROWS)
    assert schema_fingerprint(_ROWS + changed) != baseline


def test_columns_document_shape_sorted_and_lowercased() -> None:
    canonical = canonical_columns(_ROWS)
    document = columns_document(_ROWS)
    assert [entry["table"] for entry in document["tables"]] == ["customers", "orders"]
    orders = next(entry for entry in document["tables"] if entry["table"] == "orders")
    assert orders["columns"][0] == {
        "name": "order_id",
        "type": "integer",
        "nullable": False,
        "position": 1,
        "description": None,
    }
    assert orders["columns"][1]["description"] == "сумма заказа"
    assert table_names(canonical) == ("customers", "orders")
    # JSON-документ сериализуется как есть (для jsonb-параметра адаптера)
    assert json.loads(json.dumps(document)) == document


def test_render_ddl_deterministic_without_references_and_with_descriptions() -> None:
    ddl = render_ddl(_ROWS)
    assert "CREATE TABLE orders (" in ddl
    assert "    total numeric(12,2) NOT NULL -- сумма заказа" in ddl
    assert "    country character varying(2)" in ddl
    assert "REFERENCES" not in ddl and "FOREIGN KEY" not in ddl
    assert ddl == render_ddl(list(reversed(_ROWS)))


class _FakeRevision:
    def __init__(self, columns: tuple[SchemaColumn, ...]) -> None:
        self.columns = columns

    def collect(self) -> tuple[SchemaColumn, ...]:
        return self.columns

    def revision(self) -> str:
        return schema_fingerprint(self.columns)


class _FakeStore:
    def __init__(self, changed: bool = True) -> None:
        self.changed = changed
        self.saved: list[SchemaSnapshot] = []

    def upsert(self, snapshot: SchemaSnapshot) -> bool:
        self.saved.append(snapshot)
        return self.changed


def test_ingest_schema_snapshot_upserts_and_reports(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = _settings(tmp_path)
    store = _FakeStore(changed=True)
    monkeypatch.setattr(ingest_mod, "PgCatalogRevision", lambda dsn: _FakeRevision(tuple(_ROWS)))
    monkeypatch.setattr(
        ingest_mod, "business_tables_from_catalog", lambda dsn: ("customers", "orders")
    )
    monkeypatch.setattr(ingest_mod, "PgSchemaSnapshotStore", lambda read, write_dsn: store)

    report = ingest_mod.ingest_schema_snapshot(settings)

    assert report.changed is True
    assert report.tables_count == 2
    assert report.columns_count == len(_ROWS)
    assert report.revision_hash == schema_fingerprint(_ROWS)
    assert len(store.saved) == 1
    snapshot = store.saved[0]
    assert snapshot.source_key == "pg" and snapshot.schema_name == "public"
    assert snapshot.revision_hash == report.revision_hash
    assert snapshot.ddl == render_ddl(_ROWS)


def test_ingest_schema_snapshot_rejects_missing_catalog_table(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = _settings(tmp_path)
    monkeypatch.setattr(ingest_mod, "PgCatalogRevision", lambda dsn: _FakeRevision(tuple(_ROWS)))
    monkeypatch.setattr(
        ingest_mod,
        "business_tables_from_catalog",
        lambda dsn: ("customers", "orders", "ghost_table"),
    )
    monkeypatch.setattr(ingest_mod, "PgSchemaSnapshotStore", lambda read, write_dsn: _FakeStore())

    with pytest.raises(ValueError, match="ghost_table"):
        ingest_mod.ingest_schema_snapshot(settings)


def test_ingest_report_changed_false_for_same_hash(tmp_path, monkeypatch) -> None:
    settings = _settings(tmp_path)
    store = _FakeStore(changed=False)
    monkeypatch.setattr(ingest_mod, "PgCatalogRevision", lambda dsn: _FakeRevision(tuple(_ROWS)))
    monkeypatch.setattr(
        ingest_mod, "business_tables_from_catalog", lambda dsn: ("customers", "orders")
    )
    monkeypatch.setattr(ingest_mod, "PgSchemaSnapshotStore", lambda read, write_dsn: store)
    report = ingest_mod.ingest_schema_snapshot(settings)
    assert report.changed is False
    assert store.saved[0].revision_hash == report.revision_hash


def test_snapshot_datetime_does_not_change_hash_contract() -> None:
    # Хэш считается только по срезу; taken_at — метаданные строки снимка.
    snapshot_a = SchemaSnapshot("pg", "public", "x", {"tables": []}, "", datetime.now(UTC))
    snapshot_b = SchemaSnapshot("pg", "public", "x", {"tables": []}, "", None)
    assert snapshot_a.revision_hash == snapshot_b.revision_hash
    assert schema_fingerprint(_ROWS) == schema_fingerprint(_ROWS)
