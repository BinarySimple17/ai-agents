"""Кодовые переходы целевого графа FSM + ReAct solve (S11005, ADR-014 §4.1–4.2).

Маршрут читает только типизированные кодовые поля: `solve.status`/`pending_action`
(ReAct), флаг identity от `resolve_access` и `clarify_question` (ветка
уточнения). Текст модели/наблюдения маршрутом не управляет.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from text_to_sql_agent.application.services.clarify_contract import (
    CLARIFICATION_NEEDED_FLAG,
)
from text_to_sql_agent.domain.solve import SolveState, SolveStatus

State = Mapping[str, Any]

# Кодовые флаги целевого маршрута (единый источник для веток react_routing):
# identity_failed ставит resolve_access (fail-closed), clarification_needed —
# clarify-узел при исчерпании раундов/пустом ответе (контракт clarify_contract).
FLAG_IDENTITY_FAILED = "identity_failed"
FLAG_CLARIFICATION_NEEDED = CLARIFICATION_NEEDED_FLAG

# Значения внутренних переходов solve-подграфа (react_graph маппит end → END)
SOLVE_ROUTE_ACT = "act"
SOLVE_ROUTE_REASON = "reason"
SOLVE_ROUTE_END = "end"


def _solve_state(state: State) -> SolveState | Mapping[str, Any] | None:
    raw = state.get("solve")
    if isinstance(raw, (SolveState, Mapping)):
        return raw
    return None


def _solve_status(state: State) -> str | None:
    solve = _solve_state(state)
    if solve is None:
        return None
    status = solve.status if isinstance(solve, SolveState) else solve.get("status")
    if isinstance(status, SolveStatus):
        return status.value
    return status if isinstance(status, str) else None


def _pending_action(state: State) -> bool:
    solve = _solve_state(state)
    if solve is None:
        return False
    action = solve.pending_action if isinstance(solve, SolveState) else solve.get("pending_action")
    return action is not None


def route_target_resolve_access(state: State) -> str:
    """resolve_access → clarify (ветка уточнения) | terminal_rejected."""
    if (state.get("route_flags") or {}).get(FLAG_IDENTITY_FAILED):
        return "terminal_rejected"
    return "clarify"


def route_target_clarify(state: State) -> str:
    """clarify → solve (пропуск/после resume) | terminal_clarification (R6).

    Маршрут читает только кодовый флаг `FLAG_CLARIFICATION_NEEDED`: при
    исчерпании раундов/пустом ответе clarify-узел ставит его и ошибку →
    терминал; успешный resume/пропуск сбрасывает флаг → тот же solve.
    """
    if (state.get("route_flags") or {}).get(FLAG_CLARIFICATION_NEEDED):
        return "terminal_clarification"
    return "solve"


def route_target_solve(state: State) -> str:
    """solve → interpret (finish) | clarify (S11009) | degrade | budget_stop | fail."""
    status = _solve_status(state)
    if status == SolveStatus.FINISH.value:
        return "interpret"
    if status == SolveStatus.CLARIFY.value:
        return "clarify"
    if status == SolveStatus.DEGRADE.value:
        return "terminal_degrade"
    if status == SolveStatus.BUDGET_STOP.value:
        return "terminal_budget_stop"
    return "terminal_fail"


def route_target_interpret(state: State) -> str:
    """interpret → terminal_done (валидный finish) | terminal_fail (нет ответа).

    S11006: успешный `execute_query` сам по себе не даёт `done` — interpret
    обязан собрать `final_answer` из валидного `finish`-артефакта (R5/R3).
    """
    if state.get("final_answer") is None:
        return "terminal_fail"
    return "terminal_done"


def route_solve_reason_next(state: State) -> str:
    """Внутри solve: reason → act | reason (M1-повтор) | end (терминал)."""
    if _solve_status(state) is not None:
        return SOLVE_ROUTE_END
    if _pending_action(state):
        return SOLVE_ROUTE_ACT
    return SOLVE_ROUTE_REASON


def route_solve_act_next(state: State) -> str:
    """Внутри solve: act → reason (continue) | end (finish/degrade/budget_stop)."""
    if _solve_status(state) is not None:
        return SOLVE_ROUTE_END
    return SOLVE_ROUTE_REASON
