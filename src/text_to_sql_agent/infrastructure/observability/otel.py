"""OTel-контур процесса (S18/feat-018, ADR-010 §4): спаны, метрики, `/metrics`.

Один `TracerProvider` и один `MeterProvider` на процесс; владелец — `AppRuntime`
(CLI — сам, flush/shutdown до выхода). Экспорт — OTLP/HTTP прямо в Jaeger
all-in-one, без коллектора (ADR-010 C1): эндпоинт протоколоспецифичен (полный
URL `/v1/traces`, не `host:4318`).

Механизм спанов — sink событий порта `Tracer` (ruling R1 ARCH-GATE S18):
терминального события в порту нет, поэтому корневой спан открывается на
`agent.start`, а закрывается финализатором composition по снимку терминального
state (`write_run`). События `llm.*` несут `node`/`attempt` корреляцией по
`graph.node` (прецедент писателя S49); SQL-факт приходит событием `sql.query`
от обёртки `SQLExecutor` — авто-инструментация psycopg ЗАПРЕЩЕНА:
`db.statement` понёс бы текст SQL (observability §2.2, PII).

Политика содержания: в атрибутах — идентификаторы, счётчики, латентности,
классы ошибок; текст вопроса и SQL не попадают (фильтр `privacy.py`).
Метрики — имена/типы/лейблы таблицы observability §2.3; лейблы только низкой
кардинальности (`node`, `role`, `model`, `status`, `class`, `result`).

Имена инструментов — с суффиксом `_total` (как в каноне §2.3): Prometheus-экспортёр
OTel не добавляет его повторно, а `agent_runs_total` в каноне — контракт.
`agent_cache_hits_total` заведён, но не эмитится до семантического кэша (feat-016);
`agent_breaker_open` — observable-gauge: колбэк `LLMProvider.breaker_open`
регистрирует composition (события «закрыт» в потоке нет — ruling R2).
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.exporter.prometheus import PrometheusMetricReader
from opentelemetry.metrics import CallbackOptions, Observation
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SpanExporter
from opentelemetry.trace import (
    NonRecordingSpan,
    Span,
    SpanContext,
    Status,
    StatusCode,
    TraceFlags,
    set_span_in_context,
)
from prometheus_client import CollectorRegistry, generate_latest

from text_to_sql_agent.application.ports.tracer import (
    EVENT_AGENT_START,
    EVENT_CLARIFY_INTERRUPT,
    EVENT_GRAPH_NODE,
    EVENT_LLM_BREAKER_OPEN,
    EVENT_LLM_COMPLETE,
    EVENT_LLM_REJECT,
    EVENT_LLM_TIMEOUT,
    EVENT_RATE_LIMITED,
    EVENT_SOLVE_STEP,
    EVENT_SOLVE_TOOL,
    EVENT_SQL_QUERY,
    EVENT_VALIDATE_SQL_VERDICT,
    PAYLOAD_DATASOURCE,
    PAYLOAD_ERROR_CLASS,
    PAYLOAD_LATENCY_MS,
    PAYLOAD_NODE,
    PAYLOAD_OUTCOME,
    PAYLOAD_POLICY_DENIED,
    PAYLOAD_REMAINING_RUB,
    PAYLOAD_ROLE,
    PAYLOAD_ROUTE,
    PAYLOAD_ROW_COUNT,
    PAYLOAD_STATUS,
    PAYLOAD_TIMEOUT_S,
    PAYLOAD_TOOL,
    PAYLOAD_TRUNCATED,
    PAYLOAD_TTFT_MS,
    ROUTE_FINISH,
)
from text_to_sql_agent.domain.entities import Trace
from text_to_sql_agent.infrastructure.observability.privacy import public_payload
from text_to_sql_agent.infrastructure.observability.terminal_status import (
    STATUS_BY_OUTCOME,
    terminal_status,
)

_METER_NAME = "text-to-sql-agent"
_RUN_SPAN_NAME = "agent.run"
_NODE_SPAN_PREFIX = "node."
_LLM_COMPLETE_SPAN_NAME = "llm.complete"
_LLM_TIMEOUT_SPAN_NAME = "llm.timeout"
_LLM_REJECT_SPAN_NAME = "llm.reject"
_SQL_SPAN_NAME = "sql.execute"

# Экспортёр: таймаут короткий — телеметрия best-effort и не держит ответ
# пользователю; недоступный Jaeger не должен превращать shutdown CLI в простой.
_EXPORT_TIMEOUT_S = 2.0
# Batch: события копятся 2 s, хвост гарантирует force_flush/shutdown.
_BATCH_SCHEDULE_DELAY_MS = 2000.0

# Гистограммы покрывают пороги §4: латентность — порог 20 s (NFR-1), TTFT — 3 s.
_LLM_LATENCY_BUCKETS_S: tuple[float, ...] = (0.25, 0.5, 1, 2, 3, 5, 8, 10, 15, 20, 25, 30, 60)
_LLM_TTFT_BUCKETS_S: tuple[float, ...] = (0.1, 0.25, 0.5, 1, 2, 3, 4, 5, 10)
# Бакеты остатка бюджета на finish (S11010/R6): от исчерпания до типового капа 2 ₽.
_REACT_REMAINING_RUB_BUCKETS: tuple[float, ...] = (0.0, 0.1, 0.25, 0.5, 1.0, 2.0)
_CLARIFY_OUTCOME_PAUSED = "paused"

# Канон §2.3: validator эмитит только hallucination/deny (join/step заведены, но
# не эмитятся — сноска observability §2.3, ruling R2). Outcome валидатора —
# `denied` (ADR-005), лейбл канона — `deny`.
_VALIDATOR_REJECT_LABELS = {"hallucination": "hallucination", "denied": "deny"}

_MS_PER_S = 1000.0
# Обратный перевод мс → нс для start_time спанов: OTel SDK принимает нс.
_NS_PER_MS = 1_000_000
# TTL заброшенного clarify-прогона (ревью S18-рере: без sweep пауза копила
# открытые корни бесконечно). Дефолт синхронизирован с
# `Settings.clarify_session_ttl_s` (600 s); composition передаёт фактическое.
_DEFAULT_PAUSED_RUN_TTL_S = 600.0
_TRACE_ID_HEX_LEN = 32
# span_id родителя-заглушки: валидный ненулевой id — Jaeger покажет
# экспортированный спан корнем трейса (родителя в трейсе нет).
_FAKE_PARENT_SPAN_ID = 1


@dataclass
class _RunState:
    """Открытые спаны прогона: корень + текущий узел (waterfall)."""

    trace_id: str
    root: Span
    node_span: Span | None = None
    node_name: str | None = None
    # Используется только тест-сценарием «долгий прогон» (test_otel_tracer):
    # TTL паузы считается от paused_monotonic, в проде поле не читается.
    started_monotonic: float = field(default_factory=time.monotonic)
    # Пауза clarify: корень остаётся открытым, прогон ждёт resume — новый
    # `agent.start` не должен его закрывать/вытеснять (ревью S18 I6).
    paused: bool = False
    # TTL паузы отсчитывается от момента паузы, не от старта прогона: долгий
    # активный сегмент не должен «съедать» окно ожидания ответа (финальное ревью).
    paused_monotonic: float | None = None


def _forced_parent_context(trace_id: str | None) -> Any:
    """Контекст с заданным OTel trace id (R1): не-hex/пустой → новая трасса."""
    if not trace_id or len(trace_id) != _TRACE_ID_HEX_LEN:
        return None
    try:
        numeric = int(trace_id, 16)
    except ValueError:
        return None
    if numeric == 0:
        return None
    context = SpanContext(
        trace_id=numeric,
        span_id=_FAKE_PARENT_SPAN_ID,
        is_remote=True,
        trace_flags=TraceFlags(TraceFlags.SAMPLED),
    )
    return set_span_in_context(NonRecordingSpan(context))


def _now_ns() -> int:
    return time.time_ns()


def _labels(**values: Any) -> dict[str, str | bool | int | float]:
    """Лейблы метрик: только непустые значения (пустой лейбл — лишняя серия)."""
    return {key: value for key, value in values.items() if value not in (None, "")}


def _float(value: Any) -> float | None:
    """Число из payload: bool — не число (латентность/токены — int/float)."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    return None


def _set_attributes(span: Span, attributes: Mapping[str, Any]) -> None:
    """Атрибуты спана — только скаляры; None/пустые не пишутся."""
    for key, value in attributes.items():
        if value is None or value == "":
            continue
        if isinstance(value, (bool, int, float, str)):
            span.set_attribute(key, value)


class OtelTelemetry:
    """Sink `Tracer` + финализатор прогона: OTel-спаны и метрики §2.3.

    Реализует контракт `composition.trace_finalizer_runner.RunFinalizer`
    (`write_run`) и порт `Tracer` (`record`). Best-effort: исключение экспортёра
    не рвёт прогон (BatchSpanProcessor логирует сам); ответ пользователю не
    зависит от телеметрии.
    """

    def __init__(
        self,
        *,
        traces_endpoint: str,
        service_name: str,
        service_version: str,
        enabled: bool = True,
        span_exporter: SpanExporter | None = None,
        paused_run_ttl_s: float = _DEFAULT_PAUSED_RUN_TTL_S,
    ) -> None:
        self._lock = threading.Lock()
        self._runs: dict[str, _RunState] = {}
        self._current_trace_id: str | None = None
        self._breaker_open: Callable[[], bool] | None = None
        self._paused_run_ttl_s = paused_run_ttl_s

        resource = Resource.create(
            {"service.name": service_name, "service.version": service_version}
        )
        self._tracer_provider = TracerProvider(resource=resource)
        # `span_exporter` — шов тестов (InMemorySpanExporter, без сети); в
        # production — OTLP/HTTP, один BatchSpanProcessor (ADR-010 C1).
        exporter = span_exporter
        if exporter is None and enabled:
            exporter = OTLPSpanExporter(endpoint=traces_endpoint, timeout=_EXPORT_TIMEOUT_S)
        if exporter is not None:
            self._tracer_provider.add_span_processor(
                BatchSpanProcessor(
                    exporter,
                    schedule_delay_millis=_BATCH_SCHEDULE_DELAY_MS,
                )
            )
        self._tracer = self._tracer_provider.get_tracer(_METER_NAME)

        self._registry = CollectorRegistry()
        self._metric_reader = PrometheusMetricReader(
            registry=self._registry,
            disable_target_info=True,
            scope_info_enabled=False,
        )
        self._meter_provider = MeterProvider(metric_readers=[self._metric_reader])
        meter = self._meter_provider.get_meter(_METER_NAME)

        self._runs_total = meter.create_counter(
            "agent_runs_total",
            description="FSM runs by terminal status",
        )
        self._llm_calls_total = meter.create_counter(
            "agent_llm_calls_total",
            description="LLM calls by node and role",
        )
        self._llm_latency = meter.create_histogram(
            "agent_llm_latency_seconds",
            unit="s",
            description="LLM call latency by node and role (NFR-1)",
            explicit_bucket_boundaries_advisory=_LLM_LATENCY_BUCKETS_S,
        )
        self._llm_ttft = meter.create_histogram(
            "agent_llm_ttft_seconds",
            unit="s",
            description="LLM stream TTFT by role (NFR-1, R-C2)",
            explicit_bucket_boundaries_advisory=_LLM_TTFT_BUCKETS_S,
        )
        self._llm_cost = meter.create_counter(
            "agent_llm_cost_rub_total",
            description="LLM cost in rubles by node and role (NFR-2)",
        )
        # R2: инструмент заведён, эмиссия — с семантическим кэшем (feat-016).
        self._cache_hits = meter.create_counter(
            "agent_cache_hits_total",
            description="Semantic cache hits by result",
        )
        self._validator_rejects = meter.create_counter(
            "agent_validator_rejects_total",
            description="Validator rejections by class",
        )
        self._rate_limited = meter.create_counter(
            "agent_rate_limited_total",
            description="Rejected requests due to per-user rate limit",
        )
        # S11010/R6: метрики ReAct-шага (ADR-014 §4.7) — низкая кардинальность,
        # только кодовые поля (node/route/tool/status/class), без user_id/PII.
        self._react_steps = meter.create_counter(
            "agent_react_steps_total",
            description="ReAct solve steps by node and route",
        )
        self._react_tool_calls = meter.create_counter(
            "agent_react_tool_calls_total",
            description="ReAct tool calls by tool and status",
        )
        self._react_errors = meter.create_counter(
            "agent_react_errors_total",
            description="ReAct solve failures by error class",
        )
        self._react_acl_denied = meter.create_counter(
            "agent_acl_denied_total",
            description="ACL/policy denials in ReAct tool calls (target 0)",
        )
        self._clarify_total = meter.create_counter(
            "agent_clarify_total",
            description="Clarify pauses by outcome",
        )
        self._react_remaining_rub = meter.create_histogram(
            "agent_react_remaining_rub",
            unit="rub",
            description="Remaining budget at solve finish (rub)",
            explicit_bucket_boundaries_advisory=_REACT_REMAINING_RUB_BUCKETS,
        )
        self._breaker_gauge = meter.create_observable_gauge(
            "agent_breaker_open",
            callbacks=[self._observe_breaker],
            description="Circuit breaker state (1 — open) for the LLM gateway",
        )
        self._api_info = meter.create_gauge(
            "agent_api_info",
            description="Agent API process information",
        )
        self._api_info.set(1, {"version": service_version})

    # --- регистрация внешних зависимостей (composition) ---

    def watch_breaker(self, breaker_open: Callable[[], bool]) -> None:
        """R2: observable-gauge берёт состояние breaker колбэком из composition."""
        self._breaker_open = breaker_open

    def _observe_breaker(self, options: CallbackOptions) -> Iterable[Observation]:
        breaker = self._breaker_open
        value = 1 if breaker is not None and breaker() else 0
        return [Observation(value)]

    # --- пауза/возобновление прогона (ревью S18 I6) ---

    def pause_run(self, trace_id: str) -> None:
        """Clarify-пауза: корень ждёт resume, узел закрыт (не «работал 40 минут»)."""
        with self._lock:
            run = self._runs.get(trace_id)
            if run is not None:
                self._close_node(run)
                run.paused = True
                run.paused_monotonic = time.monotonic()
            if self._current_trace_id == trace_id:
                self._current_trace_id = None

    def resume_run(self, trace_id: str) -> None:
        """Resume: вернуть приостановленный прогон активным (in-process).

        События resume-сегмента (`graph.node`, `llm.*`, `sql.query`) иначе не к
        кому привязать: `agent.start` при продолжении не эмитится, а финализатор
        открыл бы лишь синтетический корень в самом конце.

        Ограничение: cross-process resume сюда не доходит — память паузы живёт
        в `TraceFinalizerRunner` процесса; для такого продолжения остаётся
        синтетический корень на терминале (S18-отчёт, ре-ревью Minor-3).
        """
        with self._lock:
            run = self._runs.get(trace_id)
            if run is None:
                return
            run.paused = False
            run.paused_monotonic = None
            self._current_trace_id = trace_id

    def _sweep_paused(self) -> None:
        """Снять заброшенные clarify-прогоны: TTL истёк — корень закрыт (утечка)."""
        now = time.monotonic()
        expired = [
            run
            for run in self._runs.values()
            if run.paused
            and run.paused_monotonic is not None
            and now - run.paused_monotonic >= self._paused_run_ttl_s
        ]
        for run in expired:
            self._close_node(run)
            # Исход — не терминал FSM, но и не «живой» прогон: фиксируем
            # clarification, чтобы брошенный трейс был различим в Jaeger.
            status = STATUS_BY_OUTCOME["clarification"]
            run.root.set_attribute("status", status)
            run.root.set_attribute("outcome", status)
            # Как у терминала (`write_run`): не-ok корень — ERROR, иначе
            # одинаковые статусы в Jaeger выглядели бы по-разному.
            run.root.set_status(Status(StatusCode.ERROR, status))
            run.root.end(end_time=_now_ns())
            self._runs.pop(run.trace_id, None)
            if self._current_trace_id == run.trace_id:
                self._current_trace_id = None

    # --- порт Tracer ---

    def record(self, trace: Trace) -> None:
        """Событие порта → спан/метрика (PII-поля отфильтрованы)."""
        event = trace.event
        payload = public_payload(trace.payload)
        with self._lock:
            if event == EVENT_AGENT_START:
                self._start_run(payload)
                return
            if event == EVENT_RATE_LIMITED:
                # Событие эмитится ДО прогона (guardrail границы API) — метрика
                # не зависит от открытого корневого спана.
                self._rate_limited.add(1)
                return
            run = self._current_run()
            if run is None:
                return
            if event == EVENT_GRAPH_NODE:
                self._enter_node(run, payload)
            elif event == EVENT_LLM_COMPLETE:
                self._record_llm_complete(run, payload)
            elif event == EVENT_LLM_TIMEOUT:
                self._record_llm_failure(run, _LLM_TIMEOUT_SPAN_NAME, payload)
            elif event == EVENT_LLM_REJECT:
                self._record_llm_failure(run, _LLM_REJECT_SPAN_NAME, payload)
            elif event == EVENT_SQL_QUERY:
                self._record_sql(run, payload)
            elif event == EVENT_VALIDATE_SQL_VERDICT:
                self._record_validator_verdict(payload)
            elif event == EVENT_SOLVE_STEP:
                self._record_solve_step(payload)
            elif event == EVENT_SOLVE_TOOL:
                self._record_solve_tool(payload)
            elif event == EVENT_CLARIFY_INTERRUPT:
                self._clarify_total.add(1, _labels(outcome=_CLARIFY_OUTCOME_PAUSED))
            elif event == EVENT_LLM_BREAKER_OPEN:
                self._add_span_event(run, event)

    # --- финализатор прогона (R1) ---

    def write_run(self, result: dict[str, Any], *, latency_ms: int | None = None) -> None:
        """Закрыть корневой спан прогона статусом терминала + `agent_runs_total`."""
        trace_id = result.get("trace_id")
        if not trace_id:
            return
        status = terminal_status(result)
        outcome = result.get("outcome")
        with self._lock:
            run = self._runs.pop(str(trace_id), None)
            synthetic = run is None
            if synthetic:
                # Resume в другом процессе/TTL-ветка: `agent.start` здесь не
                # звучал — синтетический корень, чтобы прогон был виден в Jaeger.
                duration_ms = latency_ms if latency_ms is not None else 0
                start_ns = _now_ns() - int(duration_ms * _NS_PER_MS)
                run = self._open_run(str(trace_id), start_ns=start_ns)
                run.root.set_attribute("agent.trace_id", str(trace_id))
            self._close_node(run)
            span_status = StatusCode.OK if status == "ok" else StatusCode.ERROR
            run.root.set_attribute("status", status)
            if outcome is not None:
                run.root.set_attribute("outcome", str(outcome))
            run.root.set_status(Status(span_status, None if status == "ok" else str(outcome)))
            run.root.end(end_time=_now_ns())
            if synthetic:
                # Синтетический корень не переживает финализацию: иначе словарь
                # копил бы закрытые прогоны (утечка на каждый TTL-resume).
                self._runs.pop(run.trace_id, None)
            if self._current_trace_id == run.trace_id:
                self._current_trace_id = None
            self._runs_total.add(1, _labels(status=status))

    # --- текущая корреляция (логи/тесты) ---

    def current_trace_id(self) -> str | None:
        """OTel trace id текущего прогона (hex) — для поля `trace_id` JSON-логов."""
        with self._lock:
            run = self._current_run()
            if run is None:
                return None
            context = run.root.get_span_context()
            return format(context.trace_id, "032x") if context.is_valid else None

    # --- спаны ---

    def _current_run(self) -> _RunState | None:
        if self._current_trace_id is None:
            return None
        return self._runs.get(self._current_trace_id)

    def _open_run(self, trace_id: str, *, start_ns: int | None = None) -> _RunState:
        root = self._tracer.start_span(
            _RUN_SPAN_NAME,
            context=_forced_parent_context(trace_id),
            start_time=start_ns,
        )
        context = root.get_span_context()
        if context.is_valid:
            root.set_attribute("trace_id", format(context.trace_id, "032x"))
        run = _RunState(trace_id=trace_id, root=root)
        self._runs[trace_id] = run
        self._current_trace_id = trace_id
        return run

    def _start_run(self, payload: Mapping[str, Any]) -> None:
        trace_id = str(payload.get("trace_id") or "")
        # TTL заброшенных пауз: новый вопрос — естественная точка уборки.
        self._sweep_paused()
        previous = self._current_run()
        if previous is not None and not previous.paused:
            # Защита от незакрытого прогона (дефект протокола): закрываем, чтобы
            # не растить открытые спаны бесконечно. Приостановленный clarify
            # прогон не трогаем — resume вернёт его в `_current_trace_id`.
            self._close_node(previous)
            previous.root.end(end_time=_now_ns())
            self._runs.pop(previous.trace_id, None)
        run = self._open_run(trace_id)
        run.root.set_attribute("agent.trace_id", trace_id)
        user_id = payload.get("user_id")
        if user_id:
            run.root.set_attribute("user_id", str(user_id))
        mode = payload.get("mode")
        if mode:
            run.root.set_attribute("mode", str(mode))

    def _enter_node(self, run: _RunState, payload: Mapping[str, Any]) -> None:
        name = str(payload.get(PAYLOAD_NODE) or "unknown")
        self._close_node(run)
        node_span = self._tracer.start_span(
            f"{_NODE_SPAN_PREFIX}{name}", context=set_span_in_context(run.root)
        )
        node_span.set_attribute(PAYLOAD_NODE, name)
        run.node_span = node_span
        run.node_name = name

    def _close_node(self, run: _RunState) -> None:
        if run.node_span is not None:
            run.node_span.end(end_time=_now_ns())
            run.node_span = None
            run.node_name = None

    def _node_context(self, run: _RunState) -> Any:
        if run.node_span is not None:
            return set_span_in_context(run.node_span)
        return set_span_in_context(run.root)

    def _node_label(self, run: _RunState, payload: Mapping[str, Any]) -> str:
        return run.node_name or str(payload.get(PAYLOAD_NODE) or "unknown")

    def _record_llm_complete(self, run: _RunState, payload: Mapping[str, Any]) -> None:
        latency_ms = _float(payload.get(PAYLOAD_LATENCY_MS))
        end_ns = _now_ns()
        start_ns = end_ns - int(latency_ms * _NS_PER_MS) if latency_ms else end_ns
        span = self._tracer.start_span(
            _LLM_COMPLETE_SPAN_NAME, context=self._node_context(run), start_time=start_ns
        )
        node = self._node_label(run, payload)
        role = str(payload.get(PAYLOAD_ROLE) or "unknown")
        _set_attributes(
            span,
            {
                PAYLOAD_NODE: node,
                PAYLOAD_ROLE: role,
                "model": payload.get("model"),
                "tokens_in": payload.get("tokens_in"),
                "tokens_out": payload.get("tokens_out"),
                "cost_rub": payload.get("cost_rub"),
                "finish_reason": payload.get("finish_reason"),
                "usage_missing": payload.get("usage_missing"),
                "text_from_reasoning": payload.get("text_from_reasoning"),
                PAYLOAD_TTFT_MS: payload.get(PAYLOAD_TTFT_MS),
            },
        )
        span.end(end_time=end_ns)

        labels = _labels(node=node, role=role)
        self._llm_calls_total.add(1, labels)
        if latency_ms is not None:
            self._llm_latency.record(latency_ms / _MS_PER_S, labels)
        ttft_ms = _float(payload.get(PAYLOAD_TTFT_MS))
        if ttft_ms is not None:
            self._llm_ttft.record(ttft_ms / _MS_PER_S, _labels(role=role))
        cost = _float(payload.get("cost_rub"))
        if cost is not None:
            self._llm_cost.add(cost, labels)

    def _record_llm_failure(
        self, run: _RunState, span_name: str, payload: Mapping[str, Any]
    ) -> None:
        span = self._tracer.start_span(span_name, context=self._node_context(run))
        _set_attributes(
            span,
            {
                PAYLOAD_NODE: self._node_label(run, payload),
                PAYLOAD_ROLE: payload.get(PAYLOAD_ROLE),
                "status_code": payload.get("status_code"),
                PAYLOAD_TIMEOUT_S: payload.get(PAYLOAD_TIMEOUT_S),
                "error_class": payload.get("error_class"),
            },
        )
        span.set_status(Status(StatusCode.ERROR))
        span.end(end_time=_now_ns())

    def _record_sql(self, run: _RunState, payload: Mapping[str, Any]) -> None:
        latency_ms = _float(payload.get(PAYLOAD_LATENCY_MS))
        end_ns = _now_ns()
        start_ns = end_ns - int(latency_ms * _NS_PER_MS) if latency_ms else end_ns
        span = self._tracer.start_span(
            _SQL_SPAN_NAME, context=self._node_context(run), start_time=start_ns
        )
        outcome = str(payload.get(PAYLOAD_OUTCOME) or "unknown")
        _set_attributes(
            span,
            {
                PAYLOAD_NODE: self._node_label(run, payload),
                PAYLOAD_DATASOURCE: payload.get(PAYLOAD_DATASOURCE),
                PAYLOAD_ROW_COUNT: payload.get(PAYLOAD_ROW_COUNT),
                PAYLOAD_TRUNCATED: payload.get(PAYLOAD_TRUNCATED),
                PAYLOAD_OUTCOME: outcome,
                PAYLOAD_ERROR_CLASS: payload.get(PAYLOAD_ERROR_CLASS),
            },
        )
        if outcome != "ok":
            span.set_status(Status(StatusCode.ERROR, outcome))
        span.end(end_time=end_ns)

    def _record_validator_verdict(self, payload: Mapping[str, Any]) -> None:
        outcome = str(payload.get(PAYLOAD_OUTCOME) or "")
        label = _VALIDATOR_REJECT_LABELS.get(outcome)
        if label is not None:
            self._validator_rejects.add(1, {"class": label})

    def _record_solve_step(self, payload: Mapping[str, Any]) -> None:
        """solve.step → счётчики шагов/ошибок/остатка ₽ (без SQL/текстов)."""
        node = str(payload.get(PAYLOAD_NODE) or "unknown")
        route = str(payload.get(PAYLOAD_ROUTE) or "unknown")
        self._react_steps.add(1, _labels(node=node, route=route))
        error_class = payload.get(PAYLOAD_ERROR_CLASS)
        if isinstance(error_class, str) and error_class:
            self._react_errors.add(1, _labels(**{"class": error_class}))
        if route == ROUTE_FINISH:
            remaining = _float(payload.get(PAYLOAD_REMAINING_RUB))
            if remaining is not None:
                self._react_remaining_rub.record(remaining, _labels())

    def _record_solve_tool(self, payload: Mapping[str, Any]) -> None:
        """solve.tool → счётчики вызовов/ACL-отказов и цель 0 (без аргументов/PII)."""
        tool = str(payload.get(PAYLOAD_TOOL) or "unknown")
        status = str(payload.get(PAYLOAD_STATUS) or "unknown")
        self._react_tool_calls.add(1, _labels(tool=tool, status=status))
        if payload.get(PAYLOAD_POLICY_DENIED) is True:
            self._react_acl_denied.add(1, _labels(tool=tool))

    def _add_span_event(self, run: _RunState, name: str) -> None:
        span = run.node_span or run.root
        span.add_event(name)

    # --- служебное ---

    def render(self) -> str:
        """Exposition-текст Prometheus (`text/plain; version=0.0.4`)."""
        return generate_latest(self._registry).decode("utf-8")

    def flush(self) -> None:
        """Отправить накопленные спаны (CLI — до выхода, Batch асинхронен)."""
        self._tracer_provider.force_flush()

    def shutdown(self) -> None:
        self._meter_provider.shutdown()
        self._tracer_provider.shutdown()
