"""Юнит-тесты HTTP-входа `agent-api` (S50/feat-027) — без инфры.

Сборка — `AppRuntime.from_parts` с фейк-контейнером (S00 правило 7): LLM/БД не
вызываются, проверяются контракт SSE, порядок verify → прогон, слот прогона,
владение resume, служебные маршруты и stdout-пин CLI (BL-063).
"""

import json
import threading
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

import apps.agent_api as agent_api_module
from apps.agent_api import _start_run, create_app
from tests.unit.fakes import RecordingTracer
from text_to_sql_agent.application.ports.auth_provider import AuthenticationError
from text_to_sql_agent.application.services.s9_messages import (
    CAPABILITY_FAILED_MESSAGE,
    SOURCE_CATALOG_UNAVAILABLE_MESSAGE,
)
from text_to_sql_agent.application.use_cases.answer_question import FSMResult
from text_to_sql_agent.composition.capability import CapabilityMonitor
from text_to_sql_agent.composition.runtime import AppRuntime
from text_to_sql_agent.composition.source_freshness import (
    REASON_AGE,
    SourceFreshnessReport,
    SourceFreshnessStatus,
)
from text_to_sql_agent.config.settings import Settings
from text_to_sql_agent.domain.entities import Trace
from text_to_sql_agent.infrastructure.observability.sse_sink_tracer import SseSinkTracer
from text_to_sql_agent.infrastructure.persistence.pg_capability_probe import (
    ALL_CHECKS,
    CHECK_READ_ONLY,
    CHECK_RLS,
    CapabilityCheck,
    CapabilityReport,
    CapabilityStatus,
)

_TOKEN = "dev-analyst-token"
_USER = "u_analyst"

_DONE_ANSWER = {
    "text": "В отделе продаж 24 сотрудника.",
    "sql": "SELECT count(*) FROM employees LIMIT 1000",
    "assumptions": ["период: последний квартал"],
    "usage_notes": [],
    "row_count": 1,
    "truncated": False,
    "approximate": False,
    "incomplete": False,
    "cost_rub": 0.0,
}


def _settings(
    tmp_path: Path,
    *,
    rate_limit_user: int = 10,
    guard_max_input_chars: int = 8000,
) -> Settings:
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
        postgres_dsn="postgresql://postgres:pw@127.0.0.1:5432/agent",
        db_topology="single",  # S86: фикстура co-located (дефолт приложения — split)
        agent_ro_dsn="postgresql://agent_ro:pw@127.0.0.1:5432/agent",
        agent_planner_dsn="postgresql://agent_planner:pw@127.0.0.1:5432/agent",
        agent_trace_dsn="postgresql://agent_trace:pw@127.0.0.1:5432/agent",
        agent_analytics_dsn="",
        auth_owner_dsn="",
        valkey_url="redis://127.0.0.1:6379/0",
        neo4j_uri="bolt://127.0.0.1:7687",
        neo4j_user="neo4j",
        neo4j_password=SecretStr("pw"),
        agent_ro_password=SecretStr("agent_ro"),
        agent_planner_password=SecretStr("agent_planner"),
        agent_trace_password=SecretStr("agent_trace"),
        registry_writer_password=SecretStr("registry_writer"),
        agent_dev_tokens=SecretStr(f"{_USER}:{_TOKEN}"),
        trace_jsonl_path=tmp_path / "trace.jsonl",
        trace_db_enabled=False,
        api_sse_heartbeat_s=100.0,  # тест не должен ждать heartbeat
        rate_limit_user=rate_limit_user,
        guard_max_input_chars=guard_max_input_chars,
    )


class _FakeAuth:
    def __init__(self, tokens: dict[str, str]) -> None:
        self._tokens = tokens

    def verify(self, token: str) -> str:
        if token not in self._tokens:
            raise AuthenticationError("токен не распознан — запрос отклонён (fail-closed)")
        return self._tokens[token]


class _FakeAnswerQuestion:
    def __init__(
        self, results: list[FSMResult], sink: SseSinkTracer, *, delay_s: float = 0.0
    ) -> None:
        self._results = list(results)
        self._sink = sink
        self._delay_s = delay_s
        self.calls: list[tuple[str, Any]] = []
        self.records_status = True

    def run(self, question: str, *, user_id: str = "", thread_id: str | None = None) -> FSMResult:
        self.calls.append(("run", question, user_id, thread_id))
        if self.records_status:
            self._sink.record(Trace(event="graph.node", payload={"node": "generate_sql"}))
        if self._delay_s:
            time.sleep(self._delay_s)
        result = self._results.pop(0)
        if isinstance(result, Exception):
            raise result
        return result

    def resume(self, answer: str, *, thread_id: str, question: str | None = None) -> FSMResult:
        self.calls.append(("resume", answer, thread_id, question))
        result = self._results.pop(0)
        if isinstance(result, Exception):
            raise result
        return result


class _FakeRunner:
    def __init__(self, owners: dict[str, str]) -> None:
        self._owners = owners
        self.calls: list[str] = []

    def session_owner(self, thread_id: str) -> str | None:
        self.calls.append(thread_id)
        return self._owners.get(thread_id)


class _FakePing:
    def __init__(self, ok: bool = True) -> None:
        self.ok = ok
        self.calls = 0

    def ping(self) -> None:
        self.calls += 1
        if not self.ok:
            raise RuntimeError("down")


class _FakeContainer:
    def __init__(
        self,
        results: list[FSMResult],
        *,
        owners: dict[str, str] | None = None,
        sink: SseSinkTracer,
        postgres_ok: bool = True,
        valkey_ok: bool = True,
        delay_s: float = 0.0,
    ) -> None:
        self.auth_provider = _FakeAuth({_TOKEN: _USER})
        self.answer_question = _FakeAnswerQuestion(results, sink, delay_s=delay_s)
        self.fsm_runner = _FakeRunner(owners or {})
        self.executor = _FakePing(postgres_ok)
        self.checkpointer = _FakePing(valkey_ok)
        self.tracer = RecordingTracer()
        self.closed = False

    def close(self) -> None:
        self.closed = True


def _runtime(
    tmp_path: Path,
    results: list[FSMResult],
    *,
    owners: dict[str, str] | None = None,
    postgres_ok: bool = True,
    valkey_ok: bool = True,
    heartbeat_s: float = 100.0,
    delay_s: float = 0.0,
    rate_limit_user: int = 10,
) -> tuple[AppRuntime, _FakeContainer]:
    sink = SseSinkTracer()
    container = _FakeContainer(
        results,
        owners=owners,
        sink=sink,
        postgres_ok=postgres_ok,
        valkey_ok=valkey_ok,
        delay_s=delay_s,
    )
    settings = _settings(tmp_path, rate_limit_user=rate_limit_user).model_copy(
        update={"api_sse_heartbeat_s": heartbeat_s}
    )
    runtime = AppRuntime.from_parts(settings, container, event_sink=sink)
    return runtime, container


def _result(
    outcome: str | None,
    *,
    thread_id: str = "thread-1",
    state: dict[str, Any] | None = None,
) -> FSMResult:
    return FSMResult(outcome=outcome, state=state or {}, thread_id=thread_id)


class _FixedProbe:
    """Проба с заданным отчётом (S76/R3: тесты гейта без БД)."""

    def __init__(self, report: CapabilityReport) -> None:
        self._report = report

    def probe(self) -> CapabilityReport:
        return self._report


def _capability_monitor(status: CapabilityStatus) -> CapabilityMonitor:
    """Монитор с готовым отчётом; обязательные проверки — `status`, RLS — UNKNOWN."""
    report = CapabilityReport(
        tuple(
            CapabilityCheck(
                name,
                CapabilityStatus.UNKNOWN if name == CHECK_RLS else status,
                "ok",
            )
            for name in ALL_CHECKS
        )
    )
    monitor = CapabilityMonitor(_FixedProbe(report), RecordingTracer(), interval_s=60)
    monitor.refresh()
    return monitor


def _events(body: str) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for block in body.strip().split("\n\n"):
        data_lines = [line[6:] for line in block.splitlines() if line.startswith("data: ")]
        if data_lines:
            events.append(json.loads("\n".join(data_lines)))
    return events


def _auth() -> dict[str, str]:
    return {"Authorization": f"Bearer {_TOKEN}"}


def _wait_for_slot(runtime: AppRuntime, timeout_s: float = 2.0) -> bool:
    """Дождаться освобождения слота прогона (C1: без чтения SSE)."""
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if runtime.try_acquire_run():
            runtime.release_run()
            return True
        time.sleep(0.01)
    return False


def test_ask_without_token_is_401_and_never_runs(tmp_path: Path) -> None:
    runtime, container = _runtime(tmp_path, [_result("done")])
    with TestClient(create_app(runtime=runtime)) as client:
        response = client.post("/ask", json={"question": "вопрос"})
    assert response.status_code == 401
    assert response.json()["code"] == "unauthorized"
    assert container.answer_question.calls == []


def test_ask_accepts_auth_cookie_same_as_bearer(tmp_path: Path) -> None:
    """S54: за дверью токен приходит cookie — agent-api проверяет его сам (R2)."""
    runtime, container = _runtime(tmp_path, [_result("done")])
    cookie_name = runtime.settings.auth_cookie_name
    with TestClient(create_app(runtime=runtime)) as client:
        client.cookies.set(cookie_name, _TOKEN)
        response = client.post("/ask", json={"question": "вопрос"})
    assert response.status_code == 200
    assert container.answer_question.calls[0][2] == _USER


def test_ask_cookie_precedes_client_bearer(tmp_path: Path) -> None:
    """Подставленный клиентом Bearer чужой identity не перебивает cookie двери."""
    runtime, container = _runtime(tmp_path, [_result("done")])
    cookie_name = runtime.settings.auth_cookie_name
    with TestClient(create_app(runtime=runtime)) as client:
        client.cookies.set(cookie_name, _TOKEN)
        response = client.post(
            "/ask",
            json={"question": "вопрос"},
            headers={"Authorization": "Bearer foreign-token"},
        )
    assert response.status_code == 200
    assert container.answer_question.calls[0][2] == _USER


def test_identity_headers_are_ignored_without_token(tmp_path: Path) -> None:
    """R10: identity-заголовки не читаются — без токена они не дают доступ."""
    runtime, container = _runtime(tmp_path, [_result("done")])
    with TestClient(create_app(runtime=runtime)) as client:
        response = client.post(
            "/ask",
            json={"question": "вопрос"},
            headers={"x-user-id": _USER, "x-authenticated-user": _USER},
        )
    assert response.status_code == 401
    assert container.answer_question.calls == []


def test_identity_headers_do_not_override_token(tmp_path: Path) -> None:
    """R10: identity — только из проверенного токена, не из заголовка."""
    runtime, container = _runtime(tmp_path, [_result("done")])
    with TestClient(create_app(runtime=runtime)) as client:
        response = client.post(
            "/ask",
            json={"question": "вопрос"},
            headers={**_auth(), "x-user-id": "u_hr"},
        )
    assert response.status_code == 200
    assert container.answer_question.calls[0][2] == _USER


def test_ask_streams_status_and_result_contract(tmp_path: Path) -> None:
    result = _result(
        "done",
        state={
            "final_answer": _DONE_ANSWER,
            "trace_id": "trace-1",
            "visited_nodes": ["resolve_access", "interpret_result"],
        },
    )
    runtime, _ = _runtime(tmp_path, [result])
    with TestClient(create_app(runtime=runtime)) as client:
        response = client.post("/ask", json={"question": "вопрос"}, headers=_auth())
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert response.headers["cache-control"] == "no-cache"
    events = _events(response.text)
    assert events[0] == {"type": "status", "node": "generate_sql"}
    assert events[-1]["type"] == "result"
    contract = events[-1]
    assert contract["outcome"] == "done"
    assert contract["thread_id"] == "thread-1"
    assert contract["trace_id"] == "trace-1"
    assert contract["route"] == ["resolve_access", "interpret_result"]
    assert contract["answer"]["text"] == _DONE_ANSWER["text"]
    assert contract["error"] is None


def test_ask_streams_step_frames_without_delaying_terminal(tmp_path: Path) -> None:
    """S58: `step` идёт после `status`, терминальный кадр остаётся последним."""
    result = _result(
        "done",
        state={
            "final_answer": _DONE_ANSWER,
            "trace_id": "trace-1",
            "visited_nodes": ["resolve_access", "interpret_result"],
        },
    )
    runtime, _ = _runtime(tmp_path, [result])
    with TestClient(create_app(runtime=runtime)) as client:
        response = client.post("/ask", json={"question": "вопрос"}, headers=_auth())
    events = _events(response.text)
    assert events[0] == {"type": "status", "node": "generate_sql"}
    assert events[1] == {"type": "step", "node": "generate_sql", "phase": "enter"}
    assert events[-1]["type"] == "result"
    # Обратная совместимость: состав status-кадра не изменился (ровно node).
    status_frames = [event for event in events if event["type"] == "status"]
    assert all(set(frame) == {"type", "node"} for frame in status_frames)


def test_ask_clarify_closes_stream_with_thread_and_trace(tmp_path: Path) -> None:
    result = _result(
        None,
        thread_id="pause-1",
        state={
            "clarify_question": "Уточните период",
            "trace_id": "trace-2",
            "visited_nodes": ["clarify"],
        },
    )
    runtime, _ = _runtime(tmp_path, [result])
    with TestClient(create_app(runtime=runtime)) as client:
        response = client.post("/ask", json={"question": "вопрос"}, headers=_auth())
    events = _events(response.text)
    assert events[-1] == {
        "type": "clarify",
        "thread_id": "pause-1",
        "trace_id": "trace-2",
        "question": "Уточните период",
    }


def test_resume_foreign_thread_is_404_without_run_and_traced(tmp_path: Path) -> None:
    runtime, container = _runtime(tmp_path, [_result("done")], owners={"thread-1": "u_logist"})
    with TestClient(create_app(runtime=runtime)) as client:
        response = client.post("/ask/thread-1/resume", json={"answer": "ответ"}, headers=_auth())
    assert response.status_code == 404
    assert container.answer_question.calls == []
    assert "session.owner_rejected" in container.tracer.names()


def test_resume_unknown_thread_yields_clarification_result(tmp_path: Path) -> None:
    result = _result("clarification", state={"visited_nodes": []})
    runtime, container = _runtime(tmp_path, [result], owners={})
    with TestClient(create_app(runtime=runtime)) as client:
        response = client.post("/ask/thread-1/resume", json={"answer": "ответ"}, headers=_auth())
    assert response.status_code == 200
    assert container.answer_question.calls[0][0] == "resume"
    assert _events(response.text)[-1]["outcome"] == "clarification"


def test_resume_same_owner_continues_run(tmp_path: Path) -> None:
    result = _result(
        "done",
        state={"final_answer": _DONE_ANSWER, "trace_id": "trace-3", "visited_nodes": []},
    )
    runtime, container = _runtime(tmp_path, [result], owners={"thread-1": _USER})
    with TestClient(create_app(runtime=runtime)) as client:
        response = client.post("/ask/thread-1/resume", json={"answer": "ответ"}, headers=_auth())
    assert response.status_code == 200
    assert container.answer_question.calls[0][0] == "resume"
    assert _events(response.text)[-1]["outcome"] == "done"


def test_busy_run_slot_is_503_with_retry_after(tmp_path: Path) -> None:
    runtime, container = _runtime(tmp_path, [_result("done")])
    assert runtime.try_acquire_run()
    try:
        with TestClient(create_app(runtime=runtime)) as client:
            response = client.post("/ask", json={"question": "вопрос"}, headers=_auth())
    finally:
        runtime.release_run()
    assert response.status_code == 503
    assert response.json()["code"] == "run_slot_busy"
    assert response.headers["retry-after"] == str(runtime.settings.api_run_retry_after_s)
    assert container.answer_question.calls == []


def test_unhandled_run_exception_becomes_fail_contract(tmp_path: Path) -> None:
    runtime, container = _runtime(tmp_path, [RuntimeError("boom")])
    with TestClient(create_app(runtime=runtime)) as client:
        response = client.post("/ask", json={"question": "вопрос"}, headers=_auth())
    contract = _events(response.text)[-1]
    assert contract["type"] == "result"
    assert contract["outcome"] == "fail"
    assert contract["error"]["class"] == "RuntimeError"
    assert "boom" not in contract["error"]["message"]
    # I2 ревью S50: оператору — событие границы с классом ошибки, без message.
    assert "api.boundary_fail" in container.tracer.names()
    # BL-072.3: payload закреплён точно — {error_class, thread_id}, без текста
    boundary = [t for t in container.tracer.events if t.event == "api.boundary_fail"]
    assert boundary
    assert set(boundary[-1].payload) == {"error_class", "thread_id"}
    assert boundary[-1].payload["error_class"] == "RuntimeError"
    assert "boom" not in json.dumps(boundary[-1].payload, ensure_ascii=False)


def test_worker_releases_slot_without_stream_consumption(tmp_path: Path) -> None:
    # C1 ревью S50 (регресс): владелец слота — поток прогона, стартующий в
    # хендлере. Тело SSE не читается вовсе — слот всё равно освобождается.
    result = _result(
        "done",
        state={"final_answer": _DONE_ANSWER, "trace_id": "trace-1", "visited_nodes": []},
    )
    runtime, container = _runtime(tmp_path, [result], delay_s=0.05)
    assert runtime.try_acquire_run()  # слот захватывает хендлер
    handle = _start_run(runtime, thread_id="thread-1", user_id=_USER, question="вопрос")
    assert handle.thread is not None
    assert _wait_for_slot(runtime), "прогон не освободил слот без чтения SSE"
    assert container.answer_question.calls[0][0] == "run"


def test_ask_endpoint_starts_run_before_body_is_consumed(tmp_path: Path) -> None:
    """BL-072.2: endpoint-level C1 — прогон стартует в хендлере, не в генераторе.

    Тело SSE не итерируется вовсе: `answer_question.calls` уже содержит «run»,
    слот освобождён. Откат проводки (старт внутри генератора) делает тест красным.
    """
    result = _result(
        "done",
        state={"final_answer": _DONE_ANSWER, "trace_id": "trace-1", "visited_nodes": []},
    )
    runtime, container = _runtime(tmp_path, [result], delay_s=0.05)
    with TestClient(create_app(runtime=runtime)) as client:
        with client.stream(
            "POST", "/ask", json={"question": "вопрос"}, headers=_auth()
        ) as response:
            assert response.status_code == 200
            # Тело не читаем: выходим из контекста сразу после заголовков.
        assert _wait_for_slot(runtime), "слот не освобождён без чтения тела SSE"
    assert container.answer_question.calls
    assert container.answer_question.calls[0][0] == "run"


def test_thread_start_failure_is_traced_and_slot_released(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """BL-072.6: сбой старта потока — операторский след, слот освобождён, fail."""

    runtime, container = _runtime(tmp_path, [_result("done")])

    class _ExplodingThread:
        def __init__(self, *_args: Any, **_kwargs: Any) -> None:
            pass

        def start(self) -> None:
            raise RuntimeError("start failed")

    # Патчим ПОСЛЕ сборки рантайма: OTel-экспортёр создаёт свои пулы на старте.
    monkeypatch.setattr(threading, "Thread", _ExplodingThread)
    assert runtime.try_acquire_run()
    handle = _start_run(runtime, thread_id="thread-1", user_id=_USER, question="вопрос")
    assert handle.thread is None
    assert isinstance(handle.outcome["error"], RuntimeError)
    assert _wait_for_slot(runtime), "слот не освобождён при сбое старта потока"
    boundary = [t for t in container.tracer.events if t.event == "api.boundary_fail"]
    assert boundary and boundary[-1].payload["thread_id"] == "thread-1"
    assert "start failed" not in json.dumps(boundary[-1].payload, ensure_ascii=False)


def test_heartbeat_frames_keep_stream_alive_during_slow_run(tmp_path: Path) -> None:
    result = _result(
        "done",
        state={"final_answer": _DONE_ANSWER, "trace_id": "trace-1", "visited_nodes": []},
    )
    runtime, _ = _runtime(tmp_path, [result], heartbeat_s=0.02, delay_s=0.15)
    with TestClient(create_app(runtime=runtime)) as client:
        response = client.post("/ask", json={"question": "вопрос"}, headers=_auth())
    assert ": keep-alive" in response.text
    assert _events(response.text)[-1]["outcome"] == "done"


def test_terminal_frame_build_failure_emits_error_event(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # I1 ревью S50: если терминальный кадр не собрался, клиент получает
    # контрактный `error`, а не оборванный поток.
    result = _result("done", state={"final_answer": _DONE_ANSWER})
    runtime, _ = _runtime(tmp_path, [result])

    def _boom(_result: FSMResult) -> dict[str, Any]:
        raise RuntimeError("contract failed")

    monkeypatch.setattr(agent_api_module, "build_answer_contract", _boom)
    with TestClient(create_app(runtime=runtime)) as client:
        response = client.post("/ask", json={"question": "вопрос"}, headers=_auth())
    terminal = _events(response.text)[-1]
    assert terminal == {
        "type": "error",
        "code": "internal_error",
        "message": "прогон прерван на границе API",
    }


def test_readyz_reports_dependencies(tmp_path: Path) -> None:
    runtime, _ = _runtime(tmp_path, [])
    with TestClient(create_app(runtime=runtime)) as client:
        ready = client.get("/readyz")
    assert ready.status_code == 200
    assert ready.json()["checks"] == {"postgres": "ok", "valkey": "ok"}

    runtime, _ = _runtime(tmp_path, [], postgres_ok=False)
    with TestClient(create_app(runtime=runtime)) as client:
        not_ready = client.get("/readyz")
    assert not_ready.status_code == 503
    assert not_ready.json()["checks"]["postgres"] == "unavailable"


def test_livez_and_metrics(tmp_path: Path) -> None:
    runtime, _ = _runtime(tmp_path, [])
    with TestClient(create_app(runtime=runtime)) as client:
        live = client.get("/livez")
        metrics = client.get("/metrics")
    assert live.status_code == 200
    assert live.json() == {"status": "ok"}
    assert metrics.status_code == 200
    assert "agent_api_info" in metrics.text
    assert 'version="test"' in metrics.text


def test_long_question_is_422_input_too_long_without_run(tmp_path: Path) -> None:
    runtime, container = _runtime(tmp_path, [])
    too_long = "x" * 8001
    with TestClient(create_app(runtime=runtime)) as client:
        response = client.post("/ask", json={"question": too_long}, headers=_auth())
    assert response.status_code == 422
    assert response.json() == {
        "code": "input_too_long",
        "message": "текст запроса превышает допустимую длину — сократите формулировку",
    }
    assert too_long not in response.text
    assert container.answer_question.calls == []
    blocked = [trace for trace in container.tracer.events if trace.event == "guardrail_block"]
    assert len(blocked) == 1
    assert blocked[0].payload == {
        "category": "length",
        "user_id": _USER,
        "length": 8001,
        "limit": 8000,
    }


def test_long_question_without_token_is_401_before_guard(tmp_path: Path) -> None:
    runtime, container = _runtime(tmp_path, [])
    with TestClient(create_app(runtime=runtime)) as client:
        response = client.post("/ask", json={"question": "x" * 8001})
    assert response.status_code == 401
    assert container.answer_question.calls == []
    assert container.tracer.names() == []


def test_zero_width_padding_is_cleaned_before_run(tmp_path: Path) -> None:
    runtime, container = _runtime(tmp_path, [_result("done")])
    raw = "я" * 7995 + "\u200b" * 10  # 8005 код-точек до очистки, 7995 после
    with TestClient(create_app(runtime=runtime)) as client:
        response = client.post("/ask", json={"question": raw}, headers=_auth())
    assert response.status_code == 200
    assert container.answer_question.calls[0][1] == "я" * 7995


def test_question_empty_after_sanitizing_is_422_without_run(tmp_path: Path) -> None:
    runtime, container = _runtime(tmp_path, [])
    with TestClient(create_app(runtime=runtime)) as client:
        response = client.post("/ask", json={"question": "\u200b\u200d"}, headers=_auth())
    assert response.status_code == 422
    assert response.json()["code"] == "validation_error"
    assert container.answer_question.calls == []


def test_rate_limit_exhausted_is_429_with_retry_after(tmp_path: Path) -> None:
    runtime, container = _runtime(tmp_path, [_result("done"), _result("done")], rate_limit_user=1)
    with TestClient(create_app(runtime=runtime)) as client:
        first = client.post("/ask", json={"question": "вопрос"}, headers=_auth())
        second = client.post("/ask", json={"question": "вопрос"}, headers=_auth())
    assert first.status_code == 200
    assert second.status_code == 429
    assert second.headers["retry-after"] == "60"  # per_minute=1 → 60 s до токена
    assert second.json()["code"] == "rate_limited"
    assert len(container.answer_question.calls) == 1
    limited = [trace for trace in container.tracer.events if trace.event == "rate_limited"]
    assert limited[0].payload == {"user_id": _USER, "retry_after_s": 60}


def test_resume_long_answer_is_422_before_owner_and_run(tmp_path: Path) -> None:
    runtime, container = _runtime(tmp_path, [], owners={"thread-1": _USER})
    with TestClient(create_app(runtime=runtime)) as client:
        response = client.post("/ask/thread-1/resume", json={"answer": "x" * 8001}, headers=_auth())
    assert response.status_code == 422
    assert response.json()["code"] == "input_too_long"
    assert container.fsm_runner.calls == []  # владелец не читался — гвард раньше
    assert container.answer_question.calls == []
    blocked = [trace for trace in container.tracer.events if trace.event == "guardrail_block"]
    assert blocked[0].payload["thread_id"] == "thread-1"


def test_resume_answer_is_sanitized_before_run(tmp_path: Path) -> None:
    runtime, container = _runtime(tmp_path, [_result("done")], owners={"thread-1": _USER})
    with TestClient(create_app(runtime=runtime)) as client:
        response = client.post(
            "/ask/thread-1/resume",
            json={"answer": "за 2026\u200b"},
            headers=_auth(),
        )
    assert response.status_code == 200
    assert container.answer_question.calls[0] == ("resume", "за 2026", "thread-1", None)
    assert container.fsm_runner.calls == ["thread-1"]  # владелец — после гвардов


def test_resume_rate_limit_is_429_before_owner(tmp_path: Path) -> None:
    runtime, container = _runtime(
        tmp_path,
        [_result("done"), _result("done")],
        owners={"thread-1": _USER},
        rate_limit_user=1,
    )
    with TestClient(create_app(runtime=runtime)) as client:
        first = client.post("/ask", json={"question": "вопрос"}, headers=_auth())
        second = client.post("/ask/thread-1/resume", json={"answer": "ответ"}, headers=_auth())
    assert first.status_code == 200
    assert second.status_code == 429
    assert container.fsm_runner.calls == []  # owner lookup не состоялся
    assert len(container.answer_question.calls) == 1
    limited = [trace for trace in container.tracer.events if trace.event == "rate_limited"]
    assert limited[-1].payload["thread_id"] == "thread-1"


def test_resume_invalid_thread_id_is_422(tmp_path: Path) -> None:
    runtime, container = _runtime(tmp_path, [])
    with TestClient(create_app(runtime=runtime)) as client:
        response = client.post("/ask/bad..id/resume", json={"answer": "ответ"}, headers=_auth())
    assert response.status_code == 422
    assert container.answer_question.calls == []


# --- BL-063: stdout-пин CLI на общем контракте ---


class _CliAuth:
    def verify(self, token: str) -> str:
        return _USER


class _CliAnswerQuestion:
    def __init__(self, result: FSMResult) -> None:
        self._result = result
        self.calls: list[tuple[str, str, str | None]] = []

    def run(self, question: str, *, user_id: str = "", thread_id: str | None = None) -> FSMResult:
        self.calls.append(("run", question, thread_id))
        return self._result

    def resume(self, answer: str, *, thread_id: str, question: str | None = None) -> FSMResult:
        self.calls.append(("resume", answer, thread_id))
        return self._result


class _CliContainer:
    def __init__(self, result: FSMResult) -> None:
        self.auth_provider = _CliAuth()
        self.answer_question = _CliAnswerQuestion(result)


def test_cli_degrade_with_text_prints_no_raw_error(capsys: pytest.CaptureFixture[str]) -> None:
    from apps.cli import _run_fsm

    answer = dict(_DONE_ANSWER, text="Нет доступа к данным", sql=None)
    result = _result(
        "degrade",
        state={
            "final_answer": dict(answer, cause="rights", has_variant=False),
            "error": {"class": "x", "message": "сырая деталь БД"},
            "visited_nodes": ["degrade"],
        },
    )
    code = _run_fsm(_CliContainer(result), "вопрос", token=_TOKEN)  # type: ignore[arg-type]
    out = capsys.readouterr().out
    assert code == 0
    assert "Ответ: Нет доступа к данным" in out
    assert "Ошибка:" not in out


def test_cli_fail_without_text_prints_fixed_message(capsys: pytest.CaptureFixture[str]) -> None:
    from apps.cli import _run_fsm

    result = _result(
        "fail",
        state={"error": {"class": "x", "message": "фиксированный текст"}, "visited_nodes": []},
    )
    code = _run_fsm(_CliContainer(result), "вопрос", token=_TOKEN)  # type: ignore[arg-type]
    out = capsys.readouterr().out
    assert code == 1
    assert "Ошибка: фиксированный текст" in out


# --- Capability-check источника (S76/R3): гейт до слота/LLM/SQL ---


def test_ask_blocked_by_capability_fail_refuses_before_graph(tmp_path) -> None:
    runtime, container = _runtime(tmp_path, [_result("done")])
    container.capability_monitor = _capability_monitor(CapabilityStatus.FAIL)
    client = TestClient(create_app(runtime=runtime))
    response = client.post("/ask", json={"question": "вопрос"}, headers=_auth())
    assert response.status_code == 503
    assert response.json() == {
        "code": "capability_failed",
        "message": CAPABILITY_FAILED_MESSAGE,
    }
    assert container.answer_question.calls == []  # граф не запускался
    # Слот не занят отказом: следующий прогон может стартовать
    assert runtime.try_acquire_run() is True
    runtime.release_run()


class _FakeFreshnessMonitor:
    """Двойник монитора свежести снимка (S82/R2): вердикт и запись отказа."""

    def __init__(
        self,
        blocked: bool,
        *,
        recover_on_refresh: bool = False,
    ) -> None:
        self._blocked = blocked
        self._recover_on_refresh = recover_on_refresh
        self.refusals = 0
        self.refreshes = 0
        self.latest: SourceFreshnessReport | None = (
            SourceFreshnessReport(
                status=SourceFreshnessStatus.STALE, reason=REASON_AGE, age_s=90000.0
            )
            if blocked
            else None
        )

    def blocks_run(self) -> bool:
        return self._blocked

    def refresh_throttled(self) -> None:
        # BL-104(2): гейт перепроверяет блокирующий вердикт через throttle-метод.
        self.refreshes += 1
        if self._recover_on_refresh:
            self._blocked = False
            self.latest = SourceFreshnessReport(status=SourceFreshnessStatus.OK)

    def record_refusal(self) -> None:
        self.refusals += 1


def test_ask_blocked_by_stale_snapshot_refuses_before_slot(tmp_path) -> None:
    """S82/R2/R3: stale/incomplete снимок — 503 source_catalog_unavailable до слота."""
    runtime, container = _runtime(tmp_path, [_result("done")])
    monitor = _FakeFreshnessMonitor(blocked=True)
    container.source_freshness_monitor = monitor
    client = TestClient(create_app(runtime=runtime))
    response = client.post("/ask", json={"question": "вопрос"}, headers=_auth())
    assert response.status_code == 503
    assert response.json() == {
        "code": "source_catalog_unavailable",
        "message": SOURCE_CATALOG_UNAVAILABLE_MESSAGE,
    }
    assert container.answer_question.calls == []  # граф/LLM не запускались
    assert monitor.refusals == 1
    assert runtime.try_acquire_run() is True  # слот не занят
    runtime.release_run()


def test_ask_recovers_after_snapshot_fix_without_waiting_for_cycle(tmp_path) -> None:
    """BL-104(2), review S87 I2: гейт `/ask` перепроверяет вердикт и отпускает.

    После внешнего ingest блокирующий вердикт не ждёт цикла пробы: `/ask`
    перепроверяет его через throttle и выполняет прогон (раньше recovery был
    покрыт только для `/readyz`).
    """
    runtime, container = _runtime(tmp_path, [_result("done")])
    monitor = _FakeFreshnessMonitor(True, recover_on_refresh=True)
    container.source_freshness_monitor = monitor
    client = TestClient(create_app(runtime=runtime))
    response = client.post("/ask", json={"question": "вопрос"}, headers=_auth())
    assert response.status_code == 200
    assert monitor.refreshes == 1  # вердикт перепроверен ровно раз
    assert len(container.answer_question.calls) == 1


def test_resume_blocked_by_stale_snapshot_skips_checkpoint(tmp_path) -> None:
    runtime, container = _runtime(tmp_path, [_result("done")], owners={"thread-1": _USER})
    container.source_freshness_monitor = _FakeFreshnessMonitor(blocked=True)
    client = TestClient(create_app(runtime=runtime))
    response = client.post("/ask/thread-1/resume", json={"answer": "ответ"}, headers=_auth())
    assert response.status_code == 503
    assert response.json()["code"] == "source_catalog_unavailable"
    assert container.answer_question.calls == []


def test_resume_blocked_by_capability_fail_skips_checkpoint(tmp_path) -> None:
    runtime, container = _runtime(tmp_path, [_result("done")], owners={"thread-1": _USER})
    container.capability_monitor = _capability_monitor(CapabilityStatus.FAIL)
    client = TestClient(create_app(runtime=runtime))
    response = client.post("/ask/thread-1/resume", json={"answer": "ответ"}, headers=_auth())
    assert response.status_code == 503
    assert response.json()["code"] == "capability_failed"
    assert container.fsm_runner.calls == []  # владелец чекпоинта не читался


def test_readyz_fail_is_503_with_capability_status(tmp_path) -> None:
    runtime, container = _runtime(tmp_path, [])
    container.capability_monitor = _capability_monitor(CapabilityStatus.FAIL)
    client = TestClient(create_app(runtime=runtime))
    response = client.get("/readyz")
    assert response.status_code == 503
    body = response.json()
    assert body["status"] == "not_ready"
    assert body["capability"]["status"] == "fail"
    assert body["capability"]["checks"][CHECK_READ_ONLY] == "fail"


def test_readyz_unknown_does_not_block(tmp_path) -> None:
    # R3: сбой/неопределимость пробы (UNKNOWN) — fail-open наблюдаемости.
    runtime, container = _runtime(tmp_path, [])
    container.capability_monitor = _capability_monitor(CapabilityStatus.UNKNOWN)
    client = TestClient(create_app(runtime=runtime))
    response = client.get("/readyz")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ready"
    assert body["capability"]["status"] == "unknown"


def test_readyz_blocked_snapshot_is_503_with_source_catalog(tmp_path) -> None:
    """S82/R3: stale снимок — 503 и поле source_catalog со статусом/причиной."""
    runtime, container = _runtime(tmp_path, [])
    monitor = _FakeFreshnessMonitor(True)
    container.source_freshness_monitor = monitor
    client = TestClient(create_app(runtime=runtime))
    response = client.get("/readyz")
    assert response.status_code == 503
    body = response.json()
    assert body["status"] == "not_ready"
    assert body["source_catalog"] == {"status": "stale", "reason": REASON_AGE}
    assert monitor.refreshes == 1  # блокирующий вердикт перепроверен


def test_readyz_recovers_after_snapshot_fix_without_waiting_for_cycle(tmp_path) -> None:
    """S82: ingest починил снимок — /readyz перепроверяет и снимает 503 сразу."""
    runtime, container = _runtime(tmp_path, [])
    monitor = _FakeFreshnessMonitor(True, recover_on_refresh=True)
    container.source_freshness_monitor = monitor
    client = TestClient(create_app(runtime=runtime))
    response = client.get("/readyz")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ready"
    assert body["source_catalog"] == {"status": "ok"}
    assert monitor.refreshes == 1


def test_cli_blocked_by_capability_fail_refuses_without_run(
    capsys: pytest.CaptureFixture[str],
) -> None:
    from apps.cli import _run_fsm

    container = _CliContainer(_result("done"))
    container.capability_monitor = _capability_monitor(CapabilityStatus.FAIL)
    code = _run_fsm(container, "вопрос", token=_TOKEN)  # type: ignore[arg-type]
    out = capsys.readouterr().out
    assert code == 1
    assert CAPABILITY_FAILED_MESSAGE in out


def test_cli_blocked_by_stale_snapshot_refuses_without_run(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """S82/R3: CLI — тот же фиксированный отказ до FSM, что и API."""
    from apps.cli import _run_fsm

    container = _CliContainer(_result("done"))
    monitor = _FakeFreshnessMonitor(True)
    container.source_freshness_monitor = monitor
    code = _run_fsm(container, "вопрос", token=_TOKEN)  # type: ignore[arg-type]
    out = capsys.readouterr().out
    assert code == 1
    assert SOURCE_CATALOG_UNAVAILABLE_MESSAGE in out
    assert monitor.refusals == 1
    assert container.answer_question.calls == []


def test_eval_blocked_by_stale_snapshot_refuses_without_run(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    """S82/R3: eval — весь набор не прогоняется, код 2 и S9-текст в stderr."""
    from types import SimpleNamespace

    import apps.eval_run as eval_module

    monitor = _FakeFreshnessMonitor(True)
    container = SimpleNamespace(
        capability_monitor=None,
        source_freshness_monitor=monitor,
        eval_metrics_reader=None,
        close=lambda: None,
    )
    env = SimpleNamespace(
        container=container,
        dev_tokens={
            u: "t"
            for u in (
                "u_analyst",
                "u_boris",
                "u_hr",
                "u_logist",
            )
        },
        analytics_configured=True,
    )
    monkeypatch.setattr(eval_module, "build_eval_process", lambda: env)
    code = eval_module.main(
        [
            "--dataset",
            "src/tests/eval/datasets/hw06/evaluation.json",
            "--out",
            str(tmp_path),
        ]
    )
    captured = capsys.readouterr()
    assert code == 2
    assert SOURCE_CATALOG_UNAVAILABLE_MESSAGE in captured.err
    assert monitor.refusals == 1
