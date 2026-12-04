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
    ]
    for step in traces:
        assert step is not None
        assert set(step) <= STEP_KEYS
        assert not set(step) & _FORBIDDEN_KEYS
