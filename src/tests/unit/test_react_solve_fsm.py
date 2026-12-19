"""Юнит-тесты целевого FSM solve + ReAct-подграфа (S11005, Tasks 1–2).

Без БД/реального LLM/Docker: `build_target_fsm` из composition собирается на
фейках; MemorySaver для checkpointer. Проверяются макро-маршрут и терминалы,
скриптованный ReAct-эпизод (наблюдение влияет на действие), M1, капы/дедлайн/₽,
ACL-deny → немедленный degrade, finish-гейт, трасса solve.step/solve.tool и
отсутствие старых узлов/AGENT_MODE в целевом графе.
"""

from __future__ import annotations

import json
from pathlib import Path

from langgraph.checkpoint.memory import MemorySaver
from pydantic import SecretStr

from tests.unit.fakes import FakeExecutor, FakePermissionStore, RecordingTracer
from tests.unit.react_fakes import (
    FakeBudgetGuard,
    FakeClock,
    FakeGraphStore,
    FakeSnapshotStore,
    FakeVectorStore,
    ScriptedLLM,
    make_schema_snapshot,
    text_response,
    tool_response,
)
from text_to_sql_agent.application.ports.tracer import (
    EVENT_SOLVE_STEP,
    EVENT_SOLVE_TOOL,
    PAYLOAD_M1_FAILURES,
    PAYLOAD_NODE,
    PAYLOAD_REMAINING_LLM_CALLS,
    PAYLOAD_REMAINING_RUB,
    PAYLOAD_ROLE,
    PAYLOAD_ROUTE,
    PAYLOAD_STATUS,
    PAYLOAD_STEP,
    PAYLOAD_TOOL,
    ROUTE_BUDGET_STOP,
    ROUTE_DEGRADE,
    ROUTE_RETRY,
    TOOL_STATUS_DENIED,
)
from text_to_sql_agent.application.services.clarify_contract import (
    CLARIFY_ROUNDS_EXHAUSTED_CLASS,
    MAX_CLARIFY_ROUNDS,
)
from text_to_sql_agent.application.services.initial_state import initial_state
from text_to_sql_agent.application.services.react_solve_nodes import (
    INTERPRET_INCOMPLETE_NOTE,
)
from text_to_sql_agent.composition.react_runtime import build_target_fsm
from text_to_sql_agent.config.settings import Settings
from text_to_sql_agent.domain.solve import SolveState, SolveStatus
from text_to_sql_agent.orchestration.react_graph import build_solve_subgraph

_LEGACY_NODES = {
    "plan_joins",
    "build_skeleton",
    "plan_query",
    "generate_sql",
    "generate_step_sql",
    "validate_sql",
    "check_cost",
    "execute_sql",
    "merge_results",
    "compact_result",
    "diagnose_error",
    "degrade",
    "interpret_result",
}
_TARGET_MODULES = (
    "orchestration/react_graph.py",
    "orchestration/react_routing.py",
    "application/services/react_solve_nodes.py",
)


def _settings(
    tmp_path: Path,
    *,
    max_llm_calls: int = 10,
    deadline_s: float = 90.0,
) -> Settings:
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
        postgres_dsn="postgresql://postgres:pw@127.0.0.1:5432/agent",
        business_postgres_dsn="postgresql://postgres:pw@127.0.0.1:5433/business",
        agent_ro_dsn="postgresql://agent_ro:pw@127.0.0.1:5433/business",
        agent_trace_dsn="postgresql://agent_trace:pw@127.0.0.1:5432/agent",
        valkey_url="redis://127.0.0.1:6379/0",
        neo4j_uri="bolt://127.0.0.1:7687",
        neo4j_user="neo4j",
        neo4j_password=SecretStr("pw"),
        agent_ro_password=SecretStr("agent_ro"),
        agent_planner_password=SecretStr("agent_planner"),
        agent_trace_password=SecretStr("agent_trace"),
        registry_writer_password=SecretStr("registry_writer"),
        trace_jsonl_path=tmp_path / "trace.jsonl",
        trace_db_enabled=False,
        fsm_max_llm_calls=max_llm_calls,
        fsm_deadline_s=deadline_s,
    )


def _build(
    tmp_path: Path,
    llm: ScriptedLLM,
    *,
    permission_store: FakePermissionStore | None = None,
    snapshot_store: FakeSnapshotStore | None = None,
    graph_store: FakeGraphStore | None = None,
    executor: FakeExecutor | None = None,
    budget_guard: FakeBudgetGuard | None = None,
    max_llm_calls: int = 10,
    deadline_s: float = 90.0,
    clock: FakeClock | None = None,
    handlers=None,
):
    tracer = RecordingTracer()
    runtime = build_target_fsm(
        settings=_settings(tmp_path, max_llm_calls=max_llm_calls, deadline_s=deadline_s),
        permission_store=permission_store or FakePermissionStore(),
        snapshot_store=snapshot_store or FakeSnapshotStore(make_schema_snapshot()),
        vector_store=FakeVectorStore(),
        graph_store=graph_store or FakeGraphStore(),
        executor=executor or FakeExecutor(),
        llm=llm,
        budget_guard=budget_guard,
        tracer=tracer,
        checkpointer=MemorySaver(),
        clock=clock,
        handlers=handlers,
    )
    return runtime, tracer


def _invoke(runtime, *, user_id: str = "analyst", **extra_state):
    state = initial_state("Сколько заказов?", user_id, trace_id="trace-1")
    state.update(extra_state)
    return runtime.app.invoke(
        state,
        config={"configurable": {"thread_id": "thread-1"}, "recursion_limit": 60},
    )


def _solve(result) -> SolveState:
    raw = result["solve"]
    return raw if isinstance(raw, SolveState) else SolveState.model_validate(raw)


def test_target_graph_shape_and_no_legacy_nodes(tmp_path: Path) -> None:
    runtime, _tracer = _build(tmp_path, ScriptedLLM())
    nodes = set(runtime.app.get_graph().nodes)
    assert {
        "resolve_access",
        "clarify",
        "solve",
        "interpret",
        "terminal_done",
        "terminal_degrade",
        "terminal_budget_stop",
        "terminal_clarification",
        "terminal_rejected",
        "terminal_fail",
    } <= nodes
    assert nodes.isdisjoint(_LEGACY_NODES)

    subgraph = build_solve_subgraph(reason_node=lambda _state: {}, act_node=lambda _state: {})
    sub_nodes = set(subgraph.get_graph().nodes)
    assert {"reason", "act"} <= sub_nodes

    src_root = Path(__file__).resolve().parents[2]
    for relative in _TARGET_MODULES:
        source = (src_root / "text_to_sql_agent" / relative).read_text(encoding="utf-8")
        assert "AGENT_MODE" not in source


def test_resolve_access_rejects_missing_identity(tmp_path: Path) -> None:
    llm = ScriptedLLM()
    runtime, _tracer = _build(tmp_path, llm)

    result = _invoke(runtime, user_id="")

    assert result["outcome"] == "rejected"
    assert llm.calls == []
    assert result["error"]["class"] == "identity_missing"


def test_clarify_branch_is_skipped_by_default_and_exhaustion_is_terminal(
    tmp_path: Path,
) -> None:
    llm = ScriptedLLM([tool_response("inspect_schema", {"tables": ["orders"]})])
    runtime, _tracer = _build(tmp_path, llm, max_llm_calls=1)

    skipped = _invoke(runtime)

    assert skipped["outcome"] == "budget_stop"
    assert skipped["incomplete"] is True
    assert "clarify" in skipped["visited_nodes"]
    assert "reason" in skipped["visited_nodes"]
    assert "act" in skipped["visited_nodes"]

    llm2 = ScriptedLLM()
    runtime2, _tracer2 = _build(tmp_path, llm2)
    clarified = _invoke(
        runtime2,
        clarify_question="Уточните период",
        clarify_rounds=MAX_CLARIFY_ROUNDS,
    )
    assert clarified["outcome"] == "clarification"
    assert clarified["error"]["class"] == CLARIFY_ROUNDS_EXHAUSTED_CLASS
    assert llm2.calls == []


def test_react_happy_path_observation_influences_next_action(tmp_path: Path) -> None:
    seen_users: list[str] = []

    def inspect_step(calls):
        seen_users.append(calls[-1]["messages"][-1]["content"])
        return tool_response("inspect_schema", {"tables": ["orders"]})

    def validate_step(calls):
        content = calls[-1]["messages"][-1]["content"]
        seen_users.append(content)
        assert "Наблюдений пока нет" not in content
        return tool_response("validate_sql", {"sql": "SELECT id FROM orders"})

    def execute_step(calls):
        content = calls[-1]["messages"][-1]["content"]
        seen_users.append(content)
        assert "LIMIT 1000" in content
        return tool_response("execute_query", {"sql": "SELECT id FROM orders"})

    def finish_step(calls):
        seen_users.append(calls[-1]["messages"][-1]["content"])
        return tool_response("finish", {"summary": "найдено заказов"})

    llm = ScriptedLLM([inspect_step, validate_step, execute_step, finish_step])
    executor = FakeExecutor()
    runtime, tracer = _build(tmp_path, llm, executor=executor)

    result = _invoke(runtime)

    assert result["outcome"] == "done"
    assert len(llm.calls) == 4
    assert len(llm.calls[0]["tools"]) == 8
    assert all(call["role"] == "mid" for call in llm.calls)
    assert "Наблюдений пока нет" in seen_users[0]
    assert "inspect_schema" in seen_users[1] and "orders" in seen_users[1]
    assert "LIMIT 1000" in seen_users[2]
    assert "execute_query" in seen_users[3]

    assert len(executor.requests) == 1
    assert "LIMIT 1000" in executor.requests[0].sql
    assert executor.ctxs[0].scope == {"tables": ["customers", "orders"]}

    final_answer = result["final_answer"]
    assert final_answer["text"] == "найдено заказов"
    assert "LIMIT 1000" in final_answer["sql"]
    assert final_answer["row_count"] == 1
    assert final_answer["truncated"] is False
    assert final_answer["incomplete"] is False

    solve = _solve(result)
    assert solve.status is SolveStatus.FINISH
    assert solve.final is not None
    assert solve.final.summary == "найдено заказов"
    assert solve.final.row_count == 1
    assert solve.counters.steps == 4
    assert solve.counters.llm_calls == 4
    assert solve.counters.tool_calls == 4
    assert solve.counters.m1_failures == 0
    assert len(solve.history) == 4
    assert solve.artifact is not None
    assert solve.artifact.execution is not None
    assert solve.artifact.execution.sql == solve.artifact.validated_sql

    events = tracer.events
    names = tracer.names()
    assert names.count(EVENT_SOLVE_STEP) == 8
    assert names.count(EVENT_SOLVE_TOOL) == 4
    step_payloads = [e.payload for e in events if e.event == EVENT_SOLVE_STEP]
    for payload in step_payloads:
        assert {
            PAYLOAD_NODE,
            PAYLOAD_STEP,
            PAYLOAD_ROUTE,
            PAYLOAD_STATUS,
            PAYLOAD_M1_FAILURES,
            PAYLOAD_REMAINING_LLM_CALLS,
            PAYLOAD_REMAINING_RUB,
        } <= set(payload)
    assert PAYLOAD_TOOL in step_payloads[0] and PAYLOAD_ROLE in step_payloads[0]
    serialized = json.dumps([e.payload for e in events], ensure_ascii=False, default=str)
    for forbidden in ("SELECT", "orders", "найдено", "LIMIT"):
        assert forbidden not in serialized


def test_m1_invalid_action_retries_then_exhausts(tmp_path: Path) -> None:
    llm = ScriptedLLM(
        [
            text_response("нет действия"),
            tool_response("inspect_schema", {"tables": ["orders"]}),
        ]
    )
    runtime, _tracer = _build(tmp_path, llm, max_llm_calls=2)

    retried = _invoke(runtime)

    assert retried["outcome"] == "budget_stop"
    assert retried["incomplete"] is True
    solve = _solve(retried)
    assert solve.counters.m1_failures == 1
    assert solve.counters.llm_calls == 2
    assert solve.history[0].error_class == "no_tool_call"
    assert [call["role"] for call in llm.calls] == ["mid", "mid"]

    llm2 = ScriptedLLM([text_response(), text_response(), text_response()])
    runtime2, tracer2 = _build(tmp_path, llm2, max_llm_calls=10)
    exhausted = _invoke(runtime2)

    assert exhausted["outcome"] == "degrade"
    assert len(llm2.calls) == 3
    solve2 = _solve(exhausted)
    assert solve2.counters.m1_failures == 3
    assert solve2.status is SolveStatus.DEGRADE
    routes = [
        event.payload[PAYLOAD_ROUTE] for event in tracer2.events if event.event == EVENT_SOLVE_STEP
    ]
    assert routes == [ROUTE_RETRY, ROUTE_RETRY, ROUTE_DEGRADE]


def test_cap_llm_calls_stops_after_single_tool_with_incomplete(tmp_path: Path) -> None:
    llm = ScriptedLLM([tool_response("inspect_schema", {"tables": ["orders"]})])
    runtime, tracer = _build(tmp_path, llm, max_llm_calls=1)

    result = _invoke(runtime)

    assert result["outcome"] == "budget_stop"
    assert result["incomplete"] is True
    assert len(llm.calls) == 1
    solve = _solve(result)
    assert solve.counters.steps == 1
    assert solve.counters.tool_calls == 1
    assert solve.status is SolveStatus.BUDGET_STOP
    last_step = [event.payload for event in tracer.events if event.event == EVENT_SOLVE_STEP][-1]
    assert last_step[PAYLOAD_ROUTE] == ROUTE_BUDGET_STOP


def test_rub_budget_exhausted_stops_before_llm(tmp_path: Path) -> None:
    llm = ScriptedLLM([tool_response("inspect_schema", {"tables": []})])
    runtime, _tracer = _build(tmp_path, llm, budget_guard=FakeBudgetGuard(remaining=0.0))

    result = _invoke(runtime)

    assert result["outcome"] == "budget_stop"
    assert result["incomplete"] is True
    assert llm.calls == []


def test_deadline_exceeded_inside_tool_call_stops_with_budget_stop(tmp_path: Path) -> None:
    clock = FakeClock()

    def slow_reason(_calls):
        clock.advance(11.0)
        return tool_response("inspect_schema", {"tables": ["orders"]})

    llm = ScriptedLLM([slow_reason])
    runtime, tracer = _build(tmp_path, llm, deadline_s=10.0, clock=clock)

    result = _invoke(runtime)

    assert result["outcome"] == "budget_stop"
    assert result["incomplete"] is True
    assert len(llm.calls) == 1
    solve = _solve(result)
    assert solve.status is SolveStatus.BUDGET_STOP
    tool_events = [event for event in tracer.events if event.event == EVENT_SOLVE_TOOL]
    assert tool_events[-1].payload["error_class"] == "deadline_exceeded"


def test_acl_deny_degrades_immediately_without_retry(tmp_path: Path) -> None:
    permission_store = FakePermissionStore(
        tables={"orders": ("*",)},
        catalog=frozenset({"orders", "customers"}),
    )
    llm = ScriptedLLM([tool_response("validate_sql", {"sql": "SELECT id FROM customers"})])
    executor = FakeExecutor()
    runtime, tracer = _build(tmp_path, llm, permission_store=permission_store, executor=executor)

    result = _invoke(runtime)

    assert result["outcome"] == "degrade"
    assert len(llm.calls) == 1
    assert executor.requests == []
    solve = _solve(result)
    assert solve.status is SolveStatus.DEGRADE
    tool_events = [event for event in tracer.events if event.event == EVENT_SOLVE_TOOL]
    assert len(tool_events) == 1
    assert tool_events[0].payload["status"] == TOOL_STATUS_DENIED
    assert tool_events[0].payload["policy_denied"] is True


def test_finish_gate_rejects_until_validated_and_executed(tmp_path: Path) -> None:
    llm = ScriptedLLM(
        [
            tool_response("finish", {"summary": "рано"}),
            tool_response("validate_sql", {"sql": "SELECT id FROM orders"}),
            tool_response("finish", {"summary": "рано 2"}),
            tool_response("execute_query", {"sql": "SELECT id FROM orders"}),
            tool_response("finish", {"summary": "итог"}),
        ]
    )
    runtime, _tracer = _build(tmp_path, llm)

    result = _invoke(runtime)

    assert result["outcome"] == "done"
    assert len(llm.calls) == 5
    solve = _solve(result)
    assert solve.counters.tool_calls == 5
    finish_errors = [
        observation
        for observation in solve.history
        if observation.tool == "finish" and not observation.ok
    ]
    assert len(finish_errors) == 2
    assert all(item.error_class == "finish_gate_failed" for item in finish_errors)
    assert solve.counters.m1_failures == 2
    assert solve.final is not None and solve.final.summary == "итог"
    assert solve.final.row_count == 1
    assert solve.final.truncated is False
    assert solve.final.incomplete is False
    assert result["final_answer"]["text"] == "итог"


def test_finish_summary_guard_exhaustion_degrades_by_m1(tmp_path: Path) -> None:
    # S11012: новый summary-guard finish — ретраибельный finish_gate_failed;
    # три схемных summary подряд после успешного execute → degrade, не цикл.
    llm = ScriptedLLM(
        [
            tool_response("execute_query", {"sql": "SELECT id FROM orders"}),
            *[
                tool_response("finish", {"summary": "В таблице orders есть строки."})
                for _ in range(3)
            ],
        ]
    )
    runtime, _tracer = _build(tmp_path, llm)

    result = _invoke(runtime)

    assert result["outcome"] == "degrade"
    assert result["incomplete"] is True
    solve = _solve(result)
    assert solve.counters.m1_failures == 3
    assert solve.status is SolveStatus.DEGRADE
    finish_errors = [
        observation
        for observation in solve.history
        if observation.tool == "finish" and not observation.ok
    ]
    assert len(finish_errors) == 3
    assert all(item.payload == {"issues": ["summary:schema_mention"]} for item in finish_errors)
    assert result["final_answer"]["sql"] is None


def test_finish_sql_arg_mismatch_after_execute_exhausts_m1(tmp_path: Path) -> None:
    # S11012/q03-подобный сценарий: final исполнен, но модель передаёт в finish
    # свой SQL без LIMIT — ретраибельный sql:mismatch с адресной подсказкой;
    # три отказа подряд исчерпывают M1 → degrade, гейт не ослаблен.
    llm = ScriptedLLM(
        [
            tool_response("execute_query", {"sql": "SELECT id FROM orders"}),
            *[
                tool_response(
                    "finish",
                    {"summary": "Заказы получены.", "sql": "SELECT id FROM orders"},
                )
                for _ in range(3)
            ],
        ]
    )
    runtime, _tracer = _build(tmp_path, llm)

    result = _invoke(runtime)

    assert result["outcome"] == "degrade"
    solve = _solve(result)
    assert solve.counters.m1_failures == 3
    finish_errors = [
        observation
        for observation in solve.history
        if observation.tool == "finish" and not observation.ok
    ]
    assert len(finish_errors) == 3
    assert all(item.payload == {"issues": ["sql:mismatch"]} for item in finish_errors)
    assert all("оставь sql пустым" in (item.message or "") for item in finish_errors)


def test_finish_gate_exhaustion_degrades_by_m1(tmp_path: Path) -> None:
    # S11010/R5: отказ finish-гейта учитывается в M1; три невалидных finish
    # подряд → degrade (incomplete=True), а не бесконечный цикл до LLM-капа.
    llm = ScriptedLLM([tool_response("finish", {"summary": "рано"}) for _ in range(3)])
    runtime, _tracer = _build(tmp_path, llm)

    result = _invoke(runtime)

    assert result["outcome"] == "degrade"
    assert result["incomplete"] is True
    assert len(llm.calls) == 3
    assert [call["role"] for call in llm.calls] == ["mid", "mid", "strong"]
    solve = _solve(result)
    assert solve.counters.m1_failures == 3
    assert solve.status is SolveStatus.DEGRADE
    assert result["final_answer"]["sql"] is None
    assert result["final_answer"]["incomplete"] is True
    assert result["final_answer"]["cause"] == "technical"


def test_finish_gate_m1_failure_prefers_budget_stop_on_cap(tmp_path: Path) -> None:
    # S11010/R5: если вместе с отказом finish исчерпан кап LLM-вызовов,
    # приоритет — budget_stop с incomplete=True, а не degrade.
    llm = ScriptedLLM([tool_response("finish", {"summary": "рано"}) for _ in range(3)])
    runtime, _tracer = _build(tmp_path, llm, max_llm_calls=3)

    result = _invoke(runtime)

    assert result["outcome"] == "budget_stop"
    assert result["incomplete"] is True
    assert len(llm.calls) == 3
    solve = _solve(result)
    assert solve.counters.m1_failures == 3
    assert solve.status is SolveStatus.BUDGET_STOP
    assert result["final_answer"]["sql"] is None
    assert result["final_answer"]["incomplete"] is True
    assert result["final_answer"]["cause"] == "budget"


def test_non_retryable_tool_failure_degrades(tmp_path: Path) -> None:
    llm = ScriptedLLM([tool_response("inspect_schema", {"tables": ["orders"]})])
    runtime, _tracer = _build(tmp_path, llm, snapshot_store=FakeSnapshotStore(None))

    result = _invoke(runtime)

    assert result["outcome"] == "degrade"
    assert len(llm.calls) == 1
    solve = _solve(result)
    assert solve.history[-1].error_class == "schema_snapshot_missing"
    assert solve.status is SolveStatus.DEGRADE


def test_long_sql_crosses_payload_limit_and_stays_consistent(tmp_path: Path) -> None:
    # Critical fix S11005: payload наблюдения обрезается 4000 символов, а SQL
    # может быть до 20 000 — полный артефакт/финал идут внутренним каналом.
    long_sql = "SELECT id FROM orders WHERE " + " AND ".join(
        f"total >= {index}" for index in range(420)
    )
    assert 4000 < len(long_sql) < 20000
    llm = ScriptedLLM(
        [
            tool_response("validate_sql", {"sql": long_sql}),
            tool_response("execute_query", {"sql": long_sql}),
            tool_response("finish", {"summary": "длинный запрос исполнен"}),
        ]
    )
    executor = FakeExecutor()
    runtime, _tracer = _build(tmp_path, llm, executor=executor)

    result = _invoke(runtime)

    assert result["outcome"] == "done"
    solve = _solve(result)
    assert solve.artifact is not None
    assert solve.artifact.validated_sql is not None
    assert len(solve.artifact.validated_sql) > 4000
    assert solve.artifact.execution is not None
    assert solve.artifact.execution.sql == solve.artifact.validated_sql
    assert solve.final is not None
    assert solve.final.sql == solve.artifact.validated_sql
    assert solve.final.row_count == 1
    assert solve.final.truncated is False
    assert solve.final.incomplete is False
    assert result["final_answer"]["sql"] == solve.artifact.validated_sql
    assert len(result["final_answer"]["sql"]) > 4000
    assert solve.history[0].truncated is True  # payload обрезан, артефакт — нет
    assert solve.history[0].artifact is None and solve.history[0].final is None
    serialized_history = json.dumps(
        [item.model_dump(mode="json") for item in solve.history],
        ensure_ascii=False,
    )
    # BL-104/п.1: exclude=True подтверждается отсутствием ключей в model_dump
    # каждого наблюдения (в payload finish ключ "final" — легальный JSON ответа;
    # старая проверка экранированных кавычек была тавтологией).
    assert '"artifact"' not in serialized_history
    assert all(
        "artifact" not in item and "final" not in item
        for item in (observation.model_dump() for observation in solve.history)
    )


def test_validate_success_without_typed_artifact_degrades(tmp_path: Path) -> None:
    # BL-104/п.2: handler вернул ok=True, но без типизированного artifact →
    # кодовый гейт не доверяет пустому каналу → degrade (не пустой артефакт).
    from text_to_sql_agent.domain.solve import ToolObservation

    def ok_without_artifact(_args, _context):
        return ToolObservation(ok=True, tool="validate_sql", payload={"outcome": "ok"})

    llm = ScriptedLLM([tool_response("validate_sql", {"sql": "SELECT id FROM orders"})])
    runtime, _tracer = _build(tmp_path, llm, handlers={"validate_sql": ok_without_artifact})

    result = _invoke(runtime)

    assert result["outcome"] == "degrade"
    solve = _solve(result)
    assert solve.status is SolveStatus.DEGRADE
    assert solve.artifact is None
    assert result["final_answer"]["sql"] is None
    assert result["final_answer"]["cause"] == "technical"


def test_finish_success_without_typed_final_degrades(tmp_path: Path) -> None:
    # BL-104/п.2: finish вернул ok=True без типизированного final → degrade
    from text_to_sql_agent.domain.solve import ToolObservation

    def ok_without_final(_args, _context):
        return ToolObservation(ok=True, tool="finish", payload={"final": {"summary": "итог"}})

    llm = ScriptedLLM([tool_response("finish", {"summary": "итог"})])
    runtime, _tracer = _build(tmp_path, llm, handlers={"finish": ok_without_final})

    result = _invoke(runtime)

    assert result["outcome"] == "degrade"
    solve = _solve(result)
    assert solve.status is SolveStatus.DEGRADE
    assert solve.final is None
    assert result["final_answer"]["sql"] is None


def test_truncated_execution_result_propagates_flags_to_final(tmp_path: Path) -> None:
    from text_to_sql_agent.application.ports.sql_executor import QueryResult

    llm = ScriptedLLM(
        [
            tool_response("validate_sql", {"sql": "SELECT id FROM orders"}),
            tool_response("execute_query", {"sql": "SELECT id FROM orders"}),
            tool_response("finish", {"summary": "первые строки"}),
        ]
    )
    executor = FakeExecutor(
        result=QueryResult(columns=["id"], rows=[{"id": 1}], row_count=1, truncated=True)
    )
    runtime, _tracer = _build(tmp_path, llm, executor=executor)

    result = _invoke(runtime)

    assert result["outcome"] == "done"
    assert result["truncated"] is True
    assert result["incomplete"] is True
    solve = _solve(result)
    assert solve.final is not None
    assert solve.final.truncated is True and solve.final.incomplete is True
    assert result["final_answer"]["truncated"] is True
    assert result["final_answer"]["incomplete"] is True
    assert result["final_answer"]["text"] == f"первые строки {INTERPRET_INCOMPLETE_NOTE}"


def test_resolved_empty_permissions_are_empty_world_not_identity_failure(
    tmp_path: Path,
) -> None:
    permission_store = FakePermissionStore(tables={}, catalog=frozenset())
    llm = ScriptedLLM([tool_response("inspect_schema", {"tables": []})])
    runtime, _tracer = _build(tmp_path, llm, permission_store=permission_store, max_llm_calls=1)

    result = _invoke(runtime)

    solve = _solve(result)
    observation = solve.history[-1]
    assert observation.ok is True
    assert observation.tool == "inspect_schema"
    assert observation.error_class != "permission_denied"
    assert observation.payload is not None
    assert observation.payload["tables"] == []
    assert solve.counters.tool_calls == 1
    assert result["outcome"] == "budget_stop"


def test_m1_third_attempt_escalates_to_strong_role(tmp_path: Path) -> None:
    llm = ScriptedLLM(
        [
            text_response(),
            text_response(),
            tool_response("inspect_schema", {"tables": ["orders"]}),
        ]
    )
    runtime, _tracer = _build(tmp_path, llm, max_llm_calls=3)

    result = _invoke(runtime)

    # Третья попытка — strong и завершает прогон единственным tool-вызовом
    # (кап 3: после него новый reason не стартует — budget_stop).
    assert [call["role"] for call in llm.calls] == ["mid", "mid", "strong"]
    solve = _solve(result)
    assert solve.counters.m1_failures == 2
    assert result["outcome"] == "budget_stop"


def test_m1_escalation_denied_when_reserve_not_covered(tmp_path: Path) -> None:
    llm = ScriptedLLM(
        [
            text_response(),
            text_response(),
            tool_response("inspect_schema", {"tables": ["orders"]}),
        ]
    )
    runtime, tracer = _build(
        tmp_path, llm, max_llm_calls=5, budget_guard=FakeBudgetGuard(remaining=0.6)
    )

    result = _invoke(runtime)

    assert result["outcome"] == "degrade"
    assert result["incomplete"] is True
    assert [call["role"] for call in llm.calls] == ["mid", "mid"]
    solve = _solve(result)
    assert solve.status is SolveStatus.DEGRADE
    assert solve.counters.m1_failures == 2
    assert result["final_answer"]["incomplete"] is True
    assert result["final_answer"]["cause"] == "technical"
    last_step = [e.payload for e in tracer.events if e.event == EVENT_SOLVE_STEP][-1]
    assert last_step[PAYLOAD_ROUTE] == ROUTE_DEGRADE
    assert last_step["error_class"] == "escalation_denied"


def test_react_budget_restore_preserves_counters_and_deadline() -> None:
    from text_to_sql_agent.application.services.react_budget import ReactBudget

    clock = FakeClock()
    budget = ReactBudget.restore(
        {
            "steps": 2,
            "llm_calls": 2,
            "tool_calls": 1,
            "m1_failures": 1,
            "elapsed_s": 5.0,
        },
        max_llm_calls=5,
        deadline_s=10.0,
        clock=clock,
    )

    assert budget.steps == 2
    assert budget.llm_calls == 2
    assert budget.tool_calls == 1
    assert budget.m1_failures == 1
    assert budget.remaining_llm_calls() == 3
    assert budget.counters()["elapsed_s"] == 5.0
    clock.advance(6.0)
    assert budget.exhausted_reason() == "deadline"
