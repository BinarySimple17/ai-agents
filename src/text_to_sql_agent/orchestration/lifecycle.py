"""Общие элементы жизненного цикла FSM: биндер узла и терминальные исходы.

Вынесено из `orchestration/graph.py` без изменения поведения (S11005, ruling
Q1 canon-check): целевой граф ReAct использует тот же биндер (`graph.node`/
`graph.node.exit`) и словарь терминальных payload (единый `TerminalOutcome`,
`budget_stop` → `incomplete=True`), не копируя реализацию.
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
from text_to_sql_agent.orchestration.routing import (
    FLAG_RETRY_MARKER,
    FLAG_RETRY_TARGET,
    TRANSITION_FLAGS,
)

State = Mapping[str, Any]


# Терминальные payload-дополнения (R3 ARCH-GATE S15): budget_stop — гвард капов
# перехватывает НА РЕБРЕ, узел не выполняется — частичные данные (compact/rows)
# в state нельзя выдавать за полное: incomplete ставит сам терминал
TERMINAL_PAYLOADS: dict[TerminalOutcome, dict[str, Any]] = {
    "budget_stop": {"incomplete": True},
}


def make_terminal(outcome: TerminalOutcome) -> Callable[[State], dict[str, Any]]:
    """Терминальный маркер: различимый payload исхода, затем END (state-agent v1.5).

    Все исходы — валидные done-состояния протокола, не исключения (ADR-002 §4).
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

    Вход — `graph.node` (без новых полей: семантику держат OTel-спаны и
    status-кадр), выход — отдельный факт `graph.node.exit` (ruling Q2 S58) с
    таймингом, `retry_count` гейта и `exit_kind`: `paused` у GraphInterrupt
    (clarify — пауза, не завершение), `error` у исключения, иначе `ok`.

    visited_nodes пишут только содержательные узлы (гейты/терминалы — glue, их
    ход виден через outcome/трейс) — печать порядка в CLI берётся отсюда (R3).
    На ре-входе (цикл ретрая/шаговый цикл) одноразовые флаги перехода
    (TRANSITION_FLAGS — «шаг готов», «есть ещё шаги», исходы key-set) прошлой
    итерации гасятся: одноразовый переход не может сработать дважды, иначе
    каркас зацикливается на стейл-флагах; учёт шагов ведёт код шагов (S14/S17).
    Решенческие флаги (вердикт узла) не гасятся — узел перерешает их сам.

    Гашение ДОЛЖНО дойти до state: узел, вернувший частичное обновление без
    route_flags (S05+ реализации с частичными апдейтами), всё равно получает
    очищенную карту (ревью S04 I3 — инвариант не на побочном свойстве заглушек).
    """
    # Импорт внутри: контракт старого каркаса — use-case-глубина; сохраняется
    # дословно при выносе (S11005) без изменения поведения build_fsm_app.
    from langgraph.errors import GraphInterrupt

    def binder(state: State) -> dict[str, Any]:
        started = time.perf_counter()
        exit_kind = EXIT_KIND_OK
        trace(tracer, EVENT_GRAPH_NODE, {PAYLOAD_NODE: name})
        try:
            prepared = state
            if name in (state.get("visited_nodes") or []):
                flags = state.get("route_flags") or {}
                prepared = {
                    **state,
                    "route_flags": {k: v for k, v in flags.items() if k not in TRANSITION_FLAGS},
                }
            updates = dict(node_fn(prepared))
            # Узел не трогал route_flags — очищенная карта уходит в state как есть
            # (для частичных апдейт S05+); вернул свои — его решение главнее
            updates.setdefault("route_flags", dict(prepared.get("route_flags") or {}))
            updates["visited_nodes"] = [*(state.get("visited_nodes") or []), name]
            return updates
        except GraphInterrupt:
            exit_kind = EXIT_KIND_PAUSED
            raise
        except Exception:
            exit_kind = EXIT_KIND_ERROR
            raise
        finally:
            # retry_count валиден только для активной цели ретрая (routing.
            # attempts_used) И её текущего визита (BL-083.2): после успешного
            # цикла счётчик остаётся в state и прилип бы к последующим узлам
            # как «повтор N»; маркер гейта отличает новый шаг/цикл того же узла.
            flags = state.get("route_flags") or {}
            retry_count = (
                (state.get("retry_count") or 0)
                if flags.get(FLAG_RETRY_TARGET) == name
                and flags.get(FLAG_RETRY_MARKER) == len(state.get("visited_nodes") or [])
                else 0
            )
            trace(
                tracer,
                EVENT_GRAPH_NODE_EXIT,
                {
                    PAYLOAD_NODE: name,
                    PAYLOAD_LATENCY_MS: round((time.perf_counter() - started) * 1000),
                    PAYLOAD_RETRY_COUNT: retry_count,
                    PAYLOAD_EXIT_KIND: exit_kind,
                },
            )

    return binder
