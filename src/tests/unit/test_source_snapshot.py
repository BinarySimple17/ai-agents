"""Fingerprint снимка и FK-кандидаты (S79/BL-067 2.3–2.4) — чистые функции без БД.

Пины рулингов ARCH-GATE S79 (ADR-013 §4a.5):
- R1: ревизия не зависит от порядка коллекций, но меняется при изменении
  сохранённого содержимого (комментарий, ordinal, default) и GRANT-дрейфа;
- R3: дедуп FK-кандидатов по содержимому (имя ограничения не входит), массивы
  ключа — в исходном порядке, FK без referenced-стороны — отказ.
"""

from dataclasses import fields, replace
from typing import get_args

import pytest

from text_to_sql_agent.infrastructure.persistence.source_introspector import (
    SourceColumn,
    SourceConstraint,
    SourceGrantDrift,
    SourceIntrospection,
    SourceTable,
    snapshot_revision,
)
from text_to_sql_agent.infrastructure.persistence.source_snapshot_writer import (
    ACTION_CREATED,
    ACTION_NOOP,
    ACTION_REACTIVATED,
    SnapshotWriteResult,
    SourceSnapshotIncompleteError,
    fk_candidates_from,
)


def _column(
    name: str = "id",
    ordinal: int = 1,
    data_type: str = "integer",
    is_nullable: bool = False,
    column_default: str | None = None,
    comment: str | None = None,
) -> SourceColumn:
    return SourceColumn(
        name=name,
        ordinal_position=ordinal,
        data_type=data_type,
        is_nullable=is_nullable,
        column_default=column_default,
        comment=comment,
    )


def _table(
    name: str = "orders",
    *,
    comment: str | None = None,
    columns: tuple[SourceColumn, ...] | None = None,
    constraints: tuple[SourceConstraint, ...] = (),
) -> SourceTable:
    return SourceTable(
        name=name,
        comment=comment,
        columns=columns if columns is not None else (_column(),),
        constraints=constraints,
    )


def _introspection(
    tables: tuple[SourceTable, ...] | None = None,
    grants: SourceGrantDrift | None = None,
) -> SourceIntrospection:
    return SourceIntrospection(
        schema_name="public",
        tables=tables if tables is not None else (_table(),),
        grants=grants or SourceGrantDrift(),
    )


def _fk(
    name: str = "fk_orders_customers",
    columns: tuple[str, ...] = ("customer_id",),
    referenced_table: str = "customers",
    referenced_columns: tuple[str, ...] = ("customer_id",),
) -> SourceConstraint:
    return SourceConstraint(
        name=name,
        kind="f",
        columns=columns,
        referenced_table=referenced_table,
        referenced_columns=referenced_columns,
        on_delete="a",
        on_update="a",
    )


def test_revision_is_versioned_sha256() -> None:
    revision = snapshot_revision(_introspection())
    assert revision.startswith("v1:")
    assert len(revision) == len("v1:") + 64


def test_revision_independent_of_collection_order() -> None:
    forward = _introspection(
        (
            _table(
                "orders",
                columns=(_column("id", 1), _column("total", 2)),
                constraints=(_fk(),),
            ),
            _table("customers", columns=(_column("id"),)),
        )
    )
    backward = _introspection(
        (
            _table("customers", columns=(_column("id"),)),
            _table(
                "orders",
                # Порядок коллекций в DTO не значим: колонки сортируются, имена
                # таблиц/ограничений — тоже; ordinal остаётся частью содержимого.
                columns=(_column("total", 2), _column("id", 1)),
                constraints=(_fk(),),
            ),
        )
    )
    assert snapshot_revision(forward) == snapshot_revision(backward)


@pytest.mark.parametrize(
    "changed",
    [
        _introspection((_table(comment="новый комментарий"),)),
        _introspection((_table(columns=(_column(ordinal=2),)),)),
        _introspection((_table(columns=(_column(data_type="bigint"),)),)),
        _introspection((_table(columns=(_column(column_default="0"),)),)),
        # Ловушка 3 сессии: смена только ограничений (PK/FK) обязана сменить ревизию.
        _introspection((_table(constraints=(_fk(),)),)),
        _introspection(grants=SourceGrantDrift(missing_select=("products",))),
        _introspection(grants=SourceGrantDrift(extra_visible=("audit_log",))),
    ],
)
def test_revision_changes_with_snapshot_content(changed: SourceIntrospection) -> None:
    # R1: изменилось сохранённое содержимое (включая дрейф) — новая ревизия.
    assert snapshot_revision(changed) != snapshot_revision(_introspection())


def test_revision_distinguishes_none_and_empty_string() -> None:
    absent = _introspection((_table(columns=(_column(column_default=None),)),))
    empty = _introspection((_table(columns=(_column(column_default=""),)),))
    assert snapshot_revision(absent) != snapshot_revision(empty)


def test_fk_candidates_dedup_by_content_not_name() -> None:
    table = _table(
        constraints=(
            _fk(name="fk_orders_customers"),
            _fk(name="fk_orders_customers_legacy"),
        )
    )
    candidates = fk_candidates_from(_introspection((table,)))
    assert len(candidates) == 1
    assert candidates[0].left_table == "orders"
    assert candidates[0].left_columns == ("customer_id",)
    assert candidates[0].right_table == "customers"
    assert candidates[0].right_columns == ("customer_id",)


def test_fk_candidates_preserve_key_order_and_direction() -> None:
    table = _table(
        "order_items",
        constraints=(
            _fk(
                columns=("order_id", "line_no"),
                referenced_table="orders",
                referenced_columns=("order_id", "line_no"),
            ),
        ),
    )
    candidates = fk_candidates_from(_introspection((table,)))
    assert candidates[0].left_columns == ("order_id", "line_no")
    assert candidates[0].right_columns == ("order_id", "line_no")


def test_non_fk_constraints_are_not_candidates() -> None:
    primary = SourceConstraint(name="orders_pkey", kind="p", columns=("id",))
    assert fk_candidates_from(_introspection((_table(constraints=(primary,)),))) == ()


def test_fk_without_referenced_side_is_refused() -> None:
    broken = SourceConstraint(
        name="fk_broken",
        kind="f",
        columns=("customer_id",),
        referenced_table=None,
        referenced_columns=None,
        on_delete=None,
        on_update=None,
    )
    with pytest.raises(SourceSnapshotIncompleteError):
        fk_candidates_from(_introspection((_table(constraints=(broken,)),)))


def test_replace_keeps_revision_contract() -> None:
    # Страховка для интеграционных тестов: подмена grants — единственное отличие.
    base = _introspection()
    broken = replace(base, grants=SourceGrantDrift(missing_select=("ghost",)))
    assert snapshot_revision(base) != snapshot_revision(broken)


def test_action_constants_match_result_literal() -> None:
    """Пин M5 (ревью S79): константы и `Literal[...]` поля `action` не разъедутся.

    `SnapshotWriteResult.action` — статическое зеркало констант; правка одной
    стороны без второй иначе прошла бы зелёной (сверка через `get_args`).
    """
    action_type = next(
        field.type for field in fields(SnapshotWriteResult) if field.name == "action"
    )
    assert set(get_args(action_type)) == {ACTION_CREATED, ACTION_REACTIVATED, ACTION_NOOP}
