"""Порт чтения метрик eval-отчёта из `query_trace` (S55/feat-032).

Отчёт ДЗ-06 берёт p95 latency/TTFT и стоимость из строки трейса (FR-11 —
system of record), а не из ожиданий прогона. Чтение — отдельная read-only роль
`agent_analytics` через представление `v_eval_runs`: PII-поля `query_trace`
(вопрос, SQL, допущения) в представление не входят — базовый доступ агентных
ролей не расширяется (security §2.2, ruling ARCH-GATE S55).

Порт описывает только выборку по `trace_id` (раннер знает идентификаторы из
контракта ответа); IO-адаптер — `infrastructure/observability/pg_eval_metrics_reader.py`.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol, runtime_checkable


@dataclass(frozen=True, slots=True)
class TraceMetricsRecord:
    """Не-PII метрики одной строки трейса (поля `v_eval_runs`)."""

    trace_id: str
    status: str | None = None
    latency_ms: int | None = None
    ttft_ms: int | None = None
    cost_rub: float | None = None
    truncated: bool = False


@runtime_checkable
class EvalMetricsReader(Protocol):
    """Read-only выборка метрик трейсов по идентификаторам."""

    def fetch(self, trace_ids: Sequence[str]) -> dict[str, TraceMetricsRecord]: ...
