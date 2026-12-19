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
Принимаются обе формы state.permissions: плоская `{table: [columns]}` (так её
пишет resolve_access) и обёрнутая `{"tables": {table: [columns]}}` (S11004-порт);
нормализатор — `permissions_table_map`.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

from pydantic import BaseModel

from text_to_sql_agent.domain.entities import RunContext
from text_to_sql_agent.domain.query_plan import QueryPlan
from text_to_sql_agent.domain.solve import SolveArtifact, ToolObservation


@dataclass(frozen=True, slots=True)
class ToolDefinition:
    """Определение инструмента каталога (имя, описание, типизированные аргументы)."""

    name: str
    description: str
    args_model: type[BaseModel]


@dataclass(frozen=True, slots=True)
class ToolContext:
    """Контекст вызова инструмента: identity + права (deny-by-default) + артефакт.

    ``permissions`` — нормализованная карта `{table: (columns...)}` из тех же
    `AgentState.permissions` (не вторая модель прав, S11005 ruling R3): нужна
    ACL колонок валидатору и фильтру колонок inspect_schema. ``allowed_tables``
    — производное множество таблиц. ``artifact`` — текущий проверенный
    артефакт solve (валидированный SQL + JoinPlan + исполнение) для кодового
    гейта `finish`; None — артефакта ещё нет.
    """

    run: RunContext
    allowed_tables: frozenset[str]
    permissions: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    artifact: SolveArtifact | None = None
    # S11007/R3: вопрос пользователя (act передаёт rewritten_question/question;
    # в трассу не пишется) — EntityResolver и якоря глоссария в инструментах.
    question: str = ""
    # S11007/R1: код-кандидаты плана из find_join_paths (SolveState) — сверка
    # SQL-плана в validate_sql/execute_query; не сериализуется в трассу.
    plan_candidates: tuple[QueryPlan, ...] = ()


def _columns_non_empty(columns: Any) -> bool:
    """Есть ли у таблицы хотя бы одна разрешённая колонка ('*' или список)."""
    if isinstance(columns, str):
        return bool(columns.strip())
    if isinstance(columns, (list, tuple, set, frozenset)):
        return len(columns) > 0
    return False


def _normalize_columns(columns: Any) -> tuple[str, ...]:
    """Привести колонки прав к tuple[str, ...] (CSV-строка/последовательность)."""
    if isinstance(columns, str):
        return tuple(part.strip() for part in columns.split(",") if part.strip())
    if isinstance(columns, (list, tuple, set, frozenset)):
        return tuple(str(column).strip() for column in columns if str(column).strip())
    return ()


def _normalize_table_columns(tables: Mapping[str, Any]) -> dict[str, tuple[str, ...]]:
    normalized: dict[str, tuple[str, ...]] = {}
    for table, columns in tables.items():
        if not _columns_non_empty(columns):
            continue
        table_name = str(table).strip().lower()
        values = tuple(column.lower() for column in _normalize_columns(columns))
        if table_name and values:
            normalized[table_name] = values
    return normalized


def normalized_permissions(
    permissions: Mapping[str, Any] | None,
) -> dict[str, tuple[str, ...]] | None:
    """Нормализовать права к `{table_lower: (column_lower...)}`; None — unresolved.

    Имена таблиц/колонок PostgreSQL в SQL-аудите и каталоге — нижний регистр:
    mixed-case запись прав (`Orders`, `ID`) не должна молча скрывать таблицу
    или колонку из мира инструментов (Minor S11005). `*` сохраняется как есть.
    """
    tables = permissions_table_map(permissions)
    if tables is None:
        return None
    return _normalize_table_columns(tables)


def _context_from_table_map(
    run: RunContext,
    tables: Mapping[str, Any],
    artifact: SolveArtifact | None,
    question: str = "",
    plan_candidates: Sequence[QueryPlan] = (),
) -> ToolContext:
    normalized = _normalize_table_columns(tables)
    return ToolContext(
        run=run,
        allowed_tables=frozenset(normalized),
        permissions=normalized,
        artifact=artifact,
        question=question,
        plan_candidates=tuple(plan_candidates),
    )


def tool_context_from_permissions(
    run: RunContext,
    permissions: Mapping[str, Any] | None,
    *,
    artifact: SolveArtifact | None = None,
    question: str = "",
    plan_candidates: Sequence[QueryPlan] = (),
) -> ToolContext | None:
    """Собрать `ToolContext` из `AgentState.permissions`; `None` — права не разрешены.

    Формат state: плоская карта `{table: [columns]}` (resolve_access/S00) или
    обёрнутая `{"tables": {...}}` (нормализатор `permissions_table_map`).
    Таблица без разрешённых колонок не попадает в мир (deny-by-default).
    Отсутствие прав — unresolved (шлюз откажет до обработчика), а не «всё
    разрешено»; обёртка с пустой картой `{"tables": {}}` — легальные пустые
    права (deny-by-default мир).
    """
    tables = permissions_table_map(permissions)
    if tables is None:
        return None
    return _context_from_table_map(run, tables, artifact, question, plan_candidates)


def tool_context_from_resolved_permissions(
    run: RunContext,
    permissions: Mapping[str, Any] | None,
    *,
    artifact: SolveArtifact | None = None,
    question: str = "",
    plan_candidates: Sequence[QueryPlan] = (),
) -> ToolContext | None:
    """Контекст из РАЗРЕШЁННЫХ прав, включая легальный пустой мир `{}`.

    resolve_access пишет плоскую карту; пользователь без грантов получает
    `{}` — это resolved пустой мир (deny-by-default), а не отсутствие identity.
    Не-Mapping или обёртка с не-Mapping `tables` — unresolved (None).
    """
    if not isinstance(permissions, Mapping):
        return None
    if "tables" in permissions:
        tables = permissions.get("tables")
        if not isinstance(tables, Mapping):
            return None
    else:
        tables = permissions
    return _context_from_table_map(run, tables, artifact, question, plan_candidates)


def permissions_table_map(permissions: Mapping[str, Any] | None) -> Mapping[str, Any] | None:
    """Достать карту `{table: columns}` из state.permissions (две формы контракта).

    Исторический `AgentState.permissions` — плоская карта `{table: [columns]}`
    (её пишет resolve_access и читают validate_sql/execute_sql), а S11004-порт
    ToolContext задокументирован в обёрнутой форме `{"tables": {table: ...}}`.
    Единый нормализатор принимает обе (S11005): обёртка с не-Mapping значением
    `tables` или пустой словарь без `tables` — неразрешённые права (`None`).
    """
    if not isinstance(permissions, Mapping):
        return None
    if "tables" in permissions:
        tables = permissions.get("tables")
        return tables if isinstance(tables, Mapping) else None
    return permissions if permissions else None


@runtime_checkable
class ToolHandler(Protocol):
    """Обработчик инструмента: валидированные аргументы + контекст → наблюдение."""

    def __call__(self, arguments: BaseModel, context: ToolContext) -> ToolObservation: ...
