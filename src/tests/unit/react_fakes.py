"""Общие двойники юнит-тестов S11005 (FSM solve + базовые инструменты).

Без БД, реального LLM и Docker: снимок схемы, граф, вектора, скриптованный LLM,
часы и бюджетный гвард. Все ответы — фиксированные фейки.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from text_to_sql_agent.application.ports.llm_provider import (
    LLMProviderError,
    LLMResponse,
    ToolCall,
    Usage,
)
from text_to_sql_agent.application.ports.permission_store import RightsUnavailableError
from text_to_sql_agent.application.ports.query_cost import QueryCostEstimate
from text_to_sql_agent.application.ports.schema_graph_store import (
    EdgeSemantics,
    JoinEdge,
    JoinPath,
    SchemaGraphError,
)
from text_to_sql_agent.application.ports.schema_snapshot import SchemaSnapshot
from text_to_sql_agent.application.ports.vector_store import (
    DocKind,
    KnowledgeDocument,
    VectorStoreError,
)
from text_to_sql_agent.domain.schema_fingerprint import (
    SchemaColumn,
    columns_document,
    render_ddl,
)


class FakeClock:
    def __init__(self, now: float = 1000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class FakeBudgetGuard:
    def __init__(self, remaining: float = 1.5) -> None:
        self.remaining = remaining

    def spent_rub(self) -> float:
        return 0.0

    def remaining_rub(self) -> float:
        return self.remaining

    def reset(self) -> None:
        pass


class FakeCostEstimator:
    """Двойник QueryCostEstimator: запись вызовов, фиксированная оценка/сбой."""

    def __init__(
        self,
        estimate: QueryCostEstimate | None = None,
        *,
        error: Exception | None = None,
    ) -> None:
        self.estimate_result = estimate or QueryCostEstimate(
            total_cost=12.5,
            estimated_rows=10,
            node_count=2,
            node_types=("Limit", "Seq Scan"),
            warnings_count=0,
        )
        self.error = error
        self.calls: list[dict[str, Any]] = []

    def estimate(self, sql: str, *, ctx: Any) -> QueryCostEstimate:
        self.calls.append({"sql": sql, "ctx": ctx})
        if self.error is not None:
            raise self.error
        return self.estimate_result


class FakeSnapshotStore:
    """Двойник SchemaSnapshotStore: текущий снимок или сбой."""

    def __init__(self, snapshot: SchemaSnapshot | None = None, *, error: Exception | None = None):
        self.snapshot = snapshot
        self.error = error
        self.calls = 0

    def current(self, source_key: str = "pg") -> SchemaSnapshot | None:
        self.calls += 1
        if self.error is not None:
            raise self.error
        return self.snapshot

    def upsert(self, snapshot: SchemaSnapshot) -> bool:
        self.snapshot = snapshot
        return True


class FakeVectorStore:
    """Двойник VectorStore: поиск с записью вызова + возврат заданных документов."""

    def __init__(
        self,
        documents: Sequence[KnowledgeDocument] | None = None,
        *,
        error: Exception | None = None,
    ) -> None:
        self.documents = list(documents or [])
        self.error = error
        self.search_calls: list[dict[str, Any]] = []
        self.kind_calls: list[dict[str, Any]] = []

    def search(
        self,
        query: str,
        query_embedding: list[float],
        *,
        ctx: Any,
        top_k: int,
        doc_kinds: Any = None,
    ) -> list[KnowledgeDocument]:
        self.search_calls.append(
            {
                "query": query,
                "embedding": list(query_embedding),
                "ctx": ctx,
                "top_k": top_k,
                "doc_kinds": doc_kinds,
            }
        )
        if self.error is not None:
            raise self.error
        return list(self.documents[:top_k])

    def upsert(self, documents: list[KnowledgeDocument], embeddings: list[list[float]]) -> int:
        return 0

    def get_by_kind(self, doc_kind: DocKind, *, ctx: Any) -> list[KnowledgeDocument]:
        self.kind_calls.append({"doc_kind": doc_kind, "ctx": ctx})
        return [doc for doc in self.documents if doc.doc_kind is doc_kind]


def edge_orders_customers(reverse: bool = False) -> JoinEdge:
    if reverse:
        return JoinEdge(
            rel_id="rel_orders_customers",
            from_table="customers",
            to_table="orders",
            weight=1.0,
        )
    return JoinEdge(
        rel_id="rel_orders_customers",
        from_table="orders",
        to_table="customers",
        weight=1.0,
    )


def path_orders_customers(reverse: bool = False) -> JoinPath:
    return JoinPath(edges=[edge_orders_customers(reverse=reverse)], total_weight=1.0)


def default_join_paths() -> dict[tuple[str, str], list[JoinPath]]:
    return {
        ("orders", "customers"): [path_orders_customers()],
        ("customers", "orders"): [path_orders_customers(reverse=True)],
    }


def default_semantics() -> dict[str, EdgeSemantics]:
    return {
        "rel_orders_customers": EdgeSemantics(
            rel_id="rel_orders_customers",
            join_type="inner",
            meaning="заказ принадлежит покупателю",
            left_table="orders",
            left_columns=("customer_id",),
            right_table="customers",
            right_columns=("id",),
            join_operator="=",
            cardinality="n:1",
            fanout_guard=False,
        )
    }


class FakeGraphStore:
    """Двойник SchemaGraphStore: пути по парам, семантика по rel_id, сбои."""

    def __init__(
        self,
        paths: Mapping[tuple[str, str], list[JoinPath]] | None = None,
        sem: Mapping[str, EdgeSemantics] | None = None,
        *,
        version: int = 7,
        paths_error: Exception | None = None,
        semantics_error: Exception | None = None,
    ) -> None:
        self._paths = dict(paths if paths is not None else default_join_paths())
        self._sem = dict(sem if sem is not None else default_semantics())
        self._version = version
        self._paths_error = paths_error
        self._semantics_error = semantics_error
        self.calls: list[dict[str, Any]] = []

    def graph_version(self) -> int:
        return self._version

    def find_join_paths(
        self,
        from_table: str,
        to_table: str,
        *,
        ctx: Any,
        allowed_tables: frozenset[str],
        k: int,
    ) -> list[JoinPath]:
        self.calls.append(
            {
                "from": from_table,
                "to": to_table,
                "allowed": allowed_tables,
                "k": k,
            }
        )
        if self._paths_error is not None:
            raise self._paths_error
        if from_table not in allowed_tables or to_table not in allowed_tables:
            return []
        return [
            path
            for path in self._paths.get((from_table, to_table), [])
            if set(path.tables) <= allowed_tables
        ][:k]

    def path_semantics(self, edge_ids: list[str], *, ctx: Any) -> list[EdgeSemantics]:
        if self._semantics_error is not None:
            raise self._semantics_error
        result = []
        for rel_id in edge_ids:
            if rel_id not in self._sem:
                raise SchemaGraphError(f"рёбра отсутствуют в active-реестре: {rel_id}")
            result.append(self._sem[rel_id])
        return result

    def sync(self) -> Any:
        raise NotImplementedError

    def ensure_synced(self) -> Any:
        return None


class ScriptedLLM:
    """Scripted LLMProvider: ответы по очереди (объект или функция от calls)."""

    def __init__(
        self,
        responses: Sequence[LLMResponse | Callable[[list[Any]], LLMResponse]] | None = None,
        *,
        embed_vector: list[float] | None = None,
        embed_error: Exception | None = None,
    ) -> None:
        self.responses = list(responses or [])
        self.calls: list[Any] = []
        self.embed_calls: list[list[str]] = []
        self._embed_vector = embed_vector or [0.1, 0.2, 0.3]
        self._embed_error = embed_error

    def complete(self, role: str, messages: Any, *, tools: Any = None) -> LLMResponse:
        call = {"role": role, "messages": [dict(m) for m in messages], "tools": tools}
        self.calls.append(call)
        if not self.responses:
            raise LLMProviderError("script exhausted")
        item = self.responses.pop(0)
        if callable(item):
            item = item(self.calls)
        if isinstance(item, Exception):
            raise item
        return item

    def complete_stream(self, role: str, messages: Any, *, tools: Any = None) -> Any:
        raise NotImplementedError

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        self.embed_calls.append(list(texts))
        if self._embed_error is not None:
            raise self._embed_error
        return [list(self._embed_vector) for _ in texts]

    def reset_request_budget(self) -> None:
        pass


def tool_response(
    tool: str, arguments: Mapping[str, Any] | None = None, *, reason: str = "шаг"
) -> LLMResponse:
    payload: dict[str, Any] = {"reason": reason}
    payload.update(arguments or {})
    return LLMResponse(
        model="fake-model",
        tool_calls=[
            ToolCall(
                id="call-1",
                name=tool,
                arguments=json.dumps(payload, ensure_ascii=False),
            )
        ],
        usage=Usage(tokens_in=10, tokens_out=5),
    )


def text_response(text: str = "просто текст без действия") -> LLMResponse:
    return LLMResponse(model="fake-model", text=text, usage=Usage())


def make_schema_snapshot() -> SchemaSnapshot:
    columns = [
        SchemaColumn("orders", 1, "id", "integer", False, "идентификатор заказа", "Заказы"),
        SchemaColumn("orders", 2, "customer_id", "integer", False, "покупатель"),
        SchemaColumn("orders", 3, "total", "numeric(12,2)", True, "сумма"),
        SchemaColumn(
            "customers", 1, "id", "integer", False, "идентификатор покупателя", "Покупатели"
        ),
        SchemaColumn("customers", 2, "name", "text", True, "имя"),
        SchemaColumn("secret", 1, "token", "text", False, "секрет"),
    ]
    return SchemaSnapshot(
        source_key="pg",
        schema_name="public",
        revision_hash="hash-1",
        columns=columns_document(columns),
        ddl=render_ddl(columns),
    )


def order_document() -> KnowledgeDocument:
    return KnowledgeDocument(
        doc_kind=DocKind.GLOSSARY,
        table_name="orders",
        referenced_tables=["orders"],
        content="Заказ — оформленная покупка",
        model_version="embed-1",
        source_ref="glossary:order",
        score=0.9,
    )


def secret_document() -> KnowledgeDocument:
    return KnowledgeDocument(
        doc_kind=DocKind.GLOSSARY,
        table_name="secret",
        referenced_tables=["secret"],
        content="секретное знание",
        model_version="embed-1",
        source_ref="glossary:secret",
        score=0.8,
    )


def copy_docs(docs: Sequence[KnowledgeDocument]) -> list[KnowledgeDocument]:
    return [doc.model_copy(deep=True) for doc in docs]


__all__ = [
    "FakeBudgetGuard",
    "FakeClock",
    "FakeGraphStore",
    "FakeSnapshotStore",
    "FakeVectorStore",
    "RightsUnavailableError",
    "ScriptedLLM",
    "VectorStoreError",
    "copy_docs",
    "default_join_paths",
    "default_semantics",
    "make_schema_snapshot",
    "order_document",
    "path_orders_customers",
    "secret_document",
    "text_response",
    "tool_response",
]
