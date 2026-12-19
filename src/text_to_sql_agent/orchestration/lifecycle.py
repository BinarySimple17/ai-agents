"""Общие элементы жизненного цикла целевого FSM: биндер узла и терминалы.

Целевой граф ReAct использует биндер (`graph.node`/`graph.node.exit`) и
словарь терминальных payload (единый `TerminalOutcome`, `budget_stop` →
`incomplete=True`) без дублирования в `react_graph.py`.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping
from typing import Any

from text_to_sql_agent.application.ports.tracer import (
    EVENT_GRAPH_NODE,
    EVENT_GRAPH_NODE_EXIT,
    EXIT_KIND_ERROR,
    EXIT_KIND_OK,
    EXIT_KIND_PAUSED,
    PAYLOAD_EXIT_KIND,
    PAYLOAD_LATENCY_MS,
    PAYLOAD_NODE,
    PAYLOAD_RETRY_COUNT,
    Tracer,
)
from text_to_sql_agent.domain.entities import TerminalOutcome, Trace

State = Mapping[str, Any]

# Целевой solve ведёт M1/ремонт в solve.step (m1_failures/sql_failures), а не
# в per-node retry_count; событие graph.node.exit сохраняет контракт поля.
TARGET_NODE_RETRY_COUNT = 0


# Терминальные payload-дополнения (R3 ARCH-GATE S15): budget_stop — частичные
# данные в state нельзя выдавать за полное: incomplete ставит сам терминал.
TERMINAL_PAYLOADS: dict[TerminalOutcome, dict[str, Any]] = {
    "budget_stop": {"incomplete": True},
}


def make_terminal(outcome: TerminalOutcome) -> Callable[[State], dict[str, Any]]:
    """Терминальный маркер: различимый payload исхода, затем END (ADR-002 §4).

    Все исходы — валидные done-состояния протокола, не исключения.
    """

    def terminal(state: State) -> dict[str, Any]:
        payload: dict[str, Any] = {"outcome": outcome}
        payload.update(TERMINAL_PAYLOADS.get(outcome, {}))
        return payload

    return terminal


def trace(tracer: Tracer | None, event: str, payload: dict[str, Any]) -> None:
    """Запись события узла — best-effort: трейсер не влияет на исход прогона.

    Вызывается и в `finally` выхода узла: исключение записи не должно
    подменять/маскировать исключение самого узла (Ловушка 4 S58).
    """
    if tracer is None:
        return
    try:
        tracer.record(Trace(event=event, payload=payload))
    except Exception:  # noqa: BLE001 — трейс best-effort, прогон не рвётся
        return


def content_binder(
    name: str, node_fn: Callable[[State], dict[str, Any]], tracer: Tracer | None
) -> Callable[[State], dict[str, Any]]:
    """Обёртка содержательного узла: трейс-спан + запись порядка обхода.

    Вход — `graph.node`, выход — отдельный факт `graph.node.exit` с таймингом,
    `retry_count` (целевой solve ведёт M1 в solve.step — здесь 0) и `exit_kind`:
    `paused` у GraphInterrupt (clarify — пауза, не завершение), `error` у
    исключения, иначе `ok`.

    visited_nodes пишут только содержательные узлы (гейты/терминалы — glue, их
    ход виден через outcome/трейс) — печать порядка в CLI берётся отсюда.
    """
    from langgraph.errors import GraphInterrupt

    def binder(state: State) -> dict[str, Any]:
        started = time.perf_counter()
        exit_kind = EXIT_KIND_OK
        trace(tracer, EVENT_GRAPH_NODE, {PAYLOAD_NODE: name})
        try:
            updates = dict(node_fn(state))
            # Узел, вернувший частичное обновление без route_flags, сохраняет
            # текущую карту (очистка одноразовых флагов V5 не нужна: целевые
            # флаги перерешаются узлами на каждом входе).
            updates.setdefault("route_flags", dict(state.get("route_flags") or {}))
            updates["visited_nodes"] = [*(state.get("visited_nodes") or []), name]
            return updates
        except GraphInterrupt:
            exit_kind = EXIT_KIND_PAUSED
            raise
        except Exception:
            exit_kind = EXIT_KIND_ERROR
            raise
        finally:
            trace(
                tracer,
                EVENT_GRAPH_NODE_EXIT,
                {
                    PAYLOAD_NODE: name,
                    PAYLOAD_LATENCY_MS: round((time.perf_counter() - started) * 1000),
                    PAYLOAD_RETRY_COUNT: TARGET_NODE_RETRY_COUNT,
                    PAYLOAD_EXIT_KIND: exit_kind,
                },
            )

    return binder
