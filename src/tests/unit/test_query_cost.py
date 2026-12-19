"""Юнит-тесты EXPLAIN-оценки стоимости solve (S11008, Task 1/D-068 R1).

Без БД: сборщик запроса доказывает только `EXPLAIN (FORMAT JSON)` и отсутствие
`ANALYZE`; парсер плана — компактные агрегаты и fail-closed на битом формате;
адаптер подменяет read-only транзакцию фейковым соединением.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import psycopg
import pytest

from text_to_sql_agent.application.ports.query_cost import (
    MAX_COST_NODE_TYPES,
    QueryCostEstimate,
)
from text_to_sql_agent.application.ports.sql_executor import (
    ROW_LIMIT,
    STATEMENT_TIMEOUT_S,
    SQLExecutionError,
    SQLFailureClass,
)
from text_to_sql_agent.domain.entities import RunContext
from text_to_sql_agent.infrastructure.persistence import postgres_query_cost
from text_to_sql_agent.infrastructure.persistence.postgres_query_cost import (
    PostgresQueryCostEstimator,
    build_explain_sql,
    parse_explain_estimate,
)

_RUN = RunContext(trace_id="trace-cost", user_id="analyst", scope={"tables": ["orders"]})


def _plan() -> list[dict[str, Any]]:
    return [
        {
            "Plan": {
                "Node Type": "Limit",
                "Total Cost": 42.5,
                "Plan Rows": 1001,
                "Plans": [
                    {
                        "Node Type": "Seq Scan",
                        "Total Cost": 30.0,
                        "Plan Rows": 1001,
                        "Warnings": ["warning-1"],
                        "Plans": [
                            {
                                "Node Type": "Aggregate",
                                "Total Cost": 10.0,
                                "Plan Rows": 1,
                            }
                        ],
                    }
                ],
            }
        }
    ]


def test_build_explain_sql_is_explain_format_json_and_never_analyze() -> None:
    sql = build_explain_sql("SELECT id FROM orders;")
    upper = sql.upper()
    assert sql.startswith("EXPLAIN (FORMAT JSON) SELECT * FROM (")
    assert f"LIMIT {ROW_LIMIT + 1}" in sql
    assert "ANALYZE" not in upper
    assert ";" not in sql  # хвостовой разделитель срезан до обёртки


def test_parse_explain_estimate_extracts_compact_aggregates() -> None:
    estimate = parse_explain_estimate(_plan())
    assert estimate == QueryCostEstimate(
        total_cost=42.5,
        estimated_rows=1001,
        node_count=3,
        node_types=("Limit", "Seq Scan", "Aggregate"),
        warnings_count=1,
    )


def test_parse_accepts_json_string_and_caps_node_types() -> None:
    import json

    nodes = [
        {"Node Type": f"Node {index}", "Total Cost": 1, "Plan Rows": 1}
        for index in range(MAX_COST_NODE_TYPES + 5)
    ]
    root = {"Plan": {"Node Type": "Root", "Total Cost": 7, "Plan Rows": 2, "Plans": nodes}}
    estimate = parse_explain_estimate(json.dumps([root]))
    assert estimate.total_cost == 7
    assert estimate.node_count == len(nodes) + 1
    assert len(estimate.node_types) == MAX_COST_NODE_TYPES
    assert estimate.node_types[0] == "Root"


def test_parse_rejects_malformed_plan() -> None:
    for value in (None, [], {}, {"Plan": "broken"}, "{bad json"):
        with pytest.raises(SQLExecutionError) as excinfo:
            parse_explain_estimate(value)
        assert excinfo.value.error_class is SQLFailureClass.UNKNOWN


def test_adapter_calls_only_explain_with_prepare_and_no_analyze(monkeypatch) -> None:
    executed: list[tuple[str, dict[str, Any]]] = []

    class _Cursor:
        def fetchone(self) -> dict[str, Any]:
            return {"QUERY PLAN": _plan()}

    class _Conn:
        def execute(self, sql: str, **kwargs: Any) -> _Cursor:
            executed.append((sql, kwargs))
            return _Cursor()

    seen: dict[str, Any] = {}

    @contextmanager
    def _fake_readonly_transaction(
        dsn: str, *, ctx: RunContext, statement_timeout_s: int
    ) -> Iterator[_Conn]:
        seen.update(dsn=dsn, ctx=ctx, statement_timeout_s=statement_timeout_s)
        yield _Conn()

    monkeypatch.setattr(postgres_query_cost, "readonly_transaction", _fake_readonly_transaction)
    estimator = PostgresQueryCostEstimator("postgresql://agent_ro@localhost/business")

    estimate = estimator.estimate("SELECT id FROM orders", ctx=_RUN)

    assert estimate.total_cost == 42.5
    assert seen == {
        "dsn": "postgresql://agent_ro@localhost/business",
        "ctx": _RUN,
        "statement_timeout_s": STATEMENT_TIMEOUT_S,
    }
    assert len(executed) == 1
    sql, kwargs = executed[0]
    assert sql.startswith("EXPLAIN (FORMAT JSON) ")
    assert "ANALYZE" not in sql.upper()
    assert kwargs == {"prepare": True}


def test_adapter_classifies_db_error_without_exposing_rows(monkeypatch) -> None:
    class _Conn:
        def execute(self, sql: str, **kwargs: Any) -> Any:
            raise psycopg.errors.QueryCanceled("cancelled by timeout")

    @contextmanager
    def _fake_readonly_transaction(
        dsn: str, *, ctx: RunContext, statement_timeout_s: int
    ) -> Iterator[_Conn]:
        yield _Conn()

    monkeypatch.setattr(postgres_query_cost, "readonly_transaction", _fake_readonly_transaction)
    estimator = PostgresQueryCostEstimator("postgresql://agent_ro@localhost/business")

    with pytest.raises(SQLExecutionError) as excinfo:
        estimator.estimate("SELECT id FROM orders", ctx=_RUN)
    assert excinfo.value.error_class is SQLFailureClass.TIMEOUT
    assert "postgresql://" not in str(excinfo.value)
