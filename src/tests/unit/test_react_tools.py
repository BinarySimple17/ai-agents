"""Юнит-тесты базовых инструментов solve (S11005, Task 3).

Без БД/LLM/Docker: снимок схемы, граф, векторное хранилище и SQLExecutor — фейки.
Проверяются права deny-by-default (таблицы/колонки), код-план JoinPlan+Skeleton,
повторная проверка в execute_query, finish-гейт и безопасные наблюдения ошибок.
"""

from __future__ import annotations

import json

import pytest
from pydantic import ValidationError

from tests.unit.fakes import FakeExecutor, FakePermissionStore
from tests.unit.react_fakes import (
    FakeCostEstimator,
    FakeGraphStore,
    FakeSnapshotStore,
    FakeVectorStore,
    RightsUnavailableError,
    ScriptedLLM,
    VectorStoreError,
    default_semantics,
    make_schema_snapshot,
    order_document,
    secret_document,
)
from text_to_sql_agent.application.ports.llm_provider import LLMProviderError
from text_to_sql_agent.application.ports.schema_graph_store import (
    EdgeSemantics,
    JoinEdge,
    JoinPath,
    SchemaGraphError,
)
from text_to_sql_agent.application.ports.schema_snapshot import SchemaSnapshot
from text_to_sql_agent.application.ports.sql_executor import (
    ROW_LIMIT,
    QueryResult,
    SQLExecutionError,
    SQLFailureClass,
)
from text_to_sql_agent.application.ports.tool import (
    ToolContext,
    tool_context_from_permissions,
    tool_context_from_resolved_permissions,
)
from text_to_sql_agent.application.services.react_tool_handlers import (
    ERROR_ACL_DENIED,
    ERROR_CATALOG_UNAVAILABLE,
    ERROR_CLARIFICATION_REJECTED,
    ERROR_EMBEDDING_UNAVAILABLE,
    ERROR_FINISH_GATE_FAILED,
    ERROR_GRAPH_UNAVAILABLE,
    ERROR_KNOWLEDGE_UNAVAILABLE,
    ERROR_SCHEMA_SNAPSHOT_MISSING,
    ERROR_SCHEMA_UNAVAILABLE,
    ERROR_SQL_VALIDATION_FAILED,
    PROBE_SAMPLE_ROWS,
    build_base_tool_handlers,
    make_ask_clarification_handler,
    make_check_cost_handler,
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
    ASK_CLARIFICATION,
    BASE_SOLVE_TOOLS,
    CHECK_COST,
    EXECUTE_QUERY,
    FIND_JOIN_PATHS,
    FINISH,
    INSPECT_SCHEMA,
    SEARCH_KNOWLEDGE,
    VALIDATE_SQL,
    CheckCostArgs,
    ClarifyArgs,
    ExecuteQueryArgs,
    FindJoinPathsArgs,
    FinishArgs,
    InspectSchemaArgs,
    SearchKnowledgeArgs,
    ValidateSqlArgs,
)
from text_to_sql_agent.domain.entities import RunContext
from text_to_sql_agent.domain.join_plan import JoinPlan
from text_to_sql_agent.domain.solve import SolveArtifact, SolveExecution

_RUN = RunContext(trace_id="trace-tools", user_id="analyst")
_DEFAULT_PERMISSIONS = {"orders": ["*"], "customers": ["*"]}


def _context(
    tables: dict[str, list[str]] | None = None,
    *,
    artifact: SolveArtifact | None = None,
) -> ToolContext:
    permissions = tables if tables is not None else _DEFAULT_PERMISSIONS
    context = tool_context_from_permissions(_RUN, {"tables": permissions}, artifact=artifact)
    assert context is not None
    return context


def _store(
    tables: dict[str, tuple[str, ...]] | None = None,
    *,
    catalog: frozenset[str] | None = None,
    columns: dict[str, tuple[str, ...]] | None = None,
    error: Exception | None = None,
) -> FakePermissionStore:
    return FakePermissionStore(
        tables=tables if tables is not None else {"orders": ("*",), "customers": ("*",)},
        catalog=catalog,
        columns=columns,
        error=error,
    )


def _validator(
    store: FakePermissionStore | None = None, graph: FakeGraphStore | None = None
) -> tuple[FakePermissionStore, FakeGraphStore, SolveSqlValidationService]:
    permission_store = store or _store()
    graph_store = graph or FakeGraphStore()
    return (
        permission_store,
        graph_store,
        SolveSqlValidationService(graph_store=graph_store),
    )


class TestInspectSchema:
    def test_filters_tables_and_columns_and_includes_ddl_for_star(self) -> None:
        handler = make_inspect_schema_handler(FakeSnapshotStore(make_schema_snapshot()))
        context = _context({"orders": ["*"], "customers": ["id"]})

        observation = handler(InspectSchemaArgs(tables=["orders", "customers", "secret"]), context)

        assert observation.ok is True
        assert observation.payload is not None
        payload = observation.payload
        assert payload["not_found"] == ["secret"]
        tables = {entry["table"]: entry for entry in payload["tables"]}
        assert set(tables) == {"orders", "customers"}
        assert [col["name"] for col in tables["orders"]["columns"]] == [
            "id",
            "customer_id",
            "total",
        ]
        assert "CREATE TABLE orders" in tables["orders"]["ddl"]
        assert [col["name"] for col in tables["customers"]["columns"]] == ["id"]
        assert "ddl" not in tables["customers"]  # частичные права: DDL не отдаём

    def test_overview_lists_only_allowed_tables(self) -> None:
        handler = make_inspect_schema_handler(FakeSnapshotStore(make_schema_snapshot()))
        context = _context({"orders": ["id"]})

        observation = handler(InspectSchemaArgs(tables=[]), context)

        assert observation.ok is True
        assert observation.payload is not None
        assert [entry["table"] for entry in observation.payload["tables"]] == ["orders"]
        assert [col["name"] for col in observation.payload["tables"][0]["columns"]] == ["id"]

    def test_missing_snapshot_is_fail_closed_not_empty_world(self) -> None:
        handler = make_inspect_schema_handler(FakeSnapshotStore(None))

        observation = handler(InspectSchemaArgs(tables=[]), _context())

        assert observation.ok is False
        assert observation.error_class == ERROR_SCHEMA_SNAPSHOT_MISSING
        assert observation.retryable is False

    def test_snapshot_store_error_is_safe(self) -> None:
        handler = make_inspect_schema_handler(
            FakeSnapshotStore(error=RightsUnavailableError("postgresql://u:p@host/db"))
        )

        observation = handler(InspectSchemaArgs(tables=[]), _context())

        assert observation.ok is False
        assert observation.error_class == ERROR_SCHEMA_UNAVAILABLE
        assert observation.retryable is False
        assert "postgresql" not in (observation.message or "")


class TestSearchKnowledge:
    def test_embeds_and_returns_only_allowed_documents_with_provenance(self) -> None:
        vector_store = FakeVectorStore([order_document(), secret_document()])
        llm = ScriptedLLM()
        handler = make_search_knowledge_handler(vector_store=vector_store, llm=llm)
        context = _context({"orders": ["*"]})

        observation = handler(SearchKnowledgeArgs(query="заказ", top_k=5), context)

        assert observation.ok is True
        assert observation.payload is not None
        docs = observation.payload["documents"]
        assert [doc["source_ref"] for doc in docs] == ["glossary:order"]
        assert docs[0]["doc_kind"] == "glossary"
        assert docs[0]["referenced_tables"] == ["orders"]
        assert docs[0]["content"]
        assert llm.embed_calls == [["заказ"]]
        call = vector_store.search_calls[0]
        assert call["query"] == "заказ"
        assert call["ctx"].user_id == "analyst"
        assert call["ctx"].scope == {"tables": ["orders"]}
        assert call["top_k"] == 5

    def test_vector_store_error_is_safe_observation(self) -> None:
        handler = make_search_knowledge_handler(
            vector_store=FakeVectorStore(error=VectorStoreError("postgresql://u:p@host/db")),
            llm=ScriptedLLM(),
        )

        observation = handler(SearchKnowledgeArgs(query="заказ"), _context())

        assert observation.ok is False
        assert observation.error_class == ERROR_KNOWLEDGE_UNAVAILABLE
        assert observation.retryable is True
        assert "postgresql" not in (observation.message or "")

    def test_embedding_error_is_safe_observation(self) -> None:
        handler = make_search_knowledge_handler(
            vector_store=FakeVectorStore([order_document()]),
            llm=ScriptedLLM(embed_error=LLMProviderError("gateway secret")),
        )

        observation = handler(SearchKnowledgeArgs(query="заказ"), _context())

        assert observation.ok is False
        assert observation.error_class == ERROR_EMBEDDING_UNAVAILABLE
        assert observation.retryable is True
        assert "secret" not in (observation.message or "")


class TestFindJoinPaths:
    def test_single_table_returns_honest_single_table_option(self) -> None:
        graph = FakeGraphStore()
        handler = make_find_join_paths_handler(graph)

        observation = handler(FindJoinPathsArgs(tables=["orders"]), _context())

        assert observation.ok is True
        assert observation.payload is not None
        assert observation.payload["tables"] == ["orders"]
        assert observation.payload["join_needed"] is False
        assert observation.payload["single_table"] == [{"table": "orders", "join_needed": False}]
        assert observation.payload["paths"] == []
        assert observation.payload["disconnected"] == []
        assert observation.payload["required_tables"] == []
        assert observation.payload["plans"] == [
            {
                "tables": ["orders"],
                "single_table": True,
                "graph_version": 7,
                "required_tables": [],
                "assumptions": [],
            }
        ]
        assert observation.query_plans is not None
        assert len(observation.query_plans) == 1
        assert observation.query_plans[0].single_table is True
        assert graph.calls == []

    def test_paths_from_graph_filtered_by_allowed_tables(self) -> None:
        graph = FakeGraphStore()
        handler = make_find_join_paths_handler(graph)
        context = _context({"orders": ["*"], "customers": ["*"]})

        observation = handler(FindJoinPathsArgs(tables=["orders", "customers", "secret"]), context)

        assert observation.ok is True
        assert observation.payload is not None
        payload = observation.payload
        assert payload["tables"] == ["orders", "customers"]
        assert payload["join_needed"] is True
        assert len(payload["paths"]) == 1
        assert payload["paths"][0]["edges"][0]["rel_id"] == "rel_orders_customers"
        # S11012: план отдаёт модели join_edges (join_type/пары ON), иначе валидатор
        # требует структуру скелета, которой модель не видит в наблюдении.
        plan = payload["plans"][0]
        assert plan["join_edges"][0]["rel_id"] == "rel_orders_customers"
        assert plan["join_edges"][0]["join_type"] in {"inner", "left"}
        assert plan["join_edges"][0]["from_table"] and plan["join_edges"][0]["to_table"]
        assert plan["join_edges"][0]["from_columns"] and plan["join_edges"][0]["to_columns"]
        assert "secret" not in json.dumps(payload, ensure_ascii=False)
        assert graph.calls[0]["allowed"] == frozenset({"orders", "customers"})
        assert graph.calls[0]["k"] >= 1

    def test_plans_render_mandatory_predicates_as_sql_literals(self) -> None:
        # S11012: обязательные предикаты отдаются готовыми SQL-предикатами
        # (qualified/оба таблицы ребра, строки/булевы/NULL), а не сырым словарём.
        sem = default_semantics()
        edge = sem["rel_orders_customers"].model_copy(
            update={
                "mandatory_predicates": {
                    "orders.status": "active",
                    "deleted": False,
                    "archived_at": None,
                }
            }
        )
        graph = FakeGraphStore(sem={**sem, "rel_orders_customers": edge})
        handler = make_find_join_paths_handler(graph)

        observation = handler(
            FindJoinPathsArgs(tables=["orders", "customers"]),
            _context({"orders": ["*"], "customers": ["*"]}),
        )

        assert observation.ok is True
        assert observation.payload is not None
        plan = observation.payload["plans"][0]
        assert plan["mandatory_predicates"] == {
            "rel_orders_customers": [
                "orders.status = 'active'",
                "orders.deleted = FALSE",
                "customers.deleted = FALSE",
                "orders.archived_at IS NULL",
                "customers.archived_at IS NULL",
            ]
        }
        # S11019/BL-113: для inner on_predicates отсутствует (ключ только непустой).
        assert "on_predicates" not in plan["join_edges"][0]

    def test_left_edge_exposes_on_predicates_without_changing_mandatory_payload(self) -> None:
        # S11019/BL-113 (R4): предикаты присоединяемой таблицы left-ребра
        # отдаются модели аддитивным on_predicates; mandatory_predicates — полный
        # рендер, как раньше.
        sem = default_semantics()
        edge = sem["rel_orders_customers"].model_copy(
            update={
                "join_type": "left",
                "mandatory_predicates": {
                    "customers.region": "RU",
                    "orders.status": "active",
                },
            }
        )
        graph = FakeGraphStore(sem={**sem, "rel_orders_customers": edge})
        handler = make_find_join_paths_handler(graph)

        observation = handler(
            FindJoinPathsArgs(tables=["orders", "customers"]),
            _context({"orders": ["*"], "customers": ["*"]}),
        )

        assert observation.ok is True
        assert observation.payload is not None
        plan = observation.payload["plans"][0]
        join_edge = plan["join_edges"][0]
        assert join_edge["join_type"] == "left"
        assert join_edge["on_predicates"] == ["customers.region = 'RU'"]
        assert plan["mandatory_predicates"] == {
            "rel_orders_customers": ["customers.region = 'RU'", "orders.status = 'active'"]
        }

    def test_disconnected_pair_still_has_single_table_options(self) -> None:
        handler = make_find_join_paths_handler(FakeGraphStore(paths={}))
        context = _context({"orders": ["*"], "customers": ["*"]})

        observation = handler(FindJoinPathsArgs(tables=["orders", "customers"]), context)

        assert observation.ok is True
        assert observation.payload is not None
        assert observation.payload["paths"] == []
        assert observation.payload["join_needed"] is False
        assert observation.payload["disconnected"] == [{"from": "orders", "to": "customers"}]
        assert [item["table"] for item in observation.payload["single_table"]] == [
            "orders",
            "customers",
        ]

    def test_graph_error_is_safe_observation(self) -> None:
        handler = make_find_join_paths_handler(
            FakeGraphStore(paths_error=SchemaGraphError("neo4j://user:pw@host"))
        )
        context = _context({"orders": ["*"], "customers": ["*"]})

        observation = handler(FindJoinPathsArgs(tables=["orders", "customers"]), context)

        assert observation.ok is False
        assert observation.error_class == ERROR_GRAPH_UNAVAILABLE
        assert observation.retryable is True
        assert "neo4j" not in (observation.message or "")


class TestValidateSql:
    def test_single_table_ok_returns_rewritten_sql_and_plan(self) -> None:
        store, _graph, validator = _validator()
        handler = make_validate_sql_handler(permission_store=store, solve_validator=validator)

        observation = handler(ValidateSqlArgs(sql="SELECT id FROM orders"), _context())

        assert observation.ok is True
        assert observation.payload is not None
        payload = observation.payload
        assert payload["outcome"] == "ok"
        assert payload["issues"] == []
        assert payload["enforced_limit"] == ROW_LIMIT
        assert "LIMIT 1000" in payload["sql"]
        assert payload["query_plan"]["tables"] == ["orders"]
        assert "join_edges" not in payload["query_plan"]
        assert "plan" not in payload  # BL-110: без дубля plan/query_plan

    def test_column_acl_denial_is_policy_denied_without_execution(self) -> None:
        store = _store(
            tables={"orders": ("id",)},
            catalog=frozenset({"orders"}),
        )
        _store_unused, _graph, validator = _validator(store)
        handler = make_validate_sql_handler(permission_store=store, solve_validator=validator)
        context = _context({"orders": ["id"]})

        observation = handler(ValidateSqlArgs(sql="SELECT total FROM orders"), context)

        assert observation.ok is False
        assert observation.policy_denied is True
        assert observation.retryable is False
        assert observation.error_class == ERROR_ACL_DENIED
        assert observation.payload is not None
        assert observation.payload["outcome"] == "denied"
        assert observation.payload["issues"]

    def test_table_outside_permissions_is_policy_denied(self) -> None:
        store = _store(
            tables={"orders": ("*",)},
            catalog=frozenset({"orders", "customers"}),
        )
        _store_unused, _graph, validator = _validator(store)
        handler = make_validate_sql_handler(permission_store=store, solve_validator=validator)
        context = _context({"orders": ["*"]})

        observation = handler(ValidateSqlArgs(sql="SELECT id FROM customers"), context)

        assert observation.ok is False
        assert observation.policy_denied is True
        assert observation.payload is not None
        assert observation.payload["outcome"] == "denied"
        assert "customers" in " ".join(observation.payload["issues"])

    def test_unknown_column_is_hallucination_with_issues(self) -> None:
        store = _store(
            tables={"orders": ("*",)},
            catalog=frozenset({"orders"}),
            columns={"orders": ("id", "total")},
        )
        _store_unused, _graph, validator = _validator(store)
        handler = make_validate_sql_handler(permission_store=store, solve_validator=validator)
        context = _context({"orders": ["*"]})

        observation = handler(ValidateSqlArgs(sql="SELECT nonexistent FROM orders"), context)

        assert observation.ok is False
        assert observation.policy_denied is False
        assert observation.retryable is True
        assert observation.error_class == ERROR_SQL_VALIDATION_FAILED
        assert observation.payload is not None
        assert observation.payload["outcome"] == "hallucination"
        assert "nonexistent" in " ".join(observation.payload["issues"])

    def test_join_without_graph_path_is_hallucination_not_accepted(self) -> None:
        store, _graph, validator = _validator(graph=FakeGraphStore(paths={}))
        handler = make_validate_sql_handler(permission_store=store, solve_validator=validator)

        observation = handler(
            ValidateSqlArgs(
                sql=(
                    "SELECT orders.id FROM orders JOIN customers "
                    "ON orders.customer_id = customers.id"
                )
            ),
            _context(),
        )

        assert observation.ok is False
        assert observation.retryable is True
        assert observation.payload is not None
        assert observation.payload["outcome"] == "hallucination"
        assert "нет активного пути" in " ".join(observation.payload["issues"])

    def test_join_matching_graph_plan_is_accepted(self) -> None:
        store, graph, validator = _validator()
        handler = make_validate_sql_handler(permission_store=store, solve_validator=validator)

        observation = handler(
            ValidateSqlArgs(
                sql=(
                    "SELECT orders.id FROM orders JOIN customers "
                    "ON orders.customer_id = customers.id"
                )
            ),
            _context(),
        )

        assert observation.ok is True
        assert observation.payload is not None
        assert observation.payload["outcome"] == "ok"
        plan = observation.payload["query_plan"]
        assert plan["tables"] == ["orders", "customers"]
        assert plan["join_edges"][0]["rel_id"] == "rel_orders_customers"
        assert graph.calls[0]["from"] == "orders"
        assert graph.calls[0]["to"] == "customers"

    def test_join_with_safe_right_filter_in_on_is_accepted(self) -> None:
        """D-077/R-ON: фильтр присоединяемой таблицы в ON проходит solve-валидацию."""
        store, graph, validator = _validator()
        handler = make_validate_sql_handler(permission_store=store, solve_validator=validator)

        observation = handler(
            ValidateSqlArgs(
                sql=(
                    "SELECT orders.id FROM orders JOIN customers "
                    "ON orders.customer_id = customers.id AND customers.name = 'X'"
                )
            ),
            _context(),
        )

        assert observation.ok is True
        assert observation.payload is not None
        assert observation.payload["outcome"] == "ok"
        assert observation.payload["query_plan"]["tables"] == ["orders", "customers"]
        assert graph.calls[0]["to"] == "customers"

    def test_catalog_unavailable_is_fail_closed(self) -> None:
        store = _store(error=RightsUnavailableError("postgresql://u:p@host"))
        _store_unused, _graph, validator = _validator(store)
        handler = make_validate_sql_handler(permission_store=store, solve_validator=validator)

        observation = handler(ValidateSqlArgs(sql="SELECT id FROM orders"), _context())

        assert observation.ok is False
        assert observation.error_class == ERROR_CATALOG_UNAVAILABLE
        assert observation.retryable is False
        assert "postgresql" not in (observation.message or "")


class TestExecuteQuery:
    def test_revalidates_and_executes_rewritten_sql_with_scope(self) -> None:
        store, _graph, validator = _validator()
        executor = FakeExecutor()
        handler = make_execute_query_handler(
            permission_store=store, solve_validator=validator, executor=executor
        )

        observation = handler(ExecuteQueryArgs(sql="SELECT id FROM orders"), _context())

        assert observation.ok is True
        assert len(executor.requests) == 1
        executed_sql = executor.requests[0].sql
        assert "LIMIT 1000" in executed_sql
        assert executor.ctxs[0].user_id == "analyst"
        assert executor.ctxs[0].scope == {"tables": ["customers", "orders"]}
        assert observation.payload is not None
        assert observation.payload["sql"] == executed_sql
        assert observation.payload["columns"] == ["id"]
        assert "rows" not in observation.payload
        assert observation.payload["compact"]["row_count"] == 1
        assert observation.payload["row_count"] == 1
        assert observation.payload["truncated"] is False
        assert observation.payload["query_plan"]["tables"] == ["orders"]
        assert "plan" not in observation.payload

    def test_does_not_trust_previous_validation_and_blocks_denied_sql(self) -> None:
        store = _store(
            tables={"orders": ("*",)},
            catalog=frozenset({"orders", "customers"}),
        )
        _store_unused, _graph, validator = _validator(store)
        executor = FakeExecutor()
        handler = make_execute_query_handler(
            permission_store=store, solve_validator=validator, executor=executor
        )
        context = _context({"orders": ["*"]})

        observation = handler(ExecuteQueryArgs(sql="SELECT id FROM customers"), context)

        assert observation.ok is False
        assert observation.policy_denied is True
        assert observation.retryable is False
        assert executor.requests == []

    def test_execution_error_is_safe_observation(self) -> None:
        store, _graph, validator = _validator()
        executor = FakeExecutor(
            error=SQLExecutionError(
                "postgresql://u:p@host/db column orders.secret", SQLFailureClass.SEMANTICS
            )
        )
        handler = make_execute_query_handler(
            permission_store=store, solve_validator=validator, executor=executor
        )

        observation = handler(ExecuteQueryArgs(sql="SELECT id FROM orders"), _context())

        assert observation.ok is False
        assert observation.error_class == "semantics"
        assert observation.retryable is True
        assert "postgresql" not in (observation.message or "")
        assert "secret" not in (observation.message or "")

    def test_permission_denied_from_db_is_policy_denied(self) -> None:
        store, _graph, validator = _validator()
        executor = FakeExecutor(
            error=SQLExecutionError("permission denied", SQLFailureClass.PERMISSION_DENIED)
        )
        handler = make_execute_query_handler(
            permission_store=store, solve_validator=validator, executor=executor
        )

        observation = handler(ExecuteQueryArgs(sql="SELECT id FROM orders"), _context())

        assert observation.ok is False
        assert observation.policy_denied is True
        assert observation.retryable is False
        assert observation.error_class == ERROR_ACL_DENIED

    def test_connection_and_read_only_errors_are_non_retryable(self) -> None:
        store, _graph, validator = _validator()
        for failure_class in (SQLFailureClass.CONNECTION, SQLFailureClass.READ_ONLY):
            executor = FakeExecutor(
                error=SQLExecutionError("postgresql://u:p@host/db detail", failure_class)
            )
            handler = make_execute_query_handler(
                permission_store=store, solve_validator=validator, executor=executor
            )

            observation = handler(ExecuteQueryArgs(sql="SELECT id FROM orders"), _context())

            assert observation.ok is False
            assert observation.error_class == failure_class.value
            assert observation.retryable is False
            assert observation.policy_denied is False
            assert "postgresql" not in (observation.message or "")
            assert "detail" not in (observation.message or "")

    def test_truncated_result_flag_is_preserved(self) -> None:
        from text_to_sql_agent.application.ports.sql_executor import QueryResult

        store, _graph, validator = _validator()
        executor = FakeExecutor(
            result=QueryResult(columns=["id"], rows=[{"id": 1}], row_count=1, truncated=True)
        )
        handler = make_execute_query_handler(
            permission_store=store, solve_validator=validator, executor=executor
        )

        observation = handler(ExecuteQueryArgs(sql="SELECT id FROM orders"), _context())

        assert observation.ok is True
        assert observation.payload is not None
        assert observation.payload["truncated"] is True


class TestCheckCost:
    def test_validates_acl_then_estimates_without_execution(self) -> None:
        store, _graph, validator = _validator()
        estimator = FakeCostEstimator()
        handler = make_check_cost_handler(
            permission_store=store, solve_validator=validator, cost_estimator=estimator
        )

        observation = handler(
            CheckCostArgs(sql="SELECT id FROM orders"), _context({"orders": ["*"]})
        )

        assert observation.ok is True
        assert observation.payload is not None
        assert observation.payload["sql"]
        assert "LIMIT 1000" in observation.payload["sql"]
        assert observation.payload["query_plan"]["tables"] == ["orders"]
        assert observation.payload["estimate"] == {
            "total_cost": 12.5,
            "estimated_rows": 10,
            "node_count": 2,
            "node_types": ["Limit", "Seq Scan"],
            "warnings_count": 0,
        }
        assert len(estimator.calls) == 1
        assert estimator.calls[0]["ctx"].scope == {"tables": ["orders"]}
        # check_cost — только валидационный артефакт, не финальный результат
        assert observation.artifact is not None
        assert observation.artifact.validated_sql is not None
        assert observation.artifact.execution is None
        assert observation.artifact.query_plan is not None

    def test_rejects_non_select_and_injection_before_estimator(self) -> None:
        store, _graph, validator = _validator()
        estimator = FakeCostEstimator()
        handler = make_check_cost_handler(
            permission_store=store, solve_validator=validator, cost_estimator=estimator
        )

        for sql in (
            "DELETE FROM orders",
            "EXPLAIN ANALYZE SELECT id FROM orders",
            "SELECT nope FROM orders",
        ):
            observation = handler(CheckCostArgs(sql=sql), _context())
            assert observation.ok is False
            assert observation.error_class == ERROR_SQL_VALIDATION_FAILED
            assert observation.retryable is True
        assert estimator.calls == []

    def test_acl_denied_is_policy_denied_without_estimator_call(self) -> None:
        store = _store(
            tables={"orders": ("*",)},
            catalog=frozenset({"orders", "customers"}),
        )
        _store_unused, _graph, validator = _validator(store)
        estimator = FakeCostEstimator()
        handler = make_check_cost_handler(
            permission_store=store, solve_validator=validator, cost_estimator=estimator
        )

        observation = handler(
            CheckCostArgs(sql="SELECT id FROM customers"), _context({"orders": ["*"]})
        )

        assert observation.ok is False
        assert observation.policy_denied is True
        assert observation.retryable is False
        assert estimator.calls == []

    def test_estimator_error_is_safe_and_typed(self) -> None:
        store, _graph, validator = _validator()
        estimator = FakeCostEstimator(
            error=SQLExecutionError(
                "postgresql://u:p@host/db relation customers", SQLFailureClass.SEMANTICS
            )
        )
        handler = make_check_cost_handler(
            permission_store=store, solve_validator=validator, cost_estimator=estimator
        )

        observation = handler(CheckCostArgs(sql="SELECT id FROM orders"), _context())

        assert observation.ok is False
        assert observation.error_class == "semantics"
        assert observation.retryable is True
        assert "postgresql" not in (observation.message or "")
        assert "customers" not in (observation.message or "")

    def test_permission_denied_and_read_only_errors_are_non_retryable(self) -> None:
        store, _graph, validator = _validator()
        denied = make_check_cost_handler(
            permission_store=store,
            solve_validator=validator,
            cost_estimator=FakeCostEstimator(
                error=SQLExecutionError("denied", SQLFailureClass.PERMISSION_DENIED)
            ),
        )
        denied_obs = denied(CheckCostArgs(sql="SELECT id FROM orders"), _context())
        assert denied_obs.ok is False
        assert denied_obs.policy_denied is True
        assert denied_obs.retryable is False
        assert denied_obs.error_class == ERROR_ACL_DENIED

        read_only = make_check_cost_handler(
            permission_store=store,
            solve_validator=validator,
            cost_estimator=FakeCostEstimator(
                error=SQLExecutionError("read only", SQLFailureClass.READ_ONLY)
            ),
        )
        ro_obs = read_only(CheckCostArgs(sql="SELECT id FROM orders"), _context())
        assert ro_obs.ok is False
        assert ro_obs.error_class == "read_only"
        assert ro_obs.retryable is False

    def test_connection_error_is_non_retryable_and_not_policy(self) -> None:
        store, _graph, validator = _validator()
        estimator = FakeCostEstimator(
            error=SQLExecutionError("postgresql://u:p@host/db detail", SQLFailureClass.CONNECTION)
        )
        handler = make_check_cost_handler(
            permission_store=store, solve_validator=validator, cost_estimator=estimator
        )

        observation = handler(CheckCostArgs(sql="SELECT id FROM orders"), _context())

        assert observation.ok is False
        assert observation.error_class == "connection"
        assert observation.retryable is False
        assert observation.policy_denied is False
        assert "postgresql" not in (observation.message or "")
        assert "detail" not in (observation.message or "")


class TestExecuteQueryProbeFinal:
    def _handler(self, result: QueryResult | None = None):
        store, _graph, validator = _validator()
        rows = [{"id": index} for index in range(10)]
        executor = FakeExecutor(
            result=result
            or QueryResult(columns=["id"], rows=rows, row_count=len(rows), truncated=False)
        )
        return (
            make_execute_query_handler(
                permission_store=store, solve_validator=validator, executor=executor
            ),
            executor,
        )

    def test_probe_returns_compact_sample_and_validation_only_artifact(self) -> None:
        from text_to_sql_agent.domain.result_compact import MAX_COMPACT_ROWS

        assert PROBE_SAMPLE_ROWS == MAX_COMPACT_ROWS
        total = PROBE_SAMPLE_ROWS + 5
        handler, executor = self._handler(
            QueryResult(
                columns=["id"],
                rows=[{"id": index} for index in range(total)],
                row_count=total,
                truncated=False,
            )
        )

        observation = handler(
            ExecuteQueryArgs(sql="SELECT id FROM orders", mode="probe"), _context()
        )

        assert observation.ok is True
        assert len(executor.requests) == 1
        payload = observation.payload
        assert payload is not None
        assert payload["mode"] == "probe"
        assert payload["row_count"] == total
        assert len(payload["rows"]) == PROBE_SAMPLE_ROWS
        assert payload["rows"] == [{"id": index} for index in range(PROBE_SAMPLE_ROWS)]
        assert payload["query_plan"]["tables"] == ["orders"]
        assert "plan" not in payload  # BL-110: план только в query_plan
        assert observation.artifact is not None
        assert observation.artifact.validated_sql is not None
        assert observation.artifact.execution is None
        # Проба не является финалом: finish отклоняет validation-only артефакт.
        finish = make_finish_handler()
        rejected = finish(FinishArgs(summary="итог"), _context(artifact=observation.artifact))
        assert rejected.ok is False
        assert rejected.error_class == ERROR_FINISH_GATE_FAILED

    def test_probe_wide_rows_marks_observation_truncated_within_limit(self) -> None:
        from text_to_sql_agent.domain.solve import MAX_OBSERVATION_PAYLOAD_CHARS

        rows = [{"id": index, "customer_id": "x" * 500} for index in range(PROBE_SAMPLE_ROWS)]
        handler, _executor = self._handler(
            QueryResult(
                columns=["id", "customer_id"],
                rows=rows,
                row_count=len(rows),
                truncated=False,
            )
        )

        observation = handler(
            ExecuteQueryArgs(sql="SELECT id, customer_id FROM orders", mode="probe"), _context()
        )

        assert observation.ok is True
        assert observation.truncated is True
        payload = observation.payload
        assert payload is not None
        assert payload["mode"] == "probe"
        assert "plan" not in payload
        serialized = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        assert len(serialized) <= MAX_OBSERVATION_PAYLOAD_CHARS

    def test_final_is_default_and_allows_finish(self) -> None:
        handler, _executor = self._handler()

        observation = handler(ExecuteQueryArgs(sql="SELECT id FROM orders"), _context())

        assert observation.ok is True
        payload = observation.payload
        assert payload is not None
        assert payload["mode"] == "final"
        assert "rows" not in payload  # S11010/R1: сырые строки не идут в state/промпт
        compact = payload["compact"]
        assert compact["row_count"] == 10
        assert compact["sample"] == []
        assert compact["truncated"] is False
        assert observation.artifact is not None
        assert observation.artifact.execution is not None
        assert observation.artifact.execution.compact is not None
        finish = make_finish_handler()
        accepted = finish(FinishArgs(summary="итог"), _context(artifact=observation.artifact))
        assert accepted.ok is True

    def test_final_hints_mixed_metric_filters_without_blocking(self) -> None:
        # S11020 review: подсказка о возможном смешении фильтров — адвайзори
        # (наблюдение успешно, сообщение в message), согласованный SQL — без неё.
        handler, _executor = self._handler()
        mixed = (
            "SELECT customer_id, SUM(CASE WHEN total > 0 THEN total ELSE 0 END) AS s, "
            "COUNT(*) AS c FROM orders GROUP BY customer_id"
        )

        observation = handler(ExecuteQueryArgs(sql=mixed), _context())

        assert observation.ok is True
        assert observation.message is not None
        assert "COUNT(*)" in observation.message

        consistent = (
            "SELECT customer_id, SUM(total) AS s, COUNT(*) AS c FROM orders "
            "WHERE total > 0 GROUP BY customer_id"
        )
        plain = handler(ExecuteQueryArgs(sql=consistent), _context())

        assert plain.ok is True
        assert plain.message is None

    def test_final_compact_uses_executor_row_count_without_validation_crash(self) -> None:
        # S11010 review Minor: row_count исполнителя — источник факта компакта
        # даже если rows-сэмпл короче (контракт QueryResult допускает расхождение).
        handler, _executor = self._handler(
            QueryResult(columns=["id"], rows=[{"id": 1}], row_count=5, truncated=False)
        )

        observation = handler(ExecuteQueryArgs(sql="SELECT id FROM orders"), _context())

        assert observation.ok is True
        assert observation.payload is not None
        assert observation.payload["row_count"] == 5
        assert observation.payload["compact"]["row_count"] == 5
        assert observation.artifact is not None
        assert observation.artifact.execution is not None
        assert observation.artifact.execution.row_count == 5
        assert observation.artifact.execution.compact is not None
        assert observation.artifact.execution.compact.row_count == 5

    def test_probe_revalidates_and_blocks_denied_sql(self) -> None:
        store = _store(
            tables={"orders": ("*",)},
            catalog=frozenset({"orders", "customers"}),
        )
        _store_unused, _graph, validator = _validator(store)
        executor = FakeExecutor()
        handler = make_execute_query_handler(
            permission_store=store, solve_validator=validator, executor=executor
        )

        observation = handler(
            ExecuteQueryArgs(sql="SELECT id FROM customers", mode="probe"),
            _context({"orders": ["*"]}),
        )

        assert observation.ok is False
        assert observation.policy_denied is True
        assert executor.requests == []

    def test_new_validation_invalidates_previous_final_execution(self) -> None:
        store, _graph, validator = _validator()
        validate = make_validate_sql_handler(permission_store=store, solve_validator=validator)
        execute = make_execute_query_handler(
            permission_store=store, solve_validator=validator, executor=FakeExecutor()
        )
        old_validation = validate(ValidateSqlArgs(sql="SELECT id FROM orders"), _context())
        old_execution = execute(
            ExecuteQueryArgs(sql="SELECT id FROM orders"),
            _context(artifact=old_validation.artifact),
        )
        assert old_execution.ok is True and old_execution.artifact is not None
        # Новая валидация другого SQL несёт только validation без execution.
        new_validation = validate(ValidateSqlArgs(sql="SELECT total FROM orders"), _context())
        assert new_validation.artifact is not None
        assert new_validation.artifact.execution is None
        finish = make_finish_handler()
        assert (
            finish(
                FinishArgs(summary="итог"),
                _context(artifact=new_validation.artifact),
            ).ok
            is False
        )
        # Проба тоже не сохраняет старый финальный результат.
        probe = execute(
            ExecuteQueryArgs(sql="SELECT id FROM orders", mode="probe"),
            _context(artifact=old_execution.artifact),
        )
        assert probe.artifact is not None and probe.artifact.execution is None


class TestFinishGate:
    def _plan(self) -> JoinPlan:
        return JoinPlan(tables=["orders"], edges=[], graph_version=7)

    def _executed(self, *, truncated: bool = False) -> SolveArtifact:
        from text_to_sql_agent.domain.result_compact import ResultCompact

        plan = self._plan()
        return (
            SolveArtifact()
            .with_validation("SELECT id FROM orders LIMIT 1000", plan)
            .with_execution(
                "SELECT id FROM orders LIMIT 1000",
                plan,
                row_count=10,
                truncated=truncated,
                compact=ResultCompact(
                    row_count=10,
                    sample=[],
                    truncated=truncated,
                ),
            )
        )

    def test_finish_requires_artifact(self) -> None:
        handler = make_finish_handler()

        observation = handler(FinishArgs(summary="итог"), _context())

        assert observation.ok is False
        assert observation.error_class == ERROR_FINISH_GATE_FAILED
        assert observation.retryable is True

    def test_finish_requires_execution_after_validation(self) -> None:
        handler = make_finish_handler()
        plan = self._plan()
        artifact = SolveArtifact().with_validation("SELECT id FROM orders LIMIT 1000", plan)

        observation = handler(FinishArgs(summary="итог"), _context(artifact=artifact))

        assert observation.ok is False
        assert observation.error_class == ERROR_FINISH_GATE_FAILED

    def test_finish_accepts_consistent_artifact(self) -> None:
        handler = make_finish_handler()

        observation = handler(
            FinishArgs(summary="найдено 10 строк", sql=""),
            _context(artifact=self._executed(truncated=True)),
        )

        assert observation.ok is True
        assert observation.payload is not None
        final = observation.payload["final"]
        assert final["summary"] == "найдено 10 строк"
        assert final["sql"] == "SELECT id FROM orders LIMIT 1000"
        assert final["row_count"] == 10
        assert final["truncated"] is True
        assert final["incomplete"] is True

    def test_finish_rejects_schema_mention_in_summary_as_retryable(self) -> None:
        # S11012: бизнес-summary не должен называть таблицы/колонки/инструменты —
        # иначе interpret молча подменит ответ безопасным fallback без значения.
        handler = make_finish_handler()

        observation = handler(
            FinishArgs(summary="В таблице orders найдено 10 строк."),
            _context(artifact=self._executed()),
        )

        assert observation.ok is False
        assert observation.error_class == ERROR_FINISH_GATE_FAILED
        assert observation.retryable is True
        assert "языке бизнеса" in (observation.message or "")
        assert observation.payload == {"issues": ["summary:schema_mention"]}

    def test_finish_rejects_internal_marker_in_summary_as_retryable(self) -> None:
        handler = make_finish_handler()

        observation = handler(
            FinishArgs(summary="Через execute_query получено 10 строк."),
            _context(artifact=self._executed()),
        )

        assert observation.ok is False
        assert observation.error_class == ERROR_FINISH_GATE_FAILED
        assert observation.retryable is True
        assert observation.payload == {"issues": ["summary:internal_marker"]}

    def test_finish_sanitizes_clean_business_summary(self) -> None:
        handler = make_finish_handler()

        observation = handler(
            FinishArgs(summary="\x1b[31mНайдено\x1b[0m   10   строк."),
            _context(artifact=self._executed()),
        )

        assert observation.ok is True
        assert observation.payload is not None
        assert observation.payload["final"]["summary"] == "Найдено 10 строк."

    def test_finish_rejects_schema_mention_with_digits_before_sanitize(self) -> None:
        # S11012 review: guard схемных имён проверяет нормализованный текст до
        # разделения склеенных токенов — events2024 не должен обходить guard.
        handler = make_finish_handler()

        observation = handler(
            FinishArgs(summary="В таблице events2024 найдено 10 строк."),
            _context({"events2024": ["*"]}, artifact=self._executed()),
        )

        assert observation.ok is False
        assert observation.error_class == ERROR_FINISH_GATE_FAILED
        assert observation.payload == {"issues": ["summary:schema_mention"]}

    def test_finish_sanitizes_clean_business_summary_preserving_codes(self) -> None:
        handler = make_finish_handler()

        observation = handler(
            FinishArgs(summary="\x1b[31mНайдено\x1b[0m   10   строк для B2B."),
            _context(artifact=self._executed()),
        )

        assert observation.ok is True
        assert observation.payload is not None
        assert observation.payload["final"]["summary"] == "Найдено 10 строк для B2B."

    def test_finish_rejects_foreign_sql_argument(self) -> None:
        handler = make_finish_handler()

        observation = handler(
            FinishArgs(summary="итог", sql="SELECT total FROM orders"),
            _context(artifact=self._executed()),
        )

        assert observation.ok is False
        assert observation.error_class == ERROR_FINISH_GATE_FAILED
        assert observation.retryable is True
        assert "оставь sql пустым" in (observation.message or "")
        assert observation.payload == {"issues": ["sql:mismatch"]}

    def _executed_sql(self, sql: str) -> SolveArtifact:
        from text_to_sql_agent.domain.result_compact import ResultCompact

        plan = self._plan()
        return (
            SolveArtifact()
            .with_validation(sql, plan)
            .with_execution(
                sql,
                plan,
                row_count=1,
                truncated=False,
                compact=ResultCompact(row_count=1, sample=[], truncated=False),
            )
        )

    def test_finish_accepts_mixed_breakdown_and_having_metrics(self) -> None:
        # S11020 review: адвайзори-признак не блокирует валидный SQL —
        # «всего + подмножество» в разбивке и CASE-агрегат в HAVING/ORDER BY
        # проходят finish-гейт.
        handler = make_finish_handler()
        breakdown = (
            "SELECT status, COUNT(*) AS c, "
            "SUM(CASE WHEN total > 0 THEN total ELSE 0 END) AS s "
            "FROM orders GROUP BY status LIMIT 1000"
        )
        assert (
            handler(FinishArgs(summary="итог"), _context(artifact=self._executed_sql(breakdown))).ok
            is True
        )
        having = (
            "SELECT customer_id, COUNT(*) AS c FROM orders GROUP BY customer_id "
            "HAVING SUM(CASE WHEN total > 0 THEN 1 ELSE 0 END) > 0 LIMIT 1000"
        )
        assert (
            handler(FinishArgs(summary="итог"), _context(artifact=self._executed_sql(having))).ok
            is True
        )

    def test_finish_rejects_stale_artifact_without_execution(self) -> None:
        handler = make_finish_handler()
        artifact = self._executed(truncated=True).without_execution()

        observation = handler(FinishArgs(summary="итог"), _context(artifact=artifact))

        assert observation.ok is False
        assert observation.error_class == ERROR_FINISH_GATE_FAILED

    def test_finish_rejects_execution_without_compact(self) -> None:
        handler = make_finish_handler()
        artifact = SolveArtifact(
            validated_sql="SELECT id FROM orders LIMIT 1000",
            join_plan=self._plan(),
            execution=SolveExecution(
                sql="SELECT id FROM orders LIMIT 1000", row_count=10, truncated=False
            ),
        )

        observation = handler(FinishArgs(summary="итог"), _context(artifact=artifact))

        assert observation.ok is False
        assert observation.error_class == ERROR_FINISH_GATE_FAILED

    def test_solve_execution_compact_rejects_sample_and_mismatch(self) -> None:
        from text_to_sql_agent.domain.result_compact import ResultCompact

        with pytest.raises(ValidationError):
            SolveExecution(
                sql="SELECT id FROM orders LIMIT 1000",
                row_count=10,
                compact=ResultCompact(row_count=10, sample=[{"id": 1}]),
            )
        with pytest.raises(ValidationError):
            SolveExecution(
                sql="SELECT id FROM orders LIMIT 1000",
                row_count=10,
                compact=ResultCompact(row_count=9, sample=[]),
            )
        with pytest.raises(ValidationError):
            SolveExecution(
                sql="SELECT id FROM orders LIMIT 1000",
                row_count=10,
                truncated=False,
                compact=ResultCompact(row_count=10, sample=[], truncated=True),
            )

    def test_artifact_rejects_stale_execution(self) -> None:
        with pytest.raises(ValidationError):
            SolveArtifact(
                validated_sql="SELECT id FROM orders LIMIT 1000",
                join_plan=self._plan(),
                execution=SolveExecution(sql="SELECT total FROM orders LIMIT 1000", row_count=1),
            )


class TestAskClarification:
    def test_success_returns_typed_request_and_payload(self) -> None:
        handler = make_ask_clarification_handler()

        observation = handler(
            ClarifyArgs(
                question="За какой период нужны заказы?",
                assumptions=["период — календарный год"],
            ),
            _context(),
        )

        assert observation.ok is True
        assert observation.clarify_request is not None
        assert observation.clarify_request.question == "За какой период нужны заказы?"
        assert observation.clarify_request.assumptions == ("период — календарный год",)
        assert observation.payload == {
            "question": "За какой период нужны заказы?",
            "assumptions": ["период — календарный год"],
        }

    def test_schema_mention_is_retryable_observation_without_request(self) -> None:
        handler = make_ask_clarification_handler()

        observation = handler(
            ClarifyArgs(question="Уточнить фильтр по orders и total?"), _context()
        )

        assert observation.ok is False
        assert observation.error_class == ERROR_CLARIFICATION_REJECTED
        assert observation.retryable is True
        assert observation.policy_denied is False
        assert observation.clarify_request is None
        assert "orders" not in (observation.message or "")

    def test_internal_marker_and_ansi_only_question_rejected(self) -> None:
        handler = make_ask_clarification_handler()

        marker = handler(ClarifyArgs(question="Вызвать solve.step для уточнения"), _context())
        ansi_only = handler(ClarifyArgs(question="\x1b[31m\x1b[0m"), _context())

        assert marker.ok is False and marker.retryable is True
        assert marker.error_class == ERROR_CLARIFICATION_REJECTED
        assert ansi_only.ok is False and ansi_only.retryable is True
        assert ansi_only.error_class == ERROR_CLARIFICATION_REJECTED

    def test_ansi_is_stripped_from_valid_question_and_assumptions(self) -> None:
        handler = make_ask_clarification_handler()

        observation = handler(
            ClarifyArgs(
                question="\x1b[31mЗа какой период?\x1b[0m",
                assumptions=["\x1b]0;title\x07год или квартал"],
            ),
            _context(),
        )

        assert observation.ok is True
        assert observation.clarify_request is not None
        assert observation.clarify_request.question == "За какой период?"
        assert observation.clarify_request.assumptions == ("год или квартал",)

    @pytest.mark.parametrize(
        "assumption",
        [
            "Уточнить фильтр по orders",
            "Вызвать solve.step для уточнения",
            "\x1b[31m\x1b[0m",
        ],
    )
    def test_invalid_assumption_is_retryable_observation(self, assumption: str) -> None:
        handler = make_ask_clarification_handler()

        observation = handler(
            ClarifyArgs(
                question="За какой период нужны заказы?",
                assumptions=[assumption],
            ),
            _context(),
        )

        assert observation.ok is False
        assert observation.error_class == ERROR_CLARIFICATION_REJECTED
        assert observation.retryable is True
        assert observation.policy_denied is False
        assert observation.clarify_request is None
        assert "orders" not in (observation.message or "")
        assert "solve.step" not in (observation.message or "")


def test_build_base_tool_handlers_covers_all_eight_tools() -> None:
    from tests.unit.react_fakes import FakeCostEstimator

    handlers = build_base_tool_handlers(
        snapshot_store=FakeSnapshotStore(make_schema_snapshot()),
        permission_store=_store(),
        vector_store=FakeVectorStore([order_document()]),
        graph_store=FakeGraphStore(),
        executor=FakeExecutor(),
        llm=ScriptedLLM(),
        cost_estimator=FakeCostEstimator(),
    )
    assert tuple(name for name in BASE_SOLVE_TOOLS if name in handlers) == tuple(
        name for name in BASE_SOLVE_TOOLS
    )
    assert set(handlers) == {
        INSPECT_SCHEMA,
        SEARCH_KNOWLEDGE,
        FIND_JOIN_PATHS,
        VALIDATE_SQL,
        CHECK_COST,
        EXECUTE_QUERY,
        ASK_CLARIFICATION,
        FINISH,
    }


def test_build_base_tool_handlers_without_estimator_skips_check_cost() -> None:
    handlers = build_base_tool_handlers(
        snapshot_store=FakeSnapshotStore(make_schema_snapshot()),
        permission_store=_store(),
        vector_store=FakeVectorStore([order_document()]),
        graph_store=FakeGraphStore(),
        executor=FakeExecutor(),
        llm=ScriptedLLM(),
    )
    assert CHECK_COST not in handlers
    assert set(handlers) == {
        INSPECT_SCHEMA,
        SEARCH_KNOWLEDGE,
        FIND_JOIN_PATHS,
        VALIDATE_SQL,
        EXECUTE_QUERY,
        ASK_CLARIFICATION,
        FINISH,
    }


class _StaticSnapshotStore:
    """Заглушка снимка с произвольной формой columns (проверка fail-closed)."""

    def __init__(self, snapshot: SchemaSnapshot) -> None:
        self.snapshot = snapshot

    def current(self, source_key: str = "pg") -> SchemaSnapshot | None:
        return self.snapshot

    def upsert(self, snapshot: SchemaSnapshot) -> bool:
        return True


class TestReviewRegressions:
    def test_corrupt_snapshot_shape_fails_closed(self) -> None:
        snapshot = SchemaSnapshot(
            source_key="pg",
            schema_name="public",
            revision_hash="h",
            columns={"tables": "broken"},
            ddl="",
        )
        handler = make_inspect_schema_handler(_StaticSnapshotStore(snapshot))

        observation = handler(InspectSchemaArgs(tables=[]), _context())

        assert observation.ok is False
        assert observation.error_class == ERROR_SCHEMA_UNAVAILABLE
        assert observation.retryable is False

    def test_search_knowledge_embed_budget_exhaustion_is_non_retryable(self) -> None:
        from text_to_sql_agent.application.ports.llm_provider import BudgetExceededError

        handler = make_search_knowledge_handler(
            vector_store=FakeVectorStore([order_document()]),
            llm=ScriptedLLM(embed_error=BudgetExceededError("бюджет исчерпан")),
        )

        observation = handler(SearchKnowledgeArgs(query="заказ"), _context())

        assert observation.ok is False
        assert observation.error_class == "budget_exhausted"
        assert observation.retryable is False

    def test_read_only_execution_failure_is_non_retryable(self) -> None:
        store, _graph, validator = _validator()
        executor = FakeExecutor(error=SQLExecutionError("read only", SQLFailureClass.READ_ONLY))
        handler = make_execute_query_handler(
            permission_store=store, solve_validator=validator, executor=executor
        )

        observation = handler(ExecuteQueryArgs(sql="SELECT id FROM orders"), _context())

        assert observation.ok is False
        assert observation.error_class == "read_only"
        assert observation.retryable is False

    def test_mixed_case_permissions_normalized_and_not_hidden(self) -> None:
        context = tool_context_from_resolved_permissions(_RUN, {"Orders": ["ID", "TOTAL"]})
        assert context is not None
        assert context.allowed_tables == frozenset({"orders"})
        assert context.permissions == {"orders": ("id", "total")}
        store, _graph, validator = _validator()
        handler = make_validate_sql_handler(permission_store=store, solve_validator=validator)

        observation = handler(ValidateSqlArgs(sql="SELECT id FROM orders"), context)

        assert observation.ok is True

    def test_finish_flags_consistency_validator(self) -> None:
        from text_to_sql_agent.domain.solve import SolveFinal

        with pytest.raises(ValidationError):
            SolveFinal(summary="итог", truncated=True)
        with pytest.raises(ValidationError):
            SolveFinal(summary="итог", incomplete=True)
        with pytest.raises(ValidationError):
            SolveFinal(summary="итог", sql="SELECT 1", incomplete=True)


def _star_edge(rel_id: str, from_table: str, to_table: str) -> JoinEdge:
    return JoinEdge(rel_id=rel_id, from_table=from_table, to_table=to_table, weight=1.0)


def _star_path(rel_id: str, from_table: str, to_table: str) -> JoinPath:
    return JoinPath(edges=[_star_edge(rel_id, from_table, to_table)], total_weight=1.0)


def _star_semantics(
    rel_id: str,
    left: str,
    left_col: str,
    right: str,
    right_col: str,
    cardinality: str,
) -> EdgeSemantics:
    return EdgeSemantics(
        rel_id=rel_id,
        join_type="inner",
        meaning=f"{left} ↔ {right}",
        left_table=left,
        left_columns=(left_col,),
        right_table=right,
        right_columns=(right_col,),
        join_operator="=",
        cardinality=cardinality,
        fanout_guard=False,
    )


def _star_graph() -> FakeGraphStore:
    edges = [
        ("rel_orders_customers", "orders", "customers", "customer_id", "id", "n:1"),
        ("rel_orders_items", "orders", "order_items", "id", "order_id", "1:n"),
        ("rel_orders_products", "orders", "products", "id", "id", "1:1"),
    ]
    paths: dict[tuple[str, str], list[JoinPath]] = {}
    semantics: dict[str, EdgeSemantics] = {}
    for rel_id, left, right, left_col, right_col, cardinality in edges:
        paths[(left, right)] = [_star_path(rel_id, left, right)]
        paths[(right, left)] = [_star_path(rel_id, right, left)]
        semantics[rel_id] = _star_semantics(rel_id, left, left_col, right, right_col, cardinality)
    return FakeGraphStore(paths=paths, sem=semantics)


def _star_store() -> FakePermissionStore:
    tables = ("orders", "customers", "order_items", "products")
    return _store(
        tables={name: ("*",) for name in tables},
        catalog=frozenset(tables),
        columns={
            "orders": ("id", "customer_id", "total"),
            "customers": ("id", "name"),
            "order_items": ("order_id", "qty"),
            "products": ("id", "name"),
        },
    )


def _star_context() -> ToolContext:
    context = tool_context_from_resolved_permissions(
        _RUN,
        {name: ["*"] for name in ("orders", "customers", "order_items", "products")},
    )
    assert context is not None
    return context


class TestSolveJoinPlanSpanning:
    def test_three_table_star_is_planned(self) -> None:
        store = _star_store()
        validator = SolveSqlValidationService(graph_store=_star_graph())
        handler = make_validate_sql_handler(permission_store=store, solve_validator=validator)

        observation = handler(
            ValidateSqlArgs(
                sql=(
                    "SELECT orders.id, order_items.qty FROM orders "
                    "JOIN customers ON orders.customer_id = customers.id "
                    "JOIN order_items ON orders.id = order_items.order_id"
                )
            ),
            _star_context(),
        )

        assert observation.ok is True, observation.payload
        assert observation.payload is not None
        assert observation.payload["query_plan"]["tables"] == [
            "orders",
            "customers",
            "order_items",
        ]
        assert len(observation.payload["query_plan"]["join_edges"]) == 2

    def test_four_table_star_is_planned(self) -> None:
        store = _star_store()
        validator = SolveSqlValidationService(graph_store=_star_graph())
        handler = make_validate_sql_handler(permission_store=store, solve_validator=validator)

        observation = handler(
            ValidateSqlArgs(
                sql=(
                    "SELECT orders.id, customers.name, order_items.qty, products.name "
                    "FROM orders "
                    "JOIN customers ON orders.customer_id = customers.id "
                    "JOIN order_items ON orders.id = order_items.order_id "
                    "JOIN products ON orders.id = products.id"
                )
            ),
            _star_context(),
        )

        assert observation.ok is True, observation.payload
        assert observation.payload is not None
        assert observation.payload["query_plan"]["tables"] == [
            "orders",
            "customers",
            "order_items",
            "products",
        ]
        assert len(observation.payload["query_plan"]["join_edges"]) == 3

    def test_reordered_star_sql_still_builds_spanning_plan(self) -> None:
        store = _star_store()
        validator = SolveSqlValidationService(graph_store=_star_graph())
        handler = make_validate_sql_handler(permission_store=store, solve_validator=validator)

        observation = handler(
            ValidateSqlArgs(
                sql=(
                    "SELECT customers.id, order_items.qty FROM customers "
                    "JOIN orders ON orders.customer_id = customers.id "
                    "JOIN order_items ON orders.id = order_items.order_id"
                )
            ),
            _star_context(),
        )

        assert observation.ok is True, observation.payload
        assert observation.payload is not None
        assert set(observation.payload["query_plan"]["tables"]) == {
            "customers",
            "orders",
            "order_items",
        }
        assert len(observation.payload["query_plan"]["join_edges"]) == 2

    def test_reordered_star_skips_path_through_already_seen_table(self) -> None:
        # BL-104/п.3: от customers к order_items граф отдаёт двухшаговый путь
        # customers→orders→order_items; orders уже введён (seen) — путь через
        # него обязан быть отброшен, и план строится прямым orders→order_items.
        base = _star_graph()
        paths = dict(base._paths)  # noqa: SLF001 — сборка тестового графа
        two_hop = JoinPath(
            edges=[
                JoinEdge(
                    rel_id="rel_orders_customers",
                    from_table="customers",
                    to_table="orders",
                    weight=1.0,
                ),
                JoinEdge(
                    rel_id="rel_orders_items",
                    from_table="orders",
                    to_table="order_items",
                    weight=1.0,
                ),
            ],
            total_weight=2.0,
        )
        paths[("customers", "order_items")] = [two_hop]
        graph = FakeGraphStore(paths=paths, sem=base._sem)  # noqa: SLF001
        store = _star_store()
        validator = SolveSqlValidationService(graph_store=graph)
        handler = make_validate_sql_handler(permission_store=store, solve_validator=validator)

        observation = handler(
            ValidateSqlArgs(
                sql=(
                    "SELECT customers.id, order_items.qty FROM customers "
                    "JOIN orders ON orders.customer_id = customers.id "
                    "JOIN order_items ON orders.id = order_items.order_id"
                )
            ),
            _star_context(),
        )

        assert observation.ok is True, observation.payload
        assert observation.payload is not None
        assert observation.payload["query_plan"]["tables"] == [
            "customers",
            "orders",
            "order_items",
        ]
        assert len(observation.payload["query_plan"]["join_edges"]) == 2
        assert any(call["from"] == "orders" and call["to"] == "order_items" for call in graph.calls)

    def test_disconnected_table_still_is_hallucination(self) -> None:
        store = _star_store()
        paths = {("orders", "orders"): []}
        graph = FakeGraphStore(
            paths=paths,
            sem={
                "rel_orders_customers": _star_semantics(
                    "rel_orders_customers", "orders", "customer_id", "customers", "id", "n:1"
                )
            },
        )
        validator = SolveSqlValidationService(graph_store=graph)
        handler = make_validate_sql_handler(permission_store=store, solve_validator=validator)

        observation = handler(
            ValidateSqlArgs(
                sql=(
                    "SELECT orders.id FROM orders "
                    "JOIN customers ON orders.customer_id = customers.id"
                )
            ),
            _star_context(),
        )

        assert observation.ok is False
        assert observation.payload is not None
        assert "нет активного пути" in " ".join(observation.payload["issues"])
