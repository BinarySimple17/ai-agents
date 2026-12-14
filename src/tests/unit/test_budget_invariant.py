"""Инвариант «факт ≤ кап» (D-043, D-046): пять LLM-узлов с внутренними M1-циклами
(`clarify`, `plan_joins`, `generate_sql`, `diagnose_error`, `interpret_result`)
ограничивают вызовы визита остатком глобального капа. Жадный мок (каждая попытка =
вызов) не выводит прогон за кап.

Тест узловой (вход/выход glue) + сервисный (внутренний M1-цикл интерпретатора):
сам факт вызовов проверяется на границе, которую видит прогон.
"""

from collections.abc import Callable
from typing import Any

import pytest

from text_to_sql_agent.application.ports.llm_provider import LLMResponse, Usage
from text_to_sql_agent.application.services.clarify_node import make_clarify_node
from text_to_sql_agent.application.services.clarify_service import (
    ClarifyOutcome,
    ClarifyResult,
)
from text_to_sql_agent.application.services.diagnose_error_node import (
    make_diagnose_error_node,
)
from text_to_sql_agent.application.services.diagnose_error_service import DiagnoseResult
from text_to_sql_agent.application.services.generate_sql_node import (
    make_generate_sql_node,
)
from text_to_sql_agent.application.services.generate_sql_service import (
    GenerateSqlOutcome,
    GenerateSqlResult,
)
from text_to_sql_agent.application.services.interpret_result_node import (
    make_interpret_result_node,
)
from text_to_sql_agent.application.services.interpret_result_service import (
    InterpretOutcome,
    InterpretResult,
    InterpretService,
)
from text_to_sql_agent.application.services.m1_policy import (
    MAX_ATTEMPTS,
    clamp_visit_limit,
    visit_limit_note,
)
from text_to_sql_agent.application.services.plan_joins_node import make_plan_joins_node
from text_to_sql_agent.application.services.plan_joins_service import (
    PlanJoinsResult,
    PlanOutcome,
)
from text_to_sql_agent.domain.join_plan import JoinPlan, JoinPlanEdge
from text_to_sql_agent.domain.skeleton import build_skeleton

CAP = 4  # маленький кап: остаток однозначно виден в лимите визита


def _skeleton_dict() -> dict[str, Any]:
    plan = JoinPlan(
        tables=["orders", "order_items"],
        edges=[
            JoinPlanEdge(
                rel_id="e_orders_items",
                from_table="orders",
                to_table="order_items",
                from_columns=("order_id",),
                to_columns=("order_id",),
                join_type="inner",
            )
        ],
        graph_version=1,
    )
    return build_skeleton(plan).model_dump()


class _GreedyGenerateService:
    """Жадный генератор: тратит ровно лимит вызовов и терпит неудачу."""

    def __init__(self) -> None:
        self.limits: list[int] = []

    def generate(self, **kwargs: Any) -> GenerateSqlResult:
        limit = kwargs["max_llm_calls"]
        self.limits.append(limit)
        return GenerateSqlResult(outcome=GenerateSqlOutcome.FAIL, llm_calls=limit)


class _GreedyInterpretService:
    """Жадный интерпретатор: тратит ровно лимит вызовов и уходит в INCOMPLETE."""

    def __init__(self) -> None:
        self.limits: list[int] = []

    def interpret(self, **kwargs: Any) -> InterpretResult:
        limit = kwargs["max_llm_calls"]
        self.limits.append(limit)
        return InterpretResult(outcome=InterpretOutcome.INCOMPLETE, llm_calls=limit)


class _GreedyClarifyService:
    """Жадный классификатор: тратит лимит визита и уходит в FAIL."""

    def __init__(self) -> None:
        self.limits: list[int] = []

    def clarify(self, question: str, **kwargs: Any) -> ClarifyResult:
        limit = kwargs["max_llm_calls"]
        self.limits.append(limit)
        return ClarifyResult(outcome=ClarifyOutcome.FAIL, llm_calls=limit)


class _GreedyPlanJoinsService:
    """Жадный планер: тратит лимит визита и уходит в FAIL."""

    def __init__(self) -> None:
        self.limits: list[int] = []

    def plan(self, question: str, **kwargs: Any) -> PlanJoinsResult:
        limit = kwargs["max_llm_calls"]
        self.limits.append(limit)
        return PlanJoinsResult(outcome=PlanOutcome.FAIL, llm_calls=limit)


class _GreedyDiagnoseService:
    """Жадный разбор: тратит лимит визита и возвращает «разбор не удался»."""

    def __init__(self) -> None:
        self.limits: list[int] = []

    def diagnose(self, **kwargs: Any) -> DiagnoseResult:
        limit = kwargs["max_llm_calls"]
        self.limits.append(limit)
        return DiagnoseResult(verdict=None, llm_calls=limit)


class _UnusedGate:
    """InterruptGate без pending-вопроса не вызывается — падение = дефект теста."""

    def ask(self, question: str) -> str:  # pragma: no cover
        raise AssertionError("gate.ask не должен вызываться без pending-вопроса")


def _generate_case() -> tuple[Callable[..., Any], Any, dict[str, Any]]:
    service = _GreedyGenerateService()
    node = make_generate_sql_node(service, llm_cap=CAP)
    state = {
        "question": "Сколько позиций в каждом заказе?",
        "user_id": "u_analyst",
        "skeleton": _skeleton_dict(),
        "permissions": {"orders": ["*"], "order_items": ["*"]},
        "budget_used": {"llm_calls": CAP - 2, "rub": 0.0},
    }
    return node, service, state


def _interpret_case() -> tuple[Callable[..., Any], Any, dict[str, Any]]:
    service = _GreedyInterpretService()
    node = make_interpret_result_node(service, llm_cap=CAP)
    state = {
        "question": "Сколько позиций в каждом заказе?",
        "sql": "SELECT count(*) FROM orders",
        "compact": {"row_count": 1},
        "budget_used": {"llm_calls": CAP - 1, "rub": 0.0},
        "truncated": False,
        "approximate": False,
        "incomplete": False,
    }
    return node, service, state


def _clarify_case() -> tuple[Callable[..., Any], Any, dict[str, Any]]:
    service = _GreedyClarifyService()
    node = make_clarify_node(service, _UnusedGate(), llm_cap=CAP)
    state = {
        "question": "Сколько позиций в каждом заказе?",
        "user_id": "u_analyst",
        # Остаток 1 < MAX_ATTEMPTS: тест ловит и потерю llm_cap, и потерю передачи
        "budget_used": {"llm_calls": CAP - 1, "rub": 0.0},
    }
    return node, service, state


def _plan_joins_case() -> tuple[Callable[..., Any], Any, dict[str, Any]]:
    service = _GreedyPlanJoinsService()
    node = make_plan_joins_node(service, llm_cap=CAP)
    state = {
        "question": "Сколько позиций в каждом заказе?",
        "user_id": "u_analyst",
        "budget_used": {"llm_calls": 2, "rub": 0.0},
    }
    return node, service, state


def _diagnose_case() -> tuple[Callable[..., Any], Any, dict[str, Any]]:
    service = _GreedyDiagnoseService()
    node = make_diagnose_error_node(service, llm_cap=CAP)
    state = {
        "user_id": "u_analyst",
        "error": {"class": "syntax", "message": "битый SQL"},
        # Остаток 1 < MAX_ATTEMPTS (см. _clarify_case) — срез обязан быть виден
        "budget_used": {"llm_calls": CAP - 1, "rub": 0.0},
    }
    return node, service, state


@pytest.mark.parametrize(
    "case",
    [
        _generate_case,
        _interpret_case,
        _clarify_case,
        _plan_joins_case,
        _diagnose_case,
    ],
    ids=["generate_sql", "interpret_result", "clarify", "plan_joins", "diagnose_error"],
)
def test_node_never_exceeds_remaining_cap(case: Callable[[], tuple[Any, Any, dict]]) -> None:
    node, service, state = case()
    used_before = state["budget_used"]["llm_calls"]
    updated = node(state)
    assert service.limits == [CAP - used_before]  # остаток капа = лимит визита
    assert updated["budget_used"]["llm_calls"] == CAP


def test_visit_limit_helpers_boundaries() -> None:
    # Верхний кламп M1 и пустое пояснение на штатном лимите — границы политики
    assert clamp_visit_limit(7) == MAX_ATTEMPTS
    assert clamp_visit_limit(0) == 1
    assert visit_limit_note(MAX_ATTEMPTS) == ""
    assert "остаток глобального капа" in visit_limit_note(MAX_ATTEMPTS - 1)


class _InvalidOutputLLM:
    """Шлюз без тул-вызова: каждая попытка парсинга падает → M1-ретрай."""

    def __init__(self) -> None:
        self.calls = 0

    def complete(self, role: str, messages: Any, *, tools: Any = None) -> LLMResponse:
        self.calls += 1
        return LLMResponse(text="не тул-выход", usage=Usage(), model="strong")


def test_interpret_service_honors_call_limit() -> None:
    llm = _InvalidOutputLLM()
    result = InterpretService(llm=llm).interpret(  # type: ignore[arg-type]
        question="Сколько заказов?",
        sql="SELECT count(*) FROM orders",
        compact={"row_count": 1},
        cost_rub=None,
        truncated=False,
        approximate=False,
        incomplete=False,
        max_llm_calls=1,
    )
    assert llm.calls == 1
    assert result.outcome is InterpretOutcome.INCOMPLETE
    assert result.llm_calls == 1
    # D-046: срез лимита визита называет фактическое число и причину
    assert "1 из 3" in (result.error or "")
    assert "остаток глобального капа" in (result.error or "")
