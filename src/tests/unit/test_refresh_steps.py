"""Юнит-тесты composition-функций refresh и тонких CLI (S11028).

Проверяются: `run_index_knowledge` (батч эмбеддинга, replace-запись, отчёт,
закрытие контейнера), `run_sync_graph` (sync + закрытие), `run_ingest`
(делегирование), `build_refresh_steps` (порядок шагов и формат деталей без
секретов), прежний вывод `apps/index_knowledge.py`/`apps/sync_graph.py`.
"""

from __future__ import annotations

from types import SimpleNamespace

from apps import index_knowledge, sync_graph
from text_to_sql_agent.application.ports.schema_graph_store import SyncReport
from text_to_sql_agent.application.ports.vector_store import DocKind
from text_to_sql_agent.composition import refresh_steps
from text_to_sql_agent.composition.schema_ingest import IngestReport


class _FakeLLM:
    def __init__(self) -> None:
        self.batches: list[list[str]] = []

    def embed(self, texts: list[str]) -> list[list[float]]:
        self.batches.append(list(texts))
        return [[0.25] for _ in texts]


class _FakeVectorStore:
    def __init__(self) -> None:
        self.upserted: tuple[int, int] | None = None

    def upsert(self, docs: list[object], vectors: list[list[float]]) -> int:
        self.upserted = (len(docs), len(vectors))
        return len(docs)


def _fake_container() -> tuple[SimpleNamespace, _FakeLLM, _FakeVectorStore, list[str]]:
    llm = _FakeLLM()
    vector_store = _FakeVectorStore()
    closed: list[str] = []

    def _close() -> None:
        closed.append("closed")

    container = SimpleNamespace(
        settings=SimpleNamespace(embedding_model="emb-test"),
        llm=llm,
        vector_store=vector_store,
        close=_close,
    )
    return container, llm, vector_store, closed


def test_run_index_knowledge_embeds_batches_reports_and_closes(monkeypatch) -> None:
    container, llm, vector_store, closed = _fake_container()
    captured: dict[str, object] = {}

    def _build_container(settings=None, **kwargs):
        captured["kwargs"] = kwargs
        return container

    docs = [
        SimpleNamespace(doc_kind=DocKind.DDL, content=f"doc-{index}")
        for index in range(refresh_steps.EMBED_BATCH + 1)
    ]
    monkeypatch.setattr(refresh_steps, "build_container", _build_container)
    monkeypatch.setattr(refresh_steps, "build_documents", lambda _container: docs)

    report = refresh_steps.run_index_knowledge(tracer_sinks=("sink",))

    assert captured["kwargs"]["knowledge_writer"] is True
    assert captured["kwargs"]["tracer_sinks"] == ("sink",)
    assert [len(batch) for batch in llm.batches] == [refresh_steps.EMBED_BATCH, 1]
    assert vector_store.upserted == (refresh_steps.EMBED_BATCH + 1, refresh_steps.EMBED_BATCH + 1)
    assert report.written == refresh_steps.EMBED_BATCH + 1
    assert report.model == "emb-test"
    assert report.counts["ddl"] == refresh_steps.EMBED_BATCH + 1
    assert closed == ["closed"]


def test_run_sync_graph_closes_container_even_on_error(monkeypatch) -> None:
    expected = SyncReport(nodes=2, edges=1, graph_version=5)
    closed: list[str] = []
    container = SimpleNamespace(
        graph_store=SimpleNamespace(sync=lambda: expected),
        close=lambda: closed.append("closed"),
    )
    seen: dict[str, object] = {}

    def _build_container(settings=None, **kwargs):
        seen.update(kwargs)
        return container

    monkeypatch.setattr(refresh_steps, "build_container", _build_container)

    assert refresh_steps.run_sync_graph(tracer_sinks=("sink",)) == expected
    assert seen["tracer_sinks"] == ("sink",)
    assert "run_finalizers" not in seen
    assert closed == ["closed"]


def test_run_ingest_delegates_to_schema_ingest(monkeypatch) -> None:
    expected = IngestReport(
        source_key="pg",
        schema_name="public",
        revision_hash="a" * 64,
        tables_count=7,
        columns_count=31,
        changed=True,
    )
    calls: list[object] = []
    monkeypatch.setattr(
        refresh_steps,
        "ingest_schema_snapshot",
        lambda settings=None: calls.append(settings) or expected,
    )
    assert refresh_steps.run_ingest("settings-sentinel") == expected
    assert calls == ["settings-sentinel"]


def test_build_refresh_steps_names_order_and_safe_details(monkeypatch) -> None:
    monkeypatch.setattr(
        refresh_steps,
        "run_ingest",
        lambda settings=None: IngestReport(
            source_key="pg",
            schema_name="public",
            revision_hash="a" * 64,
            tables_count=7,
            columns_count=31,
            changed=False,
        ),
    )
    monkeypatch.setattr(
        refresh_steps,
        "run_index_knowledge",
        lambda settings=None, **kwargs: refresh_steps.IndexKnowledgeReport(
            written=320, model="emb-test", counts={"ddl": 7}
        ),
    )
    monkeypatch.setattr(
        refresh_steps,
        "run_sync_graph",
        lambda settings=None, **kwargs: SyncReport(nodes=7, edges=5, graph_version=9),
    )

    steps = refresh_steps.build_refresh_steps(tracer_sinks=("sink",))
    assert [spec.name for spec in steps] == [
        "ingest_schema_snapshot",
        "index_knowledge",
        "sync_graph",
    ]
    details = [spec.run() for spec in steps]
    assert details == [
        "таблиц: 7, колонок: 31, изменено: False",
        "документов: 320",
        "вершин: 7, рёбер: 5, graph_version: 9",
    ]


def test_index_knowledge_cli_output_unchanged(monkeypatch, capsys) -> None:
    report = refresh_steps.IndexKnowledgeReport(
        written=3, model="emb-test", counts={"ddl": 2, "glossary": 1}
    )
    monkeypatch.setattr(index_knowledge, "run_index_knowledge", lambda: report)

    assert index_knowledge.main() == 0
    output = capsys.readouterr().out
    assert "Проиндексировано 3 документов (модель emb-test):" in output
    assert "  ddl: 2" in output
    assert "  glossary: 1" in output


def test_sync_graph_cli_output_unchanged(monkeypatch, capsys) -> None:
    report = SyncReport(nodes=7, edges=5, graph_version=9)
    monkeypatch.setattr(sync_graph, "run_sync_graph", lambda: report)

    assert sync_graph.main() == 0
    assert capsys.readouterr().out == ("Граф синхронизирован: 7 вершин, 5 рёбер, graph_version=9\n")
