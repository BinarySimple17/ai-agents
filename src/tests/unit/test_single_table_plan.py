"""Zero-edge JoinPlan и однотабличный скелет (BL-109 / S91, рулинг F1).

Однотабличный вопрос — законный исход планирования: план из одной таблицы и
ноля рёбер, скелет без JOIN, любой JOIN отвергается валидатором (пустой эталон
рёбер) и правилом «таблицы ⊆ план». Тесты кусают до-фиксовое поведение:
`JoinPlan` требовал ≥2 таблиц/≥1 ребро, `build_skeleton` падал на `edges[0]`.
"""

import pytest
from pydantic import ValidationError

from text_to_sql_agent.domain.join_plan import (
    JoinPlan,
    JoinPlanEdge,
    validate_join_plan,
)
from text_to_sql_agent.domain.skeleton import assemble_sql, build_skeleton


def _edge() -> JoinPlanEdge:
    return JoinPlanEdge(
        rel_id="orders_items",
        from_table="orders",
        to_table="order_items",
        from_columns=("id",),
        to_columns=("order_id",),
        join_type="inner",
    )


def _single_table_plan() -> JoinPlan:
    return JoinPlan(tables=["orders"], edges=[], graph_version=7)


def test_zero_edge_plan_is_accepted_and_validated_clean() -> None:
    plan = _single_table_plan()
    issues = validate_join_plan(plan, permissions={"orders": ["*"]}, active_rel_ids=frozenset())
    assert issues == []


def test_one_table_with_edge_is_rejected_by_domain_invariant() -> None:
    with pytest.raises(ValidationError, match="одной таблицы не может иметь рёбер"):
        JoinPlan(tables=["orders"], edges=[_edge()], graph_version=7)


def test_multi_table_without_edges_is_rejected_by_domain_invariant() -> None:
    with pytest.raises(ValidationError, match="нескольких таблиц требует"):
        JoinPlan(tables=["orders", "order_items"], edges=[], graph_version=7)


def test_multi_table_without_edges_reported_by_validator() -> None:
    # model_construct — проверка именно валидатора, а не pydantic-инварианта
    plan = JoinPlan.model_construct(
        tables=["orders", "order_items"],
        edges=[],
        graph_version=7,
        assumptions=[],
        mandatory_predicates={},
    )
    issues = validate_join_plan(
        plan,
        permissions={"orders": ["*"], "order_items": ["*"]},
        active_rel_ids=frozenset(),
    )
    assert any("не содержит рёбер" in issue for issue in issues)


def test_one_table_with_edges_reported_by_validator() -> None:
    # Обратный дрейф (I1 ревью S91): pydantic-инвариант обходится model_construct
    # (чекпойнт/битый state) — валидатор обязан поймать «1 таблица + рёбра».
    plan = JoinPlan.model_construct(
        tables=["orders"],
        edges=[_edge()],
        graph_version=7,
        assumptions=[],
        mandatory_predicates={},
    )
    issues = validate_join_plan(
        plan,
        permissions={"orders": ["*"], "order_items": ["*"]},
        active_rel_ids=frozenset({"orders_items"}),
    )
    assert any("одной таблицы содержит рёбра" in issue for issue in issues)


def test_single_table_skeleton_has_no_joins() -> None:
    skeleton = build_skeleton(_single_table_plan())
    assert skeleton.tables == ("orders",)
    assert skeleton.from_table == "orders"
    assert skeleton.join_sections == ()
    assert skeleton.mandatory_predicates == ()
    assert skeleton.skeleton_hash
    sql = assemble_sql(skeleton, select_list="COUNT(*)")
    assert sql == "SELECT COUNT(*)\nFROM orders"


def test_single_table_skeleton_rejects_edge_predicates() -> None:
    plan = JoinPlan(
        tables=["orders"],
        edges=[],
        graph_version=7,
        mandatory_predicates={"orders_items": {"mandt": "100"}},
    )
    with pytest.raises(ValueError, match="привязаны к рёбрам"):
        build_skeleton(plan)
