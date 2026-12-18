"""Целевой граф FSM + ReAct solve-подграф (S11005, ADR-014 §4.1–4.2).

Макро-маршрут (`resolve_access → clarify? → solve → interpret` + терминалы)
собирается отдельно от замороженного V5 `build_fsm_app`; старые узлы конвейера
и переключатель режима pipeline|react в нём не участвуют. Внутри узла `solve` — ReAct-подграф
`reason ⇄ act` (явные узлы, те же переходы-код из `react_routing.py`).
Оркестрация — только граф/рёбра/биндеры: логика узлов в `application/services`,
сборка зависимостей — `composition`.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from langgraph.graph import END, START, StateGraph

from text_to_sql_agent.domain.entities import AgentState, TerminalOutcome
from text_to_sql_agent.orchestration.lifecycle import content_binder, make_terminal
from text_to_sql_agent.orchestration.react_routing import (
    SOLVE_ROUTE_ACT,
    SOLVE_ROUTE_END,
    SOLVE_ROUTE_REASON,
    route_solve_act_next,
    route_solve_reason_next,
    route_target_clarify,
    route_target_interpret,
    route_target_resolve_access,
    route_target_solve,
)

State = Mapping[str, Any]

SOLVE_NODE = "solve"
REASON_NODE = "reason"
ACT_NODE = "act"

# Терминальные исходы целевого макро-графа (словарь TerminalOutcome, ADR-014 §4.1)
TARGET_TERMINAL_OUTCOMES: tuple[TerminalOutcome, ...] = (
    "done",
    "degrade",
    "budget_stop",
    "clarification",
    "rejected",
    "fail",
)


def _clarify_passthrough(state: State) -> dict[str, Any]:
    """Узел clarify S11005: ветка присутствует; interrupt/resume — S11009."""
    return {}


def build_solve_subgraph(
    *,
    reason_node: Callable[[State], dict[str, Any]],
    act_node: Callable[[State], dict[str, Any]],
    tracer: Any | None = None,
) -> Any:
    """Скомпилировать ReAct-подграф `reason ⇄ act` (общее состояние AgentState)."""
    graph: StateGraph = StateGraph(AgentState)
    graph.add_node(REASON_NODE, content_binder(REASON_NODE, reason_node, tracer))
    graph.add_node(ACT_NODE, content_binder(ACT_NODE, act_node, tracer))
    graph.add_edge(START, REASON_NODE)
    graph.add_conditional_edges(
        REASON_NODE,
        route_solve_reason_next,
        {SOLVE_ROUTE_ACT: ACT_NODE, SOLVE_ROUTE_REASON: REASON_NODE, SOLVE_ROUTE_END: END},
    )
    graph.add_conditional_edges(
        ACT_NODE,
        route_solve_act_next,
        {SOLVE_ROUTE_REASON: REASON_NODE, SOLVE_ROUTE_END: END},
    )
    return graph.compile()


def build_target_fsm_app(
    *,
    resolve_access_node: Callable[[State], dict[str, Any]],
    reason_node: Callable[[State], dict[str, Any]],
    act_node: Callable[[State], dict[str, Any]],
    interpret_node: Callable[[State], dict[str, Any]],
    clarify_node: Callable[[State], dict[str, Any]] | None = None,
    tracer: Any | None = None,
    checkpointer: Any | None = None,
) -> Any:
    """Собрать целевой макро-граф: resolve_access → clarify? → solve → interpret.

    `checkpointer` — сессия для ветки clarify (S11005: граф компилируется с
    сессией, interrupt/resume — S11009). Узлы `reason`/`act` живут в подграфе
    `solve`; переходы между макро-состояниями — только код (`react_routing`).
    """
    graph: StateGraph = StateGraph(AgentState)
    graph.add_node("resolve_access", content_binder("resolve_access", resolve_access_node, tracer))
    graph.add_node(
        "clarify", content_binder("clarify", clarify_node or _clarify_passthrough, tracer)
    )
    graph.add_node(
        SOLVE_NODE,
        build_solve_subgraph(reason_node=reason_node, act_node=act_node, tracer=tracer),
    )
    graph.add_node("interpret", content_binder("interpret", interpret_node, tracer))

    for outcome in TARGET_TERMINAL_OUTCOMES:
        graph.add_node(f"terminal_{outcome}", make_terminal(outcome))
        graph.add_edge(f"terminal_{outcome}", END)

    graph.add_edge(START, "resolve_access")
    graph.add_conditional_edges(
        "resolve_access",
        route_target_resolve_access,
        {"clarify": "clarify", "terminal_rejected": "terminal_rejected"},
    )
    graph.add_conditional_edges(
        "clarify",
        route_target_clarify,
        {SOLVE_NODE: SOLVE_NODE, "terminal_clarification": "terminal_clarification"},
    )
    graph.add_conditional_edges(
        SOLVE_NODE,
        route_target_solve,
        {
            "interpret": "interpret",
            "terminal_degrade": "terminal_degrade",
            "terminal_budget_stop": "terminal_budget_stop",
            "terminal_fail": "terminal_fail",
        },
    )
    graph.add_conditional_edges(
        "interpret",
        route_target_interpret,
        {"terminal_done": "terminal_done", "terminal_fail": "terminal_fail"},
    )
    return graph.compile(checkpointer=checkpointer)
