"""Обёртка `SQLExecutor` — факт исполнения SQL в порт `Tracer` (S18/feat-018).

Единственный механизм SQL-спана — событие порта (ruling R1/R2 ARCH-GATE S18):
адаптер psycopg авто-инструментацией НЕ оборачивается — `db.statement` понёс бы
текст SQL (PII, observability §2.2). Обёртка живёт в composition-сборке контейнера
(`build_container`), `application`/`orchestration` не знают о телеметрии.

Payload без текста запроса: `datasource`, `outcome` (ok|error), `latency_ms`,
`row_count`, `truncated`, при сбое — `error_class`. Спан `sql.execute` и
атрибуты строит sink OTel (`infrastructure/observability/otel.py`).
"""

import time
from typing import Any

from text_to_sql_agent.application.ports.sql_executor import (
    QueryRequest,
    QueryResult,
    SQLExecutionError,
    SQLExecutor,
)
from text_to_sql_agent.application.ports.tracer import (
    EVENT_SQL_QUERY,
    PAYLOAD_DATASOURCE,
    Tracer,
)
from text_to_sql_agent.domain.entities import RunContext, Trace

_MS_PER_S = 1000.0
_DATASOURCE = "postgres"
_OUTCOME_OK = "ok"
_OUTCOME_ERROR = "error"


class InstrumentedSQLExecutor:
    """`SQLExecutor`-декоратор: событие `sql.query` на каждый вызов (best-effort)."""

    def __init__(self, executor: SQLExecutor, *, tracer: Tracer) -> None:
        self._executor = executor
        self._tracer = tracer

    def __getattr__(self, name: str) -> Any:
        """Делегировать прочие методы адаптера (e.g. `ping` readiness, S50)."""
        return getattr(self._executor, name)

    def execute(self, request: QueryRequest, *, ctx: RunContext) -> QueryResult:
        started = time.monotonic()
        try:
            result = self._executor.execute(request, ctx=ctx)
        except SQLExecutionError as exc:
            self._emit(
                outcome=_OUTCOME_ERROR,
                latency_ms=self._elapsed_ms(started),
                error_class=exc.error_class.value,
            )
            raise
        self._emit(
            outcome=_OUTCOME_OK,
            latency_ms=self._elapsed_ms(started),
            row_count=result.row_count,
            truncated=result.truncated,
        )
        return result

    @staticmethod
    def _elapsed_ms(started: float) -> int:
        return round((time.monotonic() - started) * _MS_PER_S)

    def _emit(self, **payload: Any) -> None:
        try:
            self._tracer.record(
                Trace(
                    event=EVENT_SQL_QUERY,
                    payload={
                        PAYLOAD_DATASOURCE: _DATASOURCE,
                        **payload,
                    },
                )
            )
        except Exception:  # best-effort: телеметрия не рвёт канал данных
            return
