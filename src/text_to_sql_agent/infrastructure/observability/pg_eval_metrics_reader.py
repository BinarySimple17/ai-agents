"""Адаптер чтения метрик eval-отчёта под ролью `agent_analytics` (S55/feat-032).

Читает ТОЛЬКО представление `v_eval_runs` (миграция 0015): trace_id, status,
latency_ms, ttft_ms, cost_rub, truncated. PII-поля `query_trace` (вопрос, SQL,
допущения) в представление не входят — SELECT на базовую таблицу роли не
выдаётся (security §2.2: аналитический слой — views).

Соединение короткоживущее (one-shot отчёт), `connect_timeout` и
`statement_timeout` — как у канала трейса: недоступная аналитика не подвешивает
отчёт (fail-fast понятной ошибкой).
"""

from collections.abc import Sequence
from uuid import UUID

import psycopg
from psycopg.rows import dict_row

from text_to_sql_agent.application.ports.eval_metrics import TraceMetricsRecord

_CONNECT_TIMEOUT_S = 5
_STATEMENT_TIMEOUT_MS = 10_000

_FETCH_SQL = """
SELECT trace_id::text AS trace_id, status, latency_ms, ttft_ms, cost_rub, truncated
FROM v_eval_runs
WHERE trace_id = ANY(%s)
"""


class PgEvalMetricsReader:
    """`EvalMetricsReader` на psycopg 3 под DSN `agent_analytics`."""

    def __init__(self, dsn: str) -> None:
        self._dsn = dsn

    def fetch(self, trace_ids: Sequence[str]) -> dict[str, TraceMetricsRecord]:
        """Метрики по trace_id; отсутствующие строки просто не попадают в ответ."""
        if not trace_ids:
            return {}
        parsed: list[UUID] = []
        for trace_id in trace_ids:
            try:
                parsed.append(UUID(trace_id))
            except ValueError:
                continue  # не-uuid не мог попасть в трейс — пропуск, не падение отчёта
        if not parsed:
            return {}
        with (
            psycopg.connect(
                self._dsn,
                connect_timeout=_CONNECT_TIMEOUT_S,
                options=f"-c statement_timeout={_STATEMENT_TIMEOUT_MS}",
            ) as conn,
            conn.cursor(row_factory=dict_row) as cur,
        ):
            cur.execute(_FETCH_SQL, (parsed,))
            rows = cur.fetchall()
        return {
            str(row["trace_id"]): TraceMetricsRecord(
                trace_id=str(row["trace_id"]),
                status=row["status"],
                latency_ms=row["latency_ms"],
                ttft_ms=row["ttft_ms"],
                cost_rub=float(row["cost_rub"]) if row["cost_rub"] is not None else None,
                truncated=bool(row["truncated"]),
            )
            for row in rows
        }
