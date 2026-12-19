"""Целевой clarify-узел ReAct solve (S11009, D-069 R5/R6/R10/R11).

Ветка макро-графа `solve → clarify → solve`: `act` по успешному
`ask_clarification` ставит `SolveStatus.CLARIFY` и `AgentState.clarify_question`;
узел вызывает порт `InterruptGate.ask` (движок/чекпоинтер — в orchestration),
на resume получает ответ пользователя, добавляет его как
`Assumption(source="user_answer")`, инкрементирует `clarify_rounds`, очищает
вопрос/флаг и сбрасывает `solve.status=None`, возвращая прогон в тот же solve
(история/артефакт/кандидаты/счётчики сохраняются). Пустой ответ — fail-closed
терминал clarification; слишком длинный ответ санитизируется и обрезается до
`MAX_CLARIFY_ANSWER_CHARS`, после чего прогон продолжается.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from text_to_sql_agent.application.ports.interrupt_gate import InterruptGate
from text_to_sql_agent.application.services.clarify_contract import (
    CLARIFICATION_NEEDED_FLAG,
    CLARIFY_EMPTY_ANSWER_CLASS,
    CLARIFY_EMPTY_ANSWER_MESSAGE,
    CLARIFY_EMPTY_QUESTION_CLASS,
    CLARIFY_EMPTY_QUESTION_MESSAGE,
    CLARIFY_ROUNDS_EXHAUSTED_CLASS,
    CLARIFY_ROUNDS_EXHAUSTED_MESSAGE,
    MAX_CLARIFY_ANSWER_CHARS,
    MAX_CLARIFY_ROUNDS,
)
from text_to_sql_agent.application.services.safe_text import sanitize_visible_text
from text_to_sql_agent.domain.entities import Assumption
from text_to_sql_agent.domain.solve import SolveState

State = Mapping[str, Any]


def _reset_solve_status(raw: Any) -> SolveState | None:
    """Сбросить только `solve.status` после resume, сохранив остальной SolveState."""
    if isinstance(raw, SolveState):
        solve = raw
    elif isinstance(raw, Mapping):
        solve = SolveState.model_validate(dict(raw))
    else:
        return None
    return solve.model_copy(update={"status": None})


def _with_solve_reset(state: State, updates: dict[str, Any]) -> dict[str, Any]:
    """Добавить сброс `solve.status=None` (SolveState сохраняется) к обновлению узла."""
    solve = _reset_solve_status(state.get("solve"))
    if solve is not None:
        return {**updates, "solve": solve}
    return updates


def make_target_clarify_node(gate: InterruptGate) -> Callable[[State], dict[str, Any]]:
    """Фабрика целевого clarify-узла: interrupt/resume через порт, без LLM/SQL."""

    def node(state: State) -> dict[str, Any]:
        flags = dict(state.get("route_flags") or {})
        raw_question = state.get("clarify_question")
        if raw_question is None:
            # Первый проход macro-FSM (resolve_access → clarify → solve): запроса
            # уточнения нет — пропуск без interrupt/LLM.
            return {"route_flags": {**flags, CLARIFICATION_NEEDED_FLAG: False}}
        question = sanitize_visible_text(str(raw_question))
        if not question:
            return _with_solve_reset(
                state,
                {
                    "clarify_question": None,
                    "route_flags": {**flags, CLARIFICATION_NEEDED_FLAG: True},
                    "error": {
                        "class": CLARIFY_EMPTY_QUESTION_CLASS,
                        "message": CLARIFY_EMPTY_QUESTION_MESSAGE,
                    },
                },
            )
        rounds = state.get("clarify_rounds") or 0
        if rounds >= MAX_CLARIFY_ROUNDS:
            return _with_solve_reset(
                state,
                {
                    "clarify_question": None,
                    "route_flags": {**flags, CLARIFICATION_NEEDED_FLAG: True},
                    "error": {
                        "class": CLARIFY_ROUNDS_EXHAUSTED_CLASS,
                        "message": CLARIFY_ROUNDS_EXHAUSTED_MESSAGE,
                    },
                },
            )
        answer = gate.ask(question)
        cleaned = sanitize_visible_text(answer if isinstance(answer, str) else str(answer or ""))
        if len(cleaned) > MAX_CLARIFY_ANSWER_CHARS:
            cleaned = cleaned[: MAX_CLARIFY_ANSWER_CHARS - 1] + "…"
        if not cleaned:
            return _with_solve_reset(
                state,
                {
                    "clarify_question": None,
                    "route_flags": {**flags, CLARIFICATION_NEEDED_FLAG: True},
                    "error": {
                        "class": CLARIFY_EMPTY_ANSWER_CLASS,
                        "message": CLARIFY_EMPTY_ANSWER_MESSAGE,
                    },
                },
            )
        assumptions = [
            *(state.get("assumptions") or []),
            Assumption(source="user_answer", text=cleaned),
        ]
        base = (state.get("rewritten_question") or state.get("question") or "").strip()
        result: dict[str, Any] = {
            "assumptions": assumptions,
            "clarify_question": None,
            "clarify_rounds": rounds + 1,
            "rewritten_question": f"{base}; уточнение: {cleaned}",
            "route_flags": {**flags, CLARIFICATION_NEEDED_FLAG: False},
            "error": None,
        }
        return _with_solve_reset(state, result)

    return node
