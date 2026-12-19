"""Проекция трейс-событий прогона в SSE-кадр `step` (S58/feat-033, ruling Q1).

Форма контракта между трейсом и границей API — поэтому живёт в composition
(прецедент `answer_contract`), а не в бизнес-узлах: apps → composition.

Белый список полей и deny-by-default (ruling Q4). Наружу не идут: `user_id`
(вердикты), `detail` (события `*.unavailable`), промпты/тексты ответов, `model`
и токены (`llm.complete` → только `cost_rub`), сырые ошибки БД, имена таблиц
вне прав (план `plan_joins` уже отфильтрован ACL — проекция наследует права).
Проекция — по КЛЮЧАМ, не `dict(payload)`: будущее поле вердикта не протечёт
в браузер само по себе (trap 11 S58).
"""

from __future__ import annotations

from typing import Any

from text_to_sql_agent.application.ports.tracer import (
    EVENT_DIAGNOSE_VERDICT,
    EVENT_EXECUTE_PROBE,
    EVENT_GENERATE_SQL_VERDICT,
    EVENT_GRAPH_NODE,
    EVENT_GRAPH_NODE_EXIT,
    EVENT_LLM_COMPLETE,
    EVENT_PLAN_JOINS_VERDICT,
    EVENT_SKELETON_BUILT,
    EVENT_SOLVE_STEP,
    EVENT_VALIDATE_SQL_VERDICT,
    PAYLOAD_CANDIDATE_TABLES,
    PAYLOAD_COST_RUB,
    PAYLOAD_COUNTS,
    PAYLOAD_ERROR_CLASS,
    PAYLOAD_EXIT_KIND,
    PAYLOAD_JOIN_EDGES,
    PAYLOAD_JOIN_FROM,
    PAYLOAD_JOIN_TO,
    PAYLOAD_LATENCY_MS,
    PAYLOAD_NODE,
    PAYLOAD_OUTCOME,
    PAYLOAD_REMAINING_LLM_CALLS,
    PAYLOAD_REMAINING_RUB,
    PAYLOAD_RETRY_COUNT,
    PAYLOAD_ROUTE,
    PAYLOAD_STEP,
    PAYLOAD_TABLES,
    PAYLOAD_TOOL,
    PAYLOAD_VERDICT,
)

STEP_PHASE_ENTER = "enter"
STEP_PHASE_EXIT = "exit"

# Поля кадра `step` — и только они (openapi `StepEvent`). Новый ключ здесь —
# осознанное расширение контракта, а не побочный эффект проекции.
# S11010/BL-105: +tool/step/error_class/remaining_llm_calls/remaining_rub
# (аддитивное расширение openapi 1.4.0 для проекции `solve.step`).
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

# Ключи элемента `tables`: имя и (если известно) число строк.
STEP_TABLE_NAME = "name"
STEP_TABLE_ROWS = "rows"

# Узлы-источники вердиктов: событие → имя узла FSM для панелей решений.
_VERDICT_NODES: dict[str, str] = {
    EVENT_PLAN_JOINS_VERDICT: "plan_joins",
    EVENT_VALIDATE_SQL_VERDICT: "validate_sql",
    EVENT_GENERATE_SQL_VERDICT: "generate_sql",
    EVENT_DIAGNOSE_VERDICT: "diagnose_error",
    EVENT_EXECUTE_PROBE: "execute_sql",
}


def build_step_event(trace: Any) -> dict[str, Any] | None:
    """Событие трейса → кадр `step`; событие вне белого списка → None.

    `graph.node`/`graph.node.exit` — фазы входа/выхода узла; вердикты и факты
    (`plan_joins`, `validate_sql`, `generate_sql`, `diagnose`, `execute.probe`,
    `skeleton.built`) несут данные панелей; `llm.complete` — только `cost_rub`.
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
    elif event == EVENT_PLAN_JOINS_VERDICT:
        step = {
            "node": _VERDICT_NODES[event],
            "verdict": _as_text(payload.get(PAYLOAD_OUTCOME)),
            "tables": _name_rows(payload.get(PAYLOAD_CANDIDATE_TABLES)),
        }
    elif event == EVENT_EXECUTE_PROBE:
        step = {
            "node": _VERDICT_NODES[event],
            "verdict": _as_text(payload.get(PAYLOAD_VERDICT)),
            "tables": _counted_rows(payload.get(PAYLOAD_COUNTS)),
        }
    elif event in _VERDICT_NODES:
        verdict_key = "error_class" if event == EVENT_DIAGNOSE_VERDICT else PAYLOAD_OUTCOME
        step = {
            "node": _VERDICT_NODES[event],
            "verdict": _as_text(payload.get(verdict_key)),
        }
    elif event == EVENT_SKELETON_BUILT:
        step = {
            "node": "build_skeleton",
            "tables": _name_rows(payload.get(PAYLOAD_TABLES)),
            "join_edges": _join_edges(payload.get(PAYLOAD_JOIN_EDGES)),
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


def _as_int(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def _as_number(value: Any) -> float | None:
    """Число (int/float, не bool) → float; иное — None."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _name_rows(names: Any) -> list[dict[str, Any]] | None:
    """Имена таблиц → [{name, rows: None}]; не-список → None."""
    if not isinstance(names, (list, tuple)):
        return None
    rows = [
        {STEP_TABLE_NAME: name, STEP_TABLE_ROWS: None} for name in names if isinstance(name, str)
    ]
    return rows or None


def _counted_rows(counts: Any) -> list[dict[str, Any]] | None:
    """Счётчики пробы {table: n} → [{name, rows}] в стабильном порядке."""
    if not isinstance(counts, dict):
        return None
    rows = [
        {STEP_TABLE_NAME: name, STEP_TABLE_ROWS: count}
        for name, count in sorted(counts.items())
        if isinstance(name, str) and isinstance(count, int) and not isinstance(count, bool)
    ]
    return rows or None


def _join_edges(edges: Any) -> list[dict[str, str]] | None:
    """Пары join-рёбер → [{from, to}]: только эти два ключа (проекция)."""
    if not isinstance(edges, (list, tuple)):
        return None
    pairs: list[dict[str, str]] = []
    for edge in edges:
        if not isinstance(edge, dict):
            continue
        source = edge.get(PAYLOAD_JOIN_FROM)
        target = edge.get(PAYLOAD_JOIN_TO)
        if isinstance(source, str) and isinstance(target, str):
            pairs.append({PAYLOAD_JOIN_FROM: source, PAYLOAD_JOIN_TO: target})
    return pairs or None
