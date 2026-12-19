"""Терминалы целевого ядра и честность fallback-путей (S11010, Task 3).

Без БД/реального LLM/Docker: проверяются безопасные тексты/классы fallback-
исключений `AnswerQuestion`/раннера, сохранение флагов incomplete, `interpret`
без валидного finish → fail, clarification-пауза не теряет вопрос/допущения.
"""

from __future__ import annotations

from typing import Any

from tests.unit.fakes import RecordingTracer
from text_to_sql_agent.application.ports.checkpointer import CheckpointStoreError
from text_to_sql_agent.application.ports.llm_provider import (
    BudgetExceededError,
    LLMRequestError,
)
from text_to_sql_agent.application.services.clarify_contract import CLARIFY_EMPTY_ANSWER_CLASS
from text_to_sql_agent.application.services.react_clarify_node import (
    make_target_clarify_node,
)
from text_to_sql_agent.application.services.react_solve_nodes import make_interpret_node
from text_to_sql_agent.application.use_cases.answer_question import AnswerQuestion
from text_to_sql_agent.domain.entities import Assumption
from text_to_sql_agent.domain.solve import SolveState
from text_to_sql_agent.orchestration.react_routing import (
    route_target_clarify,
    route_target_interpret,
)
from text_to_sql_agent.orchestration.routing import FLAG_CLARIFICATION_NEEDED
from text_to_sql_agent.orchestration.runner import LangGraphRunner

_RAW = "postgresql://agent_ro:secret@127.0.0.1:5433/business"


class _RaisingRunner:
    def __init__(self, exc: Exception) -> None:
        self._exc = exc

    def run(self, state: dict[str, Any], *, thread_id: str | None = None) -> dict[str, Any]:
        raise self._exc

    def resume(self, answer: str, *, thread_id: str, question: str | None = None) -> dict[str, Any]:
        raise self._exc


class _StubLLM:
    def reset_request_budget(self) -> None:
        pass


def test_budget_exception_fallback_is_incomplete_and_safe() -> None:
    result = AnswerQuestion(runner=_RaisingRunner(BudgetExceededError(_RAW)), llm=_StubLLM()).run(
        "Сколько заказов?", user_id="u1", thread_id="t-budget"
    )

    assert result.outcome == "budget_stop"
    assert result.thread_id == "t-budget"
    assert result.state["incomplete"] is True
    assert result.answer is None
    assert result.state["error"] == {
        "class": "BudgetExceededError",
        "message": "исчерпан бюджет прогона — результат неполный",
    }
    assert _RAW not in str(result.state["error"])


def test_provider_exception_fallback_is_degrade_and_safe() -> None:
    result = AnswerQuestion(runner=_RaisingRunner(LLMRequestError(_RAW)), llm=_StubLLM()).resume(
        "ответ", thread_id="t-provider", question="Вопрос?"
    )

    assert result.outcome == "degrade"
    assert result.thread_id == "t-provider"
    assert result.state["incomplete"] is False
    assert result.answer is None
    assert result.state["error"] == {
        "class": "LLMRequestError",
        "message": "шлюз LLM недоступен — повторите запрос позже",
    }
    assert _RAW not in str(result.state["error"])


def test_runner_checkpoint_failure_is_safe_fail() -> None:
    class _BrokenApp:
        def invoke(self, state: dict[str, Any], *, config: dict[str, Any]) -> dict[str, Any]:
            raise CheckpointStoreError(_RAW)

    tracer = RecordingTracer()
    runner = LangGraphRunner(_BrokenApp(), deadline_s=90.0, recursion_limit=10, tracer=tracer)
    result = runner.run({"question": "Сколько заказов?", "user_id": "u1"}, thread_id="t-fail")

    assert result["outcome"] == "fail"
    assert result["error"] == {
        "class": "checkpoint_unavailable",
        "message": "хранилище сессий недоступно — повторите запрос позже",
    }
    assert _RAW not in str(result["error"])
    assert result["question"] == "Сколько заказов?"


def test_interpret_without_finish_routes_to_fail() -> None:
    state: dict[str, Any] = {"solve": SolveState(), "budget_used": {"rub": 0.0}}
    updates = make_interpret_node()(state)
    assert updates["final_answer"] is None
    assert updates["error"]["class"] == "interpret_without_finish"
    assert route_target_interpret({**state, **updates}) == "terminal_fail"


def test_clarify_terminal_keeps_question_and_assumptions() -> None:
    class _EmptyGate:
        def ask(self, question: str) -> str:
            return "   "

    state: dict[str, Any] = {
        "question": "Сколько заказов?",
        "assumptions": [Assumption(source="user_answer", text="период — 2025")],
        "clarify_question": "За какой период?",
        "clarify_rounds": 0,
        "route_flags": {},
        "solve": SolveState(),
    }
    updates = make_target_clarify_node(_EmptyGate())(state)

    assert updates["error"]["class"] == CLARIFY_EMPTY_ANSWER_CLASS
    assert updates["clarify_question"] is None
    assert updates["route_flags"][FLAG_CLARIFICATION_NEEDED] is True
    assert "question" not in updates and "assumptions" not in updates
    assert state["question"] == "Сколько заказов?"
    assert state["assumptions"] == [Assumption(source="user_answer", text="период — 2025")]
    assert route_target_clarify({**state, **updates}) == "terminal_clarification"
