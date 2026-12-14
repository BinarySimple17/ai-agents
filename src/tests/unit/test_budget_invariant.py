"""Инвариант «факт ≤ кап» (D-043): узлы с несколькими вызовами на визит
(`generate_sql`, `interpret_result`) ограничивают попытки остатком глобального
капа. Жадный мок (каждая попытка = вызов) не выводит прогон за кап.

Тест узловой (вход/выход glue) + сервисный (внутренний M1-цикл интерпретатора):
сам факт вызовов проверяется на границе, которую видит прогон.
"""

from typing import Any

from text_to_sql_agent.application.ports.llm_provider import LLMResponse, Usage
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


def test_generate_node_never_exceeds_remaining_cap() -> None:
    service = _GreedyGenerateService()
    node = make_generate_sql_node(service, llm_cap=CAP)
    updated = node(
        {
            "question": "Сколько позиций в каждом заказе?",
            "user_id": "u_analyst",
            "skeleton": _skeleton_dict(),
            "permissions": {"orders": ["*"], "order_items": ["*"]},
            "budget_used": {"llm_calls": CAP - 2, "rub": 0.0},
        }
    )
    assert service.limits == [2]  # остаток капа = лимит визита
    assert updated["budget_used"]["llm_calls"] == CAP


def test_interpret_node_never_exceeds_remaining_cap() -> None:
    service = _GreedyInterpretService()
    node = make_interpret_result_node(service, llm_cap=CAP)
    updated = node(
        {
            "question": "Сколько позиций в каждом заказе?",
            "sql": "SELECT count(*) FROM orders",
            "compact": {"row_count": 1},
            "budget_used": {"llm_calls": CAP - 1, "rub": 0.0},
            "truncated": False,
            "approximate": False,
            "incomplete": False,
        }
    )
    assert service.limits == [1]
    assert updated["budget_used"]["llm_calls"] == CAP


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
