"""Единая фабрика стартового state прогона (контракт стыка 1, S11006/R9).

Стартовый state целевого FSM+ReAct: ``initial_state`` вызывают use case
`AnswerQuestion` и тесты; поле ``solve`` стартует пустым `SolveState` — второй
фабрики нет. ``user_id`` — verified identity (ruling R4 ARCH-GATE S05:
`AuthProvider.verify` в точке входа ДО прогона; пусто — узел resolve_access
fail-closed → rejected). Флаги усечения — False (неполное не выдаётся за
полное); route_flags/retry_count/visited_nodes — нейтральные кодовые дефолты;
clarify_question/interrupted/trace_id — interrupt-механика и корреляция
прогона (rulings R1–R3 ARCH-GATE S08: trace_id/interrupted ставит раннер,
clarify_question — clarify-узел при неоднозначном вердикте).
"""

from __future__ import annotations

from text_to_sql_agent.domain.entities import AgentState
from text_to_sql_agent.domain.solve import SolveState


def initial_state(question: str, user_id: str = "", *, trace_id: str | None = None) -> AgentState:
    """Стартовый state целевого прогона: нейтральные кодовые дефолты."""
    return {
        "question": question,
        "user_id": user_id,
        "rewritten_question": None,
        "assumptions": [],
        "clarify_question": None,
        "clarify_rounds": 0,  # завершённые раунды уточнения (D-049)
        "permissions": {},
        "graph_version": None,
        "join_plan": None,
        "skeleton": None,
        "skeleton_hash": None,
        "sql": None,
        "validation": None,
        "rows": None,
        "row_count": None,
        "compact": None,
        "final_answer": None,  # финальный payload исхода (S15) — interpret/degrade
        "error": None,
        "diagnosis": None,
        "retry_count": 0,
        "budget_used": {"llm_calls": 0, "rub": 0.0},
        "route_flags": {},
        "truncated": False,
        "approximate": False,
        "incomplete": False,
        "visited_nodes": [],
        "outcome": None,
        "deadline_at": None,
        "trace_id": trace_id,
        "interrupted": False,
        "solve": SolveState(),
    }
