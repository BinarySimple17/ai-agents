"""Интеграционный тест SQL-контура solve (S11008, Task 3): second-lock + EXPLAIN.

Проверяет целевой `execute_query` (повторная валидация/права → `PostgresExecutor`)
и `PostgresQueryCostEstimator` при дрейфе role-дефолта
`default_transaction_read_only=off`: транзакция запроса (`readonly_transaction`)
и канал EXPLAIN обязаны выставить `current_setting('transaction_read_only') = on`
независимо от дрейфа.
Без инфраструктуры тест скипается с причиной (`business_available`/DSN).
"""

from __future__ import annotations

import os

import psycopg
import pytest
from psycopg.conninfo import make_conninfo

from tests.unit.fakes import FakePermissionStore
from tests.unit.react_fakes import FakeGraphStore
from text_to_sql_agent.application.ports.sql_executor import (
    STATEMENT_TIMEOUT_S,
    QueryRequest,
)
from text_to_sql_agent.application.ports.tool import tool_context_from_permissions
from text_to_sql_agent.application.services.react_tool_handlers import (
    make_execute_query_handler,
)
from text_to_sql_agent.application.services.solve_sql_validation import (
    SolveSqlValidationService,
)
from text_to_sql_agent.application.services.tool_catalog import ExecuteQueryArgs
from text_to_sql_agent.domain.entities import RunContext
from text_to_sql_agent.infrastructure.persistence._pg_readonly import (
    readonly_transaction,
)
from text_to_sql_agent.infrastructure.persistence.postgres_executor import PostgresExecutor
from text_to_sql_agent.infrastructure.persistence.postgres_query_cost import (
    PostgresQueryCostEstimator,
)

_TRACE_ID = "integration-react-sql-contour"
_USER_ID = "integration-agent"
_SCOPE = {"tables": ["orders"]}


def _ro_dsn() -> str:
    dsn = os.getenv("AGENT_RO_DSN", "").strip()
    if not dsn:
        pytest.skip("AGENT_RO_DSN не задан — скопируйте .env.example в .env")
    return dsn


def test_target_execute_and_explain_preserve_second_lock_under_role_drift(
    business_available,
) -> None:
    ro_dsn = _ro_dsn()
    drifted_dsn = make_conninfo(ro_dsn, options="-c default_transaction_read_only=off")
    with psycopg.connect(drifted_dsn) as probe:
        assert probe.execute("SHOW default_transaction_read_only").fetchone()[0] == "off"

    executor = PostgresExecutor(drifted_dsn)
    store = FakePermissionStore(
        tables={"orders": ("*",)},
        catalog=frozenset({"orders"}),
        columns={"orders": ("order_id", "customer_id", "total", "status")},
    )
    context = tool_context_from_permissions(
        RunContext(trace_id=_TRACE_ID, user_id=_USER_ID, scope=_SCOPE),
        {"tables": {"orders": ["*"]}},
    )
    assert context is not None
    handler = make_execute_query_handler(
        permission_store=store,
        solve_validator=SolveSqlValidationService(graph_store=FakeGraphStore()),
        executor=executor,
    )

    observation = handler(
        ExecuteQueryArgs(sql="SELECT order_id FROM orders LIMIT 1", mode="probe"), context
    )
    assert observation.ok is True, observation.message
    assert observation.artifact is not None and observation.artifact.execution is None

    # Тот же read-only канал: второй замок активен даже при дрейфе role-дефолта.
    ctx = RunContext(trace_id=_TRACE_ID, user_id=_USER_ID, scope=_SCOPE)
    lock_probe = executor.execute(
        QueryRequest(sql="SELECT current_setting('transaction_read_only') AS ro"), ctx=ctx
    )
    assert lock_probe.rows[0]["ro"] == "on"
    with readonly_transaction(
        drifted_dsn, ctx=ctx, statement_timeout_s=STATEMENT_TIMEOUT_S
    ) as conn:
        lock_row = conn.execute("SELECT current_setting('transaction_read_only') AS ro").fetchone()
    assert lock_row is not None and lock_row["ro"] == "on"

    estimate = PostgresQueryCostEstimator(drifted_dsn).estimate(
        "SELECT order_id FROM orders LIMIT 1", ctx=ctx
    )
    assert estimate.total_cost >= 0
    assert estimate.node_count >= 1
    assert estimate.node_types
