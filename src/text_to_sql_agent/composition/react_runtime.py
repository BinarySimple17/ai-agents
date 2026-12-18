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

from text_to_sql_agent.application.ports.budget_guard import BudgetGuard
from text_to_sql_agent.application.ports.tool import ToolHandler
from text_to_sql_agent.application.ports.tracer import Tracer
from text_to_sql_agent.application.services.react_budget import ReactBudget
from text_to_sql_agent.application.services.tool_catalog import ToolCatalog
from text_to_sql_agent.application.services.tool_gateway import ToolGateway
from text_to_sql_agent.config.settings import Settings

__all__ = ["ReactRuntime", "build_react_runtime"]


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
