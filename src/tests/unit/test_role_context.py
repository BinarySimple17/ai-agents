"""Ролевая сборка контекста (D-026 доп. 6): kind-поиски, DDL-fetch, fail-open реранка."""

from text_to_sql_agent.application.ports.reranker import RerankError
from text_to_sql_agent.application.ports.vector_store import (
    DocKind,
    KnowledgeDocument,
    VectorStoreError,
)
from text_to_sql_agent.application.services.role_context import (
    FEW_SHOT_TOP_K,
    GLOSSARY_TOP_K,
    RELATIONSHIP_TOP_K,
    collect_role_context,
)
from text_to_sql_agent.domain.entities import RunContext

_CTX = RunContext(trace_id="t-role", user_id="u_logist")


def _doc(kind: DocKind, ref: str, content: str | None = None) -> KnowledgeDocument:
    return KnowledgeDocument(
        doc_kind=kind,
        content=content or f"контент {ref}",
        model_version="m",
        source_ref=ref,
    )


class _FakeLLM:
    def __init__(self) -> None:
        self.embed_calls = 0

    def embed(self, texts: list[str]) -> list[list[float]]:
        self.embed_calls += 1
        return [[0.1] * 4 for _ in texts]


class _FakeStore:
    def __init__(
        self,
        docs: list[KnowledgeDocument],
        *,
        ddl_error: Exception | None = None,
    ) -> None:
        self._docs = docs
        self._ddl_error = ddl_error
        self.search_calls: list[tuple[int, tuple[DocKind, ...]]] = []

    def search(
        self,
        query: str,
        query_embedding: list[float],
        *,
        ctx: RunContext,
        top_k: int,
        doc_kinds: list[DocKind] | None = None,
    ) -> list[KnowledgeDocument]:
        kinds = tuple(doc_kinds or ())
        self.search_calls.append((top_k, kinds))
        return [doc for doc in self._docs if not kinds or doc.doc_kind in kinds][:top_k]

    def get_by_kind(self, doc_kind: DocKind, *, ctx: RunContext) -> list[KnowledgeDocument]:
        if self._ddl_error is not None:
            raise self._ddl_error
        return [doc for doc in self._docs if doc.doc_kind is doc_kind]


class _FailingReranker:
    def rerank(self, query: str, docs: list[KnowledgeDocument], *, top_k: int | None):
        raise RuntimeError("реранкер упал")


class _TypedFailingReranker:
    def rerank(self, query: str, docs: list[KnowledgeDocument], *, top_k: int | None):
        raise RerankError("сеть реранкера недоступна")


class _IdentityReranker:
    def __init__(self) -> None:
        self.calls = 0

    def rerank(self, query: str, docs: list[KnowledgeDocument], *, top_k: int | None):
        self.calls += 1
        return docs


def _corpus() -> list[KnowledgeDocument]:
    return [
        _doc(DocKind.GLOSSARY, "glossary:выручка"),
        _doc(DocKind.RELATIONSHIP, "rel:e_orders_items"),
        _doc(DocKind.FEW_SHOT, "few_shot:выручка-по-кампаниям"),
        _doc(DocKind.DDL, "ddl:orders"),
        _doc(DocKind.DDL, "ddl:customers"),
        _doc(DocKind.NOISE, "noise:1"),
    ]


def test_role_searches_use_small_top_k_and_kind_filter() -> None:
    store = _FakeStore(_corpus())
    collect_role_context("выручка", llm=_FakeLLM(), vector_store=store, reranker=None, ctx=_CTX)
    assert store.search_calls == [
        (GLOSSARY_TOP_K, (DocKind.GLOSSARY,)),
        (RELATIONSHIP_TOP_K, (DocKind.RELATIONSHIP,)),
        (FEW_SHOT_TOP_K, (DocKind.FEW_SHOT,)),
    ]


def test_block_order_is_knowledge_then_ddl_then_examples() -> None:
    role_context = collect_role_context(
        "выручка", llm=_FakeLLM(), vector_store=_FakeStore(_corpus()), reranker=None, ctx=_CTX
    )
    assert [doc.doc_kind for doc in role_context.docs] == [
        DocKind.GLOSSARY,
        DocKind.RELATIONSHIP,
        DocKind.DDL,
        DocKind.DDL,
        DocKind.FEW_SHOT,
    ]
    assert role_context.ddl_docs and all(d.doc_kind is DocKind.DDL for d in role_context.ddl_docs)
    assert role_context.ddl_error is None


def test_reranker_failure_is_fail_open() -> None:
    role_context = collect_role_context(
        "выручка",
        llm=_FakeLLM(),
        vector_store=_FakeStore(_corpus()),
        reranker=_FailingReranker(),
        ctx=_CTX,
    )
    assert role_context.rerank_failed is True
    assert role_context.docs  # знания не потеряны


def test_rerank_error_is_fail_open() -> None:
    # Контракт порта: типизированный RerankError не теряет найденное (fail-open)
    role_context = collect_role_context(
        "выручка",
        llm=_FakeLLM(),
        vector_store=_FakeStore(_corpus()),
        reranker=_TypedFailingReranker(),
        ctx=_CTX,
    )
    assert role_context.rerank_failed is True
    assert role_context.docs


def test_reranker_called_once_without_ddl() -> None:
    reranker = _IdentityReranker()
    collect_role_context(
        "выручка",
        llm=_FakeLLM(),
        vector_store=_FakeStore(_corpus()),
        reranker=reranker,
        ctx=_CTX,
    )
    assert reranker.calls == 1


def test_ddl_failure_keeps_knowledge_and_reports_error() -> None:
    role_context = collect_role_context(
        "выручка",
        llm=_FakeLLM(),
        vector_store=_FakeStore(_corpus(), ddl_error=VectorStoreError("память недоступна")),
        reranker=None,
        ctx=_CTX,
    )
    assert role_context.ddl_docs == []
    assert role_context.ddl_error is not None
    assert "память недоступна" in role_context.ddl_error
    assert role_context.docs  # знания ролей остались
    assert all(doc.doc_kind is not DocKind.DDL for doc in role_context.docs)


def test_empty_ddl_is_not_error() -> None:
    corpus = [doc for doc in _corpus() if doc.doc_kind is not DocKind.DDL]
    role_context = collect_role_context(
        "выручка", llm=_FakeLLM(), vector_store=_FakeStore(corpus), reranker=None, ctx=_CTX
    )
    assert role_context.ddl_docs == []
    assert role_context.ddl_error is None


def test_duplicate_source_ref_kept_once() -> None:
    docs = [
        _doc(DocKind.GLOSSARY, "glossary:выручка"),
        _doc(DocKind.DDL, "glossary:выручка"),
    ]
    role_context = collect_role_context(
        "выручка", llm=_FakeLLM(), vector_store=_FakeStore(docs), reranker=None, ctx=_CTX
    )
    assert [doc.source_ref for doc in role_context.docs].count("glossary:выручка") == 1
