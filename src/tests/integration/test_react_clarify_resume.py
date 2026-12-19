"""Интеграционные тесты target clarify resume (S11009): живой Valkey-чекпоинтер.

Целевой runtime (`container.answer_question` → макро-FSM `resolve_access →
clarify → solve ⇄ interpret`) с настоящим `ValkeyCheckpointer` (TTL из
Settings) и скриптованным LLM (S00 правило 7, реальный шлюз не вызывается).
Остальные порты — фейки unit-контура: проверяется именно хранение паузы в
Valkey, продолжение того же solve, TTL/чужой thread/повторный resume и
возврат возобновляемого `thread_id` при запуске без него. Без живого Valkey
тесты скипаются с причиной (`valkey_available`).
"""

from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Any
from uuid import uuid4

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
    PAYLOAD_ROUTE,
    PAYLOAD_TOOL,
    ROUTE_CLARIFY,
)
from text_to_sql_agent.application.services.clarify_contract import (
    CLARIFY_ROUNDS_EXHAUSTED_CLASS,
    MAX_CLARIFY_ROUNDS,
)
from text_to_sql_agent.composition.container import build_container
from text_to_sql_agent.config.settings import Settings
from text_to_sql_agent.domain.solve import SolveStatus

_SQL = "SELECT id FROM orders"
_QUESTION = "За какой период нужны заказы?"
_ANSWER = "за 2025 календарный год"
_USER_ID = "u_analyst"
# Верхняя граница ожидания истечения TTL в polling-цикле (S11015/R8):
# TTL в тесте 1 с; запас на медленную машину/CI, без фиксированного sleep.
_TTL_POLL_TIMEOUT_S = 10.0
_TTL_POLL_INTERVAL_S = 0.05


class _Revision:
    def revision(self) -> str:
        return "hash-1"


class _Guard:
    def spent_rub(self) -> float:
        return 0.0

    def remaining_rub(self) -> float:
        return 1.5

    def reset(self) -> None:
        pass


def _settings(tmp_path: Path, *, ttl_s: int = 600) -> Settings:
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
        valkey_url=os.getenv("VALKEY_URL", "redis://127.0.0.1:6379/0"),
        neo4j_uri="bolt://127.0.0.1:7673",
        neo4j_user="neo4j",
        neo4j_password=SecretStr("pw"),
        agent_ro_password=SecretStr("agent_ro"),
        agent_planner_password=SecretStr("agent_planner"),
        agent_trace_password=SecretStr("agent_trace"),
        registry_writer_password=SecretStr("registry_writer"),
        agent_dev_tokens=SecretStr("tester:dev-test-token"),
        trace_jsonl_path=tmp_path / "trace-react-clarify-resume.jsonl",
        trace_db_enabled=False,
        clarify_session_ttl_s=ttl_s,
    )


def _store() -> FakePermissionStore:
    return FakePermissionStore(
        tables={"orders": ("*",), "customers": ("*",)},
        catalog=frozenset({"orders", "customers"}),
        columns={
            "orders": ("id", "customer_id", "total", "status"),
            "customers": ("id", "name"),
        },
    )


def _flow_responses() -> list[Any]:
    return [
        tool_response(
            "ask_clarification",
            {"question": _QUESTION, "assumptions": ["период — календарный год"]},
        ),
        tool_response("validate_sql", {"sql": _SQL}),
        tool_response("execute_query", {"sql": _SQL}),
        tool_response("finish", {"summary": "Заказы найдены."}),
    ]


def _build(
    tmp_path: Path,
    responses: list[Any],
    *,
    ttl_s: int = 600,
):
    llm = ScriptedLLM(responses)
    tracer = RecordingTracer()
    settings = _settings(tmp_path, ttl_s=ttl_s)
    container = build_container(
        settings,
        llm=llm,
        vector_store=FakeVectorStore(),
        graph_store=FakeGraphStore(),
        executor=FakeExecutor(),
        cost_estimator=FakeCostEstimator(),
        permission_store=_store(),
        schema_snapshot_store=FakeSnapshotStore(make_schema_snapshot()),
        catalog_revision=_Revision(),
        budget_guard=_Guard(),
        tracer_sinks=[tracer],
    )
    return container, llm, tracer, settings


def _owner(container: Any, thread_id: str) -> str | None:
    return container.fsm_runner.session_owner(thread_id)


def _has_checkpoint(container: Any, thread_id: str) -> bool:
    """Публичный контракт checkpointer: сессия жива, пока `get_tuple` не None."""
    return container.checkpointer.get_tuple({"configurable": {"thread_id": thread_id}}) is not None


def _wait_for_expiry(container: Any, thread_id: str) -> None:
    """Polling с верхним пределом вместо фиксированного sleep (S11015/R8)."""
    deadline = time.monotonic() + _TTL_POLL_TIMEOUT_S
    while time.monotonic() < deadline and _has_checkpoint(container, thread_id):
        time.sleep(_TTL_POLL_INTERVAL_S)
    assert not _has_checkpoint(container, thread_id), "чекпоинт не истёк за верхнюю границу"


def test_pause_lives_in_valkey_resume_continues_same_run_and_repeat_resume_fails(
    tmp_path: Path, valkey_available
) -> None:
    container, llm, tracer, settings = _build(tmp_path, _flow_responses())
    try:
        thread_id = uuid4().hex
        paused = container.answer_question.run(
            "Сколько заказов?", user_id=_USER_ID, thread_id=thread_id
        )

        assert paused.paused is True and paused.outcome is None
        assert paused.thread_id == thread_id
        assert paused.clarify_question == _QUESTION
        assert len(llm.calls) == 1
        assert _owner(container, thread_id) == _USER_ID
        # Пауза физически в Valkey: публичный get_tuple видит чекпоинт.
        assert _has_checkpoint(container, thread_id), "чекпоинт паузы не найден в Valkey"

        resumed = container.answer_question.resume(
            _ANSWER, thread_id=thread_id, question="Сколько заказов?"
        )

        assert resumed.outcome == "done"
        assert len(llm.calls) == 4
        solve = resumed.state["solve"]
        assert solve.status is SolveStatus.FINISH
        assert solve.counters.steps == 4
        assert solve.counters.llm_calls == 4
        assert [item.tool for item in solve.history] == [
            "ask_clarification",
            "validate_sql",
            "execute_query",
            "finish",
        ]
        assert resumed.state["clarify_question"] is None
        assert resumed.state["clarify_rounds"] == 1
        answers = [a for a in resumed.state["assumptions"] if a.source == "user_answer"]
        assert [a.text for a in answers] == [_ANSWER]
        assert resumed.answer is not None
        assert resumed.answer["text"] == "Заказы найдены."
        assert resumed.state["visited_nodes"].count("clarify") == 2

        interrupts = [e.payload for e in tracer.events if e.event == EVENT_CLARIFY_INTERRUPT]
        assert len(interrupts) == 1
        assert interrupts[0]["thread_id"] == thread_id
        assert interrupts[0]["question"] == _QUESTION
        assert interrupts[0]["user_id"] == _USER_ID
        clarify_steps = [
            e.payload
            for e in tracer.events
            if e.payload.get(PAYLOAD_TOOL) == "ask_clarification"
            and e.payload.get(PAYLOAD_ROUTE) == ROUTE_CLARIFY
        ]
        assert len(clarify_steps) == 1
        # Сырой ответ пользователя не уходит в трассу (JSONL-файл прогона).
        assert _ANSWER not in settings.trace_jsonl_path.read_text(encoding="utf-8")

        calls_before_repeat = len(llm.calls)
        repeated = container.answer_question.resume("ещё ответ", thread_id=thread_id)
        assert repeated.outcome == "fail"
        assert repeated.state["error"]["class"] == "resume_without_interrupt"
        assert len(llm.calls) == calls_before_repeat
    finally:
        container.close()


def test_expired_ttl_resume_is_clarification_terminal_without_llm(
    tmp_path: Path, valkey_available
) -> None:
    container, llm, _tracer, _settings_obj = _build(tmp_path, _flow_responses()[:1], ttl_s=1)
    try:
        thread_id = uuid4().hex
        paused = container.answer_question.run(
            "Сколько заказов?", user_id=_USER_ID, thread_id=thread_id
        )
        assert paused.paused is True
        _wait_for_expiry(container, thread_id)
        final = container.answer_question.resume(
            _ANSWER, thread_id=thread_id, question="Сколько заказов?"
        )

        assert final.outcome == "clarification"
        assert final.state["error"]["class"] == "clarify_session_expired"
        assert final.state["clarify_question"] is None
        assert len(llm.calls) == 1
        assert not _has_checkpoint(container, thread_id)
    finally:
        container.close()


def test_unknown_thread_is_not_resumed_original_session_still_works(
    tmp_path: Path, valkey_available
) -> None:
    """Неизвестный thread не резюмируется; владелец исходной сессии — `_USER_ID`.

    Проверка отказа «чужому пользователю» по `session_owner` живёт на границе
    HTTP (`apps/agent_api.py`, существующие API-тесты); здесь проверяется, что
    неизвестный thread не продолжает чужой прогон, а исходная сессия жива.
    """
    container, llm, _tracer, _settings_obj = _build(tmp_path, _flow_responses())
    try:
        thread_id = uuid4().hex
        paused = container.answer_question.run(
            "Сколько заказов?", user_id=_USER_ID, thread_id=thread_id
        )
        assert paused.paused is True
        assert _owner(container, thread_id) == _USER_ID
        unknown_thread_id = uuid4().hex
        assert _owner(container, unknown_thread_id) is None

        unknown = container.answer_question.resume(
            _ANSWER, thread_id=unknown_thread_id, question="Сколько заказов?"
        )
        assert unknown.outcome == "clarification"
        assert unknown.state["error"]["class"] == "clarify_session_expired"
        assert len(llm.calls) == 1

        resumed = container.answer_question.resume(_ANSWER, thread_id=thread_id)
        assert resumed.outcome == "done"
        assert len(llm.calls) == 4
    finally:
        container.close()


def test_run_without_thread_id_returns_resumable_id(tmp_path: Path, valkey_available) -> None:
    container, llm, _tracer, _settings_obj = _build(tmp_path, _flow_responses())
    try:
        paused = container.answer_question.run("Сколько заказов?", user_id=_USER_ID)
        assert paused.paused is True
        assert paused.thread_id
        assert _owner(container, paused.thread_id) == _USER_ID
        assert _has_checkpoint(container, paused.thread_id)

        final = container.answer_question.resume(_ANSWER, thread_id=paused.thread_id)
        assert final.outcome == "done"
        assert len(llm.calls) == 4
    finally:
        container.close()


def test_two_rounds_across_valkey_pauses_then_third_is_exhausted(
    tmp_path: Path, valkey_available
) -> None:
    """Два раунда уточнения через живые паузы Valkey; третий вопрос — терминал."""
    responses = [
        tool_response("ask_clarification", {"question": "Первый вопрос?"}),
        tool_response("ask_clarification", {"question": "Второй вопрос?"}),
        tool_response("ask_clarification", {"question": "Третий вопрос?"}),
    ]
    container, llm, _tracer, _settings_obj = _build(tmp_path, responses)
    try:
        thread_id = uuid4().hex
        first = container.answer_question.run(
            "Сколько заказов?", user_id=_USER_ID, thread_id=thread_id
        )
        assert first.paused is True and first.clarify_question == "Первый вопрос?"

        second = container.answer_question.resume("ответ 1", thread_id=thread_id)
        assert second.paused is True and second.clarify_question == "Второй вопрос?"
        assert second.state["clarify_rounds"] == 1
        assert len(llm.calls) == 2

        third = container.answer_question.resume("ответ 2", thread_id=thread_id)
        assert third.outcome == "clarification"
        assert third.state["error"]["class"] == CLARIFY_ROUNDS_EXHAUSTED_CLASS
        assert third.state["clarify_question"] is None
        assert third.state["clarify_rounds"] == MAX_CLARIFY_ROUNDS
        assert len(llm.calls) == 3
        answers = [a.text for a in third.state["assumptions"] if a.source == "user_answer"]
        assert answers == ["ответ 1", "ответ 2"]
    finally:
        container.close()
