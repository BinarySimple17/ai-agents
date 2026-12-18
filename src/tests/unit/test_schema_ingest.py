"""Юнит-тесты fingerprint/DDL снимка и composition-ingest (S11003, Task 2).

Проверяются: детерминизм sha256 (порядок строк не влияет; изменение типа/
nullable/колонки/описания/описания таблицы/GRANT-видимого среза меняет хэш;
taken_at не входит), форма JSONB/DDL без REFERENCES и с описаниями таблиц и
колонок, а также orchestration ingest-а (сверка каталога, идемпотентный upsert,
отчёт).
"""

from __future__ import annotations

import json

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
    # description входит в хэш (уточнение R8): comment-only дрейф обновляет снимок.
    with_changed_description = [
        SchemaColumn(
            row.table,
            row.position,
            row.name,
            row.data_type,
            row.nullable,
            "другое" if row.description is not None else row.description,
        )
        for row in _ROWS
    ]
    assert schema_fingerprint(with_changed_description) != direct


def _replace_row(table: str, position: int, replacement: SchemaColumn) -> list[SchemaColumn]:
    return [
        replacement if (row.table.lower(), row.position) == (table, position) else row
        for row in _ROWS
    ]


@pytest.mark.parametrize(
    "replacement",
    [
        SchemaColumn("orders", 1, "order_id", "bigint", False),
        SchemaColumn("orders", 1, "order_id", "integer", True),
        SchemaColumn("orders", 1, "order_id_2", "integer", False),
        SchemaColumn("orders", 1, "order_id", "integer", False, "описание"),
    ],
)
def test_fingerprint_changes_when_column_field_changes(replacement: SchemaColumn) -> None:
    # Замена строки, а не добавление: доказывает, что type/nullable/name/description
    # реально входят в payload (удаление поля из payload уронит тест).
    baseline = schema_fingerprint(_ROWS)
    replaced = _replace_row("orders", 1, replacement)
    assert schema_fingerprint(replaced) != baseline


@pytest.mark.parametrize(
    "extra",
    [
        SchemaColumn("orders", 3, "extra", "text", True),
        SchemaColumn("delivered", 1, "delivery_id", "integer", False),
    ],
)
def test_fingerprint_changes_on_new_column_or_visible_table(extra: SchemaColumn) -> None:
    assert schema_fingerprint([*_ROWS, extra]) != schema_fingerprint(_ROWS)


def test_columns_document_shape_sorted_and_lowercased() -> None:
    canonical = canonical_columns(_ROWS)
    document = columns_document(_ROWS)
    assert [entry["table"] for entry in document["tables"]] == ["customers", "orders"]
    orders = next(entry for entry in document["tables"] if entry["table"] == "orders")
    assert orders["description"] is None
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


def test_table_description_in_document_fingerprint_and_ddl() -> None:
    with_table_description = [
        SchemaColumn(
            row.table,
            row.position,
            row.name,
            row.data_type,
            row.nullable,
            row.description,
            "Заказы клиентов (шапка заказа)" if row.table.lower() == "orders" else None,
        )
        for row in _ROWS
    ]
    assert schema_fingerprint(with_table_description) != schema_fingerprint(_ROWS)
    document = columns_document(with_table_description)
    orders = next(entry for entry in document["tables"] if entry["table"] == "orders")
    assert orders["description"] == "Заказы клиентов (шапка заказа)"
    ddl = render_ddl(with_table_description)
    assert "-- Заказы клиентов (шапка заказа)\nCREATE TABLE orders (" in ddl
    # Изменение только табличного описания меняет хэш и DDL (comment-only дрейф).
    changed_table_description = [
        SchemaColumn(
            row.table,
            row.position,
            row.name,
            row.data_type,
            row.nullable,
            row.description,
            "Другое описание заказов" if row.table.lower() == "orders" else None,
        )
        for row in _ROWS
    ]
    assert schema_fingerprint(changed_table_description) != schema_fingerprint(
        with_table_description
    )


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


def test_fingerprint_normalizes_names_types_and_descriptions() -> None:
    noisy = [
        SchemaColumn(
            " Orders ", 1, " ORDER_ID ", " integer ", False, table_description="  Заказы "
        ),
        SchemaColumn(
            "orders",
            2,
            "total",
            "numeric(12,2)",
            False,
            "  сумма   заказа ",
            " Заказы ",
        ),
    ]
    clean = [
        SchemaColumn("orders", 1, "order_id", "integer", False, None, "Заказы"),
        SchemaColumn("orders", 2, "total", "numeric(12,2)", False, "сумма заказа", "Заказы"),
    ]
    assert schema_fingerprint(noisy) == schema_fingerprint(clean)
    assert columns_document(noisy) == columns_document(clean)
    assert render_ddl(noisy) == render_ddl(clean)
