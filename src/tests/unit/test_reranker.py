"""Тесты заглушки реранкера: порт + NoopReranker (перенос V3 → V4).

Реальный реранкер — отдельное решение владельца (D-026); заглушка проверяется
как контракт: порядок поиска сохраняется, `top_k` режет хвост, порт структурно
реализован. Fail-open на типизированном RerankError — тест потребителя
(test_role_context.test_rerank_error_is_fail_open).
"""

import pytest

from text_to_sql_agent.application.ports.reranker import Reranker, RerankError
from text_to_sql_agent.application.ports.vector_store import DocKind, KnowledgeDocument
from text_to_sql_agent.infrastructure.rerank.noop import NoopReranker


def _doc(ref: str) -> KnowledgeDocument:
    return KnowledgeDocument(
        doc_kind=DocKind.GLOSSARY,
        content=f"контент {ref}",
        model_version="m",
        source_ref=ref,
    )


def test_noop_reranker_preserves_search_order_and_identity() -> None:
    docs = [_doc("a"), _doc("b"), _doc("c")]
    result = NoopReranker().rerank("вопрос", docs)
    assert [d.source_ref for d in result] == ["a", "b", "c"]
    assert result is not docs  # новый список, документы те же объекты
    assert all(a is b for a, b in zip(result, docs, strict=True))


def test_noop_reranker_cuts_top_k_tail() -> None:
    docs = [_doc("a"), _doc("b"), _doc("c")]
    result = NoopReranker().rerank("вопрос", docs, top_k=2)
    assert [d.source_ref for d in result] == ["a", "b"]


def test_noop_reranker_top_k_none_returns_all() -> None:
    docs = [_doc("a"), _doc("b")]
    assert NoopReranker().rerank("вопрос", docs, top_k=None) == docs


def test_noop_reranker_rejects_non_positive_top_k() -> None:
    # Контракт как у поиска: top_k=0/отрицательный — ошибка вызова, не тихий []
    for bad in (0, -1):
        with pytest.raises(ValueError, match="top_k"):
            NoopReranker().rerank("вопрос", [_doc("a")], top_k=bad)


def test_noop_reranker_satisfies_runtime_protocol() -> None:
    assert isinstance(NoopReranker(), Reranker)


def test_rerank_error_is_typed_exception() -> None:
    # Fail-open живёт на стороне потребителя, но сбой обязан быть различим
    assert issubclass(RerankError, Exception)
