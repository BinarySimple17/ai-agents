"""Сборка live-наблюдаемости процесса (S18/feat-018): состав, не утечка в apps.

`apps` не импортируют `infrastructure` напрямую (контракт import-linter S30):
CLI и `agent-api` получают готовый OTel-контур отсюда. Формат логов резолвится
composition (R3): долгоживущий процесс — json, CLI — console, явный
`LOG_FORMAT` в Settings главнее.

Возвращается кортеж: финализатор/метрики (`OtelTelemetry`) и sink'и цепочки
`Tracer` в порядке «OTel → JSON-лог» (первым открывается корневой спан, потом
лог видит trace_id).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from text_to_sql_agent.application.ports.tracer import Tracer
from text_to_sql_agent.config.settings import Settings
from text_to_sql_agent.infrastructure.observability.json_logging import (
    configure_logging,
    event_log_tracer_for,
    resolve_log_format,
)
from text_to_sql_agent.infrastructure.observability.otel import OtelTelemetry


@dataclass(slots=True)
class Observability:
    """Готовый контур процесса: OTel-телеметрия + приёмники событий."""

    telemetry: OtelTelemetry
    tracer_sinks: list[Tracer]


def build_observability(
    settings: Settings,
    *,
    service_name: str,
    service_version: str,
    default_log_format: str,
) -> Observability:
    """Собрать OTel-контур: логи, спаны/метрики, sinks цепочки `Tracer`."""
    log_format = resolve_log_format(settings.log_format, default=default_log_format)
    configure_logging(log_format)
    telemetry = OtelTelemetry(
        traces_endpoint=settings.otel_traces_endpoint,
        service_name=service_name,
        service_version=service_version,
        enabled=settings.otel_enabled,
        # TTL брошенного clarify-прогона — тот же, что у чекпоинта сессии.
        paused_run_ttl_s=float(settings.clarify_session_ttl_s),
    )
    sinks: list[Tracer] = [telemetry]
    event_log = event_log_tracer_for(log_format, trace_id_provider=telemetry.current_trace_id)
    if event_log is not None:
        sinks.append(event_log)
    return Observability(telemetry=telemetry, tracer_sinks=sinks)


def watch_breaker(telemetry: OtelTelemetry, llm: Any) -> None:
    """R2: observable-gauge `agent_breaker_open` — состояние адаптера (порт не обещает).

    Реальный адаптер (`openai_provider`) отдаёт состояние **property**
    `breaker_open`, а не метод (ревью S18 C3): регистрируем лямбду, которая
    перечитывает атрибут на каждый scrape. callable-ветка — совместимость с
    адаптерами-методами и стабами.
    """
    breaker = getattr(llm, "breaker_open", None)
    if breaker is None:
        return
    if callable(breaker):
        telemetry.watch_breaker(lambda: bool(breaker()))
        return
    telemetry.watch_breaker(lambda: bool(getattr(llm, "breaker_open", False)))
