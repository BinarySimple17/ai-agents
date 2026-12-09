"""Unit-тесты JSON-логов (S18/feat-018, observability §2.2, ruling R3).

Каждая строка — валидный JSON с `ts`/`level`/`event`/`trace_id`; текст вопроса,
SQL и сырой текст БД (`detail`) — не попадают (фильтр `privacy.log_payload`);
`user_id` — в теле события, не отдельным лейблом.
"""

from __future__ import annotations

import json
import logging

from text_to_sql_agent.application.ports.tracer import (
    EVENT_AGENT_START,
    EVENT_EXECUTE_UNAVAILABLE,
    EVENT_GUARDRAIL_BLOCK,
    EVENT_LLM_TIMEOUT,
    EVENT_RESOLVE_RIGHTS_UNAVAILABLE,
    EVENT_SOURCE_CATALOG_INCOMPLETE,
    EVENT_SOURCE_CATALOG_REFUSED,
    EVENT_SOURCE_CATALOG_STALE,
)
from text_to_sql_agent.domain.entities import Trace
from text_to_sql_agent.infrastructure.observability.json_logging import (
    ConsoleFormatter,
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


def test_console_formatter_renders_payload_fields() -> None:
    """BL-104(4): console-формат печатает поля события, а не только `event:`.

    Стоковый `Formatter` рендерил лишь message — вердикт ingest-события
    (`status`/`reason`/`classes`) в консоли терялся, хотя §2.2 обещает payload.
    """
    import io

    stream = io.StringIO()
    logger = logging.getLogger("agent.events.console")
    logger.handlers.clear()
    logger.propagate = False
    handler = logging.StreamHandler(stream)
    handler.setFormatter(ConsoleFormatter("%(levelname)s %(message)s"))
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    tracer = JsonLogTracer(logger_name="agent.events.console")
    tracer.record(
        Trace(
            event=EVENT_SOURCE_CATALOG_STALE,
            payload={"status": "stale", "reason": "age", "age_s": 7200},
        )
    )
    line = stream.getvalue()
    assert "event: source_catalog.stale" in line
    assert "age_s=7200" in line
    assert "reason=age" in line
    assert "status=stale" in line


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


def test_raw_db_detail_not_in_stdout_log() -> None:
    """Регресс C2: сырой текст БД (`detail`) в stdout JSON-лога не попадает.

    security §3/A7: `detail` ошибок execute/diagnose — внутренний канал
    (query_trace/JSONL), в лог-строку agent-api идёт только класс дефекта.
    """
    import io

    stream = io.StringIO()
    tracer = _make_tracer(stream)
    tracer.record(
        Trace(
            event=EVENT_EXECUTE_UNAVAILABLE,
            payload={
                "user_id": "u_analyst",
                "class": "sql_execution",
                "detail": 'relation "x" does not exist LINE 1: SELECT secret FROM x',
            },
        )
    )
    entry = _captured_line(stream.getvalue())
    assert entry["class"] == "sql_execution"
    assert "detail" not in entry
    assert "SELECT secret" not in stream.getvalue()


def test_failure_event_logged_as_warning() -> None:
    """§2.2: `llm.timeout` — WARNING, а не INFO (фильтрация по уровню работает)."""
    import io

    stream = io.StringIO()
    tracer = _make_tracer(stream)
    tracer.record(Trace(event=EVENT_LLM_TIMEOUT, payload={"role": "mid", "timeout_s": 30}))
    entry = _captured_line(stream.getvalue())
    assert entry["level"] == "WARNING"
    assert entry["timeout_s"] == 30


def test_rights_unavailable_logged_as_warning() -> None:
    """`resolve.rights_unavailable` — WARNING (суффикс `_unavailable` не ловится)."""
    import io

    stream = io.StringIO()
    tracer = _make_tracer(stream)
    tracer.record(Trace(event=EVENT_RESOLVE_RIGHTS_UNAVAILABLE, payload={"user_id": "u_analyst"}))
    entry = _captured_line(stream.getvalue())
    assert entry["level"] == "WARNING"


def test_source_catalog_failures_logged_as_warning() -> None:
    """S82/R7: stale/incomplete/refused — WARNING, иначе алерт по уровню слеп."""
    import io

    for event in (
        EVENT_SOURCE_CATALOG_STALE,
        EVENT_SOURCE_CATALOG_INCOMPLETE,
        EVENT_SOURCE_CATALOG_REFUSED,
    ):
        stream = io.StringIO()
        _make_tracer(stream).record(Trace(event=event, payload={"status": "stale"}))
        assert _captured_line(stream.getvalue())["level"] == "WARNING"
