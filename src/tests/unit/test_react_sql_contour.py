"""Scripted-тесты SQL-контура solve (S11008, Tasks 2–3).

Без БД/реального LLM/Docker: скриптованный LLM + MemorySaver + фейки портов.
Проверяются ремонт SQL (валидация/исполнение), M1-эскалация и исчерпание попыток,
приоритет budget_stop, ACL deny без ретрая/счётчика, проба/финал и stale-артефакт,
`check_cost` через канал EXPLAIN, fan-out/CASE-ремонт.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from langgraph.checkpoint.memory import MemorySaver
from pydantic import SecretStr

from tests.unit.fakes import FakeExecutor, FakePermissionStore, RecordingTracer
from tests.unit.react_fakes import (
    FakeCostEstimator,
    FakeGraphStore,
    FakeSnapshotStore,
    FakeVectorStore,
    ScriptedLLM,
    make_schema_snapshot,
    tool_response,
)
from text_to_sql_agent.application.ports.schema_graph_store import (
    EdgeSemantics,
    JoinEdge,
    JoinPath,
)
from text_to_sql_agent.application.ports.sql_executor import (
    QueryResult,
    SQLExecutionError,
    SQLFailureClass,
)
from text_to_sql_agent.application.ports.tracer import (
    EVENT_SOLVE_STEP,
    EVENT_SOLVE_TOOL,
    PAYLOAD_NODE,
    PAYLOAD_SQL_FAILURES,
    PAYLOAD_TOOL,
    ROUTE_DEGRADE,
)
from text_to_sql_agent.application.services.initial_state import initial_state
from text_to_sql_agent.application.services.react_budget import ReactBudget
from text_to_sql_agent.application.services.react_solve_nodes import (
    DEGRADE_TEXT_TECHNICAL,
    make_act_node,
)
from text_to_sql_agent.application.services.tool_catalog import CHECK_COST
from text_to_sql_agent.application.services.tool_gateway import ERROR_UNKNOWN_TOOL
from text_to_sql_agent.composition.container import build_container
from text_to_sql_agent.composition.react_runtime import build_target_fsm
from text_to_sql_agent.config.settings import Settings
from text_to_sql_agent.domain.solve import SolveAction, SolveState, ToolObservation

_VALID_SQL = "SELECT id FROM orders"
_REPAIR_SQL_1 = "SELECT total FROM orders"
_REPAIR_SQL_2 = "SELECT customer_id FROM orders"
_BAD_COLUMN_SQL = "SELECT nope FROM orders"
_GUARD_BAD_SQL = (
    "SELECT SUM(CASE WHEN orders.status = 'paid' THEN orders.total END) "
    "FROM orders JOIN order_items ON orders.id = order_items.order_id"
)
_GUARD_OK_SQL = (
    "SELECT SUM(order_items.qty) FROM orders JOIN order_items ON orders.id = order_items.order_id"
)


def _settings(tmp_path: Path, *, max_llm_calls: int = 10, deadline_s: float = 90.0) -> Settings:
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
        trace_jsonl_path=tmp_path / "trace-sql-contour.jsonl",
        trace_db_enabled=False,
        fsm_max_llm_calls=max_llm_calls,
        fsm_deadline_s=deadline_s,
    )


class _Revision:
    def revision(self) -> str:
        return "hash-1"


class _Guard:
    def __init__(self, *, remaining: float = 1.5, spent: float = 0.0) -> None:
        self._remaining = remaining
        self._spent = spent

    def spent_rub(self) -> float:
        return self._spent

    def remaining_rub(self) -> float:
        return self._remaining

    def reset(self) -> None:
        pass


class _FlakyExecutor:
    """Первые N вызовов падают, затем отдаёт успешный результат."""

    def __init__(self, failures: list[SQLExecutionError]) -> None:
        self._failures = list(failures)
        self.requests: list[Any] = []
        self.ctxs: list[Any] = []

    def execute(self, request: Any, *, ctx: Any) -> QueryResult:
        self.requests.append(request)
        self.ctxs.append(ctx)
        if self._failures:
            raise self._failures.pop(0)
        return QueryResult(
            columns=["customer_id"],
            rows=[{"customer_id": 1}],
            row_count=1,
            truncated=False,
        )


def _store(*, tables: tuple[str, ...] = ("orders", "customers")) -> FakePermissionStore:
    columns = {
        "orders": ("id", "customer_id", "total", "status"),
        "customers": ("id", "name"),
        "order_items": ("id", "order_id", "qty"),
    }
    catalog = frozenset({"orders", "customers", "order_items"})
    return FakePermissionStore(
        tables={table: ("*",) for table in tables},
        catalog=catalog,
        columns=columns,
    )


def _guard_graph() -> FakeGraphStore:
    edge = JoinEdge(
        rel_id="e_orders_items",
        from_table="orders",
        to_table="order_items",
        weight=1.0,
    )
    reverse_edge = JoinEdge(
        rel_id="e_orders_items",
        from_table="order_items",
        to_table="orders",
        weight=1.0,
    )
    path = JoinPath(edges=[edge], total_weight=1.0)
    reverse_path = JoinPath(edges=[reverse_edge], total_weight=1.0)
    sem = EdgeSemantics(
        rel_id="e_orders_items",
        join_type="inner",
        meaning="заказ раскрывается в позиции",
        left_table="orders",
        left_columns=("id",),
        right_table="order_items",
        right_columns=("order_id",),
        cardinality="1:n",
        fanout_guard=True,
    )
    return FakeGraphStore(
        paths={
            ("orders", "order_items"): [path],
            ("order_items", "orders"): [reverse_path],
        },
        sem={"e_orders_items": sem},
    )


class _FlakyCostEstimator(FakeCostEstimator):
    """Первые N вызовов EXPLAIN-оценки падают, затем успех (ремонт check_cost)."""

    def __init__(
        self, *, failures: int, failure_class: SQLFailureClass = SQLFailureClass.SYNTAX
    ) -> None:
        super().__init__()
        self._failures = failures
        self._failure_class = failure_class

    def estimate(self, sql: str, *, ctx: Any):
        self.calls.append({"sql": sql, "ctx": ctx})
        if self._failures:
            self._failures -= 1
            raise SQLExecutionError("cost failure", self._failure_class)
        return self.estimate_result


def _build_target_without_estimator(
    tmp_path: Path,
    responses: list[Any],
    *,
    handlers: Any | None = None,
):
    llm = ScriptedLLM(responses)
    tracer = RecordingTracer()
    runtime = build_target_fsm(
        settings=_settings(tmp_path),
        permission_store=_store(),
        snapshot_store=FakeSnapshotStore(make_schema_snapshot()),
        vector_store=FakeVectorStore(),
        graph_store=FakeGraphStore(),
        executor=FakeExecutor(),
        llm=llm,
        budget_guard=_Guard(),
        tracer=tracer,
        checkpointer=MemorySaver(),
        handlers=handlers,
    )
    return runtime, llm, tracer


def _solve_raw(state: Any) -> SolveState:
    solve = state["solve"]
    return solve if isinstance(solve, SolveState) else SolveState.model_validate(solve)


def _build(
    tmp_path: Path,
    responses: list[Any],
    *,
    executor: Any | None = None,
    store: FakePermissionStore | None = None,
    graph: FakeGraphStore | None = None,
    max_llm_calls: int = 10,
    guard: _Guard | None = None,
    cost_estimator: FakeCostEstimator | None = None,
):
    llm = ScriptedLLM(responses)
    tracer = RecordingTracer()
    cost_fake = cost_estimator or FakeCostEstimator()
    container = build_container(
        _settings(tmp_path, max_llm_calls=max_llm_calls),
        checkpointer=MemorySaver(),
        llm=llm,
        vector_store=FakeVectorStore(),
        graph_store=graph or FakeGraphStore(),
        executor=executor or FakeExecutor(),
        permission_store=store or _store(),
        schema_snapshot_store=FakeSnapshotStore(make_schema_snapshot()),
        catalog_revision=_Revision(),
        budget_guard=guard or _Guard(),
        tracer_sinks=[tracer],
        cost_estimator=cost_fake,
    )
    return container, llm, tracer, cost_fake


def _solve(result: Any) -> SolveState:
    solve = result.state["solve"]
    assert isinstance(solve, SolveState)
    return solve


def test_validation_error_observation_repairs_sql_and_finishes(tmp_path: Path) -> None:
    seen: list[str] = []

    def bad_validate(calls):
        seen.append(calls[-1]["messages"][-1]["content"])
        return tool_response("validate_sql", {"sql": _BAD_COLUMN_SQL})

    def good_validate(calls):
        content = calls[-1]["messages"][-1]["content"]
        seen.append(content)
        assert "issues" in content
        return tool_response("validate_sql", {"sql": _VALID_SQL})

    def execute(calls):
        seen.append(calls[-1]["messages"][-1]["content"])
        return tool_response("execute_query", {"sql": _VALID_SQL})

    def finish(calls):
        seen.append(calls[-1]["messages"][-1]["content"])
        return tool_response("finish", {"summary": "Заказы найдены."})

    container, llm, tracer, _cost = _build(tmp_path, [bad_validate, good_validate, execute, finish])

    result = container.answer_question.run("Заказы?", user_id="tester", thread_id="repair-val")

    assert result.outcome == "done"
    assert len(llm.calls) == 4
    assert [call["role"] for call in llm.calls] == ["mid", "mid", "mid", "mid"]
    solve = _solve(result)
    assert solve.counters.sql_failures == 0
    assert solve.history[0].error_class == "sql_validation_failed"
    assert solve.history[0].retryable is True
    assert "nope" not in (solve.history[0].message or "")
    assert solve.artifact is not None and solve.artifact.execution is not None
    assert result.answer is not None and result.answer["row_count"] == 1
    step_events = [event.payload for event in tracer.events if event.event == EVENT_SOLVE_STEP]
    assert all(PAYLOAD_SQL_FAILURES in payload for payload in step_events)
    assert any(payload[PAYLOAD_SQL_FAILURES] == 1 for payload in step_events)


def test_execution_error_repair_escalates_on_third_attempt_and_resets(tmp_path: Path) -> None:
    executor = _FlakyExecutor(
        [
            SQLExecutionError("syntax", SQLFailureClass.SYNTAX),
            SQLExecutionError("syntax", SQLFailureClass.SYNTAX),
        ]
    )
    responses = [
        tool_response("execute_query", {"sql": _VALID_SQL}),
        tool_response("execute_query", {"sql": _REPAIR_SQL_1}),
        tool_response("execute_query", {"sql": _REPAIR_SQL_2}),
        tool_response("finish", {"summary": "Готово."}),
    ]
    container, llm, _tracer, _cost = _build(tmp_path, responses, executor=executor)

    result = container.answer_question.run("Заказы?", user_id="tester", thread_id="repair-exec")

    assert result.outcome == "done"
    assert len(llm.calls) == 4
    assert [call["role"] for call in llm.calls] == ["mid", "mid", "strong", "mid"]
    assert len(executor.requests) == 3
    solve = _solve(result)
    assert solve.counters.sql_failures == 0
    assert solve.history[0].error_class == "syntax"
    assert solve.history[1].error_class == "syntax"
    assert solve.artifact is not None and solve.artifact.execution is not None
    assert "customer_id" in (result.answer or {}).get("sql", "")


def test_repair_exhaustion_degrades_with_safe_text(tmp_path: Path) -> None:
    responses = [tool_response("validate_sql", {"sql": _BAD_COLUMN_SQL}) for _ in range(3)]
    container, llm, tracer, _cost = _build(tmp_path, responses)

    result = container.answer_question.run("Заказы?", user_id="tester", thread_id="repair-exhaust")

    assert result.outcome == "degrade"
    assert result.state["incomplete"] is True
    assert len(llm.calls) == 3
    assert [call["role"] for call in llm.calls] == ["mid", "mid", "strong"]
    solve = _solve(result)
    assert solve.counters.sql_failures == 3
    assert solve.counters.m1_failures == 0
    answer = result.answer
    assert answer is not None
    assert answer["text"] == DEGRADE_TEXT_TECHNICAL
    assert answer["sql"] is None
    assert answer["cause"] == "technical"
    assert answer["incomplete"] is True
    for leak in ("nope", "orders", "sql_validation_failed", "SELECT"):
        assert leak not in answer["text"]
    step_payloads = [event.payload for event in tracer.events if event.event == EVENT_SOLVE_STEP]
    assert step_payloads[-1][PAYLOAD_SQL_FAILURES] == 3
    assert step_payloads[-1]["route"] == ROUTE_DEGRADE


def test_repair_exhaustion_prefers_budget_stop_on_cap(tmp_path: Path) -> None:
    responses = [tool_response("validate_sql", {"sql": _BAD_COLUMN_SQL}) for _ in range(3)]
    container, llm, _tracer, _cost = _build(tmp_path, responses, max_llm_calls=3)

    result = container.answer_question.run("Заказы?", user_id="tester", thread_id="repair-budget")

    assert result.outcome == "budget_stop"
    assert result.state["incomplete"] is True
    assert len(llm.calls) == 3
    solve = _solve(result)
    assert solve.counters.sql_failures == 3
    answer = result.answer
    assert answer is not None
    assert answer["cause"] == "budget"
    assert answer["incomplete"] is True


def test_repair_escalation_denied_without_budget_reserve(tmp_path: Path) -> None:
    responses = [
        tool_response("validate_sql", {"sql": _BAD_COLUMN_SQL}),
        tool_response("validate_sql", {"sql": _BAD_COLUMN_SQL}),
    ]
    container, llm, _tracer, _cost = _build(
        tmp_path,
        responses,
        max_llm_calls=5,
        guard=_Guard(remaining=0.6),
    )

    result = container.answer_question.run("Заказы?", user_id="tester", thread_id="repair-reserve")

    assert result.outcome == "degrade"
    assert result.state["incomplete"] is True
    assert len(llm.calls) == 2
    assert [call["role"] for call in llm.calls] == ["mid", "mid"]
    solve = _solve(result)
    assert solve.counters.sql_failures == 2
    assert result.answer is not None and result.answer["incomplete"] is True


def test_acl_denial_degrades_immediately_without_retry_or_counter(tmp_path: Path) -> None:
    store = _store(tables=("orders",))
    container, llm, tracer, _cost = _build(
        tmp_path,
        [tool_response("validate_sql", {"sql": "SELECT id FROM customers"})],
        store=store,
    )

    result = container.answer_question.run("Клиенты?", user_id="tester", thread_id="repair-acl")

    assert result.outcome == "degrade"
    assert len(llm.calls) == 1
    solve = _solve(result)
    assert solve.counters.sql_failures == 0
    assert solve.counters.m1_failures == 0
    answer = result.answer
    assert answer is not None
    assert answer["cause"] == "rights"
    assert answer["sql"] is None
    assert "customers" not in answer["text"]
    tool_events = [event.payload for event in tracer.events if event.event == EVENT_SOLVE_TOOL]
    assert len(tool_events) == 1 and tool_events[0]["policy_denied"] is True


def test_connection_execution_error_degrades_without_retry_or_counter(tmp_path: Path) -> None:
    executor = FakeExecutor(
        error=SQLExecutionError("connection refused", SQLFailureClass.CONNECTION)
    )
    container, llm, tracer, _cost = _build(
        tmp_path,
        [tool_response("execute_query", {"sql": _VALID_SQL})],
        executor=executor,
    )

    result = container.answer_question.run("Заказы?", user_id="tester", thread_id="conn-exec")

    assert result.outcome == "degrade"
    assert len(llm.calls) == 1
    assert [call["role"] for call in llm.calls] == ["mid"]
    solve = _solve(result)
    assert solve.counters.sql_failures == 0
    assert solve.counters.m1_failures == 0
    assert solve.artifact is None
    assert solve.history[0].error_class == "connection"
    assert solve.history[0].retryable is False
    assert result.state["incomplete"] is False
    answer = result.answer
    assert answer is not None
    assert answer["text"] == DEGRADE_TEXT_TECHNICAL
    assert answer["cause"] == "technical"
    assert answer["incomplete"] is False
    assert answer["sql"] is None
    assert "connection" not in answer["text"]
    tool_events = [event.payload for event in tracer.events if event.event == EVENT_SOLVE_TOOL]
    assert len(tool_events) == 1
    assert tool_events[0]["tool"] == "execute_query"
    assert tool_events[0]["retryable"] is False
    assert tool_events[0]["policy_denied"] is False
    step_payloads = [event.payload for event in tracer.events if event.event == EVENT_SOLVE_STEP]
    assert any(
        payload.get(PAYLOAD_NODE) == "act"
        and payload.get(PAYLOAD_TOOL) == "execute_query"
        and payload["route"] == ROUTE_DEGRADE
        for payload in step_payloads
    )


def test_connection_check_cost_error_degrades_without_retry_or_counter(tmp_path: Path) -> None:
    cost = _FlakyCostEstimator(failures=1, failure_class=SQLFailureClass.CONNECTION)
    container, llm, tracer, _cost = _build(
        tmp_path,
        [tool_response("check_cost", {"sql": _VALID_SQL})],
        cost_estimator=cost,
    )

    result = container.answer_question.run("Заказы?", user_id="tester", thread_id="conn-cost")

    assert result.outcome == "degrade"
    assert len(llm.calls) == 1
    assert [call["role"] for call in llm.calls] == ["mid"]
    assert len(cost.calls) == 1
    solve = _solve(result)
    assert solve.counters.sql_failures == 0
    assert solve.counters.m1_failures == 0
    assert solve.artifact is None
    assert solve.history[0].error_class == "connection"
    assert solve.history[0].retryable is False
    assert result.state["incomplete"] is False
    answer = result.answer
    assert answer is not None
    assert answer["text"] == DEGRADE_TEXT_TECHNICAL
    assert answer["cause"] == "technical"
    assert answer["incomplete"] is False
    assert answer["sql"] is None
    tool_events = [event.payload for event in tracer.events if event.event == EVENT_SOLVE_TOOL]
    assert len(tool_events) == 1
    assert tool_events[0]["tool"] == "check_cost"
    assert tool_events[0]["retryable"] is False
    assert tool_events[0]["policy_denied"] is False
    step_payloads = [event.payload for event in tracer.events if event.event == EVENT_SOLVE_STEP]
    assert any(
        payload.get(PAYLOAD_NODE) == "act"
        and payload.get(PAYLOAD_TOOL) == "check_cost"
        and payload["route"] == ROUTE_DEGRADE
        for payload in step_payloads
    )


@pytest.mark.parametrize(
    "failure_class",
    [
        SQLFailureClass.UNKNOWN,
        SQLFailureClass.TIMEOUT,
        SQLFailureClass.SYNTAX,
        SQLFailureClass.SEMANTICS,
    ],
)
def test_repairable_execution_failures_stay_retryable_and_count_sql_attempt(
    tmp_path: Path, failure_class: SQLFailureClass
) -> None:
    executor = _FlakyExecutor([SQLExecutionError("repairable", failure_class)])
    responses = [
        tool_response("execute_query", {"sql": _VALID_SQL}),
        tool_response("execute_query", {"sql": _VALID_SQL}),
        tool_response("finish", {"summary": "Заказы найдены."}),
    ]
    container, llm, tracer, _cost = _build(tmp_path, responses, executor=executor)

    result = container.answer_question.run(
        "Заказы?", user_id="tester", thread_id=f"repairable-{failure_class.value}"
    )

    assert result.outcome == "done"
    assert [call["role"] for call in llm.calls] == ["mid", "mid", "mid"]
    solve = _solve(result)
    assert solve.counters.sql_failures == 0  # успешный execute сбросил счётчик
    assert solve.history[0].error_class == failure_class.value
    assert solve.history[0].retryable is True
    step_payloads = [event.payload for event in tracer.events if event.event == EVENT_SOLVE_STEP]
    execute_steps = [
        payload[PAYLOAD_SQL_FAILURES]
        for payload in step_payloads
        if payload.get(PAYLOAD_NODE) == "act" and payload.get(PAYLOAD_TOOL) == "execute_query"
    ]
    assert execute_steps == [1, 0]


def test_probe_cannot_finish_until_final_execution(tmp_path: Path) -> None:
    responses = [
        tool_response("validate_sql", {"sql": _VALID_SQL}),
        tool_response("execute_query", {"sql": _VALID_SQL, "mode": "probe"}),
        tool_response("finish", {"summary": "Пробный итог."}),
        tool_response("execute_query", {"sql": _VALID_SQL, "mode": "final"}),
        tool_response("finish", {"summary": "Финальный итог."}),
    ]
    executor = FakeExecutor()
    container, llm, _tracer, _cost = _build(tmp_path, responses, executor=executor)

    result = container.answer_question.run("Заказы?", user_id="tester", thread_id="probe-final")

    assert result.outcome == "done"
    assert len(llm.calls) == 5
    assert len(executor.requests) == 2
    solve = _solve(result)
    # Провал finish-гейта после пробы не считается SQL-неудачей ремонта.
    assert solve.counters.sql_failures == 0
    failed_finish = [item for item in solve.history if item.tool == "finish" and not item.ok]
    assert len(failed_finish) == 1
    assert failed_finish[0].error_class == "finish_gate_failed"
    assert result.answer is not None and result.answer["text"] == "Финальный итог."


def test_check_cost_available_and_does_not_execute(tmp_path: Path) -> None:
    cost = FakeCostEstimator()
    responses = [
        tool_response("check_cost", {"sql": _VALID_SQL}),
        tool_response("execute_query", {"sql": _VALID_SQL}),
        tool_response("finish", {"summary": "Оценено и выполнено."}),
    ]
    executor = FakeExecutor()
    container, llm, tracer, _cost = _build(
        tmp_path, responses, executor=executor, cost_estimator=cost
    )

    result = container.answer_question.run("Заказы?", user_id="tester", thread_id="check-cost")

    assert result.outcome == "done"
    assert len(llm.calls) == 3
    assert len(cost.calls) == 1
    assert len(executor.requests) == 1  # только final execute, не EXPLAIN
    serialized = str([event.payload for event in tracer.events])
    assert "SELECT" not in serialized
    assert "ANALYZE" not in serialized.upper()


def test_check_cost_error_is_sql_repair_observation_and_success_resets(tmp_path: Path) -> None:
    cost = _FlakyCostEstimator(failures=1)
    responses = [
        tool_response("check_cost", {"sql": _VALID_SQL}),
        tool_response("check_cost", {"sql": _VALID_SQL}),
        tool_response("execute_query", {"sql": _VALID_SQL}),
        tool_response("finish", {"summary": "Оценено и выполнено."}),
    ]
    container, llm, tracer, _cost = _build(tmp_path, responses, cost_estimator=cost)

    result = container.answer_question.run("Заказы?", user_id="tester", thread_id="cost-repair")

    assert result.outcome == "done"
    assert [call["role"] for call in llm.calls] == ["mid", "mid", "mid", "mid"]
    assert len(cost.calls) == 2
    solve = _solve(result)
    assert solve.counters.sql_failures == 0
    assert solve.history[0].error_class == "syntax"
    step_payloads = [event.payload for event in tracer.events if event.event == EVENT_SOLVE_STEP]
    assert any(payload[PAYLOAD_SQL_FAILURES] == 1 for payload in step_payloads)
    cost_steps = [
        payload[PAYLOAD_SQL_FAILURES]
        for payload in step_payloads
        if payload.get(PAYLOAD_NODE) == "act" and payload.get(PAYLOAD_TOOL) == "check_cost"
    ]
    assert cost_steps == [1, 0]


def test_check_cost_after_final_requires_fresh_final_execution(tmp_path: Path) -> None:
    responses = [
        tool_response("execute_query", {"sql": _VALID_SQL, "mode": "final"}),
        tool_response("check_cost", {"sql": _VALID_SQL}),
        tool_response("finish", {"summary": "После оценки."}),
        tool_response("execute_query", {"sql": _VALID_SQL, "mode": "final"}),
        tool_response("finish", {"summary": "Финальный итог."}),
    ]
    executor = FakeExecutor()
    container, llm, _tracer, cost = _build(
        tmp_path, responses, executor=executor, cost_estimator=FakeCostEstimator()
    )

    result = container.answer_question.run("Заказы?", user_id="tester", thread_id="cost-stale")

    assert result.outcome == "done"
    assert len(executor.requests) == 2
    assert len(cost.calls) == 1
    solve = _solve(result)
    failed_finish = [item for item in solve.history if item.tool == "finish" and not item.ok]
    assert len(failed_finish) == 1
    assert failed_finish[0].error_class == "finish_gate_failed"
    assert result.answer is not None and result.answer["text"] == "Финальный итог."


def test_gateway_handler_unavailable_does_not_count_sql_repair(tmp_path: Path) -> None:
    responses = [
        tool_response("check_cost", {"sql": _VALID_SQL}),
        tool_response("check_cost", {"sql": _VALID_SQL}),
        tool_response("validate_sql", {"sql": _VALID_SQL}),
        tool_response("execute_query", {"sql": _VALID_SQL}),
        tool_response("finish", {"summary": "Готово."}),
    ]
    runtime, llm, tracer = _build_target_without_estimator(tmp_path, responses)

    result = runtime.app.invoke(
        initial_state("Заказы?", "tester", trace_id="trace-unavailable"),
        config={"configurable": {"thread_id": "gateway-unavailable"}, "recursion_limit": 60},
    )

    assert result["outcome"] == "done"
    assert [call["role"] for call in llm.calls] == ["mid", "mid", "mid", "mid", "mid"]
    solve = _solve_raw(result)
    assert solve.counters.sql_failures == 0
    assert solve.counters.m1_failures == 0
    assert solve.history[0].error_class == "handler_unavailable"
    assert solve.history[0].retryable is True
    step_payloads = [event.payload for event in tracer.events if event.event == EVENT_SOLVE_STEP]
    assert all(payload[PAYLOAD_SQL_FAILURES] == 0 for payload in step_payloads)
    assert all(payload["route"] != ROUTE_DEGRADE for payload in step_payloads)


def test_gateway_tool_error_does_not_count_sql_repair(tmp_path: Path) -> None:
    def _raising_cost(arguments: Any, context: Any) -> Any:
        raise RuntimeError("cost handler failure")

    responses = [
        tool_response("check_cost", {"sql": _VALID_SQL}),
        tool_response("validate_sql", {"sql": _VALID_SQL}),
        tool_response("execute_query", {"sql": _VALID_SQL}),
        tool_response("finish", {"summary": "Готово."}),
    ]
    runtime, llm, tracer = _build_target_without_estimator(
        tmp_path, responses, handlers={CHECK_COST: _raising_cost}
    )

    result = runtime.app.invoke(
        initial_state("Заказы?", "tester", trace_id="trace-tool-error"),
        config={"configurable": {"thread_id": "gateway-tool-error"}, "recursion_limit": 60},
    )

    assert result["outcome"] == "done"
    assert [call["role"] for call in llm.calls] == ["mid", "mid", "mid", "mid"]
    solve = _solve_raw(result)
    assert solve.counters.sql_failures == 0
    assert solve.counters.m1_failures == 0
    assert solve.history[0].error_class == "tool_error"
    assert solve.history[0].retryable is True
    step_payloads = [event.payload for event in tracer.events if event.event == EVENT_SOLVE_STEP]
    assert all(payload[PAYLOAD_SQL_FAILURES] == 0 for payload in step_payloads)
    assert all(payload["route"] != ROUTE_DEGRADE for payload in step_payloads)


def test_gateway_unknown_tool_observation_does_not_count_sql_repair() -> None:
    class _StubGateway:
        def invoke(self, action: Any, *, budget: Any, context: Any, step: Any = None):
            return ToolObservation(
                ok=False,
                tool="validate_sql",
                error_class=ERROR_UNKNOWN_TOOL,
                message="инструмент не входит в каталог solve",
                retryable=True,
            )

    budgets: list[ReactBudget] = []

    def _restore(counters: Any) -> ReactBudget:
        budget = ReactBudget(max_llm_calls=10, deadline_s=90.0)
        budget.steps = 1
        budgets.append(budget)
        return budget

    node = make_act_node(gateway=_StubGateway(), restore_budget=_restore)
    action = SolveAction(reason="проверяю", tool="validate_sql", arguments={"sql": _VALID_SQL})
    state = {
        "solve": SolveState(pending_action=action),
        "user_id": "tester",
        "trace_id": "trace-unknown-tool",
        "permissions": {"orders": ["*"]},
        "rewritten_question": "Заказы?",
    }

    update = node(state)

    solve = update["solve"]
    if not isinstance(solve, SolveState):
        solve = SolveState.model_validate(solve)
    assert solve.status is None
    assert solve.pending_action is None
    assert solve.counters.sql_failures == 0
    assert solve.counters.m1_failures == 0
    assert solve.history[-1].error_class == ERROR_UNKNOWN_TOOL
    assert budgets[-1].sql_failures == 0
    assert budgets[-1].m1_failures == 0


def test_fanout_case_error_is_observation_for_safe_repair(tmp_path: Path) -> None:
    seen: list[str] = []

    def bad_validate(calls):
        return tool_response("validate_sql", {"sql": _GUARD_BAD_SQL})

    def good_validate(calls):
        content = calls[-1]["messages"][-1]["content"]
        seen.append(content)
        assert "fan-out" in content
        return tool_response("validate_sql", {"sql": _GUARD_OK_SQL})

    def execute(calls):
        return tool_response("execute_query", {"sql": _GUARD_OK_SQL})

    def finish(calls):
        return tool_response("finish", {"summary": "Сумма по позициям."})

    store = FakePermissionStore(
        tables={"orders": ("*",), "order_items": ("*",)},
        catalog=frozenset({"orders", "order_items"}),
        columns={
            "orders": ("id", "customer_id", "total", "status"),
            "order_items": ("id", "order_id", "qty"),
        },
    )
    container, llm, _tracer, _cost = _build(
        tmp_path,
        [bad_validate, good_validate, execute, finish],
        store=store,
        graph=_guard_graph(),
    )

    result = container.answer_question.run(
        "Сумма по позициям?", user_id="tester", thread_id="guard"
    )

    assert result.outcome == "done"
    assert len(llm.calls) == 4
    assert len(seen) == 1
    solve = _solve(result)
    assert solve.history[0].error_class == "sql_validation_failed"
    assert solve.counters.sql_failures == 0
    assert result.answer is not None
    assert "SUM(order_items.qty)" in (result.answer["sql"] or "")
