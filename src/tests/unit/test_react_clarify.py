"""Юнит-тесты ask_clarification и interrupt/resume целевого solve (S11009).

Без БД/реального LLM/Docker: MemorySaver + ScriptedLLM + фейки портов.
Проверяются схема/бизнес-валидация инструмента, пауза после ask_clarification,
resume тем же thread в тот же solve с сохранением истории/артефакта/счётчиков,
влияние ответа на следующий reason, лимит 2 раундов, пустой/длинный ответ,
невалидный вопрос без паузы и контракт unknown/repeated resume.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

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
from text_to_sql_agent.application.ports.tracer import (
    EVENT_CLARIFY_INTERRUPT,
    EVENT_SOLVE_STEP,
    PAYLOAD_ROUTE,
    PAYLOAD_TOOL,
    ROUTE_CLARIFY,
)
from text_to_sql_agent.application.services.clarify_contract import (
    CLARIFY_EMPTY_ANSWER_CLASS,
    CLARIFY_ROUNDS_EXHAUSTED_CLASS,
    CLARIFY_SESSION_EXPIRED_CLASS,
    MAX_CLARIFY_ANSWER_CHARS,
    MAX_CLARIFY_ROUNDS,
)
from text_to_sql_agent.application.services.react_budget import ReactBudget
from text_to_sql_agent.application.services.react_clarify_node import (
    make_target_clarify_node,
)
from text_to_sql_agent.application.services.react_solve_nodes import make_act_node
from text_to_sql_agent.application.services.react_tool_handlers import (
    ERROR_CLARIFICATION_REJECTED,
)
from text_to_sql_agent.composition.container import build_container
from text_to_sql_agent.config.settings import Settings
from text_to_sql_agent.domain.entities import Assumption
from text_to_sql_agent.domain.solve import (
    SolveAction,
    SolveState,
    SolveStatus,
    ToolObservation,
)
from text_to_sql_agent.orchestration.react_routing import (
    FLAG_CLARIFICATION_NEEDED,
    route_target_clarify,
    route_target_solve,
)
from text_to_sql_agent.orchestration.runner import RESUME_NO_INTERRUPT_CLASS

_VALID_SQL = "SELECT id FROM orders"
_QUESTION = "За какой период нужны заказы?"
_ANSWER = "за 2025 календарный год"


def _settings(tmp_path: Path, *, max_llm_calls: int = 10) -> Settings:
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
        trace_jsonl_path=tmp_path / "trace-react-clarify.jsonl",
        trace_db_enabled=False,
        fsm_max_llm_calls=max_llm_calls,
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


def _store() -> FakePermissionStore:
    return FakePermissionStore(
        tables={"orders": ("*",), "customers": ("*",)},
        catalog=frozenset({"orders", "customers"}),
        columns={
            "orders": ("id", "customer_id", "total", "status"),
            "customers": ("id", "name"),
        },
    )


def _build(
    tmp_path: Path,
    responses: list[Any],
    *,
    executor: FakeExecutor | None = None,
    max_llm_calls: int = 10,
):
    llm = ScriptedLLM(responses)
    tracer = RecordingTracer()
    container = build_container(
        _settings(tmp_path, max_llm_calls=max_llm_calls),
        checkpointer=MemorySaver(),
        llm=llm,
        vector_store=FakeVectorStore(),
        graph_store=FakeGraphStore(),
        executor=executor or FakeExecutor(),
        permission_store=_store(),
        schema_snapshot_store=FakeSnapshotStore(make_schema_snapshot()),
        catalog_revision=_Revision(),
        budget_guard=_Guard(),
        tracer_sinks=[tracer],
        cost_estimator=FakeCostEstimator(),
    )
    return container, llm, tracer


def _solve(result: Any) -> SolveState:
    solve = result.state["solve"]
    assert isinstance(solve, SolveState)
    return solve


def test_clarify_invalidates_prior_execution_and_requires_fresh_execute(tmp_path: Path) -> None:
    # S11010/R3a: исполнение до уточнения не годится для finish после resume —
    # ответ меняет контекст вопроса; нужен свежий execute_query.
    responses = [
        tool_response("validate_sql", {"sql": _VALID_SQL}),
        tool_response("execute_query", {"sql": _VALID_SQL}),
        tool_response("ask_clarification", {"question": _QUESTION}),
        tool_response("finish", {"summary": "старый результат"}),
        tool_response("execute_query", {"sql": _VALID_SQL}),
        tool_response("finish", {"summary": "свежий результат"}),
    ]
    container, llm, _tracer = _build(tmp_path, responses)

    paused = container.answer_question.run("Заказы?", user_id="tester", thread_id="stale-1")
    assert paused.paused is True
    assert _solve(paused).artifact is not None
    assert _solve(paused).artifact.execution is None

    resumed = container.answer_question.resume(_ANSWER, thread_id="stale-1", question="Заказы?")

    assert resumed.outcome == "done"
    assert len(llm.calls) == 6
    solve = _solve(resumed)
    finish_errors = [item for item in solve.history if item.tool == "finish" and not item.ok]
    assert len(finish_errors) == 1
    assert finish_errors[0].error_class == "finish_gate_failed"
    assert resumed.answer is not None and resumed.answer["text"] == "свежий результат"


def test_pause_and_resume_preserves_solve_state_and_answer_reaches_reason(
    tmp_path: Path,
) -> None:
    seen_after_resume: list[str] = []

    def validate_step(calls):
        return tool_response("validate_sql", {"sql": _VALID_SQL})

    def ask_step(calls):
        return tool_response(
            "ask_clarification",
            {"question": _QUESTION, "assumptions": ["период — календарный год"]},
        )

    def execute_step(calls):
        content = calls[-1]["messages"][-1]["content"]
        seen_after_resume.append(content)
        assert _ANSWER in content
        assert "Допущения/ответы уточнения" in content
        return tool_response("execute_query", {"sql": _VALID_SQL})

    def finish_step(calls):
        return tool_response("finish", {"summary": "Заказы за 2025 год найдены."})

    container, llm, tracer = _build(tmp_path, [validate_step, ask_step, execute_step, finish_step])

    paused = container.answer_question.run("Заказы?", user_id="tester", thread_id="clarify-1")

    assert paused.paused is True
    assert paused.outcome is None
    assert paused.thread_id == "clarify-1"
    assert paused.clarify_question == _QUESTION
    assert len(llm.calls) == 2
    solve = _solve(paused)
    assert solve.status is SolveStatus.CLARIFY
    assert solve.artifact is not None
    assert solve.artifact.validated_sql is not None
    assert solve.artifact.execution is None  # валидация до паузы сохранена
    assert solve.counters.steps == 2
    assert solve.counters.llm_calls == 2
    assert solve.counters.tool_calls == 2
    assert [item.tool for item in solve.history] == ["validate_sql", "ask_clarification"]
    step_events = [e.payload for e in tracer.events if e.event == EVENT_SOLVE_STEP]
    clarify_steps = [
        p
        for p in step_events
        if p.get(PAYLOAD_TOOL) == "ask_clarification" and p.get(PAYLOAD_ROUTE) == ROUTE_CLARIFY
    ]
    assert len(clarify_steps) == 1
    interrupts = [e.payload for e in tracer.events if e.event == EVENT_CLARIFY_INTERRUPT]
    assert len(interrupts) == 1
    assert interrupts[0]["question"] == _QUESTION
    assert "user_id" in interrupts[0] and interrupts[0]["thread_id"] == "clarify-1"

    resumed = container.answer_question.resume(_ANSWER, thread_id="clarify-1", question="Заказы?")

    assert resumed.outcome == "done"
    assert seen_after_resume and _ANSWER in seen_after_resume[0]
    assert len(llm.calls) == 4  # ask_clarification не повторяется; act/LLM до resume — нет
    solve = _solve(resumed)
    assert solve.status is SolveStatus.FINISH
    assert solve.counters.steps == 4
    assert solve.counters.llm_calls == 4
    assert solve.counters.tool_calls == 4
    assert [item.tool for item in solve.history] == [
        "validate_sql",
        "ask_clarification",
        "execute_query",
        "finish",
    ]
    assert resumed.state["clarify_question"] is None
    assert resumed.state["clarify_rounds"] == 1
    assert resumed.state["error"] is None
    user_answers = [a for a in resumed.state["assumptions"] if a.source == "user_answer"]
    assert [a.text for a in user_answers] == [_ANSWER]
    assert resumed.answer is not None and resumed.answer["text"] == "Заказы за 2025 год найдены."
    assert resumed.visited_nodes.count("clarify") == 2


def test_two_rounds_then_third_question_is_exhausted_terminal(tmp_path: Path) -> None:
    responses = [
        tool_response("ask_clarification", {"question": "Первый вопрос?"}),
        tool_response("ask_clarification", {"question": "Второй вопрос?"}),
        tool_response("ask_clarification", {"question": "Третий вопрос?"}),
    ]
    container, llm, _tracer = _build(tmp_path, responses)

    first = container.answer_question.run("Заказы?", user_id="tester", thread_id="rounds-1")
    assert first.paused is True and first.clarify_question == "Первый вопрос?"
    second = container.answer_question.resume("ответ 1", thread_id="rounds-1")
    assert second.paused is True and second.clarify_question == "Второй вопрос?"
    assert second.state["clarify_rounds"] == 1
    assert len(llm.calls) == 2

    third = container.answer_question.resume("ответ 2", thread_id="rounds-1")

    assert third.outcome == "clarification"
    assert third.state["error"]["class"] == CLARIFY_ROUNDS_EXHAUSTED_CLASS
    assert third.state["clarify_question"] is None
    assert third.state["question"] == "Заказы?"
    assert third.state["clarify_rounds"] == MAX_CLARIFY_ROUNDS
    assert len(llm.calls) == 3
    answers = [a.text for a in third.state["assumptions"] if a.source == "user_answer"]
    assert answers == ["ответ 1", "ответ 2"]
    assert _solve(third).status is None
    assert "orders" not in (third.state["error"].get("message") or "")


def test_empty_answer_fail_closed_clarification_without_extra_llm(tmp_path: Path) -> None:
    container, llm, _tracer = _build(
        tmp_path, [tool_response("ask_clarification", {"question": _QUESTION})]
    )

    paused = container.answer_question.run("Заказы?", user_id="tester", thread_id="empty-1")
    assert paused.paused is True

    final = container.answer_question.resume("  \x1b[31m \x1b[0m ", thread_id="empty-1")

    assert final.outcome == "clarification"
    assert final.state["error"]["class"] == CLARIFY_EMPTY_ANSWER_CLASS
    assert final.state["clarify_rounds"] == 0
    assert final.state["clarify_question"] is None
    assert _solve(final).status is None
    assert [a for a in final.state["assumptions"] if a.source == "user_answer"] == []
    assert len(llm.calls) == 1


def test_invalid_schema_question_is_retryable_observation_without_interrupt(
    tmp_path: Path,
) -> None:
    responses = [
        tool_response("ask_clarification", {"question": f"Уточнить orders для {_QUESTION}"}),
        tool_response("validate_sql", {"sql": _VALID_SQL}),
        tool_response("execute_query", {"sql": _VALID_SQL}),
        tool_response("finish", {"summary": "Готово."}),
    ]
    container, llm, tracer = _build(tmp_path, responses)

    result = container.answer_question.run("Заказы?", user_id="tester", thread_id="invalid-1")

    assert result.outcome == "done"
    assert len(llm.calls) == 4
    solve = _solve(result)
    assert solve.history[0].tool == "ask_clarification"
    assert solve.history[0].error_class == ERROR_CLARIFICATION_REJECTED
    assert solve.history[0].retryable is True
    assert solve.history[0].policy_denied is False
    assert result.state["clarify_question"] is None
    assert result.state["clarify_rounds"] == 0
    assert not any(e.event == EVENT_CLARIFY_INTERRUPT for e in tracer.events)


def test_invalid_assumption_is_retryable_observation_without_interrupt(
    tmp_path: Path,
) -> None:
    responses = [
        tool_response(
            "ask_clarification",
            {"question": _QUESTION, "assumptions": ["Уточнить фильтр по orders"]},
        ),
        tool_response("validate_sql", {"sql": _VALID_SQL}),
        tool_response("execute_query", {"sql": _VALID_SQL}),
        tool_response("finish", {"summary": "Готово."}),
    ]
    container, llm, tracer = _build(tmp_path, responses)

    result = container.answer_question.run("Заказы?", user_id="tester", thread_id="invalid-2")

    assert result.outcome == "done"
    assert len(llm.calls) == 4
    solve = _solve(result)
    assert solve.history[0].tool == "ask_clarification"
    assert solve.history[0].error_class == ERROR_CLARIFICATION_REJECTED
    assert solve.history[0].retryable is True
    assert solve.history[0].policy_denied is False
    assert result.state["clarify_question"] is None
    assert result.state["clarify_rounds"] == 0
    assert not any(e.event == EVENT_CLARIFY_INTERRUPT for e in tracer.events)


def test_unknown_thread_and_repeated_resume_contract(tmp_path: Path) -> None:
    responses = [
        tool_response("ask_clarification", {"question": _QUESTION}),
        tool_response("validate_sql", {"sql": _VALID_SQL}),
        tool_response("execute_query", {"sql": _VALID_SQL}),
        tool_response("finish", {"summary": "Готово."}),
    ]
    container, llm, _tracer = _build(tmp_path, responses)

    expired = container.answer_question.resume(
        "поздний ответ", thread_id="missing-thread", question="Заказы?"
    )

    assert expired.outcome == "clarification"
    assert expired.state["error"]["class"] == CLARIFY_SESSION_EXPIRED_CLASS
    assert llm.calls == []

    paused = container.answer_question.run("Заказы?", user_id="tester", thread_id="owner-1")
    assert paused.paused is True
    assert container.fsm_runner.session_owner("owner-1") == "tester"
    assert container.fsm_runner.session_owner("missing-thread") is None
    final = container.answer_question.resume(_ANSWER, thread_id="owner-1")
    assert final.outcome == "done"
    calls_before = len(llm.calls)

    repeated = container.answer_question.resume("ещё ответ", thread_id="owner-1")

    assert repeated.outcome == "fail"
    assert repeated.state["error"]["class"] == RESUME_NO_INTERRUPT_CLASS
    assert len(llm.calls) == calls_before


def test_clarify_node_sanitizes_and_truncates_answer() -> None:
    class _LongGate:
        def ask(self, question: str) -> str:
            assert question == "Вопрос?"
            return "\x1b[31m" + ("а" * (MAX_CLARIFY_ANSWER_CHARS + 200)) + "\x1b[0m"

    node = make_target_clarify_node(_LongGate())
    solve = SolveState(status=SolveStatus.CLARIFY)
    state = {
        "clarify_question": "Вопрос?",
        "clarify_rounds": 0,
        "assumptions": [],
        "question": "Исходный вопрос",
        "rewritten_question": None,
        "route_flags": {},
        "solve": solve,
    }

    updated = node(state)

    assert updated["clarify_question"] is None
    assert updated["clarify_rounds"] == 1
    assert updated["error"] is None
    assert updated["route_flags"][FLAG_CLARIFICATION_NEEDED] is False
    answer = updated["assumptions"][0]
    assert isinstance(answer, Assumption) and answer.source == "user_answer"
    assert len(answer.text) == MAX_CLARIFY_ANSWER_CHARS
    assert "\x1b" not in answer.text
    assert updated["rewritten_question"] == f"Исходный вопрос; уточнение: {answer.text}"
    assert updated["solve"].status is None


def test_act_uses_rewritten_question_for_tool_context() -> None:
    """BL-112: целевой clarify обновляет rewritten_question, act передаёт его инструментам."""
    seen_questions: list[str] = []

    class _CaptureGateway:
        def invoke(self, action: Any, *, budget: Any, context: Any, step: Any = None):
            seen_questions.append(context.question)
            return ToolObservation(ok=True, tool="inspect_schema", payload={"tables": []})

    def _restore(counters: Any) -> ReactBudget:
        return ReactBudget(max_llm_calls=10, deadline_s=90.0)

    node = make_act_node(gateway=_CaptureGateway(), restore_budget=_restore)
    action = SolveAction(reason="проверяю", tool="inspect_schema", arguments={})
    state = {
        "solve": SolveState(pending_action=action),
        "user_id": "tester",
        "trace_id": "trace-rewritten-question",
        "permissions": {"orders": ["*"]},
        "question": "Заказы?",
        "rewritten_question": "Заказы?; уточнение: за 2025 календарный год",
    }

    node(state)

    assert seen_questions == ["Заказы?; уточнение: за 2025 календарный год"]


def test_target_clarify_routes_read_code_flags_only() -> None:
    assert route_target_solve({"solve": {"status": "clarify"}}) == "clarify"
    assert route_target_solve({"solve": {"status": "finish"}}) == "interpret"
    assert route_target_solve({"solve": {"status": "degrade"}}) == "terminal_degrade"
    assert route_target_solve({"solve": {"status": "budget_stop"}}) == "terminal_budget_stop"
    assert route_target_solve({"solve": {"status": None}}) == "terminal_fail"

    assert (
        route_target_clarify({"route_flags": {FLAG_CLARIFICATION_NEEDED: True}})
        == "terminal_clarification"
    )
    # S11009 R6: текст clarify_question сам по себе не маршрутизирует
    assert route_target_clarify({"clarify_question": "вопрос"}) == "solve"
    assert route_target_clarify({"route_flags": {FLAG_CLARIFICATION_NEEDED: False}}) == "solve"
