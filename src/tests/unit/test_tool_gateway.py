"""Юнит-тесты `ToolGateway` (S11004, Task 3).

Без БД и реального LLM: whitelist/схема, контекст прав (deny-by-default),
бюджет/дедлайн до вызова, ошибки обработчика как наблюдение, ACL-отказ
неретраибелен, обрезка payload, аудит `solve.tool` без сырых данных и
best-effort устойчивость к сбою трейсера.
"""

from __future__ import annotations

import json

from pydantic import BaseModel

from tests.unit.fakes import RecordingTracer
from text_to_sql_agent.application.ports.tool import ToolContext, tool_context_from_permissions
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
)
from text_to_sql_agent.application.services.react_budget import ReactBudget
from text_to_sql_agent.application.services.tool_catalog import (
    EXECUTE_QUERY,
    INSPECT_SCHEMA,
    VALIDATE_SQL,
    create_base_tool_catalog,
)
from text_to_sql_agent.application.services.tool_gateway import (
    ERROR_BUDGET_EXHAUSTED,
    ERROR_DEADLINE_EXCEEDED,
    ERROR_HANDLER_UNAVAILABLE,
    ERROR_INVALID_ARGUMENTS,
    ERROR_PERMISSION_DENIED,
    ERROR_POLICY_DENIED,
    ERROR_TOOL_ERROR,
    ERROR_UNKNOWN_TOOL,
    ToolGateway,
)
from text_to_sql_agent.domain.entities import RunContext
from text_to_sql_agent.domain.solve import (
    MAX_OBSERVATION_PAYLOAD_CHARS,
    SolveAction,
    ToolObservation,
    ToolPolicyDeniedError,
)

_RUN = RunContext(trace_id="trace-1", user_id="analyst")
_ACTION_ARGUMENTS = {"sql": "SELECT secret FROM orders", "tables": ["orders"]}


class _FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class _FakeGuard:
    def __init__(self, remaining: float = 1.5) -> None:
        self.remaining = remaining

    def spent_rub(self) -> float:
        return 0.0

    def remaining_rub(self) -> float:
        return self.remaining

    def reset(self) -> None:
        pass


def _context(permissions: dict | None = None) -> ToolContext:
    if permissions is None:
        permissions = {"tables": {"orders": ["*"], "customers": ["*"]}}
    context = tool_context_from_permissions(_RUN, permissions)
    assert context is not None
    return context


def _action(
    tool: str = INSPECT_SCHEMA, arguments: dict | None = None, reason: str = "шаг"
) -> SolveAction:
    return SolveAction(
        reason=reason,
        tool=tool,
        arguments=_ACTION_ARGUMENTS if arguments is None else arguments,
    )


def _budget(
    *,
    clock: _FakeClock | None = None,
    guard: _FakeGuard | None = None,
    max_llm_calls: int = 10,
    deadline_s: float = 90.0,
) -> ReactBudget:
    return ReactBudget(
        max_llm_calls=max_llm_calls,
        deadline_s=deadline_s,
        budget_guard=guard,
        clock=clock or _FakeClock(),
    )


class _HandlerSpy:
    def __init__(self, result: ToolObservation | None = None) -> None:
        self.calls: list[tuple[BaseModel, ToolContext]] = []
        self._result = result or ToolObservation.success(INSPECT_SCHEMA, {"tables": ["orders"]})

    def __call__(self, arguments: BaseModel, context: ToolContext) -> ToolObservation:
        self.calls.append((arguments, context))
        return self._result


class TestGatewayHappyPath:
    def test_successful_call_returns_observation_and_audits(self) -> None:
        catalog = create_base_tool_catalog()
        spy = _HandlerSpy()
        catalog.bind_handler(INSPECT_SCHEMA, spy)
        tracer = RecordingTracer()
        gateway = ToolGateway(catalog=catalog, tracer=tracer, clock=_FakeClock())
        clock = _FakeClock()
        budget = _budget(clock=clock, guard=_FakeGuard(remaining=1.5))

        observation = gateway.invoke(
            _action(INSPECT_SCHEMA, {"tables": ["orders"]}),
            budget=budget,
            context=_context(),
            step=4,
        )

        assert observation.ok is True
        assert observation.tool == INSPECT_SCHEMA
        assert observation.payload == {"tables": ["orders"]}
        assert observation.truncated is False
        assert len(spy.calls) == 1
        validated_args, received_context = spy.calls[0]
        assert validated_args.model_dump() == {"tables": ["orders"]}
        assert received_context.allowed_tables == frozenset({"orders", "customers"})
        assert budget.tool_calls == 1

        assert len(tracer.events) == 1
        event = tracer.events[0]
        assert event.event == EVENT_SOLVE_TOOL
        payload = event.payload
        assert payload == {
            PAYLOAD_TOOL: INSPECT_SCHEMA,
            PAYLOAD_STEP: 4,
            PAYLOAD_STATUS: TOOL_STATUS_OK,
            PAYLOAD_LATENCY_MS: 0.0,
            PAYLOAD_RETRYABLE: False,
            PAYLOAD_POLICY_DENIED: False,
            PAYLOAD_TRUNCATED: False,
            PAYLOAD_REMAINING_LLM_CALLS: 10,
            PAYLOAD_REMAINING_RUB: 1.5,
        }

    def test_audit_contains_no_raw_arguments_sql_or_secret(self) -> None:
        catalog = create_base_tool_catalog()
        spy = _HandlerSpy(ToolObservation.success(VALIDATE_SQL, {"verdict": "ok"}))
        catalog.bind_handler(VALIDATE_SQL, spy)
        tracer = RecordingTracer()
        gateway = ToolGateway(catalog=catalog, tracer=tracer)
        action = SolveAction(
            reason="проверяю SELECT по orders",
            tool=VALIDATE_SQL,
            arguments={"sql": "SELECT secret FROM orders"},
        )
        gateway.invoke(action, budget=_budget(), context=_context())

        serialized = json.dumps(tracer.events[0].payload, ensure_ascii=False)
        for forbidden in ("SELECT", "secret", "orders", "проверяю"):
            assert forbidden not in serialized

    def test_empty_resolved_permissions_is_deny_by_default_not_wildcard(self) -> None:
        catalog = create_base_tool_catalog()
        spy = _HandlerSpy()
        catalog.bind_handler(INSPECT_SCHEMA, spy)
        gateway = ToolGateway(catalog=catalog)
        context = _context({"tables": {}})
        assert context.allowed_tables == frozenset()

        observation = gateway.invoke(_action(INSPECT_SCHEMA, {}), budget=_budget(), context=context)

        assert observation.ok is True
        assert spy.calls[0][1].allowed_tables == frozenset()

    def test_table_with_empty_columns_is_not_visible(self) -> None:
        context = _context({"tables": {"orders": [], "customers": ["id"]}})
        assert context.allowed_tables == frozenset({"customers"})

    def test_unresolved_permissions_returns_no_context(self) -> None:
        assert tool_context_from_permissions(_RUN, None) is None
        assert tool_context_from_permissions(_RUN, {}) is None
        assert tool_context_from_permissions(_RUN, {"tables": "bad"}) is None


class TestGatewayRefusals:
    def test_unknown_tool_is_retryable_and_handler_not_called(self) -> None:
        catalog = create_base_tool_catalog()
        spy = _HandlerSpy()
        catalog.bind_handler(INSPECT_SCHEMA, spy)
        tracer = RecordingTracer()
        gateway = ToolGateway(catalog=catalog, tracer=tracer)

        observation = gateway.invoke(
            _action("drop_table", {}), budget=_budget(), context=_context()
        )

        assert observation.ok is False
        assert observation.error_class == ERROR_UNKNOWN_TOOL
        assert observation.retryable is True
        assert observation.policy_denied is False
        assert spy.calls == []
        assert tracer.events[0].payload[PAYLOAD_STATUS] == TOOL_STATUS_REJECTED

    def test_invalid_arguments_is_retryable_and_handler_not_called(self) -> None:
        catalog = create_base_tool_catalog()
        spy = _HandlerSpy()
        catalog.bind_handler(INSPECT_SCHEMA, spy)
        tracer = RecordingTracer()
        gateway = ToolGateway(catalog=catalog, tracer=tracer)
        budget = _budget()

        observation = gateway.invoke(
            _action(INSPECT_SCHEMA, {"tables": "orders"}),
            budget=budget,
            context=_context(),
        )

        assert observation.ok is False
        assert observation.error_class == ERROR_INVALID_ARGUMENTS
        assert observation.retryable is True
        assert spy.calls == []
        assert budget.tool_calls == 0
        assert tracer.events[0].payload[PAYLOAD_STATUS] == TOOL_STATUS_REJECTED

    def test_missing_context_is_non_retryable_permission_denied(self) -> None:
        catalog = create_base_tool_catalog()
        spy = _HandlerSpy()
        catalog.bind_handler(INSPECT_SCHEMA, spy)
        tracer = RecordingTracer()
        gateway = ToolGateway(catalog=catalog, tracer=tracer)

        observation = gateway.invoke(_action(INSPECT_SCHEMA, {}), budget=_budget(), context=None)

        assert observation.ok is False
        assert observation.error_class == ERROR_PERMISSION_DENIED
        assert observation.retryable is False
        assert observation.policy_denied is True
        assert spy.calls == []
        payload = tracer.events[0].payload
        assert payload[PAYLOAD_STATUS] == TOOL_STATUS_DENIED
        assert payload[PAYLOAD_POLICY_DENIED] is True
        assert payload[PAYLOAD_RETRYABLE] is False

    def test_policy_denied_handler_error_is_non_retryable(self) -> None:
        catalog = create_base_tool_catalog()

        def deny(arguments: BaseModel, context: ToolContext) -> ToolObservation:
            raise ToolPolicyDeniedError("acl denied")

        catalog.bind_handler(EXECUTE_QUERY, deny)
        tracer = RecordingTracer()
        gateway = ToolGateway(catalog=catalog, tracer=tracer)
        budget = _budget()

        observation = gateway.invoke(
            _action(EXECUTE_QUERY, {"sql": "SELECT 1"}),
            budget=budget,
            context=_context(),
        )

        assert observation.ok is False
        assert observation.error_class == ERROR_POLICY_DENIED
        assert observation.retryable is False
        assert observation.policy_denied is True
        assert budget.tool_calls == 1
        payload = tracer.events[0].payload
        assert payload[PAYLOAD_STATUS] == TOOL_STATUS_DENIED
        assert payload[PAYLOAD_POLICY_DENIED] is True

    def test_generic_handler_error_is_retryable_without_details(self) -> None:
        catalog = create_base_tool_catalog()

        def boom(arguments: BaseModel, context: ToolContext) -> ToolObservation:
            raise RuntimeError("postgresql://user:secret@host/db traceback")

        catalog.bind_handler(EXECUTE_QUERY, boom)
        tracer = RecordingTracer()
        gateway = ToolGateway(catalog=catalog, tracer=tracer)

        observation = gateway.invoke(
            _action(EXECUTE_QUERY, {"sql": "SELECT 1"}),
            budget=_budget(),
            context=_context(),
        )

        assert observation.ok is False
        assert observation.error_class == ERROR_TOOL_ERROR
        assert observation.retryable is True
        assert observation.message is not None
        assert "postgresql" not in observation.message
        assert "secret" not in observation.message
        assert "traceback" not in observation.message
        payload = tracer.events[0].payload
        assert payload[PAYLOAD_STATUS] == TOOL_STATUS_ERROR
        assert payload[PAYLOAD_RETRYABLE] is True
        serialized = json.dumps(payload, ensure_ascii=False)
        assert "postgresql" not in serialized and "secret" not in serialized

    def test_missing_handler_is_retryable_and_not_counted_as_tool_call(self) -> None:
        catalog = create_base_tool_catalog()
        gateway = ToolGateway(catalog=catalog)
        budget = _budget()

        observation = gateway.invoke(_action(INSPECT_SCHEMA, {}), budget=budget, context=_context())

        assert observation.ok is False
        assert observation.error_class == ERROR_HANDLER_UNAVAILABLE
        assert observation.retryable is True
        assert budget.tool_calls == 0

    def test_non_observation_handler_result_is_tool_error(self) -> None:
        catalog = create_base_tool_catalog()

        def wrong(arguments: BaseModel, context: ToolContext) -> ToolObservation:
            return {"ok": True}  # type: ignore[return-value]

        catalog.bind_handler(INSPECT_SCHEMA, wrong)
        gateway = ToolGateway(catalog=catalog)

        observation = gateway.invoke(
            _action(INSPECT_SCHEMA, {}), budget=_budget(), context=_context()
        )

        assert observation.ok is False
        assert observation.error_class == ERROR_TOOL_ERROR
        assert observation.retryable is True

    def test_policy_denied_observation_normalizes_retryable_false(self) -> None:
        catalog = create_base_tool_catalog()
        spy = _HandlerSpy(
            ToolObservation(
                ok=False,
                tool=INSPECT_SCHEMA,
                error_class=ERROR_POLICY_DENIED,
                retryable=True,
                policy_denied=True,
            )
        )
        catalog.bind_handler(INSPECT_SCHEMA, spy)
        gateway = ToolGateway(catalog=catalog)

        observation = gateway.invoke(
            _action(INSPECT_SCHEMA, {}), budget=_budget(), context=_context()
        )

        assert observation.policy_denied is True
        assert observation.retryable is False


class TestGatewayBudgetAndDeadline:
    def test_llm_cap_exhausted_before_call(self) -> None:
        catalog = create_base_tool_catalog()
        spy = _HandlerSpy()
        catalog.bind_handler(INSPECT_SCHEMA, spy)
        tracer = RecordingTracer()
        gateway = ToolGateway(catalog=catalog, tracer=tracer)
        budget = _budget(max_llm_calls=1)
        budget.record_llm_call()
        budget.record_llm_call()  # превышение капа (rogue-вызов мимо гейта)

        observation = gateway.invoke(_action(INSPECT_SCHEMA, {}), budget=budget, context=_context())

        assert observation.ok is False
        assert observation.error_class == ERROR_BUDGET_EXHAUSTED
        assert observation.retryable is False
        assert spy.calls == []
        assert tracer.events[0].payload[PAYLOAD_REMAINING_LLM_CALLS] == 0

    def test_steps_cap_exhausted_before_call(self) -> None:
        catalog = create_base_tool_catalog()
        spy = _HandlerSpy()
        catalog.bind_handler(INSPECT_SCHEMA, spy)
        gateway = ToolGateway(catalog=catalog)
        budget = _budget(max_llm_calls=1)
        budget.record_step()
        budget.record_step()  # превышение капа итераций

        observation = gateway.invoke(_action(INSPECT_SCHEMA, {}), budget=budget, context=_context())

        assert observation.error_class == ERROR_BUDGET_EXHAUSTED
        assert observation.retryable is False
        assert spy.calls == []

    def test_last_iteration_can_call_tool_after_reason_call(self) -> None:
        # Регресс ревью S11004 Important-1: при капе 1 LLM-вызов единственной
        # итерации уже потрачен, но её act/finish (в т.ч. finish) обязан пройти.
        catalog = create_base_tool_catalog()
        spy = _HandlerSpy()
        catalog.bind_handler(INSPECT_SCHEMA, spy)
        gateway = ToolGateway(catalog=catalog)
        budget = _budget(max_llm_calls=1)
        budget.record_step()
        budget.record_llm_call()

        observation = gateway.invoke(_action(INSPECT_SCHEMA, {}), budget=budget, context=_context())

        assert observation.ok is True
        assert len(spy.calls) == 1
        assert budget.can_start_step() is False
        # Попытка начать вторую итерацию без гейта — блок шлюза.
        budget.record_step()
        budget.record_llm_call()
        blocked = gateway.invoke(_action(INSPECT_SCHEMA, {}), budget=budget, context=_context())
        assert blocked.ok is False
        assert blocked.error_class == ERROR_BUDGET_EXHAUSTED

    def test_deadline_exhausted_before_call(self) -> None:
        catalog = create_base_tool_catalog()
        spy = _HandlerSpy()
        catalog.bind_handler(INSPECT_SCHEMA, spy)
        gateway = ToolGateway(catalog=catalog)
        clock = _FakeClock()
        budget = _budget(clock=clock, deadline_s=90.0)
        clock.advance(90.0)

        observation = gateway.invoke(_action(INSPECT_SCHEMA, {}), budget=budget, context=_context())

        assert observation.error_class == ERROR_DEADLINE_EXCEEDED
        assert observation.retryable is False
        assert spy.calls == []

    def test_rub_budget_exhausted_before_call(self) -> None:
        catalog = create_base_tool_catalog()
        spy = _HandlerSpy()
        catalog.bind_handler(INSPECT_SCHEMA, spy)
        gateway = ToolGateway(catalog=catalog)
        budget = _budget(guard=_FakeGuard(remaining=0.0))

        observation = gateway.invoke(_action(INSPECT_SCHEMA, {}), budget=budget, context=_context())

        assert observation.error_class == ERROR_BUDGET_EXHAUSTED
        assert observation.retryable is False
        assert spy.calls == []


class TestGatewayObservationLimitsAndAuditResilience:
    def test_large_payload_is_truncated_and_valid_json(self) -> None:
        catalog = create_base_tool_catalog()
        payload = {"description": "x" * 10000, "rows": [{"v": "y" * 100}] * 50}
        spy = _HandlerSpy(ToolObservation.success(EXECUTE_QUERY, payload))
        catalog.bind_handler(EXECUTE_QUERY, spy)
        tracer = RecordingTracer()
        gateway = ToolGateway(catalog=catalog, tracer=tracer)

        observation = gateway.invoke(
            _action(EXECUTE_QUERY, {"sql": "SELECT 1"}),
            budget=_budget(),
            context=_context(),
        )

        assert observation.ok is True
        assert observation.truncated is True
        assert observation.payload is not None
        serialized = json.dumps(observation.payload, ensure_ascii=False, separators=(",", ":"))
        assert len(serialized) <= MAX_OBSERVATION_PAYLOAD_CHARS
        assert json.loads(serialized) == observation.payload
        assert tracer.events[0].payload[PAYLOAD_TRUNCATED] is True

    def test_tracer_failure_does_not_break_invocation(self) -> None:
        class _BoomTracer:
            def record(self, trace: object) -> None:
                raise RuntimeError("tracer down")

        catalog = create_base_tool_catalog()
        spy = _HandlerSpy()
        catalog.bind_handler(INSPECT_SCHEMA, spy)
        gateway = ToolGateway(catalog=catalog, tracer=_BoomTracer())  # type: ignore[arg-type]

        observation = gateway.invoke(
            _action(INSPECT_SCHEMA, {}), budget=_budget(), context=_context()
        )

        assert observation.ok is True

    def test_audit_error_class_present_only_for_failures(self) -> None:
        catalog = create_base_tool_catalog()
        catalog.bind_handler(INSPECT_SCHEMA, _HandlerSpy())
        tracer = RecordingTracer()
        gateway = ToolGateway(catalog=catalog, tracer=tracer)

        gateway.invoke(_action(INSPECT_SCHEMA, {}), budget=_budget(), context=_context())
        assert PAYLOAD_ERROR_CLASS not in tracer.events[0].payload

        gateway.invoke(_action("unknown_tool", {}), budget=_budget(), context=_context())
        assert tracer.events[1].payload[PAYLOAD_ERROR_CLASS] == ERROR_UNKNOWN_TOOL
        assert tracer.events[1].payload[PAYLOAD_STATUS] == TOOL_STATUS_REJECTED

    def test_default_step_uses_budget_steps_counter(self) -> None:
        catalog = create_base_tool_catalog()
        catalog.bind_handler(INSPECT_SCHEMA, _HandlerSpy())
        tracer = RecordingTracer()
        gateway = ToolGateway(catalog=catalog, tracer=tracer)
        budget = _budget()
        budget.record_step()
        budget.record_step()

        gateway.invoke(_action(INSPECT_SCHEMA, {}), budget=budget, context=_context())

        assert tracer.events[0].payload[PAYLOAD_STEP] == 2
