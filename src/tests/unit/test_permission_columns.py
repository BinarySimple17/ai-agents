"""Юнит-тесты общего CSV-кодека колонок прав (S11027, ADR-015 v1.1)."""

from __future__ import annotations

import pytest

from text_to_sql_agent.application.ports.permission_store import RightsUnavailableError
from text_to_sql_agent.infrastructure.persistence.permission_columns import (
    _normalize_columns,
    serialize_columns,
)
from text_to_sql_agent.infrastructure.persistence.pg_permission_store import (
    _normalize_columns as reexported_normalize,
)


def test_normalize_columns_reexport_keeps_semantics() -> None:
    assert reexported_normalize is _normalize_columns
    assert _normalize_columns("id, name,id", "orders") == ("id", "name")
    assert _normalize_columns("*,id", "orders") == ("*",)
    with pytest.raises(RightsUnavailableError, match="пуст"):
        _normalize_columns("  ", "orders")
    with pytest.raises(RightsUnavailableError, match="повреждён"):
        _normalize_columns("id,,name", "orders")


@pytest.mark.parametrize(
    "raw",
    ["*", "id", "id,name", "id, name,id", "Name,ID", "a,b,c"],
)
def test_serialize_roundtrip(raw: str) -> None:
    parsed = _normalize_columns(raw, "orders")
    serialized = serialize_columns(parsed)
    assert _normalize_columns(serialized, "orders") == parsed
    if parsed == ("*",):
        assert serialized == "*"
    else:
        assert serialized == ",".join(parsed)
