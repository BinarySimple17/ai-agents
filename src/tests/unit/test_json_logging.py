"""Unit-тесты JSON-логов (S18/feat-018, observability §2.2, ruling R3).

Каждая строка — валидный JSON с `ts`/`level`/`event`/`trace_id`; текст вопроса и
Payload'а PII — не попадает (фильтр `privacy.public_payload`); `user_id` — в теле
события, не отдельным лейблом.
"""

from __future__ import annotations

import json
import logging

from text_to_sql_agent.application.ports.tracer import EVENT_AGENT_START, EVENT_GUARDRAIL_BLOCK
from text_to_sql_agent.domain.entities import Trace
from text_to_sql_agent.infrastructure.observability.json_logging import (
    JsonFormatter,
    JsonLogTracer,
    resolve_log_format,
)

_TRACE_ID = "ab" * 16
_QUESTION = "Сколько заказов у клиентов из РФ?"


def _captured_line(caplog_line: str) -> dict:
    return json.loads(caplog_line)


def _make_tracer(stream, *, trace_id: str | None = _TRACE_ID) -> JsonLogTracer:
    logger = logging.getLogger("agent.events.test")
    logger.handlers.clear()
    logger.propagate = False
    handler = logging.StreamHandler(stream)
    handler.setFormatter(JsonFormatter())
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    return JsonLogTracer(
        logger_name="agent.events.test",
        trace_id_provider=lambda: trace_id,
    )


def test_event_line_is_json_with_trace_id() -> None:
    import io

    stream = io.StringIO()
    tracer = _make_tracer(stream)
    tracer.record(
        Trace(
            event=EVENT_AGENT_START,
            payload={
                "question": _QUESTION,
                "trace_id": _TRACE_ID,
                "user_id": "u_analyst",
                "mode": "fsm",
            },
        )
    )
    entry = _captured_line(stream.getvalue())
    assert entry["event"] == EVENT_AGENT_START
    assert entry["trace_id"] == _TRACE_ID
    assert entry["user_id"] == "u_analyst"
    assert entry["mode"] == "fsm"
    assert entry["level"] == "INFO"
    assert entry["ts"].endswith("Z")
    # Политика §2.2: текста вопроса в логе нет.
    assert _QUESTION not in stream.getvalue()
    assert "question" not in entry


def test_guardrail_event_has_no_question_text() -> None:
    import io

    stream = io.StringIO()
    tracer = _make_tracer(stream, trace_id=None)
    tracer.record(
        Trace(
            event=EVENT_GUARDRAIL_BLOCK,
            payload={
                "category": "injection",
                "user_id": "u_analyst",
                "length": 120,
                "limit": 8000,
            },
        )
    )
    entry = _captured_line(stream.getvalue())
    assert entry["category"] == "injection"
    assert entry["length"] == 120
    assert "trace_id" not in entry  # вне прогона trace_id нет — поле опущено
    assert "question" not in entry


def test_resolve_log_format() -> None:
    assert resolve_log_format("auto", default="json") == "json"
    assert resolve_log_format("auto", default="console") == "console"
    assert resolve_log_format("json", default="console") == "json"
    assert resolve_log_format("console", default="json") == "console"
