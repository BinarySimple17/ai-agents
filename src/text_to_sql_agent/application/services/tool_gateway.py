"""`ToolGateway` — единственная точка исполнения инструментов solve (ADR-014 §4.4; S11004).

Шлюз stateless: счётчики/бюджет — per-run VO `ReactBudget`, передаваемый на
вызов (ruling R4 canon-check S11004). Порядок проверок ДО обработчика:
whitelist/каталог → resolved identity/прав -> бюджет/дедлайн → схема аргументов
→ наличие обработчика → вызов. Любая ошибка превращается в типизированное
наблюдение (`ToolObservation`), прогон не падает:
- неизвестный инструмент / невалидные аргументы → ретраибельное наблюдение (M1);
- нет identity/контекста прав, политический/ACL-отказ обработчика →
  неретраибельное наблюдение с `policy_denied=True` (сигнал немедленного degrade);
- исчерпание бюджета/дедлайна до вызова → неретраибельное наблюдение;
- ошибка обработчика → ретраибельное наблюдение с безопасной фразой (без
  деталей инфраструктуры/стека/сырого текста исключения).

Аудит каждого вызова — только через порт `Tracer` (событие `solve.tool`):
имя инструмента, шаг, статус, латентность, остаток бюджета и флаги; сырых
аргументов/SQL/строк/секретов/PII в событии нет. Запись best-effort — сбой
трейсера не ломает вызов.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

from text_to_sql_agent.application.ports.tool import ToolContext
from text_to_sql_agent.application.ports.tracer import (
    EVENT_SOLVE_TOOL,
    PAYLOAD_ERROR_CLASS,
    PAYLOAD_LATENCY_MS,
    PAYLOAD_POLICY_DENIED,
    PAYLOAD_REMAINING_LLM_CALLS,
    PAYLOAD_REMAINING_RUB,
    PAYLOAD_RETRYABLE,
    PAYLOAD_STATUS,
    PAYLOAD_STEP,
    PAYLOAD_TOOL,
    PAYLOAD_TRUNCATED,
    TOOL_STATUS_DENIED,
    TOOL_STATUS_ERROR,
    TOOL_STATUS_OK,
    TOOL_STATUS_REJECTED,
    Tracer,
)
from text_to_sql_agent.application.services.react_budget import (
    CAP_BUDGET_RUB,
    CAP_DEADLINE,
    CAP_LLM_CALLS,
    CAP_STEPS,
    ReactBudget,
)
from text_to_sql_agent.application.services.tool_catalog import (
    ToolArgumentsError,
    ToolCatalog,
)
from text_to_sql_agent.domain.entities import RunContext, Trace
from text_to_sql_agent.domain.solve import (
    SolveAction,
    ToolObservation,
    ToolPolicyDeniedError,
)

# Классы ошибок наблюдения (стабильные имена для модели/трассы)
ERROR_UNKNOWN_TOOL = "unknown_tool"
ERROR_INVALID_ARGUMENTS = "invalid_arguments"
ERROR_PERMISSION_DENIED = "permission_denied"
ERROR_BUDGET_EXHAUSTED = "budget_exhausted"
ERROR_DEADLINE_EXCEEDED = "deadline_exceeded"
ERROR_HANDLER_UNAVAILABLE = "handler_unavailable"
ERROR_POLICY_DENIED = "policy_denied"
ERROR_TOOL_ERROR = "tool_error"

# Безопасные сообщения наружу/в модель: без деталей инфраструктуры и стека.
_MESSAGE_UNKNOWN_TOOL = "инструмент не входит в каталог solve"
_MESSAGE_INVALID_ARGUMENTS = "аргументы не соответствуют схеме инструмента"
_MESSAGE_PERMISSION_DENIED = "нет разрешённого контекста прав/identity — вызов отклонён"
_MESSAGE_BUDGET_EXHAUSTED = "исчерпан бюджет прогона"
_MESSAGE_DEADLINE_EXCEEDED = "исчерпан дедлайн прогона"
_MESSAGE_HANDLER_UNAVAILABLE = "инструмент объявлен, но обработчик не привязан"
_MESSAGE_POLICY_DENIED = "действие отклонено политикой доступа"
_MESSAGE_TOOL_ERROR = "инструмент завершился внутренней ошибкой"

# Причина исчерпания капа → класс ошибки наблюдения.
_CAP_ERROR_CLASS: dict[str, str] = {
    CAP_STEPS: ERROR_BUDGET_EXHAUSTED,
    CAP_LLM_CALLS: ERROR_BUDGET_EXHAUSTED,
    CAP_DEADLINE: ERROR_DEADLINE_EXCEEDED,
    CAP_BUDGET_RUB: ERROR_BUDGET_EXHAUSTED,
}
_CAP_MESSAGE: dict[str, str] = {
    CAP_STEPS: _MESSAGE_BUDGET_EXHAUSTED,
    CAP_LLM_CALLS: _MESSAGE_BUDGET_EXHAUSTED,
    CAP_DEADLINE: _MESSAGE_DEADLINE_EXCEEDED,
    CAP_BUDGET_RUB: _MESSAGE_BUDGET_EXHAUSTED,
}
_MS_PER_S = 1000.0
_LATENCY_DIGITS = 3


def _has_resolved_context(context: ToolContext) -> bool:
    """Runtime-guard: контекст действительно `ToolContext`, identity непустая.

    `ToolContext` — dataclass без runtime-валидации, поэтому проверяем типы
    явно (защита от невалидированных конструкций/подмены). ACL по таблицам
    выполняют обработчики, а не шлюз (ruling R6).
    """
    if not isinstance(context, ToolContext):
        return False
    run = context.run
    if not isinstance(run, RunContext):
        return False
    if not run.trace_id.strip() or not run.user_id.strip():
        return False
    return isinstance(context.allowed_tables, frozenset)


def _status_for(observation: ToolObservation) -> str:
    """Статус вызова для аудита solve.tool."""
    if observation.ok:
        return TOOL_STATUS_OK
    if observation.policy_denied:
        return TOOL_STATUS_DENIED
    if observation.error_class == ERROR_TOOL_ERROR:
        return TOOL_STATUS_ERROR
    return TOOL_STATUS_REJECTED


def _normalize(observation: ToolObservation, *, tool: str) -> ToolObservation:
    """Пересобрать наблюдение: tool из действия, права и лимиты — по политике."""
    return ToolObservation(
        ok=observation.ok,
        tool=tool,
        payload=observation.payload,
        error_class=observation.error_class,
        message=observation.message,
        retryable=False if observation.policy_denied else observation.retryable,
        policy_denied=observation.policy_denied,
        truncated=observation.truncated,
    )


class ToolGateway:
    """Единая точка вызова инструментов solve (whitelist/права/бюджет/аудит)."""

    def __init__(
        self,
        *,
        catalog: ToolCatalog,
        tracer: Tracer | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._catalog = catalog
        self._tracer = tracer
        self._clock = clock

    def invoke(
        self,
        action: SolveAction,
        *,
        budget: ReactBudget,
        context: ToolContext | None = None,
        step: int | None = None,
    ) -> ToolObservation:
        """Выполнить действие через шлюз; вернуть типизированное наблюдение."""
        started_at = self._clock()
        tool = action.tool
        audit_step = budget.steps if step is None else step

        def done(observation: ToolObservation) -> ToolObservation:
            normalized = _normalize(observation, tool=tool)
            self._audit(
                tool=tool,
                step=audit_step,
                observation=normalized,
                started_at=started_at,
                budget=budget,
            )
            return normalized

        # 1. Whitelist/каталог
        if self._catalog.get(tool) is None:
            return done(
                ToolObservation.failure(
                    tool,
                    error_class=ERROR_UNKNOWN_TOOL,
                    message=_MESSAGE_UNKNOWN_TOOL,
                    retryable=True,
                )
            )

        # 2. Resolved identity и контекст прав (deny-by-default)
        if context is None or not _has_resolved_context(context):
            return done(
                ToolObservation.failure(
                    tool,
                    error_class=ERROR_PERMISSION_DENIED,
                    message=_MESSAGE_PERMISSION_DENIED,
                    retryable=False,
                    policy_denied=True,
                )
            )

        # 3. Бюджет/дедлайн до вызова (текущая итерация уже оплачена)
        cap = budget.tool_block_reason()
        if cap is not None:
            return done(
                ToolObservation.failure(
                    tool,
                    error_class=_CAP_ERROR_CLASS[cap],
                    message=_CAP_MESSAGE[cap],
                    retryable=False,
                )
            )

        # 4. Схема аргументов (независимо от парсера действия)
        try:
            validated_arguments = self._catalog.validate_arguments(tool, action.arguments)
        except ToolArgumentsError:
            return done(
                ToolObservation.failure(
                    tool,
                    error_class=ERROR_INVALID_ARGUMENTS,
                    message=_MESSAGE_INVALID_ARGUMENTS,
                    retryable=True,
                )
            )

        # 5. Обработчик
        handler = self._catalog.handler(tool)
        if handler is None:
            return done(
                ToolObservation.failure(
                    tool,
                    error_class=ERROR_HANDLER_UNAVAILABLE,
                    message=_MESSAGE_HANDLER_UNAVAILABLE,
                    retryable=True,
                )
            )

        budget.record_tool_call()
        try:
            result = handler(validated_arguments, context)
        except ToolPolicyDeniedError:
            return done(
                ToolObservation.failure(
                    tool,
                    error_class=ERROR_POLICY_DENIED,
                    message=_MESSAGE_POLICY_DENIED,
                    retryable=False,
                    policy_denied=True,
                )
            )
        except Exception:  # noqa: BLE001 — ошибка инструмента = наблюдение, не падение прогона
            return done(
                ToolObservation.failure(
                    tool,
                    error_class=ERROR_TOOL_ERROR,
                    message=_MESSAGE_TOOL_ERROR,
                    retryable=True,
                )
            )
        if not isinstance(result, ToolObservation):
            return done(
                ToolObservation.failure(
                    tool,
                    error_class=ERROR_TOOL_ERROR,
                    message=_MESSAGE_TOOL_ERROR,
                    retryable=True,
                )
            )
        return done(result)

    def _audit(
        self,
        *,
        tool: str,
        step: int,
        observation: ToolObservation,
        started_at: float,
        budget: ReactBudget,
    ) -> None:
        """Best-effort запись события solve.tool через порт Tracer (без сырых данных)."""
        if self._tracer is None:
            return
        latency_ms = round(max(0.0, self._clock() - started_at) * _MS_PER_S, _LATENCY_DIGITS)
        remaining_rub = budget.remaining_rub()
        payload: dict[str, Any] = {
            PAYLOAD_TOOL: tool,
            PAYLOAD_STEP: step,
            PAYLOAD_STATUS: _status_for(observation),
            PAYLOAD_LATENCY_MS: latency_ms,
            PAYLOAD_RETRYABLE: observation.retryable,
            PAYLOAD_POLICY_DENIED: observation.policy_denied,
            PAYLOAD_TRUNCATED: observation.truncated,
            PAYLOAD_REMAINING_LLM_CALLS: budget.remaining_llm_calls(),
            PAYLOAD_REMAINING_RUB: remaining_rub,
        }
        if observation.error_class is not None:
            payload[PAYLOAD_ERROR_CLASS] = observation.error_class
        try:
            self._tracer.record(Trace(event=EVENT_SOLVE_TOOL, payload=payload))
        except Exception:  # noqa: BLE001 — аудит best-effort, не ломает прогон
            return
