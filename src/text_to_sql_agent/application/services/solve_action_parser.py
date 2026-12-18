"""Парсер действия solve из ответа LLM (ADR-014 §4.2; S11004).

Модель возвращает ровно один tool_call: имя — инструмент из каталога,
JSON-аргументы — объект с общим полем `reason` и аргументами инструмента.
Парсинг/валидация — код: ошибки типизированы (`SolveActionParseError.code`),
чтобы узел ReAct превращал их в ретраибельное наблюдение для M1, а не в
исключение прогона. Свободный текст модели маршрутом/ретраями не управляет;
`reason` — краткий план, а не канал команд.

Сообщения ошибок не содержат сырых аргументов (SQL/данных) — только код стадии
и безопасную сводку схемы (имена полей/типы нарушений).
"""

from __future__ import annotations

import json
from enum import StrEnum

from text_to_sql_agent.application.ports.llm_provider import LLMResponse
from text_to_sql_agent.application.services.tool_catalog import (
    ToolArgumentsError,
    ToolCatalog,
)
from text_to_sql_agent.domain.solve import (
    MAX_REASON_CHARS,
    MAX_TOOL_NAME_CHARS,
    REASON_FIELD,
    SolveAction,
)


class SolveActionParseErrorCode(StrEnum):
    """Код ошибки разбора действия (стабильные имена для наблюдения/трассы)."""

    NO_TOOL_CALL = "no_tool_call"
    MULTIPLE_TOOL_CALLS = "multiple_tool_calls"
    INVALID_JSON = "invalid_json"
    UNKNOWN_TOOL = "unknown_tool"
    INVALID_FIELDS = "invalid_fields"


class SolveActionParseError(ValueError):
    """Действие не разобрано/не прошло схему: ретраибельное наблюдение для M1."""

    def __init__(self, code: SolveActionParseErrorCode, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(message)


def parse_solve_action(response: LLMResponse, catalog: ToolCatalog) -> SolveAction:
    """Разобрать ответ LLM в `SolveAction`; ошибки — `SolveActionParseError`."""
    calls = response.tool_calls
    if len(calls) == 0:
        raise SolveActionParseError(
            SolveActionParseErrorCode.NO_TOOL_CALL,
            "ответ модели не содержит tool call — выберите один инструмент из каталога",
        )
    if len(calls) > 1:
        raise SolveActionParseError(
            SolveActionParseErrorCode.MULTIPLE_TOOL_CALLS,
            "ответ модели содержит несколько tool call — за шаг ровно одно действие",
        )

    call = calls[0]
    tool = (call.name or "").strip()
    if not tool or len(tool) > MAX_TOOL_NAME_CHARS:
        raise SolveActionParseError(
            SolveActionParseErrorCode.INVALID_FIELDS,
            "имя инструмента пустое или длиннее допустимого предела",
        )
    if not catalog.has(tool):
        raise SolveActionParseError(
            SolveActionParseErrorCode.UNKNOWN_TOOL,
            f"неизвестный инструмент вне каталога: {tool!r}",
        )

    raw_arguments = call.arguments or ""
    try:
        parsed = json.loads(raw_arguments)
    except (json.JSONDecodeError, TypeError):
        raise SolveActionParseError(
            SolveActionParseErrorCode.INVALID_JSON,
            "аргументы tool call не являются валидным JSON-объектом",
        ) from None
    if not isinstance(parsed, dict):
        raise SolveActionParseError(
            SolveActionParseErrorCode.INVALID_JSON,
            "аргументы tool call обязаны быть JSON-объектом",
        )

    reason = parsed.pop(REASON_FIELD, None)
    if not isinstance(reason, str) or not reason.strip():
        raise SolveActionParseError(
            SolveActionParseErrorCode.INVALID_FIELDS,
            f"поле {REASON_FIELD!r} обязательно и непусто",
        )
    reason = reason.strip()
    if len(reason) > MAX_REASON_CHARS:
        raise SolveActionParseError(
            SolveActionParseErrorCode.INVALID_FIELDS,
            f"поле {REASON_FIELD!r} длиннее предела {MAX_REASON_CHARS} символов",
        )

    try:
        catalog.validate_arguments(tool, parsed)
    except ToolArgumentsError as exc:
        raise SolveActionParseError(
            SolveActionParseErrorCode.INVALID_FIELDS,
            str(exc),
        ) from None

    return SolveAction(reason=reason, tool=tool, arguments=parsed)
