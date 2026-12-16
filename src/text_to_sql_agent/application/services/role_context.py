"""Ролевая сборка retrieval-контекста (D-026 доп. 6; перенос V3 → V4).

Retrieval-контекст FSM собирается не одной семантической лотереей, а ролями:
глоссарий/связи/примеры — отдельные kind-поиски, DDL — детерминированный
kind-fetch по правам. Иначе DDL, глоссарий и примеры конкурируют в одном top-k,
ребро связи проигрывает шуму, а схема не влезает в контекст.

Порядок блока: знания вопроса (glossary/relationship) → схема (DDL) → примеры.
Дедуп по source_ref сохраняет первое вхождение: роль старше DDL-дубля.
Реранкер — один вызов на объединённых кандидатах ролей (без DDL: схема либо
полна, либо caller пишет деградацию), fail-open.
"""

from dataclasses import dataclass, field

from text_to_sql_agent.application.ports.llm_provider import LLMProvider
from text_to_sql_agent.application.ports.reranker import Reranker
from text_to_sql_agent.application.ports.vector_store import (
    DocKind,
    KnowledgeDocument,
    VectorStore,
    VectorStoreError,
)
from text_to_sql_agent.domain.entities import RunContext

# Числа ролей — замер D-026 доп. 6: вопрос редко требует больше двух терминов и трёх
# связей; DDL приходит полнотой kind-fetch, а не ростом top-k.
GLOSSARY_TOP_K = 2
RELATIONSHIP_TOP_K = 3
FEW_SHOT_TOP_K = 2
_ROLE_RETRIEVAL = (
    (DocKind.GLOSSARY, GLOSSARY_TOP_K),
    (DocKind.RELATIONSHIP, RELATIONSHIP_TOP_K),
    (DocKind.FEW_SHOT, FEW_SHOT_TOP_K),
)
_KNOWLEDGE_KINDS = frozenset({DocKind.GLOSSARY, DocKind.RELATIONSHIP})


@dataclass(frozen=True)
class RoleContext:
    """Документы в порядке блока + статус потерь DDL/реранка."""

    docs: list[KnowledgeDocument] = field(default_factory=list)
    ddl_docs: list[KnowledgeDocument] = field(default_factory=list)
    rerank_failed: bool = False
    ddl_error: str | None = None


def collect_role_context(
    question: str,
    *,
    llm: LLMProvider,
    vector_store: VectorStore,
    reranker: Reranker | None,
    ctx: RunContext,
) -> RoleContext:
    """Один эмбеддинг → три kind-поиска → реранкер → kind-fetch DDL.

    Сбой поиска роли — исключение (контекст недоступен целиком); сбой/пустота
    DDL — ``ddl_error``/пустой список (знания остаются, caller пишет деградацию).
    """
    [query_vector] = llm.embed([question])
    role_hits: list[KnowledgeDocument] = []
    for kind, top_k in _ROLE_RETRIEVAL:
        role_hits.extend(
            vector_store.search(question, query_vector, ctx=ctx, top_k=top_k, doc_kinds=[kind])
        )

    rerank_failed = False
    reranked = role_hits
    if reranker is not None:
        try:
            reranked = reranker.rerank(question, role_hits, top_k=None)
        except Exception:  # реранк best-effort: сбой не теряет найденное
            rerank_failed = True

    knowledge = [doc for doc in reranked if doc.doc_kind in _KNOWLEDGE_KINDS]
    examples = [doc for doc in reranked if doc.doc_kind is DocKind.FEW_SHOT]
    ddl_docs: list[KnowledgeDocument] = []
    ddl_error: str | None = None
    try:
        ddl_docs = vector_store.get_by_kind(DocKind.DDL, ctx=ctx)
    except (VectorStoreError, RuntimeError, ValueError) as exc:
        ddl_error = str(exc)

    return RoleContext(
        docs=_dedup_by_source_ref([*knowledge, *ddl_docs, *examples]),
        ddl_docs=ddl_docs,
        rerank_failed=rerank_failed,
        ddl_error=ddl_error,
    )


def _dedup_by_source_ref(docs: list[KnowledgeDocument]) -> list[KnowledgeDocument]:
    """Дедуп по source_ref с сохранением первого вхождения (порядок ролей)."""
    seen: set[str] = set()
    unique: list[KnowledgeDocument] = []
    for doc in docs:
        if doc.source_ref in seen:
            continue
        seen.add(doc.source_ref)
        unique.append(doc)
    return unique
