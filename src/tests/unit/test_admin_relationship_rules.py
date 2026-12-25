"""Юнит-тесты чистых правил валидации ребра реестра связей (S11029).

Без IO: `validate_relationship_fields`, `validate_edge_id`, фильтры и разбор
таблицы снимка; граничные кейсы: типы/арность ключей, self-join, cardinality +
fanout_guard, `join_operator`, `mandatory_predicates`, `temporal`, теги.
"""

from __future__ import annotations

import pytest

from text_to_sql_agent.application.ports.admin import (
    AdminUnavailableError,
    AdminValidationError,
    RelationshipFields,
)
from text_to_sql_agent.application.services.admin_relationship_rules import (
    snapshot_table_columns,
    validate_domain_filter,
    validate_edge_id,
    validate_relationship_fields,
    validate_replaced_by,
    validate_status_filter,
    validate_table_filter,
)

_CATALOG = frozenset({"orders", "customers", "order_items", "invoices"})
_SNAPSHOT = {
    "orders": {
        "order_id": "integer",
        "customer_id": "integer",
        "campaign_id": "integer",
        "status": "text",
        "created_at": "timestamp without time zone",
    },
    "customers": {
        "customer_id": "integer",
        "email": "text",
        "created_at": "timestamp without time zone",
    },
    "order_items": {
        "order_id": "integer",
        "order_item_id": "integer",
        "product_id": "integer",
        "quantity": "integer",
    },
    "invoices": {
        "invoice_id": "integer",
        "order_id": "integer",
        "amount": "numeric(12,2)",
    },
}


def _fields(**overrides: object) -> RelationshipFields:
    base: dict[str, object] = {
        "left_table": "orders",
        "left_columns": ("customer_id",),
        "right_table": "customers",
        "right_columns": ("customer_id",),
        "join_operator": "=",
        "join_type": "inner",
        "cardinality": "n:1",
        "fanout_guard": False,
        "mandatory_predicates": {},
        "temporal": None,
        "meaning": "заказ принадлежит клиенту",
        "intent_tags": ("buyer",),
        "usage_notes": None,
        "weight": 1.0,
        "domain": "sales",
        "owner": "curator",
    }
    base.update(overrides)
    return RelationshipFields(**base)  # type: ignore[arg-type]


def _validate(**overrides: object) -> RelationshipFields:
    return validate_relationship_fields(
        fields=_fields(**overrides),
        catalog_tables=_CATALOG,
        snapshot_tables=_SNAPSHOT,
    )


def test_valid_fields_are_normalized_and_metadata_kept() -> None:
    result = _validate(
        left_table=" ORDERS ",
        left_columns=(" CUSTOMER_ID ",),
        right_table="Customers",
        right_columns=("CUSTOMER_ID",),
        mandatory_predicates={"Orders.Status": "paid", "customer_id": 7, "orders.order_id": None},
        temporal={"mode": "as_of", "column": "created_at", "days": 30, "nullable": None},
        intent_tags=("buyer", "buyer", " client "),
        usage_notes="  заметка  ",
        weight=2,
    )
    assert result.left_table == "orders"
    assert result.left_columns == ("customer_id",)
    assert result.right_table == "customers"
    assert result.right_columns == ("customer_id",)
    assert result.mandatory_predicates == {
        "orders.status": "paid",
        "customer_id": 7,
        "orders.order_id": None,
    }
    assert result.temporal == {
        "mode": "as_of",
        "column": "created_at",
        "days": 30,
        "nullable": None,
    }
    assert result.intent_tags == ("buyer", "client")
    assert result.usage_notes == "заметка"
    assert result.weight == 2.0


def test_edge_id_and_filters_validation() -> None:
    assert validate_edge_id("e_orders_customers_2") == "e_orders_customers_2"
    for bad in ("", "E_UPPER", "e-dash", "e space", "e.dot", "я", "a" * 129):
        with pytest.raises(AdminValidationError):
            validate_edge_id(bad)
    assert validate_status_filter(None) is None
    assert validate_status_filter(" active ") == "active"
    with pytest.raises(AdminValidationError):
        validate_status_filter("archived")
    assert validate_table_filter(" Orders ") == "orders"
    assert validate_table_filter("  ") is None
    assert validate_domain_filter("  sales ") == "sales"
    assert validate_domain_filter("  ") is None
    with pytest.raises(AdminValidationError):
        validate_domain_filter("x" * 1025)
    assert validate_replaced_by(None) is None
    assert validate_replaced_by("e_other") == "e_other"
    with pytest.raises(AdminValidationError):
        validate_replaced_by("Bad-ID")


def test_table_checks_self_join_catalog_and_snapshot() -> None:
    with pytest.raises(AdminValidationError, match="самой собой"):
        _validate(right_table="orders", right_columns=("customer_id",))
    with pytest.raises(AdminValidationError, match="каталоге"):
        _validate(right_table="ghost", right_columns=("customer_id",))
    with pytest.raises(AdminValidationError, match="снимке"):
        validate_relationship_fields(
            fields=_fields(right_table="customers"),
            catalog_tables=frozenset({"orders", "customers", "ghost"}),
            snapshot_tables={"orders": {"customer_id": "integer"}},
        )
    with pytest.raises(AdminValidationError, match="некорректное имя таблицы"):
        _validate(right_table="bad table")


def test_key_columns_membership_arity_types_and_duplicates() -> None:
    with pytest.raises(AdminValidationError, match="отсутствует в снимке"):
        _validate(right_columns=("missing",))
    with pytest.raises(AdminValidationError, match="число колонок"):
        _validate(left_columns=("order_id", "customer_id"))
    with pytest.raises(AdminValidationError, match="дубль"):
        _validate(left_columns=("customer_id", "customer_id"), right_columns=("customer_id",))
    with pytest.raises(AdminValidationError, match="типы ключевых"):
        _validate(right_columns=("email",))
    with pytest.raises(AdminValidationError, match="число колонок"):
        _validate(left_columns=("customer_id",), right_columns=())
    with pytest.raises(AdminValidationError, match="дубль"):
        validate_relationship_fields(
            fields=_fields(left_columns=("customer_id", "customer_id")),
            catalog_tables=_CATALOG,
            snapshot_tables=_SNAPSHOT,
        )


def test_columns_must_belong_to_their_side() -> None:
    # campaign_id есть в orders, но не в customers; email есть в customers, но не в orders.
    with pytest.raises(AdminValidationError):
        _validate(
            left_columns=("customer_id", "campaign_id"), right_columns=("customer_id", "email")
        )
    with pytest.raises(AdminValidationError, match="отсутствует в снимке"):
        _validate(right_columns=("campaign_id",))


def test_missing_snapshot_type_is_unavailable_error() -> None:
    broken = {"orders": {"customer_id": ""}, "customers": {"customer_id": "integer"}}
    with pytest.raises(AdminUnavailableError, match="тип колонки"):
        validate_relationship_fields(
            fields=_fields(),
            catalog_tables=_CATALOG,
            snapshot_tables=broken,
        )


def test_join_contract_and_fanout_guard() -> None:
    for bad in ("<>", "!=", "", None):
        with pytest.raises(AdminValidationError, match="join_operator"):
            _validate(join_operator=bad)
    with pytest.raises(AdminValidationError, match="join_type"):
        _validate(join_type="right")
    with pytest.raises(AdminValidationError, match="cardinality"):
        _validate(cardinality="many:many")
    for cardinality in ("1:1", "n:m"):
        with pytest.raises(AdminValidationError, match="fanout_guard"):
            _validate(cardinality=cardinality, fanout_guard=True)
    assert _validate(cardinality="1:n", fanout_guard=True).fanout_guard is True
    assert _validate(cardinality="n:1", fanout_guard=True).fanout_guard is True


def test_weight_required_text_and_bounds() -> None:
    for bad in (0, -1, float("nan"), float("inf"), "1", True, 1_000_001):
        with pytest.raises(AdminValidationError, match="weight"):
            _validate(weight=bad)
    for field in ("meaning", "domain", "owner"):
        with pytest.raises(AdminValidationError, match=field):
            _validate(**{field: "   "})
        with pytest.raises(AdminValidationError, match=field):
            _validate(**{field: "x" * 1025})
    with pytest.raises(AdminValidationError, match="usage_notes"):
        _validate(usage_notes="x" * 2049)


def test_intent_tags_validation() -> None:
    with pytest.raises(AdminValidationError, match="intent_tags"):
        _validate(intent_tags="buyer")
    with pytest.raises(AdminValidationError, match="пустой"):
        _validate(intent_tags=("buyer", "  "))
    with pytest.raises(AdminValidationError, match="длинный"):
        _validate(intent_tags=("x" * 65,))
    with pytest.raises(AdminValidationError, match="много"):
        _validate(intent_tags=tuple(f"t{i}" for i in range(33)))


def test_mandatory_predicates_contract() -> None:
    with pytest.raises(AdminValidationError, match="объектом"):
        _validate(mandatory_predicates=["x"])
    with pytest.raises(AdminValidationError, match="вне ребра"):
        _validate(mandatory_predicates={"other.column": "x"})
    with pytest.raises(AdminValidationError, match="отсутствует в снимке"):
        _validate(mandatory_predicates={"orders.missing": "x"})
    with pytest.raises(AdminValidationError, match="отсутствует в снимке"):
        _validate(mandatory_predicates={"missing": "x"})
    with pytest.raises(AdminValidationError, match="скаляром"):
        _validate(mandatory_predicates={"customer_id": ["a", "b"]})
    with pytest.raises(AdminValidationError, match="скаляром"):
        _validate(mandatory_predicates={"customer_id": {"nested": True}})
    with pytest.raises(AdminValidationError, match="некорректное значение"):
        _validate(mandatory_predicates={"customer_id": float("nan")})
    with pytest.raises(AdminValidationError, match="дубль"):
        _validate(mandatory_predicates={"customer_id": 1, "Customer_ID": 2})
    with pytest.raises(AdminValidationError, match="много"):
        _validate(mandatory_predicates={f"c{i}": 1 for i in range(33)})
    with pytest.raises(AdminValidationError, match="слишком длинное"):
        _validate(mandatory_predicates={"customer_id": "x" * 513})


def test_mandatory_predicates_bare_key_requires_both_sides() -> None:
    # customer_id есть в orders и customers — ок; order_id есть только в orders.
    assert _validate(mandatory_predicates={"customer_id": 1}).mandatory_predicates == {
        "customer_id": 1
    }
    with pytest.raises(AdminValidationError, match="отсутствует в снимке"):
        _validate(mandatory_predicates={"order_id": 1})


def test_temporal_contract() -> None:
    with pytest.raises(AdminValidationError, match="объектом"):
        _validate(temporal=[1])
    with pytest.raises(AdminValidationError, match="скаляром"):
        _validate(temporal={"nested": {"a": 1}})
    assert _validate(temporal={}).temporal is None
    assert _validate(temporal={"key": "as_of", "flag": True}).temporal == {
        "key": "as_of",
        "flag": True,
    }


def test_snapshot_table_columns_parsing_and_errors() -> None:
    assert snapshot_table_columns(
        {"columns": [{"name": "ID", "type": "INTEGER"}, {"name": " skipped "}]}
    ) == {"id": "integer", "skipped": ""}
    with pytest.raises(AdminUnavailableError):
        snapshot_table_columns({"columns": "not-list"})
    with pytest.raises(AdminUnavailableError):
        snapshot_table_columns({"columns": [{"name": ""}]})
