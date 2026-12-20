"""Белый список SSE-кадра `step` (S58/feat-033, Task 2; rulings Q1/Q4; S11013).

Проекция — по ключам: `user_id`, `detail`, промпты, `model`/токены, сырые
ошибки и чужие таблицы не могут протечь даже при расширении payload событий.
Целевой контур (S11013): `graph.node`/`graph.node.exit`, `llm.complete`,
`solve.step`; V5-события вердиктов удалены вместе с узлами.
"""

from __future__ import annotations

from typing import Any

import pytest

from text_to_sql_agent.application.ports.tracer import (
    EVENT_GRAPH_NODE,
    EVENT_GRAPH_NODE_EXIT,
    EVENT_LLM_COMPLETE,
    EVENT_SOLVE_STEP,
    EVENT_SOLVE_TOOL,
    ROUTE_CONTINUE,
    ROUTE_RETRY,
)
from text_to_sql_agent.application.services.m1_policy import failed_attempts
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
    step = _step(EVENT_GRAPH_NODE, {"node": "resolve_access"})
    assert step == {"node": "resolve_access", "phase": "enter"}


def test_exit_frame_carries_timing_attempt_and_exit_kind() -> None:
    step = _step(
        EVENT_GRAPH_NODE_EXIT,
        {
            "node": "reason",
            "latency_ms": 1234,
            "retry_count": 0,
            "exit_kind": "ok",
            "detail": "внутренняя деталь",
            "user_id": "u_analyst",
            "prompt": "сырой промпт",
        },
    )
    assert step == {
        "node": "reason",
        "phase": "exit",
        "duration_ms": 1234,
        "attempt": 0,
        "verdict": "ok",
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


@pytest.mark.parametrize(
    ("m1_failures", "sql_failures", "expected"),
    [(0, 0, 0), (1, 0, 1), (0, 2, 2), (2, 1, 2), (3, 5, 5)],
)
def test_failed_attempts_uses_max_of_m1_and_sql_counters(
    m1_failures: int, sql_failures: int, expected: int
) -> None:
    """BL-112: общая формула M1-политики (attempt reason и кадр solve.step)."""
    assert failed_attempts(m1_failures, sql_failures) == expected


def test_solve_step_projects_retry_attempt_from_m1_or_sql_counters() -> None:
    retry = _step(
        EVENT_SOLVE_STEP,
        {"node": "reason", "route": ROUTE_RETRY, "m1_failures": 1, "sql_failures": 0},
    )
    assert retry is not None and retry["attempt"] == 1
    sql_error = _step(
        EVENT_SOLVE_STEP,
        {
            "node": "act",
            "route": ROUTE_CONTINUE,
            "m1_failures": 0,
            "sql_failures": 2,
            "error_class": "syntax",
        },
    )
    assert sql_error is not None and sql_error["attempt"] == 2
    both = _step(
        EVENT_SOLVE_STEP,
        {
            "node": "reason",
            "route": ROUTE_RETRY,
            "m1_failures": 2,
            "sql_failures": 1,
        },
    )
    assert both is not None and both["attempt"] == 2  # max, как в M1-политике
    normal = _step(
        EVENT_SOLVE_STEP,
        {"node": "act", "route": ROUTE_CONTINUE, "m1_failures": 1, "sql_failures": 0},
    )
    assert normal is not None and "attempt" not in normal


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
        "attempt": 2,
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
        "llm.retry",
        "sql.query",
        "some.future.event",
    ],
)
def test_foreign_events_are_dropped(event: str) -> None:
    assert _step(event, {"node": "reason", "detail": "сбой"}) is None


def test_malformed_traces_are_dropped() -> None:
    class _TraceLike:
        def __init__(self, event: Any, payload: Any) -> None:
            self.event = event
            self.payload = payload

    assert build_step_event(object()) is None
    assert build_step_event(_TraceLike(EVENT_GRAPH_NODE, None)) is None
    assert build_step_event(_TraceLike(EVENT_GRAPH_NODE, ["node"])) is None
    assert _step(EVENT_GRAPH_NODE, {"node": ""}) is None
    assert _step(EVENT_GRAPH_NODE_EXIT, {"node": "reason"}) == {
        "node": "reason",
        "phase": "exit",
    }


def test_every_step_stays_inside_whitelist() -> None:
    traces = [
        _step(EVENT_GRAPH_NODE, {"node": "resolve_access"}),
        _step(EVENT_GRAPH_NODE_EXIT, {"node": "resolve_access", "latency_ms": 1}),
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
