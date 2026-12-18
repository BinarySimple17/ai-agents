"""Порт инструментов solve-фазы (ADR-014 §4.3–4.4; S11004).

`ToolDefinition` — именованный инструмент каталога: имя, описание для модели и
pydantic-схема аргументов (`extra="forbid"` — лишние поля отклоняются,
OpenAI-tool-spec строится из `model_json_schema()` без зависимости `jsonschema`).
`ToolHandler` — обработчик инструмента; возвращает типизированное наблюдение
(`ToolObservation`) или поднимает `ToolPolicyDeniedError` (ACL/политика) /
`ToolError`; неизвестное исключение шлюз сам превращает в ретраибельное
наблюдение без деталей инфраструктуры.

`ToolContext` — проверенный контекст вызова: `RunContext` (identity/трасса) +
разрешённые таблицы из `AgentState.permissions` (`{tables: {table: [columns]}}`).
Вторая модель прав не заводится (ADR-005/ADR-014 §4.4): пустой permissions —
deny-by-default мир, отсутствие resolved permissions — отказ до вызова.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable

from pydantic import BaseModel

from text_to_sql_agent.domain.entities import RunContext
from text_to_sql_agent.domain.solve import ToolObservation


@dataclass(frozen=True, slots=True)
class ToolDefinition:
    """Определение инструмента каталога (имя, описание, типизированные аргументы)."""

    name: str
    description: str
    args_model: type[BaseModel]


@dataclass(frozen=True, slots=True)
class ToolContext:
    """Контекст вызова инструмента: identity + разрешённые таблицы (deny-by-default)."""

    run: RunContext
    allowed_tables: frozenset[str]


def _columns_non_empty(columns: Any) -> bool:
    """Есть ли у таблицы хотя бы одна разрешённая колонка ('*' или список)."""
    if isinstance(columns, str):
        return bool(columns.strip())
    if isinstance(columns, (list, tuple, set, frozenset)):
        return len(columns) > 0
    return False


def tool_context_from_permissions(
    run: RunContext,
    permissions: Mapping[str, Any] | None,
) -> ToolContext | None:
    """Собрать `ToolContext` из `AgentState.permissions`; `None` — права не разрешены.

    Формат state: `{"tables": {table: [columns]}}` (S00 стык 3). Таблица без
    разрешённых колонок не попадает в мир (deny-by-default). Отсутствие
    `tables`/`permissions` — unresolved (шлюз откажет до обработчика), а не
    «всё разрешено».
    """
    if not isinstance(permissions, Mapping):
        return None
    tables = permissions.get("tables")
    if not isinstance(tables, Mapping):
        return None
    allowed = frozenset(
        str(table) for table, columns in tables.items() if _columns_non_empty(columns)
    )
    return ToolContext(run=run, allowed_tables=allowed)


@runtime_checkable
class ToolHandler(Protocol):
    """Обработчик инструмента: валидированные аргументы + контекст → наблюдение."""

    def __call__(self, arguments: BaseModel, context: ToolContext) -> ToolObservation: ...
