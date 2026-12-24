"""Composition-функции шагов refresh (S11028, ADR-015 §4 п.7).

Единая цепочка `ingest → index-knowledge → sync-graph` (ADR-014 v1.1,
`make refresh-schema`) переиспользуется CLI-приложениями и фоновым refresh-job
`agent-api`. `apps` вызывает только эти функции (границы слоёв: apps не
импортирует infrastructure/config напрямую).

Каждый шаг — отдельная функция с собственным одноразовым контейнером, где
нужен (`index_knowledge` — `knowledge_writer=True`, свой LLM/₽-аккумулятор;
`sync_graph` — только чтение реестра и запись Neo4j). Контейнер закрывается в
`finally` (драйверы/httpx-пул не текут); `tracer_sinks`/`run_finalizers`
пробрасываются из composition-runtime, чтобы события и стоимость эмбеддингов
job попадали в общую телеметрию.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from text_to_sql_agent.application.ports.admin import (
    REFRESH_STEP_INDEX,
    REFRESH_STEP_INGEST,
    REFRESH_STEP_SYNC,
)
from text_to_sql_agent.application.ports.schema_graph_store import SyncReport
from text_to_sql_agent.application.ports.tracer import Tracer
from text_to_sql_agent.application.ports.vector_store import DocKind
from text_to_sql_agent.application.services.refresh_job_service import RefreshStepSpec
from text_to_sql_agent.composition.container import build_container
from text_to_sql_agent.composition.knowledge_docs import build_documents
from text_to_sql_agent.composition.schema_ingest import IngestReport, ingest_schema_snapshot
from text_to_sql_agent.composition.trace_finalizer_runner import RunFinalizer
from text_to_sql_agent.config.settings import Settings

# Батч эмбеддинга: LM Studio принимает списки, но большой батч на одну просьбу
# рискует таймаутом шлюза (llm_request_timeout_s); 16 чанков — безопасный размер
EMBED_BATCH = 16


@dataclass(frozen=True, slots=True)
class IndexKnowledgeReport:
    """Краткая сводка index-knowledge (без DSN/секретов)."""

    written: int
    model: str
    counts: dict[str, int]


def run_ingest(settings: Settings | None = None) -> IngestReport:
    """Шаг `ingest_schema_snapshot`: срез business-схемы → снимок в control."""
    return ingest_schema_snapshot(settings)


def run_index_knowledge(
    settings: Settings | None = None,
    *,
    tracer_sinks: Sequence[Tracer] = (),
    run_finalizers: Sequence[RunFinalizer] = (),
) -> IndexKnowledgeReport:
    """Шаг `index_knowledge`: документы → эмбеддинги → replace-запись pgvector."""
    container = build_container(
        settings,
        knowledge_writer=True,
        tracer_sinks=tracer_sinks,
        run_finalizers=run_finalizers,
    )
    try:
        docs = build_documents(container)
        vectors: list[list[float]] = []
        for start in range(0, len(docs), EMBED_BATCH):
            batch = docs[start : start + EMBED_BATCH]
            vectors.extend(container.llm.embed([doc.content for doc in batch]))
        written = container.vector_store.upsert(docs, vectors)
        counts = {kind.value: sum(1 for d in docs if d.doc_kind == kind) for kind in DocKind}
        return IndexKnowledgeReport(
            written=written,
            model=container.settings.embedding_model,
            counts=counts,
        )
    finally:
        container.close()


def run_sync_graph(
    settings: Settings | None = None,
    *,
    tracer_sinks: Sequence[Tracer] = (),
    run_finalizers: Sequence[RunFinalizer] = (),
) -> SyncReport:
    """Шаг `sync_graph`: активные рёбра реестра → снапшот Neo4j под локом."""
    container = build_container(
        settings,
        tracer_sinks=tracer_sinks,
        run_finalizers=run_finalizers,
    )
    try:
        return container.graph_store.sync()
    finally:
        container.close()


def build_refresh_steps(
    settings: Settings | None = None,
    *,
    tracer_sinks: Sequence[Tracer] = (),
    run_finalizers: Sequence[RunFinalizer] = (),
) -> tuple[RefreshStepSpec, ...]:
    """Шаги refresh-job для `RefreshJobService` (порядок — канон `make refresh-schema`)."""

    def _ingest() -> str:
        report = run_ingest(settings)
        return (
            f"таблиц: {report.tables_count}, колонок: {report.columns_count}, "
            f"изменено: {report.changed}"
        )

    def _index() -> str:
        report = run_index_knowledge(
            settings, tracer_sinks=tracer_sinks, run_finalizers=run_finalizers
        )
        return f"документов: {report.written}"

    def _sync() -> str:
        report = run_sync_graph(settings, tracer_sinks=tracer_sinks, run_finalizers=run_finalizers)
        return (
            f"вершин: {report.nodes}, рёбер: {report.edges}, graph_version: {report.graph_version}"
        )

    return (
        RefreshStepSpec(name=REFRESH_STEP_INGEST, run=_ingest),
        RefreshStepSpec(name=REFRESH_STEP_INDEX, run=_index),
        RefreshStepSpec(name=REFRESH_STEP_SYNC, run=_sync),
    )


__all__ = [
    "EMBED_BATCH",
    "IndexKnowledgeReport",
    "build_refresh_steps",
    "run_index_knowledge",
    "run_ingest",
    "run_sync_graph",
]
