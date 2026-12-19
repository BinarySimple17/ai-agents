"""Белый список SSE-кадра `step` (S58/feat-033, Task 2; rulings Q1/Q4).

Проекция — по ключам: `user_id`, `detail`, промпты, `model`/токены, сырые
ошибки и чужие таблицы не могут протечь даже при расширении payload событий.
"""

from __future__ import annotations

from typing import Any

import pytest

from text_to_sql_agent.application.ports.tracer import (
    EVENT_DIAGNOSE_VERDICT,
    EVENT_EXECUTE_PROBE,
    EVENT_GENERATE_SQL_VERDICT,
    EVENT_GRAPH_NODE,
    EVENT_GRAPH_NODE_EXIT,
    EVENT_LLM_COMPLETE,
    EVENT_PLAN_JOINS_VERDICT,
    EVENT_SKELETON_BUILT,
    EVENT_SOLVE_STEP,
    EVENT_SOLVE_TOOL,
    EVENT_VALIDATE_SQL_VERDICT,
)
from text_to_sql_agent.composition.run_events import STEP_KEYS, build_step_event
from text_to_sql_agent.domain.entities import Trace

_FORBIDDEN_KEYS = {
    "user_id",
    "detail",
    "prompt",
    "message",
    "model",
    "tokens_in",
    "tokens_out",
    "sql",
    "answer",
    "question",
    "rows",
    "arguments",
    "args",
    "role",
    "policy_denied",
}


def _step(event: str, payload: dict[str, Any]) -> dict[str, Any] | None:
    return build_step_event(Trace(event=event, payload=payload))


def test_enter_frame_is_minimal() -> None:
    step = _step(EVENT_GRAPH_NODE, {"node": "plan_joins"})
    assert step == {"node": "plan_joins", "phase": "enter"}


def test_exit_frame_carries_timing_attempt_and_exit_kind() -> None:
    step = _step(
        EVENT_GRAPH_NODE_EXIT,
        {
            "node": "generate_sql",
            "latency_ms": 1234,
            "retry_count": 2,
            "exit_kind": "ok",
            "detail": "внутренняя деталь",
            "user_id": "u_analyst",
            "prompt": "сырой промпт",
        },
    )
    assert step == {
        "node": "generate_sql",
        "phase": "exit",
        "duration_ms": 1234,
        "attempt": 2,
        "verdict": "ok",
    }


def test_plan_joins_verdict_keeps_only_acl_tables() -> None:
    step = _step(
        EVENT_PLAN_JOINS_VERDICT,
        {
            "user_id": "u_analyst",
            "outcome": "plan",
            "graph_version": 7,
            "candidate_tables": ["employees", "departments"],
            "hit_edge_ids": ["employees.department_id→departments"],
            "forbidden_tables": ["salaries"],
        },
    )
    assert step == {
        "node": "plan_joins",
        "verdict": "plan",
        "tables": [
            {"name": "employees", "rows": None},
            {"name": "departments", "rows": None},
        ],
    }


def test_probe_carries_per_table_rows() -> None:
    step = _step(
        EVENT_EXECUTE_PROBE,
        {
            "user_id": "u_analyst",
            "tables": ["employees"],
            "counts": {"employees": 0, "departments": 3},
            "verdict": "lost_join",
        },
    )
    assert step == {
        "node": "execute_sql",
        "verdict": "lost_join",
        "tables": [
            {"name": "departments", "rows": 3},
            {"name": "employees", "rows": 0},
        ],
    }


@pytest.mark.parametrize(
    ("event", "payload", "verdict"),
    [
        (EVENT_VALIDATE_SQL_VERDICT, {"outcome": "ok", "issues": 0}, "ok"),
        (
            EVENT_DIAGNOSE_VERDICT,
            {"error_class": "hallucination", "retry_futile": True},
            "hallucination",
        ),
        (EVENT_GENERATE_SQL_VERDICT, {"outcome": "sql", "tables": 3}, "sql"),
    ],
)
def test_verdict_events_project_status_without_raw_text(
    event: str, payload: dict[str, Any], verdict: str
) -> None:
    step = _step(event, {**payload, "user_id": "u_analyst", "detail": "raw"})
    assert step is not None
    assert step["verdict"] == verdict
    assert "user_id" not in step and "detail" not in step


def test_skeleton_built_projects_tables_and_edge_pairs_only() -> None:
    step = _step(
        EVENT_SKELETON_BUILT,
        {
            "tables": ["employees", "departments"],
            "join_edges": [
                {
                    "from": "employees",
                    "to": "departments",
                    "from_columns": ["department_id"],
                    "to_columns": ["id"],
                    "join_operator": "=",
                }
            ],
        },
    )
    assert step == {
        "node": "build_skeleton",
        "tables": [
            {"name": "employees", "rows": None},
            {"name": "departments", "rows": None},
        ],
        "join_edges": [{"from": "employees", "to": "departments"}],
    }


def test_llm_complete_projects_cost_only() -> None:
    step = _step(
        EVENT_LLM_COMPLETE,
        {
            "role": "mid",
            "model": "gpt-secret",
            "tokens_in": 100,
            "tokens_out": 50,
            "cost_rub": 0.0123,
            "prompt": "текст",
        },
    )
    assert step == {"cost_rub": 0.0123}


def test_solve_step_projects_whitelist_fact_frame_without_phase() -> None:
    step = _step(
        EVENT_SOLVE_STEP,
        {
            "node": "act",
            "step": 3,
            "route": "finish",
            "status": "ok",
            "latency_ms": 42,
            "tool": "finish",
            "role": "mid",
            "error_class": "finish_gate_failed",
            "remaining_llm_calls": 7,
            "remaining_rub": 1.25,
            "m1_failures": 1,
            "sql_failures": 2,
            "truncated": True,
            "user_id": "u_analyst",
            "sql": "SELECT id FROM orders",
            "rows": [{"id": 1}],
            "prompt": "сырой промпт",
            "answer": "ответ",
        },
    )
    assert step == {
        "node": "act",
        "duration_ms": 42,
        "verdict": "finish",
        "tool": "finish",
        "step": 3,
        "error_class": "finish_gate_failed",
        "remaining_llm_calls": 7,
        "remaining_rub": 1.25,
    }
    assert "phase" not in step  # кадр-факт; enter/exit дают graph.node/exit


def test_solve_step_requires_node_and_solve_tool_is_not_projected() -> None:
    assert _step(EVENT_SOLVE_STEP, {"route": "act", "sql": "SELECT 1"}) is None
    assert _step(EVENT_SOLVE_STEP, {"node": "", "route": "act"}) is None
    assert (
        _step(
            EVENT_SOLVE_TOOL,
            {"tool": "finish", "status": "ok", "step": 1, "sql": "SELECT 1"},
        )
        is None
    )


@pytest.mark.parametrize(
    "event",
    [
        "plan_joins.unavailable",
        "validate_sql.unavailable",
        "llm.retry",
        "sql.query",
        "some.future.event",
    ],
)
def test_foreign_events_are_dropped(event: str) -> None:
    assert _step(event, {"node": "plan_joins", "detail": "cбой"}) is None


def test_malformed_traces_are_dropped() -> None:
    class _TraceLike:
        def __init__(self, event: Any, payload: Any) -> None:
            self.event = event
            self.payload = payload

    assert build_step_event(object()) is None
    assert build_step_event(_TraceLike(EVENT_GRAPH_NODE, None)) is None
    assert build_step_event(_TraceLike(EVENT_GRAPH_NODE, ["node"])) is None
    assert _step(EVENT_GRAPH_NODE, {"node": ""}) is None
    assert _step(EVENT_GRAPH_NODE_EXIT, {"node": "plan_joins"}) == {
        "node": "plan_joins",
        "phase": "exit",
    }


def test_every_step_stays_inside_whitelist() -> None:
    traces = [
        _step(EVENT_GRAPH_NODE, {"node": "resolve_access"}),
        _step(EVENT_GRAPH_NODE_EXIT, {"node": "resolve_access", "latency_ms": 1}),
        _step(EVENT_PLAN_JOINS_VERDICT, {"outcome": "plan", "candidate_tables": ["a", "b"]}),
        _step(EVENT_EXECUTE_PROBE, {"counts": {"a": 1}, "verdict": "empty"}),
        _step(EVENT_SKELETON_BUILT, {"tables": ["a", "b"], "join_edges": []}),
        _step(EVENT_LLM_COMPLETE, {"cost_rub": 0.5}),
        _step(
            EVENT_SOLVE_STEP,
            {
                "node": "reason",
                "step": 1,
                "route": "act",
                "latency_ms": 10,
                "tool": "inspect_schema",
                "remaining_llm_calls": 9,
                "remaining_rub": 1.9,
            },
        ),
    ]
    for step in traces:
        assert step is not None
        assert set(step) <= STEP_KEYS
        assert not set(step) & _FORBIDDEN_KEYS
