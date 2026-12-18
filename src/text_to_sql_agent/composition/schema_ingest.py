"""Composition-функция ingest снимка схемы (S11003, ADR-014 §4.6.1(4)).

`apps/ingest_schema.py` вызывает только эту функцию (границы слоёв: apps не
импортирует infrastructure/config напрямую). Ингест делает два соединения:
чтение business-схемы под `AGENT_RO_DSN` (read-only) и запись снимка в
control-БД под сервисным `POSTGRES_DSN`. Ничего, кроме снимка, не обновляет:
восстановление после `stale` — `make refresh-schema` (цепочка снимок → знания → граф),
отдельные шаги — `make index-knowledge`/`make sync-graph` (S11014, ADR-014 §4.6.1(6)).
"""

from __future__ import annotations

from dataclasses import dataclass

from text_to_sql_agent.application.ports.schema_snapshot import (
    BUSINESS_SOURCE_KEY,
    DEFAULT_SCHEMA_NAME,
    SchemaSnapshot,
)
from text_to_sql_agent.config.settings import Settings, load_settings
from text_to_sql_agent.domain.schema_fingerprint import (
    columns_document,
    render_ddl,
    schema_fingerprint,
    table_names,
)
from text_to_sql_agent.infrastructure.memory.errors import shorten_error_message
from text_to_sql_agent.infrastructure.memory.knowledge_sources import (
    business_tables_from_catalog,
)
from text_to_sql_agent.infrastructure.persistence.pg_catalog_revision import PgCatalogRevision
from text_to_sql_agent.infrastructure.persistence.pg_schema_snapshot_store import (
    PgSchemaSnapshotStore,
)


@dataclass(frozen=True, slots=True)
class IngestReport:
    """Краткая сводка ingest-а для CLI (без DSN/секретов)."""

    source_key: str
    schema_name: str
    revision_hash: str
    tables_count: int
    columns_count: int
    changed: bool


def ingest_schema_snapshot(settings: Settings | None = None) -> IngestReport:
    """Снять текущий срез business-схемы и атомарно upsert-нуть снимок в control."""
    settings = settings or load_settings()
    service_dsn = settings.postgres_dsn.get_secret_value()
    revision_adapter = PgCatalogRevision(settings.agent_ro_dsn.get_secret_value())
    columns = revision_adapter.collect()

    # Каталог источников (SoT бизнес-таблиц) обязан быть покрыт срезом: иначе
    # DDL-доки упадут позже на индексации, а не на ingest-е (R1 ARCH-GATE S11003).
    catalog_tables = set(business_tables_from_catalog(service_dsn))
    slice_tables = set(table_names(columns))
    missing = sorted(catalog_tables - slice_tables)
    if missing:
        raise ValueError(
            "таблицы каталога agent_data_sources отсутствуют в срезе business-схемы "
            f"под agent_ro: {missing} — проверьте GRANT SELECT и каталог"
        )

    revision_hash = schema_fingerprint(columns)
    snapshot = SchemaSnapshot(
        source_key=BUSINESS_SOURCE_KEY,
        schema_name=DEFAULT_SCHEMA_NAME,
        revision_hash=revision_hash,
        columns=columns_document(columns),
        ddl=render_ddl(columns),
    )
    store = PgSchemaSnapshotStore(settings.agent_planner_dsn, write_dsn=service_dsn)
    changed = store.upsert(snapshot)
    return IngestReport(
        source_key=snapshot.source_key,
        schema_name=snapshot.schema_name,
        revision_hash=revision_hash,
        tables_count=len(slice_tables),
        columns_count=len(columns),
        changed=changed,
    )


__all__ = ["IngestReport", "ingest_schema_snapshot", "shorten_error_message"]
