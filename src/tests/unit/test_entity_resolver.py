"""Юнит-тесты EntityResolver (S99042): основы, ё→е, ACL, неоднозначность, кап."""

from text_to_sql_agent.application.ports.permission_store import TableMetadata
from text_to_sql_agent.application.services.entity_resolver import (
    MAX_ENTITY_TABLES,
    EntityResolver,
)

_METADATA = {
    "customers": TableMetadata("customers", aliases=("клиент", "покупател")),
    "products": TableMetadata("products", aliases=("товар", "продукт")),
    "orders": TableMetadata("orders", aliases=("заказ",)),
    "order_items": TableMetadata("order_items", aliases=("позици",)),
    "bonuses": TableMetadata("bonuses", aliases=("преми", "елка")),
}


def _resolve(question: str, allowed: set[str] | None = None):
    return EntityResolver().resolve(
        question,
        allowed_tables=frozenset(allowed if allowed is not None else _METADATA),
        metadata=_METADATA,
    )


def test_matches_russian_stems() -> None:
    result = _resolve("Какие товары покупали клиенты из РФ в 2026 году?")
    assert result.tables == ("customers", "products")
    assert ("products", "товар") in result.matched_terms
    assert ("customers", "клиент") in result.matched_terms
    assert result.ambiguous is False


def test_normalizes_yo_and_acute() -> None:
    # ё→е: «ёлка» → основа «елка»; U+0301 в «това́ры» не мешает основе «товар».
    result = _resolve("Какие това́ры и ёлка были?")
    assert result.tables == ("bonuses", "products")


def test_acl_filters_before_ambiguity() -> None:
    # products вне прав: вопрос про товары/клиентов → только customers, без ambiguity.
    result = _resolve("товары клиентов", allowed={"customers"})
    assert result.tables == ("customers",)
    assert result.ambiguous is False


def test_no_matches_returns_empty() -> None:
    result = _resolve("Сколько всего записей?")
    assert result.tables == ()
    assert result.matched_terms == ()
    assert result.ambiguous is False


def test_shared_alias_is_ambiguous_among_allowed() -> None:
    metadata = {
        "products": TableMetadata("products", aliases=("товар",)),
        "other": TableMetadata("other", aliases=("товар",)),
    }
    result = EntityResolver().resolve(
        "Какие товары?",
        allowed_tables=frozenset(metadata),
        metadata=metadata,
    )
    assert result.ambiguous is True
    assert result.tables == ()


def test_three_explicit_entities_allowed() -> None:
    # q6 mini-eval: ответ на уточнение называет orders/order_items/products —
    # 3 явные сущности в пределах капа не считаются неоднозначностью.
    result = _resolve(
        "Топ-5 товаров по выручке; уточнение: сумму позиций по заказам paid и shipped"
    )
    assert result.tables == ("order_items", "orders", "products")
    assert result.ambiguous is False


def test_more_than_cap_is_ambiguous() -> None:
    question = "товары клиентов из заказов и позиций"
    # 4 сущности — больше MAX_ENTITY_TABLES (3).
    assert MAX_ENTITY_TABLES == 3
    result = _resolve(question)
    assert result.ambiguous is True
    assert result.tables == ()


def test_short_aliases_ignored() -> None:
    metadata = {"x": TableMetadata("x", aliases=("от", ""))}
    result = EntityResolver().resolve(
        "отчёт по продажам",
        allowed_tables=frozenset({"x"}),
        metadata=metadata,
    )
    assert result.tables == ()
    assert result.ambiguous is False


def test_empty_question_returns_empty() -> None:
    result = _resolve("   ")
    assert result.tables == ()
    assert result.ambiguous is False
