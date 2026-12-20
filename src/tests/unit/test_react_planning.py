"""Юнит-тесты планирования solve (S11007, Task 3): QueryPlan, общий хелпер,
полные контекстные инструменты и сценарные q6/q8 + scripted ReAct.

Без БД/реального LLM/Docker: фейки портов, скриптованный LLM и MemorySaver.
Проверяются: доменный QueryPlan и совместимость SolveArtifact; общие правила
кандидатов/глоссария D-054/D-055 и единый ассемблер JoinPlan; inspect_schema
(метаданные каталога/деградация), search_knowledge (NOISE/doc_kinds), target
find_join_paths (EntityResolver + якоря + фильтрация путей + QueryPlan);
скриптованный ReAct, где наблюдение меняет следующее действие.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from langgraph.checkpoint.memory import MemorySaver
from pydantic import SecretStr, ValidationError

from tests.unit.fakes import FakeExecutor, FakePermissionStore, RecordingTracer
from tests.unit.react_fakes import (
    FakeGraphStore,
    FakeSnapshotStore,
    FakeVectorStore,
    RightsUnavailableError,
    ScriptedLLM,
    VectorStoreError,
    make_schema_snapshot,
    tool_response,
)
from text_to_sql_agent.application.ports.permission_store import TableMetadata
from text_to_sql_agent.application.ports.schema_graph_store import (
    EdgeSemantics,
    JoinEdge,
    JoinPath,
    SchemaGraphError,
)
from text_to_sql_agent.application.ports.tool import (
    ToolContext,
    tool_context_from_permissions,
)
from text_to_sql_agent.application.ports.vector_store import DocKind, KnowledgeDocument
from text_to_sql_agent.application.services.entity_resolver import EntityResolver
from text_to_sql_agent.application.services.plan_candidates import (
    build_join_plan_from_edges,
    candidate_tables,
    glossary_requirements,
    merge_entity_tables,
    orient_chain,
    orient_edges,
)
from text_to_sql_agent.application.services.react_tool_handlers import (
    ERROR_FINISH_GATE_FAILED,
    ERROR_GRAPH_UNAVAILABLE,
    ERROR_SQL_VALIDATION_FAILED,
    make_execute_query_handler,
    make_find_join_paths_handler,
    make_finish_handler,
    make_inspect_schema_handler,
    make_search_knowledge_handler,
    make_validate_sql_handler,
)
from text_to_sql_agent.application.services.solve_sql_validation import (
    SolveSqlValidationService,
)
from text_to_sql_agent.application.services.tool_catalog import (
    ExecuteQueryArgs,
    FindJoinPathsArgs,
    FinishArgs,
    InspectSchemaArgs,
    SearchKnowledgeArgs,
    ValidateSqlArgs,
)
from text_to_sql_agent.composition.container import build_container
from text_to_sql_agent.config.settings import Settings
from text_to_sql_agent.domain.entities import RunContext
from text_to_sql_agent.domain.join_plan import JoinPlan
from text_to_sql_agent.domain.query_plan import QueryPlan, query_plan_matches_join_plan
from text_to_sql_agent.domain.solve import SolveArtifact, SolveExecution, SolveState
from text_to_sql_agent.domain.sql_validation import ValidationOutcome

_RUN = RunContext(trace_id="trace-planning", user_id="analyst")
_ALL_PERMISSIONS = {"orders": ["*"], "order_items": ["*"], "products": ["*"], "customers": ["*"]}
_COLUMNS = {
    "orders": ("id", "customer_id", "total"),
    "order_items": ("id", "order_id", "product_id", "quantity"),
    "products": ("product_id", "name", "price"),
    "customers": ("id", "name"),
}
_JOIN_SQL = (
    "SELECT products.name FROM orders "
    "JOIN order_items ON orders.id = order_items.order_id "
    "JOIN products ON order_items.product_id = products.product_id"
)
_TWO_TABLE_SQL = (
    "SELECT products.name FROM order_items "
    "JOIN products ON order_items.product_id = products.product_id"
)


def _context(
    permissions: dict[str, list[str]] | None = None,
    *,
    question: str = "",
    plan_candidates: tuple[QueryPlan, ...] = (),
    artifact: SolveArtifact | None = None,
) -> ToolContext:
    context = tool_context_from_permissions(
        _RUN,
        {"tables": permissions if permissions is not None else _ALL_PERMISSIONS},
        artifact=artifact,
        question=question,
        plan_candidates=plan_candidates,
    )
    assert context is not None
    return context


def _semantics() -> dict[str, EdgeSemantics]:
    return {
        "e_orders_items": EdgeSemantics(
            rel_id="e_orders_items",
            join_type="inner",
            meaning="заказ раскрывается в позиции",
            left_table="orders",
            left_columns=("id",),
            right_table="order_items",
            right_columns=("order_id",),
            cardinality="1:n",
        ),
        "e_products_items": EdgeSemantics(
            rel_id="e_products_items",
            join_type="inner",
            meaning="товар продаётся в позициях заказов",
            left_table="products",
            left_columns=("product_id",),
            right_table="order_items",
            right_columns=("product_id",),
            cardinality="1:n",
        ),
        "e_customers_orders": EdgeSemantics(
            rel_id="e_customers_orders",
            join_type="inner",
            meaning="клиент разместил заказ",
            left_table="customers",
            left_columns=("id",),
            right_table="orders",
            right_columns=("customer_id",),
            cardinality="1:n",
        ),
    }


def _path(*edges: tuple[str, str, str, float], weight: float) -> JoinPath:
    return JoinPath(
        edges=[
            JoinEdge(rel_id=rel_id, from_table=from_table, to_table=to_table, weight=edge_weight)
            for rel_id, from_table, to_table, edge_weight in edges
        ],
        total_weight=weight,
    )


def _graph_paths() -> dict[tuple[str, str], list[JoinPath]]:
    orders_items = _path(("e_orders_items", "orders", "order_items", 1.0), weight=1.0)
    items_products = _path(("e_products_items", "order_items", "products", 1.0), weight=1.0)
    orders_items_products = _path(
        ("e_orders_items", "orders", "order_items", 1.0),
        ("e_products_items", "order_items", "products", 1.0),
        weight=2.0,
    )
    customers_orders = _path(("e_customers_orders", "customers", "orders", 1.0), weight=1.0)
    customers_orders_items = _path(
        ("e_customers_orders", "customers", "orders", 1.0),
        ("e_orders_items", "orders", "order_items", 1.0),
        weight=2.0,
    )
    four_tables = _path(
        ("e_customers_orders", "customers", "orders", 1.0),
        ("e_orders_items", "orders", "order_items", 1.0),
        ("e_products_items", "order_items", "products", 1.0),
        weight=3.0,
    )
    return {
        ("orders", "order_items"): [orders_items],
        ("order_items", "orders"): [orders_items],
        ("orders", "products"): [orders_items_products],
        ("products", "orders"): [orders_items_products],
        ("order_items", "products"): [items_products],
        ("products", "order_items"): [items_products],
        ("customers", "orders"): [customers_orders],
        ("orders", "customers"): [customers_orders],
        ("customers", "order_items"): [customers_orders_items],
        ("order_items", "customers"): [customers_orders_items],
        ("customers", "products"): [four_tables],
        ("products", "customers"): [four_tables],
    }


def _graph() -> FakeGraphStore:
    return FakeGraphStore(paths=_graph_paths(), sem=_semantics())


def _metadata() -> dict[str, TableMetadata]:
    return {
        "orders": TableMetadata("orders", display_name="Заказы", aliases=("заказ",)),
        "order_items": TableMetadata("order_items", display_name="Позиции", aliases=("позици",)),
        "products": TableMetadata("products", display_name="Товары", aliases=("товар",)),
        "customers": TableMetadata(
            "customers", display_name="Клиенты", aliases=("клиент", "покупател")
        ),
    }


def _glossary(
    source_ref: str, table_name: str, referenced_tables: list[str], content: str
) -> KnowledgeDocument:
    return KnowledgeDocument(
        doc_kind=DocKind.GLOSSARY,
        table_name=table_name,
        referenced_tables=referenced_tables,
        content=content,
        model_version="embed-1",
        source_ref=source_ref,
        score=0.99,
    )


def _glossary_revenue() -> KnowledgeDocument:
    return _glossary(
        "glossary:выручка",
        "orders",
        ["orders", "order_items", "products"],
        "Выручка — сумма orders.total по статусам paid/shipped",
    )


def _glossary_unmatched() -> KnowledgeDocument:
    return _glossary(
        "glossary:позиция заказа",
        "order_items",
        ["order_items", "products"],
        "Позиция заказа — строка заказа",
    )


def _noise(index: int = 0) -> KnowledgeDocument:
    return KnowledgeDocument(
        doc_kind=DocKind.NOISE,
        table_name=None,
        referenced_tables=["order_items", "products"],
        content=f"[шум: дистрактор {index}]",
        model_version="embed-1",
        source_ref=f"noise:{index:04d}",
        score=0.95,
    )


def _store(
    *,
    tables: dict[str, tuple[str, ...]] | None = None,
    metadata: dict[str, TableMetadata] | None = None,
    error: Exception | None = None,
) -> FakePermissionStore:
    return FakePermissionStore(
        tables=tables
        if tables is not None
        else {"orders": ("*",), "order_items": ("*",), "products": ("*",), "customers": ("*",)},
        columns=_COLUMNS,
        metadata=metadata if metadata is not None else _metadata(),
        error=error,
    )


# --- Task 1: QueryPlan / SolveArtifact ---------------------------------------


class TestQueryPlan:
    def test_single_table_zero_edge_is_valid_query_plan(self) -> None:
        query_plan = QueryPlan(
            join_plan=JoinPlan(tables=["orders"], edges=[], graph_version=7),
            required_tables=("orders",),
        )
        assert query_plan.single_table is True
        assert query_plan.tables == ["orders"]
        assert query_plan.graph_version == 7
        assert query_plan.assumptions == []
        assert query_plan.covers_required() is True

    def test_required_tables_are_normalized_and_empty_rejected(self) -> None:
        plan = JoinPlan(tables=["orders"], edges=[], graph_version=1)
        normalized = QueryPlan(join_plan=plan, required_tables=(" orders ", "orders", "customers"))
        assert normalized.required_tables == ("orders", "customers")
        with pytest.raises(ValidationError):
            QueryPlan(join_plan=plan, required_tables=("orders", " "))

    def test_matches_join_plan_by_table_set_and_graph_version(self) -> None:
        candidate = QueryPlan(
            join_plan=JoinPlan(tables=["orders", "order_items"], edges=[], graph_version=7)
        )
        reordered = JoinPlan(tables=["order_items", "orders"], edges=[], graph_version=7)
        other_version = JoinPlan(tables=["orders", "order_items"], edges=[], graph_version=8)
        other_tables = JoinPlan(tables=["orders"], edges=[], graph_version=7)
        assert query_plan_matches_join_plan(candidate, reordered) is True
        assert query_plan_matches_join_plan(candidate, other_version) is False
        assert query_plan_matches_join_plan(candidate, other_tables) is False

    def test_solve_artifact_keeps_legacy_join_plan_constructor_and_property(self) -> None:
        plan = JoinPlan(tables=["orders"], edges=[], graph_version=7)
        sql = "SELECT id FROM orders LIMIT 1000"
        artifact = SolveArtifact(
            validated_sql=sql,
            join_plan=plan,
            execution=SolveExecution(sql=sql, row_count=1),
        )
        assert artifact.query_plan is not None
        assert artifact.query_plan.join_plan == plan
        assert artifact.join_plan == plan
        assert artifact.query_plan.required_tables == ()

    def test_solve_artifact_validation_with_query_plan_preserves_required_tables(self) -> None:
        plan = JoinPlan(tables=["orders"], edges=[], graph_version=7)
        query_plan = QueryPlan(join_plan=plan, required_tables=("orders",))
        artifact = (
            SolveArtifact()
            .with_validation("SELECT id FROM orders LIMIT 1000", query_plan=query_plan)
            .with_execution(
                "SELECT id FROM orders LIMIT 1000",
                row_count=1,
                truncated=False,
                query_plan=query_plan,
            )
        )
        assert artifact.query_plan == query_plan
        assert artifact.query_plan.single_table is True

    def test_solve_artifact_requires_plan_for_validated_sql(self) -> None:
        with pytest.raises(ValidationError):
            SolveArtifact(validated_sql="SELECT id FROM orders LIMIT 1000")


# --- Общий хелпер кандидатов/глоссария/ассемблера ----------------------------


class TestPlanCandidatesHelper:
    def test_glossary_anchor_and_referenced_tables_not_candidates(self) -> None:
        docs = [_glossary_revenue(), _glossary_unmatched()]
        question = "Топ-5 товаров по выручке"
        refs, required = glossary_requirements(docs, question, _ALL_PERMISSIONS)
        assert refs == frozenset({"glossary:выручка"})
        assert required == frozenset({"orders"})
        candidates = candidate_tables(docs, set(_ALL_PERMISSIONS), glossary_refs=refs)
        # D-055: у глоссария кандидат только якорь; referenced_tables — ACL
        assert candidates == ["orders"]
        assert candidate_tables(docs[:1], set(_ALL_PERMISSIONS), glossary_refs=frozenset()) == []

    def test_noise_does_not_add_candidates_and_ddl_adds_referenced(self) -> None:
        ddl = KnowledgeDocument(
            doc_kind=DocKind.DDL,
            table_name="orders",
            referenced_tables=["orders", "customers"],
            content="CREATE TABLE orders ...",
            model_version="embed-1",
            source_ref="ddl:orders",
        )
        candidates = candidate_tables(
            [_noise(), ddl, _glossary_revenue()],
            set(_ALL_PERMISSIONS),
            glossary_refs=frozenset(),
        )
        assert candidates == ["orders", "customers"]

    def test_merge_entity_tables_protects_required_and_entities_at_cap(self) -> None:
        candidates = ["a", "b", "c", "d", "e", "anchor"]
        merged = merge_entity_tables(
            candidates,
            ["entities"],
            required_tables=frozenset({"anchor", "entities"}),
        )
        assert merged == ["a", "b", "c", "d", "anchor", "entities"]

    def test_orient_chain_reverses_left_edge_to_registry_direction(self) -> None:
        sem = EdgeSemantics(
            rel_id="e_left",
            join_type="left",
            meaning="заказ и покупатель",
            left_table="orders",
            left_columns=("customer_id",),
            right_table="customers",
            right_columns=("id",),
            cardinality="n:1",
        )
        reversed_path = _path(("e_left", "customers", "orders", 1.0), weight=1.0)
        oriented = orient_chain(reversed_path, {"e_left": sem})
        assert oriented is not None
        assert oriented.edges[0].from_table == "orders"
        assert oriented.edges[0].to_table == "customers"
        assert orient_edges(reversed_path.edges, {"e_left": sem}) == tuple(oriented.edges)

    def test_assembler_rejects_inner_after_left_and_keeps_temporal_assumptions(self) -> None:
        sem_left = EdgeSemantics(
            rel_id="e_left",
            join_type="left",
            meaning="заказ и покупатель",
            usage_notes="клиент может отсутствовать",
            temporal={"note": "на дату заказа"},
            left_table="orders",
            left_columns=("customer_id",),
            right_table="customers",
            right_columns=("id",),
            cardinality="n:1",
        )
        sem_inner = EdgeSemantics(
            rel_id="e_inner",
            join_type="inner",
            meaning="заказ раскрывается в позиции",
            left_table="orders",
            left_columns=("id",),
            right_table="order_items",
            right_columns=("order_id",),
            cardinality="1:n",
        )
        sem = {"e_left": sem_left, "e_inner": sem_inner}
        edges = [
            JoinEdge(rel_id="e_left", from_table="orders", to_table="customers", weight=1.0),
        ]
        plan = build_join_plan_from_edges(
            ["orders", "customers"], edges, sem_by_rel=sem, graph_version=7
        )
        assert plan.tables == ["orders", "customers"]
        assert plan.edges[0].join_type == "left"
        assert plan.edges[0].from_columns == ("customer_id",)
        assert plan.edges[0].to_columns == ("id",)
        assert "клиент может отсутствовать" in plan.assumptions
        assert any("временная связь" in note for note in plan.assumptions)
        # INNER после LEFT по nullable-стороне — не рендеримо (fail-closed)
        bad_edges = [
            *edges,
            JoinEdge(rel_id="e_inner", from_table="customers", to_table="order_items", weight=1),
        ]
        with pytest.raises(ValueError):
            build_join_plan_from_edges(
                ["orders", "customers", "order_items"],
                bad_edges,
                sem_by_rel=sem,
                graph_version=7,
            )


# --- Task 2: inspect_schema / search_knowledge -------------------------------


class TestInspectSchemaMetadata:
    def test_metadata_display_name_and_aliases_filtered_by_allowed_tables(self) -> None:
        metadata = {
            "orders": TableMetadata(
                "orders",
                display_name="Заказы",
                description="таблица заказов",
                aliases=("заказ",),
            ),
            "secret": TableMetadata("secret", display_name="Секрет", aliases=("секрет",)),
        }
        handler = make_inspect_schema_handler(
            FakeSnapshotStore(make_schema_snapshot()),
            permission_store=FakePermissionStore(
                tables={"orders": ("*",)},
                metadata=metadata,
            ),
        )
        observation = handler(
            InspectSchemaArgs(tables=["orders", "secret"]), _context({"orders": ["*"]})
        )
        assert observation.ok is True
        assert observation.payload is not None
        tables = {entry["table"]: entry for entry in observation.payload["tables"]}
        assert set(tables) == {"orders"}
        assert tables["orders"]["display_name"] == "Заказы"
        assert tables["orders"]["aliases"] == ["заказ"]
        assert tables["orders"]["description"]
        assert "Секрет" not in json.dumps(observation.payload, ensure_ascii=False)

    def test_metadata_failure_degrades_without_leak_or_rights_expansion(self) -> None:
        handler = make_inspect_schema_handler(
            FakeSnapshotStore(make_schema_snapshot()),
            permission_store=FakePermissionStore(
                tables={"orders": ("*",)},
                error=RightsUnavailableError("postgresql://u:p@host/db"),
            ),
        )
        observation = handler(InspectSchemaArgs(tables=[]), _context({"orders": ["*"]}))
        assert observation.ok is True
        assert observation.payload is not None
        assert [entry["table"] for entry in observation.payload["tables"]] == ["orders"]
        assert "display_name" not in observation.payload["tables"][0]
        assert "postgresql" not in json.dumps(observation.payload, ensure_ascii=False)


class TestSearchKnowledgeTarget:
    def test_noise_is_filtered_from_model_but_search_measurement_unchanged(self) -> None:
        vector_store = FakeVectorStore([_noise(), _glossary_revenue()])
        handler = make_search_knowledge_handler(vector_store=vector_store, llm=ScriptedLLM())
        observation = handler(SearchKnowledgeArgs(query="выручка", top_k=8), _context())
        assert observation.ok is True
        assert observation.payload is not None
        docs = observation.payload["documents"]
        assert [doc["source_ref"] for doc in docs] == ["glossary:выручка"]
        assert "noise" not in json.dumps(observation.payload, ensure_ascii=False)
        # Замер не подменяется: дефолтный поиск без doc_kinds и с top_k=8
        assert vector_store.search_calls[0]["doc_kinds"] is None
        assert vector_store.search_calls[0]["top_k"] == 8

    def test_doc_kinds_filter_is_forwarded_and_noise_rejected_by_schema(self) -> None:
        vector_store = FakeVectorStore([_glossary_revenue(), _noise()])
        handler = make_search_knowledge_handler(vector_store=vector_store, llm=ScriptedLLM())
        observation = handler(
            SearchKnowledgeArgs(query="выручка", top_k=4, doc_kinds=["glossary"]), _context()
        )
        assert observation.ok is True
        assert vector_store.search_calls[0]["doc_kinds"] == [DocKind.GLOSSARY]
        with pytest.raises(ValidationError):
            SearchKnowledgeArgs(query="выручка", doc_kinds=["noise"])
        with pytest.raises(ValidationError):
            SearchKnowledgeArgs(query="выручка", doc_kinds=[])


# --- Task 2/3: target find_join_paths (q6/q8/ACL/деградация) ------------------


class TestFindJoinPathsTarget:
    def _handler(
        self,
        *,
        graph: FakeGraphStore | None = None,
        store: FakePermissionStore | None = None,
        vector_store: FakeVectorStore | None = None,
    ):
        return make_find_join_paths_handler(
            graph or _graph(),
            permission_store=store if store is not None else _store(),
            vector_store=vector_store
            if vector_store is not None
            else FakeVectorStore([_glossary_revenue()]),
            entity_resolver=EntityResolver(),
        )

    def test_q6_entity_and_glossary_anchor_filter_short_path(self) -> None:
        observation = self._handler()(
            FindJoinPathsArgs(tables=["products", "order_items"]),
            _context(question="Топ-5 товаров по выручке"),
        )
        assert observation.ok is True
        assert observation.payload is not None
        payload = observation.payload
        assert payload["required_tables"] == ["orders", "products"]
        assert payload["entity_tables"] == ["products"]
        assert payload["glossary_anchors"] == ["orders"]
        assert payload["ambiguous"] is False
        assert payload["metadata_degraded"] is False
        assert payload["plans"]
        assert all({"orders", "products"} <= set(plan["tables"]) for plan in payload["plans"])
        assert any(
            set(plan["tables"]) == {"orders", "order_items", "products"}
            for plan in payload["plans"]
        )
        # Короткий путь order_items↔products без таблицы-якоря orders отфильтрован
        assert not any(
            set(plan["tables"]) == {"order_items", "products"} for plan in payload["plans"]
        )
        assert observation.query_plans is not None
        assert all(plan.covers_required() for plan in observation.query_plans)
        assert all(plan.single_table is False for plan in observation.query_plans)

    def test_q6_customers_question_builds_four_table_plan(self) -> None:
        observation = self._handler()(
            FindJoinPathsArgs(tables=["products", "order_items"]),
            _context(question="Какие товары покупали клиенты из РФ в 2026 году?"),
        )
        assert observation.ok is True
        assert observation.payload is not None
        payload = observation.payload
        assert payload["entity_tables"] == ["customers", "products"]
        assert payload["required_tables"] == ["customers", "products"]
        assert payload["glossary_anchors"] == []
        assert any(
            set(plan["tables"]) == {"customers", "orders", "order_items", "products"}
            for plan in payload["plans"]
        )
        assert all(
            plan["required_tables"] == ["customers", "products"] for plan in payload["plans"]
        )

    def test_q8_single_table_orders_without_fanout_join_or_unmatched_glossary(self) -> None:
        vector_store = FakeVectorStore([_glossary_revenue(), _glossary_unmatched(), _noise()])
        observation = self._handler(vector_store=vector_store)(
            FindJoinPathsArgs(tables=["orders"]),
            _context(question="Выручка и число заказов по месяцам 2026 года"),
        )
        assert observation.ok is True
        assert observation.payload is not None
        payload = observation.payload
        assert payload["required_tables"] == ["orders"]
        assert payload["entity_tables"] == ["orders"]
        assert payload["glossary_anchors"] == ["orders"]
        assert payload["single_table"] == [{"table": "orders", "join_needed": False}]
        assert payload["plans"] == [
            {
                "tables": ["orders"],
                "single_table": True,
                "graph_version": 7,
                "required_tables": ["orders"],
                "assumptions": [],
            }
        ]
        assert "order_items" not in json.dumps(payload, ensure_ascii=False)
        assert observation.query_plans is not None
        plan = observation.query_plans[0]
        assert plan.single_table is True
        assert plan.join_plan.edges == []
        assert plan.graph_version == 7

    def test_acl_filters_requested_and_resolved_tables(self) -> None:
        metadata = dict(_metadata())
        metadata["secret"] = TableMetadata("secret", aliases=("секрет",))
        store = FakePermissionStore(
            tables={"orders": ("*",)},
            columns=_COLUMNS,
            metadata=metadata,
        )
        observation = self._handler(store=store)(
            FindJoinPathsArgs(tables=["orders", "secret"]),
            _context({"orders": ["*"]}, question="Покажи секрет по заказам"),
        )
        assert observation.ok is True
        assert observation.payload is not None
        assert observation.payload["tables"] == ["orders"]
        assert "secret" not in json.dumps(observation.payload, ensure_ascii=False)

    def test_ambiguous_entity_is_not_guessed(self) -> None:
        metadata = {
            "orders": TableMetadata("orders", aliases=("заказ",)),
            "customers": TableMetadata("customers", aliases=("заказ",)),
        }
        store = FakePermissionStore(
            tables={"orders": ("*",), "customers": ("*",)},
            columns=_COLUMNS,
            metadata=metadata,
        )
        observation = self._handler(store=store, vector_store=FakeVectorStore())(
            FindJoinPathsArgs(tables=["orders"]),
            _context({"orders": ["*"], "customers": ["*"]}, question="Покажи заказ"),
        )
        assert observation.ok is True
        assert observation.payload is not None
        assert observation.payload["ambiguous"] is True
        assert observation.payload["entity_tables"] == []
        assert observation.payload["required_tables"] == []

    def test_metadata_failure_degrades_without_rights_expansion(self) -> None:
        store = _store(error=RightsUnavailableError("postgresql://u:p@host/db"))
        observation = self._handler(store=store)(
            FindJoinPathsArgs(tables=["orders", "customers"]),
            _context(question="Топ-5 товаров по выручке"),
        )
        assert observation.ok is True
        assert observation.payload is not None
        assert observation.payload["metadata_degraded"] is True
        assert observation.payload["entity_tables"] == []
        assert "postgresql" not in json.dumps(observation.payload, ensure_ascii=False)

    def test_vector_store_failure_degrades_glossary_hints(self) -> None:
        class _BrokenKindStore:
            def search(self, *args: Any, **kwargs: Any) -> list[KnowledgeDocument]:
                return []

            def get_by_kind(self, doc_kind: DocKind, *, ctx: Any) -> list[KnowledgeDocument]:
                raise VectorStoreError("neo4j://user:pw@host")

            def upsert(self, *args: Any, **kwargs: Any) -> int:
                return 0

        handler = make_find_join_paths_handler(
            _graph(),
            permission_store=_store(),
            vector_store=_BrokenKindStore(),  # type: ignore[arg-type]
            entity_resolver=EntityResolver(),
        )
        observation = handler(
            FindJoinPathsArgs(tables=["orders"]),
            _context(question="Выручка по заказам"),
        )
        assert observation.ok is True
        assert observation.payload is not None
        assert observation.payload["metadata_degraded"] is True
        assert observation.payload["glossary_anchors"] == []
        assert "neo4j" not in json.dumps(observation.payload, ensure_ascii=False)

    def test_candidates_are_capped_and_deterministically_ordered(self) -> None:
        handler = self._handler(vector_store=FakeVectorStore())
        args = FindJoinPathsArgs(tables=["orders", "customers", "order_items", "products"])
        first = handler(args, _context())
        second = handler(args, _context())
        assert first.ok is True and first.payload is not None
        assert second.ok is True and second.payload is not None
        assert len(first.payload["plans"]) == 5
        assert first.query_plans is not None and len(first.query_plans) == 5
        # Однотабличный fallback не вытесняется капом путей целиком
        assert first.payload["single_table"]
        assert any(plan["single_table"] for plan in first.payload["plans"])
        assert first.payload["plans"] == second.payload["plans"]
        assert [plan["tables"] for plan in first.payload["plans"]] == [
            plan["tables"] for plan in second.payload["plans"]
        ]

    def test_no_covering_path_returns_no_uncovered_candidates(self) -> None:
        short = _path(("e_products_items", "order_items", "products", 1.0), weight=1.0)
        graph = FakeGraphStore(
            paths={
                ("products", "order_items"): [short],
                ("order_items", "products"): [short],
            },
            sem={"e_products_items": _semantics()["e_products_items"]},
        )
        observation = self._handler(graph=graph)(
            FindJoinPathsArgs(tables=["products", "order_items"]),
            _context(question="Топ-5 товаров по выручке"),
        )
        assert observation.ok is True
        assert observation.payload is not None
        payload = observation.payload
        assert payload["required_tables"] == ["orders", "products"]
        assert payload["plans"] == []
        assert payload["paths"] == []
        assert payload["single_table"] == []
        assert observation.query_plans == ()

    def test_partial_semantics_does_not_crash_or_use_unbacked_path(self) -> None:
        class _PartialSemanticsGraph(FakeGraphStore):
            def path_semantics(self, edge_ids: list[str], *, ctx: Any) -> list[EdgeSemantics]:
                return [self._sem[rel_id] for rel_id in edge_ids if rel_id in self._sem]

        graph = _PartialSemanticsGraph(
            paths=_graph_paths(),
            sem={"e_orders_items": _semantics()["e_orders_items"]},
        )
        observation = self._handler(graph=graph)(
            FindJoinPathsArgs(tables=["orders", "order_items", "products"]),
            _context(),
        )
        assert observation.ok is True
        assert observation.query_plans is not None
        assert observation.query_plans
        assert all(
            edge.rel_id == "e_orders_items"
            for plan in observation.query_plans
            for edge in plan.join_plan.edges
        )

    def test_graph_version_change_during_planning_is_retryable_failure(self) -> None:
        class _ChangingGraph(FakeGraphStore):
            def path_semantics(self, edge_ids: list[str], *, ctx: Any) -> list[EdgeSemantics]:
                result = super().path_semantics(edge_ids, ctx=ctx)
                self._version += 1
                return result

        graph = _ChangingGraph(paths=_graph_paths(), sem=_semantics())
        observation = self._handler(graph=graph)(
            FindJoinPathsArgs(tables=["orders", "customers"]), _context()
        )
        assert observation.ok is False
        assert observation.error_class == ERROR_GRAPH_UNAVAILABLE
        assert observation.retryable is True
        assert observation.query_plans is None
        assert "изменился" in (observation.message or "")

    def test_graph_failure_is_safe_observation(self) -> None:
        handler = make_find_join_paths_handler(
            FakeGraphStore(paths_error=SchemaGraphError("neo4j://user:pw@host")),
            permission_store=_store(),
            vector_store=FakeVectorStore(),
            entity_resolver=EntityResolver(),
        )
        observation = handler(
            FindJoinPathsArgs(tables=["orders", "customers"]),
            _context(),
        )
        assert observation.ok is False
        assert observation.error_class == ERROR_GRAPH_UNAVAILABLE
        assert observation.retryable is True
        assert "neo4j" not in (observation.message or "")


# --- Task 1/3: сверка SQL-плана с кандидатами find_join_paths -----------------


class TestSqlValidationMatchesCandidates:
    def _handler(self) -> tuple[Any, FakePermissionStore, FakeGraphStore]:
        store = _store()
        graph = _graph()
        handler = make_validate_sql_handler(
            permission_store=store,
            solve_validator=SolveSqlValidationService(graph_store=graph),
        )
        return handler, store, graph

    def test_sql_plan_matches_candidate_and_carries_required_tables(self) -> None:
        handler, _store_unused, _graph_unused = self._handler()
        find_handler = make_find_join_paths_handler(
            _graph(),
            permission_store=_store(),
            vector_store=FakeVectorStore([_glossary_revenue()]),
            entity_resolver=EntityResolver(),
        )
        find_obs = find_handler(
            FindJoinPathsArgs(tables=["products", "order_items"]),
            _context(question="Топ-5 товаров по выручке"),
        )
        assert find_obs.ok is True and find_obs.query_plans is not None
        context = _context(
            question="Топ-5 товаров по выручке", plan_candidates=find_obs.query_plans
        )
        observation = handler(ValidateSqlArgs(sql=_JOIN_SQL), context)
        assert observation.ok is True
        assert observation.payload is not None
        assert set(observation.payload["query_plan"]["tables"]) == {
            "orders",
            "order_items",
            "products",
        }
        assert observation.payload["query_plan"]["required_tables"] == ["orders", "products"]
        assert observation.artifact is not None
        assert observation.artifact.query_plan is not None
        assert set(observation.artifact.query_plan.required_tables) == {"orders", "products"}

    def test_sql_plan_not_matching_candidates_is_retryable_validation_failure(self) -> None:
        handler, _store_unused, _graph_unused = self._handler()
        find_handler = make_find_join_paths_handler(
            _graph(),
            permission_store=_store(),
            vector_store=FakeVectorStore([_glossary_revenue()]),
            entity_resolver=EntityResolver(),
        )
        find_obs = find_handler(
            FindJoinPathsArgs(tables=["products", "order_items"]),
            _context(question="Топ-5 товаров по выручке"),
        )
        assert find_obs.query_plans is not None
        context = _context(plan_candidates=find_obs.query_plans)
        observation = handler(ValidateSqlArgs(sql=_TWO_TABLE_SQL), context)
        assert observation.ok is False
        assert observation.error_class == ERROR_SQL_VALIDATION_FAILED
        assert observation.retryable is True
        assert observation.payload is not None
        assert observation.payload["outcome"] == "hallucination"
        assert "find_join_paths" in " ".join(observation.payload["issues"])
        # Без кандидатов тот же SQL валиден — текущее поведение сохранено
        plain = handler(ValidateSqlArgs(sql=_TWO_TABLE_SQL), _context())
        assert plain.ok is True

    def test_uncovered_candidate_never_matches_sql_plan(self) -> None:
        handler, _store_unused, _graph_unused = self._handler()
        plan = build_join_plan_from_edges(
            ["order_items", "products"],
            _path(("e_products_items", "order_items", "products", 1.0), weight=1.0).edges,
            sem_by_rel=_semantics(),
            graph_version=7,
        )
        candidate = QueryPlan(join_plan=plan, required_tables=("orders", "products"))
        assert candidate.covers_required() is False
        observation = handler(
            ValidateSqlArgs(sql=_TWO_TABLE_SQL), _context(plan_candidates=(candidate,))
        )
        assert observation.ok is False
        assert observation.error_class == ERROR_SQL_VALIDATION_FAILED
        assert observation.retryable is True
        assert observation.artifact is None

    def test_version_only_mismatch_mentions_find_join_paths(self) -> None:
        handler, _store_unused, _graph_unused = self._handler()
        stale_plan = build_join_plan_from_edges(
            ["order_items", "products"],
            _path(("e_products_items", "order_items", "products", 1.0), weight=1.0).edges,
            sem_by_rel=_semantics(),
            graph_version=6,
        )
        candidate = QueryPlan(join_plan=stale_plan)
        observation = handler(
            ValidateSqlArgs(sql=_TWO_TABLE_SQL), _context(plan_candidates=(candidate,))
        )
        assert observation.ok is False
        assert observation.payload is not None
        issues = " ".join(observation.payload["issues"])
        assert "find_join_paths" in issues
        assert "версии графа" in issues

    def test_service_builds_left_plan_and_rejects_reversed_or_inner_after_left(self) -> None:
        left_sem = EdgeSemantics(
            rel_id="e_left",
            join_type="left",
            meaning="заказ и покупатель",
            usage_notes="клиент может отсутствовать",
            temporal={"note": "на дату заказа"},
            left_table="orders",
            left_columns=("customer_id",),
            right_table="customers",
            right_columns=("id",),
            cardinality="n:1",
        )
        inner_sem = EdgeSemantics(
            rel_id="e_inner",
            join_type="inner",
            meaning="позиции покупателя",
            left_table="customers",
            left_columns=("id",),
            right_table="order_items",
            right_columns=("order_id",),
            cardinality="1:n",
        )
        forward = _path(("e_left", "orders", "customers", 1.0), weight=1.0)
        reverse = _path(("e_left", "customers", "orders", 1.0), weight=1.0)
        inner = _path(("e_inner", "customers", "order_items", 1.0), weight=1.0)
        graph = FakeGraphStore(
            paths={
                ("orders", "customers"): [forward],
                ("customers", "orders"): [reverse],
                ("customers", "order_items"): [inner],
            },
            sem={"e_left": left_sem, "e_inner": inner_sem},
        )
        service = SolveSqlValidationService(graph_store=graph)
        permissions = {"orders": ("*",), "customers": ("*",), "order_items": ("*",)}
        columns = {
            "orders": ("id", "customer_id"),
            "customers": ("id",),
            "order_items": ("id", "order_id"),
        }
        kwargs = {
            "permissions": permissions,
            "data_catalog": frozenset(permissions),
            "columns_catalog": columns,
            "allowed_tables": frozenset(permissions),
            "run_ctx": _RUN,
        }
        accepted = service.check(
            "SELECT orders.id FROM orders LEFT JOIN customers ON orders.customer_id = customers.id",
            **kwargs,
        )
        assert accepted.verdict.outcome is ValidationOutcome.OK
        assert accepted.query_plan is not None
        assert accepted.query_plan.join_plan.edges[0].join_type == "left"
        assert any("временная связь" in note for note in accepted.query_plan.assumptions)

        reversed_check = service.check(
            "SELECT customers.id FROM customers "
            "LEFT JOIN orders ON customers.id = orders.customer_id",
            **kwargs,
        )
        assert reversed_check.verdict.outcome is ValidationOutcome.HALLUCINATION

        inner_after_left = service.check(
            "SELECT orders.id FROM orders "
            "LEFT JOIN customers ON orders.customer_id = customers.id "
            "JOIN order_items ON customers.id = order_items.order_id",
            **kwargs,
        )
        assert inner_after_left.verdict.outcome is ValidationOutcome.HALLUCINATION

    def test_service_missing_semantics_is_validation_failure(self) -> None:
        class _PartialSemanticsGraph(FakeGraphStore):
            def path_semantics(self, edge_ids: list[str], *, ctx: Any) -> list[EdgeSemantics]:
                return [self._sem[rel_id] for rel_id in edge_ids if rel_id in self._sem]

        graph = _PartialSemanticsGraph(
            paths={
                ("orders", "customers"): [_path(("e_left", "orders", "customers", 1.0), weight=1.0)]
            },
            sem={},
        )
        check = SolveSqlValidationService(graph_store=graph).check(
            "SELECT orders.id FROM orders JOIN customers ON orders.customer_id = customers.id",
            permissions={"orders": ("*",), "customers": ("*",)},
            data_catalog=frozenset({"orders", "customers"}),
            columns_catalog={"orders": ("id", "customer_id"), "customers": ("id",)},
            allowed_tables=frozenset({"orders", "customers"}),
            run_ctx=_RUN,
        )
        assert check.verdict.outcome is ValidationOutcome.HALLUCINATION
        assert any("семантика ребра" in issue for issue in check.verdict.issues)


class TestFinishGate:
    def _candidates(self, question: str = "Топ-5 товаров по выручке") -> tuple[QueryPlan, ...]:
        observation = make_find_join_paths_handler(
            _graph(),
            permission_store=_store(),
            vector_store=FakeVectorStore([_glossary_revenue()]),
            entity_resolver=EntityResolver(),
        )(
            FindJoinPathsArgs(tables=["products", "order_items"]),
            _context(question=question),
        )
        assert observation.ok is True and observation.query_plans is not None
        return observation.query_plans

    def test_finish_accepts_matching_candidates_and_rejects_changed_candidates(self) -> None:
        store = _store()
        validator = SolveSqlValidationService(graph_store=_graph())
        validate = make_validate_sql_handler(permission_store=store, solve_validator=validator)
        execute = make_execute_query_handler(
            permission_store=store, solve_validator=validator, executor=FakeExecutor()
        )
        finish = make_finish_handler()
        candidates = self._candidates()
        validated = validate(ValidateSqlArgs(sql=_JOIN_SQL), _context(plan_candidates=candidates))
        assert validated.ok is True and validated.artifact is not None
        executed = execute(
            ExecuteQueryArgs(sql=_JOIN_SQL),
            _context(plan_candidates=candidates, artifact=validated.artifact),
        )
        assert executed.ok is True and executed.artifact is not None
        ok = finish(
            FinishArgs(summary="Товары по выручке."),
            _context(plan_candidates=candidates, artifact=executed.artifact),
        )
        assert ok.ok is True

        other_candidates = self._candidates(question="")
        rejected = finish(
            FinishArgs(summary="Товары по выручке."),
            _context(plan_candidates=other_candidates, artifact=executed.artifact),
        )
        assert rejected.ok is False
        assert rejected.error_class == ERROR_FINISH_GATE_FAILED
        assert rejected.retryable is True

    def test_finish_rejects_artifact_plan_not_matching_sql_tables(self) -> None:
        sql = "SELECT id FROM orders LIMIT 1000"
        wrong_plan = QueryPlan(join_plan=JoinPlan(tables=["customers"], edges=[], graph_version=7))
        artifact = (
            SolveArtifact()
            .with_validation(sql, query_plan=wrong_plan)
            .with_execution(sql, row_count=1, truncated=False, query_plan=wrong_plan)
        )
        observation = make_finish_handler()(
            FinishArgs(summary="Заказы."), _context(artifact=artifact)
        )
        assert observation.ok is False
        assert observation.error_class == ERROR_FINISH_GATE_FAILED


# --- Scripted ReAct: наблюдения меняют следующее действие --------------------


def _settings(tmp_path: Path) -> Settings:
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
        postgres_dsn=SecretStr("postgresql://postgres:pw@127.0.0.1:5432/agent"),
        business_postgres_dsn=SecretStr("postgresql://postgres:pw@127.0.0.1:5433/business"),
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
        agent_dev_tokens=SecretStr("tester:dev-test-token"),
        trace_jsonl_path=tmp_path / "trace.jsonl",
        trace_db_enabled=False,
        fsm_max_llm_calls=10,
        fsm_deadline_s=90.0,
    )


class _Revision:
    def revision(self) -> str:
        return "hash-1"


class _Guard:
    def spent_rub(self) -> float:
        return 0.0

    def remaining_rub(self) -> float:
        return 1.5

    def reset(self) -> None:
        pass


class TestScriptedReActPlanning:
    def test_observations_drive_next_action_and_sql_matches_plan_candidates(
        self, tmp_path: Path
    ) -> None:
        seen_prompts: list[str] = []

        def search_step(calls):
            seen_prompts.append(calls[-1]["messages"][-1]["content"])
            return tool_response("search_knowledge", {"query": "выручка", "top_k": 8})

        def find_step(calls):
            content = calls[-1]["messages"][-1]["content"]
            seen_prompts.append(content)
            # Наблюдение search_knowledge (глоссарий «выручка») дошло до модели
            assert "glossary:выручка" in content
            assert "noise:0000" not in content
            return tool_response("find_join_paths", {"tables": ["products", "order_items"]})

        def validate_step(calls):
            content = calls[-1]["messages"][-1]["content"]
            seen_prompts.append(content)
            # Наблюдение find_join_paths (план/якоря/требования) влияет на выбор SQL
            assert "e_orders_items" in content
            assert "required_tables" in content
            return tool_response("validate_sql", {"sql": _JOIN_SQL})

        def execute_step(calls):
            content = calls[-1]["messages"][-1]["content"]
            seen_prompts.append(content)
            assert "LIMIT 1000" in content
            return tool_response("execute_query", {"sql": _JOIN_SQL})

        def finish_step(calls):
            content = calls[-1]["messages"][-1]["content"]
            seen_prompts.append(content)
            assert "row_count" in content
            return tool_response("finish", {"summary": "Товары по выручке."})

        llm = ScriptedLLM([search_step, find_step, validate_step, execute_step, finish_step])
        tracer = RecordingTracer()
        container = build_container(
            _settings(tmp_path),
            checkpointer=MemorySaver(),
            llm=llm,
            vector_store=FakeVectorStore([_noise(), _glossary_revenue()]),
            graph_store=_graph(),
            executor=FakeExecutor(),
            permission_store=_store(),
            schema_snapshot_store=FakeSnapshotStore(make_schema_snapshot()),
            catalog_revision=_Revision(),
            budget_guard=_Guard(),
            tracer_sinks=[tracer],
        )
        result = container.answer_question.run(
            "Топ-5 товаров по выручке", user_id="tester", thread_id="plan-q6"
        )

        assert result.outcome == "done"
        assert len(llm.calls) == 5
        assert len(seen_prompts) == 5
        answer = result.answer
        assert answer is not None
        assert answer["text"] == "Товары по выручке."
        assert set(answer["sql"].split()) >= {"orders", "order_items", "products"}
        solve = result.state["solve"]
        assert isinstance(solve, SolveState)
        assert solve.plan_candidates
        assert all(isinstance(plan, QueryPlan) for plan in solve.plan_candidates)
        assert any(plan.covers_required() for plan in solve.plan_candidates)
        assert solve.artifact is not None and solve.artifact.query_plan is not None
        assert set(solve.artifact.query_plan.tables) == {"orders", "order_items", "products"}
        assert "plan_joins" not in result.visited_nodes
        tool_events = [event.payload for event in tracer.events if event.event == "solve.tool"]
        assert {payload["tool"] for payload in tool_events} == {
            "search_knowledge",
            "find_join_paths",
            "validate_sql",
            "execute_query",
            "finish",
        }
        serialized = json.dumps(solve.history, ensure_ascii=False, default=str)
        assert "noise:0000" not in serialized
