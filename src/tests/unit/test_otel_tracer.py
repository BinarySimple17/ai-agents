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
    EVENT_CLARIFY_INTERRUPT,
    EVENT_GRAPH_NODE,
    EVENT_LLM_COMPLETE,
    EVENT_RATE_LIMITED,
    EVENT_SOLVE_STEP,
    EVENT_SOLVE_TOOL,
    EVENT_SQL_QUERY,
    EVENT_VALIDATE_SQL_VERDICT,
)
from text_to_sql_agent.composition.observability import watch_breaker
from text_to_sql_agent.domain.entities import Trace
from text_to_sql_agent.infrastructure.observability.otel import OtelTelemetry

_TRACE_ID = "ab" * 16  # 32 hex — валидный OTel trace id
_OTHER_TRACE_ID = "ef" * 16
_QUESTION = "Сколько заказов у клиентов из РФ?"
_SQL = "SELECT count(*) FROM orders"
_NS_PER_MS = 1_000_000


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


def test_react_metrics_mapping_has_no_pii_or_sql(telemetry: OtelTelemetry) -> None:
    _record(
        telemetry,
        EVENT_AGENT_START,
        question=_QUESTION,
        trace_id=_TRACE_ID,
        user_id="u_analyst",
        mode="fsm",
    )
    _record(
        telemetry,
        EVENT_SOLVE_STEP,
        node="act",
        step=2,
        route="finish",
        status="ok",
        latency_ms=15,
        tool="execute_query",
        error_class=None,
        remaining_llm_calls=7,
        remaining_rub=1.25,
        sql=_SQL,
        rows=[{"id": 1}],
    )
    _record(
        telemetry,
        EVENT_SOLVE_STEP,
        node="act",
        step=3,
        route="degrade",
        status="error",
        latency_ms=5,
        tool="validate_sql",
        error_class="finish_gate_failed",
        remaining_llm_calls=6,
        remaining_rub=1.1,
    )
    _record(
        telemetry,
        EVENT_SOLVE_TOOL,
        tool="validate_sql",
        status="denied",
        policy_denied=True,
        step=3,
        sql=_SQL,
    )
    _record(
        telemetry,
        EVENT_CLARIFY_INTERRUPT,
        thread_id="thread-1",
        user_id="u_analyst",
        question=_QUESTION,
    )
    text = telemetry.render()
    assert 'agent_react_steps_total{node="act",route="finish"} 1.0' in text
    assert 'agent_react_steps_total{node="act",route="degrade"} 1.0' in text
    assert 'agent_react_errors_total{class="finish_gate_failed"} 1.0' in text
    assert 'agent_react_tool_calls_total{status="denied",tool="validate_sql"} 1.0' in text
    assert 'agent_acl_denied_total{tool="validate_sql"} 1.0' in text
    assert 'agent_clarify_total{outcome="paused"} 1.0' in text
    assert "agent_react_remaining_rub_bucket" in text
    assert "u_analyst" not in text
    assert _TRACE_ID not in text
    assert _SQL not in text
    assert _QUESTION not in text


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


def test_paused_run_stays_open_and_not_finalized(
    telemetry: OtelTelemetry, exporter: InMemorySpanExporter
) -> None:
    """Пауза clarify: корень открыт (не финализирован), узел закрыт паузой."""
    _record(telemetry, EVENT_AGENT_START, trace_id=_TRACE_ID, user_id="u")
    _record(telemetry, EVENT_GRAPH_NODE, node="clarify")
    telemetry.pause_run(_TRACE_ID)
    assert telemetry._runs[_TRACE_ID].paused is True  # noqa: SLF001 — инвариант паузы
    assert telemetry.current_trace_id() is None
    spans = _spans(telemetry, exporter)
    assert all(span.name != "agent.run" for span in spans)
    # Узел не «работает 40 минут»: спан clarify закрыт в момент паузы.
    clarify = [span for span in spans if span.name == "node.clarify"]
    assert len(clarify) == 1


def test_abandoned_paused_run_swept_after_ttl(
    telemetry: OtelTelemetry, exporter: InMemorySpanExporter
) -> None:
    """Регресс I1 ре-ревью: брошенный clarify не копит открытые корни бесконечно."""
    _record(telemetry, EVENT_AGENT_START, trace_id=_TRACE_ID, user_id="u")
    _record(telemetry, EVENT_GRAPH_NODE, node="clarify")
    telemetry.pause_run(_TRACE_ID)
    # Имитируем истечение TTL чекпоинта: окно считается от момента паузы
    # (BL-073.6: Optional проверяется до арифметики — задел под type-check).
    paused_at = telemetry._runs[_TRACE_ID].paused_monotonic  # noqa: SLF001
    assert paused_at is not None
    telemetry._runs[_TRACE_ID].paused_monotonic = paused_at - (  # noqa: SLF001 — TTL
        telemetry._paused_run_ttl_s + 1  # noqa: SLF001
    )

    _record(telemetry, EVENT_AGENT_START, trace_id=_OTHER_TRACE_ID, user_id="u")
    assert _TRACE_ID not in telemetry._runs  # noqa: SLF001 — sweep снял брошенный
    telemetry.write_run({"trace_id": _OTHER_TRACE_ID, "outcome": "done"}, latency_ms=5)

    # Брошенный прогон — не терминал FSM: в agent_runs_total он не считается.
    assert 'agent_runs_total{status="clarification"}' not in telemetry.render()

    spans = _spans(telemetry, exporter)
    roots = [
        span
        for span in spans
        if span.name == "agent.run" and format(span.context.trace_id, "032x") == _TRACE_ID
    ]
    assert len(roots) == 1
    assert roots[0].attributes["status"] == "clarification"
    assert roots[0].attributes["outcome"] == "clarification"
    # Как у терминала: не-ok корень — ERROR (единый вид статуса в Jaeger).
    assert roots[0].status.status_code.name == "ERROR"


def test_long_run_recent_pause_not_swept(
    telemetry: OtelTelemetry, exporter: InMemorySpanExporter
) -> None:
    """Регресс I1 финального ревью: TTL паузы не зависит от длительности прогона."""
    _record(telemetry, EVENT_AGENT_START, trace_id=_TRACE_ID, user_id="u")
    _record(telemetry, EVENT_GRAPH_NODE, node="plan_joins")
    # Долгий активный сегмент: прогон стартовал задолго до паузы.
    telemetry._runs[_TRACE_ID].started_monotonic -= (  # noqa: SLF001 — сценарий
        telemetry._paused_run_ttl_s * 2  # noqa: SLF001
    )
    _record(telemetry, EVENT_GRAPH_NODE, node="clarify")
    telemetry.pause_run(_TRACE_ID)

    _record(telemetry, EVENT_AGENT_START, trace_id=_OTHER_TRACE_ID, user_id="u")
    assert _TRACE_ID in telemetry._runs  # noqa: SLF001 — свежая пауза не снята
    telemetry.write_run({"trace_id": _OTHER_TRACE_ID, "outcome": "done"}, latency_ms=5)

    telemetry.resume_run(_TRACE_ID)
    _record(telemetry, EVENT_GRAPH_NODE, node="generate_sql")
    _record(telemetry, EVENT_LLM_COMPLETE, role="mid", model="m", latency_ms=10)
    telemetry.write_run({"trace_id": _TRACE_ID, "outcome": "done"}, latency_ms=200)

    spans = _spans(telemetry, exporter)
    traced = [span for span in spans if format(span.context.trace_id, "032x") == _TRACE_ID]
    names = {span.name for span in traced}
    assert "node.generate_sql" in names  # resume-сегмент не потерян
    assert "llm.complete" in names
    assert len([span for span in traced if span.name == "agent.run"]) == 1


def test_span_durations_match_latency_ms(
    telemetry: OtelTelemetry, exporter: InMemorySpanExporter
) -> None:
    """Регресс C1: длительность спана = latency_ms, а не latency_ms×1000 секунд.

    Единица OTel — наносекунды: 1500 мс = 1_500_000_000 нс. Ошибка множителя
    давала 1500 с и ломала waterfall в Jaeger (ревью S18 C1).
    """
    _run_full_flight(telemetry)
    spans = _spans(telemetry, exporter)
    llm = _by_name(spans, "llm.complete")
    sql = _by_name(spans, "sql.execute")
    assert llm.end_time - llm.start_time == 1_500 * _NS_PER_MS
    assert sql.end_time - sql.start_time == 80 * _NS_PER_MS
    root = _by_name(spans, "agent.run")
    assert format(llm.context.trace_id, "032x") == _TRACE_ID
    assert llm.parent.span_id == _by_name(spans, "node.generate_sql").context.span_id
    assert root.context.trace_id == llm.context.trace_id


def test_synthetic_root_duration_matches_latency(
    telemetry: OtelTelemetry, exporter: InMemorySpanExporter
) -> None:
    """Регресс C1: cross-process resume — корень не длиннее/короче latency_ms."""
    telemetry.write_run({"trace_id": _TRACE_ID, "outcome": "done"}, latency_ms=1800)
    root = _by_name(_spans(telemetry, exporter), "agent.run")
    duration = root.end_time - root.start_time
    assert duration == pytest.approx(1800 * _NS_PER_MS, rel=0.01)
    assert root.attributes["agent.trace_id"] == _TRACE_ID


def test_pause_resume_keeps_waterfall(
    telemetry: OtelTelemetry, exporter: InMemorySpanExporter
) -> None:
    """Регресс I6: пауза A → новый вопрос B → resume A не теряет спаны A."""
    _record(telemetry, EVENT_AGENT_START, trace_id=_TRACE_ID, user_id="u")
    _record(telemetry, EVENT_GRAPH_NODE, node="clarify")
    telemetry.pause_run(_TRACE_ID)

    _record(telemetry, EVENT_AGENT_START, trace_id=_OTHER_TRACE_ID, user_id="u")
    _record(telemetry, EVENT_GRAPH_NODE, node="generate_sql")
    telemetry.write_run({"trace_id": _OTHER_TRACE_ID, "outcome": "done"}, latency_ms=100)

    telemetry.resume_run(_TRACE_ID)
    _record(telemetry, EVENT_GRAPH_NODE, node="generate_sql")
    _record(telemetry, EVENT_LLM_COMPLETE, role="mid", model="m", latency_ms=10)
    telemetry.write_run({"trace_id": _TRACE_ID, "outcome": "done"}, latency_ms=200)

    spans = _spans(telemetry, exporter)
    roots = [
        span
        for span in spans
        if span.name == "agent.run" and format(span.context.trace_id, "032x") == _TRACE_ID
    ]
    assert len(roots) == 1  # корень A закрыт ровно один раз (не вытеснен B)
    root = roots[0]
    assert root.status.status_code.name == "OK"
    assert root.attributes["status"] == "ok"
    nodes = [
        span
        for span in spans
        if span.name == "node.generate_sql" and format(span.context.trace_id, "032x") == _TRACE_ID
    ]
    assert len(nodes) == 1
    node = nodes[0]
    assert node.parent.span_id == root.context.span_id  # resume-спаны в трейсе A
    assert _by_name(spans, "llm.complete").parent.span_id == node.context.span_id


class _PropertyBreaker:
    """Как реальный адаптер: состояние breaker — property, не метод."""

    def __init__(self) -> None:
        self.open = False

    @property
    def breaker_open(self) -> bool:
        return self.open


def test_breaker_gauge_reads_property(
    telemetry: OtelTelemetry, exporter: InMemorySpanExporter
) -> None:
    """Регресс C3: `breaker_open` — property; gauge обязан её перечитывать."""
    llm = _PropertyBreaker()
    watch_breaker(telemetry, llm)
    assert "agent_breaker_open 0.0" in telemetry.render()
    llm.open = True
    assert "agent_breaker_open 1.0" in telemetry.render()
