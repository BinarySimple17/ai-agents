"""Проекция трейс-событий прогона в SSE-кадр `step` (S58/feat-033, ruling Q1).

Форма контракта между трейсом и границей API — поэтому живёт в composition
(прецедент `answer_contract`), а не в бизнес-узлах: apps → composition.

Белый список полей и deny-by-default (ruling Q4). Наружу не идут: `user_id`
(вердикты), `detail` (события `*.unavailable`), промпты/тексты ответов, `model`
и токены (`llm.complete` → только `cost_rub`), сырые ошибки БД, SQL/аргументы/
строки данных и имена таблиц вне прав; целевые события плана таблиц не несут.
Проекция — по КЛЮЧАМ, не `dict(payload)`: будущее поле вердикта не протечёт
в браузер само по себе (trap 11 S58).
"""

from __future__ import annotations

from typing import Any

from text_to_sql_agent.application.ports.tracer import (
    EVENT_GRAPH_NODE,
    EVENT_GRAPH_NODE_EXIT,
    EVENT_LLM_COMPLETE,
    EVENT_SOLVE_STEP,
    PAYLOAD_COST_RUB,
    PAYLOAD_ERROR_CLASS,
    PAYLOAD_EXIT_KIND,
    PAYLOAD_LATENCY_MS,
    PAYLOAD_M1_FAILURES,
    PAYLOAD_NODE,
    PAYLOAD_REMAINING_LLM_CALLS,
    PAYLOAD_REMAINING_RUB,
    PAYLOAD_RETRY_COUNT,
    PAYLOAD_ROUTE,
    PAYLOAD_SQL_FAILURES,
    PAYLOAD_STEP,
    PAYLOAD_TOOL,
    ROUTE_BUDGET_STOP,
    ROUTE_DEGRADE,
    ROUTE_RETRY,
)
from text_to_sql_agent.application.services.m1_policy import failed_attempts

STEP_PHASE_ENTER = "enter"
STEP_PHASE_EXIT = "exit"
# Маршруты/признаки отказа, на которых M1/SQL-счётчик означает повтор шага.
_RETRY_EVIDENCE_ROUTES = frozenset({ROUTE_RETRY, ROUTE_DEGRADE, ROUTE_BUDGET_STOP})

# Поля кадра `step` — и только они (openapi `StepEvent`). Новый ключ здесь —
# осознанное расширение контракта, а не побочный эффект проекции.
# S11010/BL-105: +tool/step/error_class/remaining_llm_calls/remaining_rub
# (аддитивное расширение openapi 1.4.0; S11013/1.4.1 — attempt из solve.step).
STEP_KEYS: frozenset[str] = frozenset(
    {
        "node",
        "phase",
        "duration_ms",
        "attempt",
        "verdict",
        "tables",
        "join_edges",
        "fields",
        "cost_rub",
        "tool",
        "step",
        "error_class",
        "remaining_llm_calls",
        "remaining_rub",
    }
)


def build_step_event(trace: Any) -> dict[str, Any] | None:
    """Событие трейса → кадр `step`; событие вне белого списка → None.

    `graph.node`/`graph.node.exit` — фазы входа/выхода узла; `llm.complete` —
    стоимость (`cost_rub`); `solve.step` — факт шага ReAct по белому списку.
    """
    event = getattr(trace, "event", None)
    payload = getattr(trace, "payload", None)
    if not isinstance(event, str) or not isinstance(payload, dict):
        return None

    step: dict[str, Any] = {}
    if event == EVENT_GRAPH_NODE:
        step = {"node": payload.get(PAYLOAD_NODE), "phase": STEP_PHASE_ENTER}
    elif event == EVENT_GRAPH_NODE_EXIT:
        step = {
            "node": payload.get(PAYLOAD_NODE),
            "phase": STEP_PHASE_EXIT,
            "duration_ms": _as_int(payload.get(PAYLOAD_LATENCY_MS)),
            "attempt": _as_int(payload.get(PAYLOAD_RETRY_COUNT)),
            "verdict": _as_text(payload.get(PAYLOAD_EXIT_KIND)),
        }
    elif event == EVENT_LLM_COMPLETE:
        cost = payload.get(PAYLOAD_COST_RUB)
        if isinstance(cost, bool) or not isinstance(cost, (int, float)):
            return None
        step = {"cost_rub": float(cost)}
    elif event == EVENT_SOLVE_STEP:
        # BL-105/S11010/R7: кадр-факт шага ReAct без phase (reason/act уже дают
        # graph.node/exit); solve.tool в SSE не проецируется — остаётся трассой.
        node = _as_text(payload.get(PAYLOAD_NODE))
        if node is None:
            return None
        step = {
            "node": node,
            "duration_ms": _as_int(payload.get(PAYLOAD_LATENCY_MS)),
            "verdict": _as_text(payload.get(PAYLOAD_ROUTE)),
            "attempt": _retry_attempt(payload),
            "tool": _as_text(payload.get(PAYLOAD_TOOL)),
            "step": _as_int(payload.get(PAYLOAD_STEP)),
            "error_class": _as_text(payload.get(PAYLOAD_ERROR_CLASS)),
            "remaining_llm_calls": _as_int(payload.get(PAYLOAD_REMAINING_LLM_CALLS)),
            "remaining_rub": _as_number(payload.get(PAYLOAD_REMAINING_RUB)),
        }
    else:
        return None

    projected = {
        key: value for key, value in step.items() if key in STEP_KEYS and value is not None
    }
    if not projected:
        return None
    node = projected.get("node")
    if node is not None and (not isinstance(node, str) or not node):
        return None
    return projected


def _as_text(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def _retry_attempt(payload: dict[str, Any]) -> int | None:
    """Номер повтора шага ReAct: общая M1-формула ``failed_attempts``."""
    m1 = _as_int(payload.get(PAYLOAD_M1_FAILURES)) or 0
    sql = _as_int(payload.get(PAYLOAD_SQL_FAILURES)) or 0
    retries = failed_attempts(m1, sql)
    if retries <= 0:
        return None
    route = payload.get(PAYLOAD_ROUTE)
    if route in _RETRY_EVIDENCE_ROUTES or _as_text(payload.get(PAYLOAD_ERROR_CLASS)):
        return retries
    return None


def _as_int(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def _as_number(value: Any) -> float | None:
    """Число (int/float, не bool) → float; иное — None."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)
