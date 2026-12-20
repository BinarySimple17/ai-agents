"""Юнит-тесты скелета (S11019/BL-113): раскладка обязательных якорей WHERE/ON,
неизменность ``skeleton_hash`` и сборка SQL.

До S11019 якоря всех рёбер рендерились в WHERE; для LEFT JOIN фильтр
присоединяемой таблицы в WHERE отсекал NULL-расширенные строки и превращал
anti-join в INNER. R1/R2 canon-check S11019: якоря таблицы, введённой ребром
``left``, код размещает в ON своего ребра (в WHERE не требует); остальные —
в WHERE как раньше; неквалифицированный ключ расщепляется по таблицам.
Дайджест остаётся над key-only ``join_sections`` и полным списком якорей —
``skeleton_hash`` не меняется ни для одного плана.
"""

from __future__ import annotations

import pytest

from text_to_sql_agent.domain.join_plan import JoinPlan, JoinPlanEdge
from text_to_sql_agent.domain.skeleton import (
    Skeleton,
    assemble_sql,
    build_skeleton,
    render_plan_mandatory_predicates,
    render_plan_on_predicates,
)

# Золотые значения skeleton_hash (алгоритм S10 не изменился в S11019):
_ZERO_EDGE_HASH = "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
_INNER_ANCHOR_HASH = "8c32ae9633b674dae80e155b6dade8cc624c456f4e856dcc08d2cbe3423ce87c"
_LEFT_NO_ANCHORS_HASH = "7f5f7b3c9c341c335c2e30969f9fe06250a6675c93e0d1cbb5f42830c101ef23"
_LEFT_ANCHOR_HASH = "40478d130d357ae64fca0abcb23d6672a399d0bf789e35d193c72ac5bd023756"


def _zero_plan() -> JoinPlan:
    return JoinPlan(tables=["orders"], edges=[], graph_version=1)


def _inner_plan() -> JoinPlan:
    return JoinPlan(
        tables=["orders", "customers"],
        edges=[
            JoinPlanEdge(
                rel_id="rel-orders-customers",
                from_table="orders",
                to_table="customers",
                from_columns=("customer_id",),
                to_columns=("id",),
                join_type="inner",
            )
        ],
        graph_version=1,
        mandatory_predicates={"rel-orders-customers": {"orders.status": "active"}},
    )


def _left_plan() -> JoinPlan:
    return JoinPlan(
        tables=["parent_entity", "child_entity"],
        edges=[
            JoinPlanEdge(
                rel_id="rel-parent-child",
                from_table="parent_entity",
                to_table="child_entity",
                from_columns=("id",),
                to_columns=("parent_entity_id",),
                join_type="left",
            )
        ],
        graph_version=1,
        mandatory_predicates={"rel-parent-child": {"child_entity.period": "X"}},
    )


def test_zero_edge_golden_hash_and_empty_predicates() -> None:
    skeleton = build_skeleton(_zero_plan())
    assert skeleton.join_sections == ()
    assert skeleton.mandatory_predicates == ()
    assert skeleton.on_predicates == ()
    assert skeleton.skeleton_hash == _ZERO_EDGE_HASH


def test_inner_anchor_stays_in_where_and_hash_is_golden() -> None:
    skeleton = build_skeleton(_inner_plan())
    assert skeleton.mandatory_predicates == ("orders.status = 'active'",)
    assert skeleton.on_predicates == ()
    assert skeleton.skeleton_hash == _INNER_ANCHOR_HASH


def test_left_anchor_moves_to_on_and_hash_is_unchanged() -> None:
    skeleton = build_skeleton(_left_plan())
    assert skeleton.join_sections == (
        "LEFT JOIN child_entity ON parent_entity.id = child_entity.parent_entity_id",
    )
    assert skeleton.mandatory_predicates == ()
    assert skeleton.on_predicates == (("rel-parent-child", "child_entity.period = 'X'"),)
    # R2: дайджест — key-only JOIN-секции + полный список якорей (тот же, что до S11019)
    assert skeleton.skeleton_hash == _LEFT_ANCHOR_HASH
    assert skeleton.skeleton_hash != _LEFT_NO_ANCHORS_HASH


def test_left_without_anchors_hash_is_golden() -> None:
    plan = _left_plan().model_copy(update={"mandatory_predicates": {}})
    skeleton = build_skeleton(plan)
    assert skeleton.mandatory_predicates == ()
    assert skeleton.on_predicates == ()
    assert skeleton.skeleton_hash == _LEFT_NO_ANCHORS_HASH


def test_left_saved_side_anchor_stays_in_where() -> None:
    plan = _left_plan().model_copy(
        update={"mandatory_predicates": {"rel-parent-child": {"parent_entity.period": "X"}}}
    )
    skeleton = build_skeleton(plan)
    assert skeleton.mandatory_predicates == ("parent_entity.period = 'X'",)
    assert skeleton.on_predicates == ()


def test_unqualified_key_splits_by_table() -> None:
    plan = _left_plan().model_copy(
        update={"mandatory_predicates": {"rel-parent-child": {"deleted": False}}}
    )
    skeleton = build_skeleton(plan)
    assert skeleton.mandatory_predicates == ("parent_entity.deleted = FALSE",)
    assert skeleton.on_predicates == (("rel-parent-child", "child_entity.deleted = FALSE"),)


def test_left_chain_dedupes_shared_table_anchor() -> None:
    plan = JoinPlan(
        tables=["a", "b", "c"],
        edges=[
            JoinPlanEdge(
                rel_id="rel-ab",
                from_table="a",
                to_table="b",
                from_columns=("id",),
                to_columns=("a_id",),
                join_type="left",
            ),
            JoinPlanEdge(
                rel_id="rel-bc",
                from_table="b",
                to_table="c",
                from_columns=("id",),
                to_columns=("b_id",),
                join_type="left",
            ),
        ],
        graph_version=1,
        mandatory_predicates={
            "rel-ab": {"deleted": False},
            "rel-bc": {"deleted": False},
        },
    )
    skeleton = build_skeleton(plan)
    assert skeleton.mandatory_predicates == ("a.deleted = FALSE",)
    assert skeleton.on_predicates == (
        ("rel-ab", "b.deleted = FALSE"),
        ("rel-bc", "c.deleted = FALSE"),
    )


def test_render_helpers_separate_on_and_keep_full_mandatory_payload() -> None:
    left = _left_plan()
    assert render_plan_on_predicates(left) == {"rel-parent-child": ["child_entity.period = 'X'"]}
    # R4: payload mandatory_predicates не меняется (полный рендер по рёбрам)
    assert render_plan_mandatory_predicates(left) == {
        "rel-parent-child": ["child_entity.period = 'X'"]
    }
    assert render_plan_on_predicates(_inner_plan()) == {}


def test_assemble_sql_places_on_anchor_in_join_not_where() -> None:
    skeleton = build_skeleton(_left_plan())
    sql = assemble_sql(skeleton, select_list="parent_entity.id")
    assert (
        "LEFT JOIN child_entity ON parent_entity.id = child_entity.parent_entity_id "
        "AND child_entity.period = 'X'" in sql
    )
    assert "WHERE" not in sql


def test_assemble_sql_keeps_where_anchor_for_inner() -> None:
    skeleton = build_skeleton(_inner_plan())
    sql = assemble_sql(skeleton, select_list="orders.id", where="orders.id > 1")
    assert "INNER JOIN customers ON orders.customer_id = customers.id" in sql
    assert "orders.status = 'active'" in sql
    assert "WHERE orders.status = 'active' AND (orders.id > 1)" in sql


def test_skeleton_roundtrip_keeps_on_predicates() -> None:
    skeleton = build_skeleton(_left_plan())
    assert Skeleton.model_validate(skeleton.model_dump()) == skeleton


def test_reordered_tables_rejected_fail_closed() -> None:
    # Ревью S11019: order tables обязан совпадать с вводом рёбер — иначе
    # assemble_sql повесил бы ON-якорь на чужой JOIN.
    plan = JoinPlan(
        tables=["a", "c", "b"],
        edges=[
            JoinPlanEdge(
                rel_id="rel-ab",
                from_table="a",
                to_table="b",
                from_columns=("id",),
                to_columns=("a_id",),
                join_type="left",
            ),
            JoinPlanEdge(
                rel_id="rel-bc",
                from_table="b",
                to_table="c",
                from_columns=("id",),
                to_columns=("b_id",),
                join_type="left",
            ),
        ],
        graph_version=1,
        mandatory_predicates={"rel-ab": {"b.x": "1"}, "rel-bc": {"c.y": "2"}},
    )
    with pytest.raises(ValueError, match="порядок таблиц плана"):
        build_skeleton(plan)


def test_assemble_sql_left_chain_places_each_anchor_on_its_join() -> None:
    plan = JoinPlan(
        tables=["a", "b", "c"],
        edges=[
            JoinPlanEdge(
                rel_id="rel-ab",
                from_table="a",
                to_table="b",
                from_columns=("id",),
                to_columns=("a_id",),
                join_type="left",
            ),
            JoinPlanEdge(
                rel_id="rel-bc",
                from_table="b",
                to_table="c",
                from_columns=("id",),
                to_columns=("b_id",),
                join_type="left",
            ),
        ],
        graph_version=1,
        mandatory_predicates={"rel-ab": {"b.x": "1"}, "rel-bc": {"c.y": "2"}},
    )
    sql = assemble_sql(build_skeleton(plan), select_list="a.id")
    assert "LEFT JOIN b ON a.id = b.a_id AND b.x = '1'" in sql
    assert "LEFT JOIN c ON b.id = c.b_id AND c.y = '2'" in sql
    assert "WHERE" not in sql
