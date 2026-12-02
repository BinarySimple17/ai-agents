"""Терминалы FSM → статусы `query_trace` (S49/feat-026, переиспользуется S18).

Единый источник маппинга «исход прогона → статус строки»: писатель трейса
(`pg_trace_writer`) и live-метрика `agent_runs_total{status}` (OTel, S18) обязаны
называть исходы одинаково — две копии словаря разъедутся при правке (AGENTS.md
Working Rules: литерал в двух местах).

Словарь — контракт чек-листа `query_trace` (er-data-model, QUERY_TRACE): значения
совпадают с CHECK статусов; `done` — протокол ответа, `ok` — значение колонки.
"""

from collections.abc import Mapping
from typing import Any

STATUS_BY_OUTCOME = {
    "done": "ok",
    "clarification": "clarification",
    "degrade": "degrade",
    "fail": "fail",
    "overflow": "overflow",
    "short_circuit": "short_circuit",
    "rejected": "rejected",
    "budget_stop": "budget_stop",
    "degraded_out": "degraded_out",
}
UNKNOWN_OUTCOME_STATUS = "fail"  # fail-closed: чужой исход не маскируется «ok»


def terminal_status(result: Mapping[str, Any]) -> str:
    """Статус терминального прогона из снимка state (fail-closed к чужим исходам)."""
    return STATUS_BY_OUTCOME.get(result.get("outcome"), UNKNOWN_OUTCOME_STATUS)
