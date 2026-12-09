"""Обогащение событий llm.* для node_timings (S49/feat-026, Task 1).

Адаптер LLMProvider — единственная точка записи событий llm.* (observability
§2.1). Для писателя query_trace здесь проверяется только отсутствующее:
- у буферизованного `complete()` есть честный `ttft_ms=None` (латентность
  вместо TTFT не подставляется — NFR-1);
- у `llm.timeout` есть лимит `timeout_s` (диагностика «сколько ждали»);
- у стрима `ttft_ms` измерен (не None).
Шлюз — только моки (S00 правило 7).
"""

import random
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import openai
import pytest
from pydantic import SecretStr

from text_to_sql_agent.application.ports.llm_provider import LLMRequestError
from text_to_sql_agent.application.ports.tracer import (
    EVENT_LLM_COMPLETE,
    EVENT_LLM_TIMEOUT,
    PAYLOAD_TIMEOUT_S,
    PAYLOAD_TTFT_MS,
)
from text_to_sql_agent.config.settings import Settings
from text_to_sql_agent.domain.entities import Trace
from text_to_sql_agent.infrastructure.llm.openai_provider import OpenAIProvider

_MESSAGES = [{"role": "user", "content": "вопрос"}]
_GATEWAY_URL = "https://gateway.test/api/v1/chat/completions"
_TIMEOUT_S = 15.0


class _RecordingTracer:
    def __init__(self) -> None:
        self.events: list[Trace] = []

    def record(self, trace: Trace) -> None:
        self.events.append(trace)

    def payloads(self, event: str) -> list[dict[str, Any]]:
        return [trace.payload for trace in self.events if trace.event == event]


def _settings(**overrides: Any) -> Settings:
    base: dict[str, Any] = {
        "llm_base_url": "https://gateway.test/api/v1",
        "llm_api_key": SecretStr("sk-test"),
        "llm_request_timeout_s": _TIMEOUT_S,
        "model_cheap": "cheap-1",
        "model_mid": "mid-1",
        "model_strong": "strong-1",
        "budget_per_request_rub": 2.0,
        "model_cheap_price_in": 3.2,
        "model_cheap_price_out": 13.0,
        "model_mid_price_in": 8.0,
        "model_mid_price_out": 12.0,
        "model_strong_price_in": 299.0,
        "model_strong_price_out": 939.0,
        "embedding_model": "embed-1",
        "postgres_dsn": "postgresql://postgres:postgres@127.0.0.1:5432/agent",
        # S86: фикстура — co-located; топология явно (дефолт приложения — split).
        "db_topology": "single",
        "agent_ro_dsn": "postgresql://agent_ro:agent_ro@127.0.0.1:5432/agent",
        "agent_planner_dsn": "postgresql://agent_planner:agent_planner@127.0.0.1:5432/agent",
        "agent_trace_dsn": "postgresql://agent_trace:agent_trace@127.0.0.1:5432/agent",
        "agent_analytics_dsn": "",
        "auth_owner_dsn": "",
        "valkey_url": "redis://127.0.0.1:6379/0",
        "neo4j_uri": "bolt://127.0.0.1:7687",
        "neo4j_user": "neo4j",
        "neo4j_password": SecretStr("neo4j-pw"),
        "agent_ro_password": SecretStr("agent_ro"),
        "agent_planner_password": SecretStr("agent_planner"),
        "agent_trace_password": SecretStr("agent_trace"),
        "registry_writer_password": SecretStr("registry_writer"),
        "trace_jsonl_path": Path(".harness/traces/trace.jsonl"),
    }
    base.update(overrides)
    return Settings(_env_file=None, **base)


def _ok_response() -> Any:
    return SimpleNamespace(
        model="mid-1",
        usage=SimpleNamespace(prompt_tokens=100, completion_tokens=20),
        choices=[SimpleNamespace(message=SimpleNamespace(content="SELECT 1", tool_calls=None))],
    )


class _FakeCompletions:
    def __init__(self, script: list[Any]) -> None:
        self.script = list(script)

    def create(self, **kwargs: Any) -> Any:
        step = self.script.pop(0)
        if isinstance(step, Exception):
            raise step
        return step


def _provider(script: list[Any], tracer: _RecordingTracer) -> OpenAIProvider:
    client = SimpleNamespace(chat=SimpleNamespace(completions=_FakeCompletions(script)))
    return OpenAIProvider(
        _settings(),
        tracer=tracer,
        client=client,  # type: ignore[arg-type] — тестовый двойник SDK-клиента
        clock=lambda: 1000.0,
        sleep=lambda _delay: None,
        rng=random.Random(42),
    )


def test_buffered_complete_has_honest_ttft_none() -> None:
    tracer = _RecordingTracer()
    provider = _provider([_ok_response()], tracer)
    provider.complete("mid", _MESSAGES)
    payload = tracer.payloads(EVENT_LLM_COMPLETE)[-1]
    assert PAYLOAD_TTFT_MS in payload
    assert payload[PAYLOAD_TTFT_MS] is None  # не latency под видом TTFT


def test_timeout_event_carries_limit() -> None:
    tracer = _RecordingTracer()
    timeout = openai.APITimeoutError(httpx.Request("POST", _GATEWAY_URL))
    provider = _provider([timeout], tracer)
    with pytest.raises(LLMRequestError):
        provider.complete("mid", _MESSAGES)
    payload = tracer.payloads(EVENT_LLM_TIMEOUT)[-1]
    assert payload[PAYLOAD_TIMEOUT_S] == _TIMEOUT_S


def test_stream_complete_has_measured_ttft() -> None:
    tracer = _RecordingTracer()
    stream = iter(
        [
            SimpleNamespace(
                model="cheap-1",
                usage=None,
                choices=[
                    SimpleNamespace(
                        delta=SimpleNamespace(
                            content="ответ", reasoning_content=None, tool_calls=None
                        ),
                        finish_reason="stop",
                    )
                ],
            )
        ]
    )
    provider = _provider([stream], tracer)
    list(provider.complete_stream("cheap", _MESSAGES))
    payload = tracer.payloads(EVENT_LLM_COMPLETE)[-1]
    assert payload[PAYLOAD_TTFT_MS] is not None  # стрим: TTFT измерен
