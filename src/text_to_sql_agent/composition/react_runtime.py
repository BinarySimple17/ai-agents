"""Сборка ReAct-контура solve (S11004; composition — единственное место сборки).

`ReactRuntime` держит неизменяемые части контура (каталог, шлюз, ссылку на
`BudgetGuard`, капы из `Settings`) и фабрику per-run счётчиков `new_budget()`:
счётчики живут в state прогона, а не в singleton-композиции (ruling R4
canon-check S11004). Значения капов читаются только здесь из `Settings` —
application-слой `Settings` не импортирует.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from text_to_sql_agent.application.ports.budget_guard import BudgetGuard
from text_to_sql_agent.application.ports.llm_provider import LLMProvider
from text_to_sql_agent.application.ports.permission_store import PermissionStore
from text_to_sql_agent.application.ports.query_cost import QueryCostEstimator
from text_to_sql_agent.application.ports.schema_graph_store import SchemaGraphStore
from text_to_sql_agent.application.ports.schema_snapshot import SchemaSnapshotStore
from text_to_sql_agent.application.ports.sql_executor import SQLExecutor
from text_to_sql_agent.application.ports.tool import ToolHandler
from text_to_sql_agent.application.ports.tracer import Tracer
from text_to_sql_agent.application.ports.vector_store import VectorStore
from text_to_sql_agent.application.services.react_budget import ReactBudget
from text_to_sql_agent.application.services.react_clarify_node import (
    make_target_clarify_node,
)
from text_to_sql_agent.application.services.react_solve_nodes import (
    make_act_node,
    make_interpret_node,
    make_reason_node,
)
from text_to_sql_agent.application.services.react_tool_handlers import (
    build_base_tool_handlers,
)
from text_to_sql_agent.application.services.resolve_access_node import (
    make_resolve_access_node,
)
from text_to_sql_agent.application.services.resolve_access_service import ResolveAccessService
from text_to_sql_agent.application.services.tool_catalog import ToolCatalog
from text_to_sql_agent.application.services.tool_gateway import ToolGateway
from text_to_sql_agent.config.settings import Settings
from text_to_sql_agent.orchestration.interrupt_gate import LangGraphInterruptGate
from text_to_sql_agent.orchestration.react_graph import build_target_fsm_app

__all__ = ["ReactRuntime", "TargetFsmRuntime", "build_react_runtime", "build_target_fsm"]


@dataclass(frozen=True, slots=True)
class ReactRuntime:
    """Собранный ReAct-контур: каталог, шлюз и параметры per-run бюджета."""

    catalog: ToolCatalog
    gateway: ToolGateway
    budget_guard: BudgetGuard | None
    max_llm_calls: int
    deadline_s: float
    clock: Callable[[], float] = time.monotonic

    def new_budget(self) -> ReactBudget:
        """Свежий per-run счётчик (новый прогон или resume) с капами из Settings."""
        return ReactBudget(
            max_llm_calls=self.max_llm_calls,
            deadline_s=self.deadline_s,
            budget_guard=self.budget_guard,
            clock=self.clock,
        )

    def restore_budget(self, counters: dict[str, Any] | None) -> ReactBudget:
        """Восстановить per-run счётчики из сериализуемого state (S11005)."""
        return ReactBudget.restore(
            counters,
            max_llm_calls=self.max_llm_calls,
            deadline_s=self.deadline_s,
            budget_guard=self.budget_guard,
            clock=self.clock,
        )


@dataclass(frozen=True, slots=True)
class TargetFsmRuntime:
    """Собранный целевой контур S11005: ReAct-рантайм + скомпилированный граф."""

    react: ReactRuntime
    app: Any


def build_target_fsm(
    *,
    settings: Settings,
    permission_store: PermissionStore,
    snapshot_store: SchemaSnapshotStore,
    vector_store: VectorStore,
    graph_store: SchemaGraphStore,
    executor: SQLExecutor,
    llm: LLMProvider,
    budget_guard: BudgetGuard | None = None,
    tracer: Tracer | None = None,
    checkpointer: Any | None = None,
    clock: Callable[[], float] | None = None,
    handlers: Mapping[str, ToolHandler] | None = None,
    resolve_access_service: ResolveAccessService | None = None,
    cost_estimator: QueryCostEstimator | None = None,
) -> TargetFsmRuntime:
    """Собрать целевой макро-FSM + ReAct solve-подграф и базовые инструменты.

    Composition — единственное место сборки: порты приходят сюда, application
    не знает LangGraph и Settings. Капы — из `Settings`, счётчики — per-run в
    state (`restore_budget`). `handlers` — точечная подмена для тестов;
    `cost_estimator` — порт EXPLAIN-оценки (None → check_cost без обработчика).
    """
    effective_clock = clock if clock is not None else time.monotonic
    base_handlers = build_base_tool_handlers(
        snapshot_store=snapshot_store,
        permission_store=permission_store,
        vector_store=vector_store,
        graph_store=graph_store,
        executor=executor,
        llm=llm,
        cost_estimator=cost_estimator,
    )
    if handlers:
        base_handlers.update(handlers)
    react = build_react_runtime(
        settings=settings,
        budget_guard=budget_guard,
        tracer=tracer,
        handlers=base_handlers,
        clock=effective_clock,
    )
    resolve_service = resolve_access_service or ResolveAccessService(permission_store)
    resolve_node = make_resolve_access_node(resolve_service, tracer=tracer)
    # Единственный источник ₽ (BudgetGuard, R4 S11006): расход пишется в
    # state.budget_used самими solve-узлами; без гварда контура — 0.0.
    spent_rub = budget_guard.spent_rub if budget_guard is not None else (lambda: 0.0)
    reason_node = make_reason_node(
        llm=llm,
        catalog=react.catalog,
        restore_budget=react.restore_budget,
        tracer=tracer,
        clock=effective_clock,
        spent_rub=spent_rub,
    )
    act_node = make_act_node(
        gateway=react.gateway,
        restore_budget=react.restore_budget,
        tracer=tracer,
        clock=effective_clock,
        spent_rub=spent_rub,
    )
    app = build_target_fsm_app(
        resolve_access_node=resolve_node,
        clarify_node=make_target_clarify_node(LangGraphInterruptGate()),
        reason_node=reason_node,
        act_node=act_node,
        interpret_node=make_interpret_node(),
        tracer=tracer,
        checkpointer=checkpointer,
    )
    return TargetFsmRuntime(react=react, app=app)


def build_react_runtime(
    *,
    settings: Settings,
    budget_guard: BudgetGuard | None,
    tracer: Tracer | None = None,
    handlers: Mapping[str, ToolHandler] | None = None,
    clock: Callable[[], float] | None = None,
) -> ReactRuntime:
    """Собрать базовый каталог, шлюз и фабрику бюджета (капы — из Settings)."""
    catalog = ToolCatalog()
    for name, handler in (handlers or {}).items():
        catalog.bind_handler(name, handler)
    effective_clock = clock if clock is not None else time.monotonic
    gateway = ToolGateway(catalog=catalog, tracer=tracer, clock=effective_clock)
    return ReactRuntime(
        catalog=catalog,
        gateway=gateway,
        budget_guard=budget_guard,
        max_llm_calls=settings.fsm_max_llm_calls,
        deadline_s=settings.fsm_deadline_s,
        clock=effective_clock,
    )
