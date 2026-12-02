"""OTel-каркас процесса `agent-api` (S50/feat-027, ADR-010 §4).

MeterProvider + Prometheus MetricReader: `/metrics` отдаёт exposition того же
HTTP-сервера, что `/livez`/`/readyz` (observability §2.3/§5). Инструменты
агента (`agent_runs_total`, `agent_llm_*` и т.д.) заводит S18; здесь — минимум
процесса: gauge `agent_api_info{version=...}`.

Свой `CollectorRegistry` — процесс не пишет в глобальный реестр
`prometheus_client.REGISTRY`: тесты и повторная сборка не конфликтуют, `render`
детерминирован. `scope_info_enabled=False`/`disable_target_info=True` — без
служебных серий `otel_scope_info`/`target_info`: контракт v1 обещает минимум.
"""

from opentelemetry.exporter.prometheus import PrometheusMetricReader
from opentelemetry.sdk.metrics import MeterProvider
from prometheus_client import CollectorRegistry, generate_latest

_METER_NAME = "agent-api"


class ProcessMetrics:
    """Prometheus-экспортёр процесса: MeterProvider + собственный реестр."""

    def __init__(self, version: str) -> None:
        self._registry = CollectorRegistry()
        self._reader = PrometheusMetricReader(
            registry=self._registry,
            disable_target_info=True,
            scope_info_enabled=False,
        )
        self._provider = MeterProvider(metric_readers=[self._reader])
        meter = self._provider.get_meter(_METER_NAME)
        self._info = meter.create_gauge(
            "agent_api_info",
            description="Agent API process information",
        )
        self._info.set(1, {"version": version})

    def render(self) -> str:
        """Exposition-текст Prometheus (`text/plain; version=0.0.4`)."""
        return generate_latest(self._registry).decode("utf-8")

    def shutdown(self) -> None:
        self._provider.shutdown()
