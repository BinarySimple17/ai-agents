"""Unit-тесты OTel-контура (S18/feat-018): спаны, метрики, PII-фильтр.

Без сети: `InMemorySpanExporter` — шов конструктора (production-экспортёр OTLP).
Проверяются контракты R1/R2 ARCH-GATE S18:
- `agent.start` открывает корневой спан с trace_id прогона (hex 32 → OTel id);
- `graph.node`/`llm.complete`/`sql.query` — дети waterfall, числа в атрибутах;
- финализатор закрывает корень статусом терминала и инкрементит `agent_runs_total`;
- вопрос/SQL в атрибутах отсутствуют (observability §2.2).
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from text_to_sql_agent.application.ports.tracer import (
    EVENT_AGENT_START,
    EVENT_GRAPH_NODE,
    EVENT_LLM_COMPLETE,
    EVENT_RATE_LIMITED,
    EVENT_SQL_QUERY,
    EVENT_VALIDATE_SQL_VERDICT,
)
from text_to_sql_agent.domain.entities import Trace
from text_to_sql_agent.infrastructure.observability.otel import OtelTelemetry

_TRACE_ID = "ab" * 16  # 32 hex — валидный OTel trace id
_QUESTION = "Сколько заказов у клиентов из РФ?"
_SQL = "SELECT count(*) FROM orders"


@pytest.fixture
def exporter() -> InMemorySpanExporter:
    return InMemorySpanExporter()


@pytest.fixture
def telemetry(exporter: InMemorySpanExporter) -> OtelTelemetry:
    telemetry = OtelTelemetry(
        traces_endpoint="",
        service_name="agent-test",
        service_version="test",
        enabled=False,
        span_exporter=exporter,
    )
    yield telemetry
    telemetry.shutdown()


def _record(telemetry: OtelTelemetry, event: str, **payload: Any) -> None:
    telemetry.record(Trace(event=event, payload=payload))


def _spans(telemetry: OtelTelemetry, exporter: InMemorySpanExporter) -> list[Any]:
    telemetry.flush()
    return exporter.get_finished_spans()


def _by_name(spans: list[Any], name: str) -> Any:
    matches = [span for span in spans if span.name == name]
    assert matches, f"спан {name!r} не найден среди {[span.name for span in spans]}"
    return matches[0]


def _run_full_flight(telemetry: OtelTelemetry) -> None:
    _record(
        telemetry,
        EVENT_AGENT_START,
        question=_QUESTION,
        trace_id=_TRACE_ID,
        user_id="u_analyst",
        mode="fsm",
    )
    _record(telemetry, EVENT_GRAPH_NODE, node="generate_sql")
    _record(
        telemetry,
        EVENT_LLM_COMPLETE,
        role="mid",
        model="qwen3.8-9b",
        tokens_in=120,
        tokens_out=40,
        cost_rub=0.012,
        latency_ms=1500,
        ttft_ms=300,
    )
    _record(
        telemetry,
        EVENT_SQL_QUERY,
        datasource="postgres",
        outcome="ok",
        latency_ms=80,
        row_count=7,
        truncated=False,
    )
    _record(telemetry, EVENT_VALIDATE_SQL_VERDICT, outcome="denied")
    telemetry.write_run({"trace_id": _TRACE_ID, "outcome": "done"}, latency_ms=1800)


def test_root_span_uses_run_trace_id(
    telemetry: OtelTelemetry, exporter: InMemorySpanExporter
) -> None:
    _run_full_flight(telemetry)
    spans = _spans(telemetry, exporter)
    root = _by_name(spans, "agent.run")
    assert format(root.context.trace_id, "032x") == _TRACE_ID
    assert root.attributes["agent.trace_id"] == _TRACE_ID
    assert root.attributes["status"] == "ok"
    assert root.status.status_code.name == "OK"


def test_waterfall_parenting_and_numbers(
    telemetry: OtelTelemetry, exporter: InMemorySpanExporter
) -> None:
    _run_full_flight(telemetry)
    spans = _spans(telemetry, exporter)
    root = _by_name(spans, "agent.run")
    node = _by_name(spans, "node.generate_sql")
    llm = _by_name(spans, "llm.complete")
    sql = _by_name(spans, "sql.execute")
    assert node.parent.span_id == root.context.span_id
    assert llm.parent.span_id == node.context.span_id
    assert sql.parent.span_id == node.context.span_id
    assert llm.attributes["tokens_in"] == 120
    assert llm.attributes["tokens_out"] == 40
    assert llm.attributes["cost_rub"] == pytest.approx(0.012)
    assert llm.attributes["ttft_ms"] == 300
    assert llm.attributes["node"] == "generate_sql"
    assert sql.attributes["row_count"] == 7
    assert sql.attributes["datasource"] == "postgres"


def test_no_question_or_sql_in_attributes(
    telemetry: OtelTelemetry, exporter: InMemorySpanExporter
) -> None:
    _run_full_flight(telemetry)
    spans = _spans(telemetry, exporter)
    serialized = json.dumps(
        [{name: str(value) for name, value in span.attributes.items()} for span in spans],
        ensure_ascii=False,
    )
    assert _QUESTION not in serialized
    assert _SQL not in serialized


def test_metrics_mapping(telemetry: OtelTelemetry, exporter: InMemorySpanExporter) -> None:
    _run_full_flight(telemetry)
    text = telemetry.render()
    assert 'agent_runs_total{status="ok"}' in text
    assert 'agent_llm_calls_total{node="generate_sql",role="mid"}' in text
    assert "agent_llm_latency_seconds_bucket" in text
    assert "agent_llm_ttft_seconds_bucket" in text
    assert 'agent_validator_rejects_total{class="deny"}' in text
    assert "agent_breaker_open" in text
    # Пользовательские идентификаторы — не лейблы (кардинальность §2.3).
    assert 'user_id="u_analyst"' not in text
    assert _TRACE_ID not in text


def test_rate_limited_metric_without_run(
    telemetry: OtelTelemetry, exporter: InMemorySpanExporter
) -> None:
    _record(telemetry, EVENT_RATE_LIMITED, user_id="u_analyst", retry_after_s=6)
    text = telemetry.render()
    assert "agent_rate_limited_total 1.0" in text


def test_non_hex_trace_id_falls_back_to_new_otel_id(
    telemetry: OtelTelemetry, exporter: InMemorySpanExporter
) -> None:
    _record(telemetry, EVENT_AGENT_START, trace_id="not-a-hex-id", user_id="u")
    telemetry.write_run({"trace_id": "not-a-hex-id", "outcome": "fail"}, latency_ms=10)
    spans = _spans(telemetry, exporter)
    root = _by_name(spans, "agent.run")
    assert root.attributes["agent.trace_id"] == "not-a-hex-id"
    assert format(root.context.trace_id, "032x") != "not-a-hex-id"
    assert root.status.status_code.name == "ERROR"


def test_synthetic_finalize_does_not_leak_run_state(
    telemetry: OtelTelemetry, exporter: InMemorySpanExporter
) -> None:
    """Resume без agent.start: синтетический корень закрыт и снят со словаря."""
    telemetry.write_run({"trace_id": _TRACE_ID, "outcome": "done"}, latency_ms=5)
    assert telemetry.current_trace_id() is None
    assert telemetry._runs == {}  # noqa: SLF001 — инвариант отсутствия утечки
    assert _by_name(_spans(telemetry, exporter), "agent.run") is not None


def test_paused_run_does_not_finalize(
    telemetry: OtelTelemetry, exporter: InMemorySpanExporter
) -> None:
    _record(telemetry, EVENT_AGENT_START, trace_id=_TRACE_ID, user_id="u")
    # Пауза clarify — финализатор раннера не зовёт write_run; проверим, что
    # незавершённый корень остаётся открытым (в экспорт не попал).
    spans = _spans(telemetry, exporter)
    assert all(span.name != "agent.run" for span in spans)
