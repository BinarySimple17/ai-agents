"""Reconciliation «объявлено/физика/гранты» (S82/BL-067 2.7) — чистые функции.

Пины рулингов ARCH-GATE S82 (ADR-013 §4a.8):
- R5: блокируют только «объявлено, но нет в снимке/источнике» и «объявлено,
  но нет SELECT»; `extra_visible` — предупреждение; дрейф колонок/типов/
  ограничений — информационный класс (новая ревизия, не отказ);
- R7/R8: `reconciliation` версионирован (`version`, `verdict`, `compared_with`,
  `classes`, `counts`); имена — только в отчёте, не в payload событий.
"""

from text_to_sql_agent.infrastructure.persistence.source_introspector import (
    SourceColumn,
    SourceConstraint,
    SourceGrantDrift,
    SourceIntrospection,
    SourceTable,
)
from text_to_sql_agent.infrastructure.persistence.source_reconciliation import (
    BLOCKING_CLASSES,
    CLASS_COLUMN_DRIFT,
    CLASS_CONSTRAINT_DRIFT,
    CLASS_DECLARED_MISSING,
    CLASS_DECLARED_WITHOUT_SELECT,
    CLASS_ORDER,
    CLASS_TABLE_DRIFT,
    CLASS_VISIBLE_OUTSIDE_ALLOWLIST,
    RECONCILIATION_VERSION,
    VERDICT_COMPLETE,
    VERDICT_INCOMPLETE,
    build_reconciliation,
)
from text_to_sql_agent.infrastructure.persistence.source_snapshot_reader import SourceSnapshot


def _column(name: str = "id", data_type: str = "integer") -> SourceColumn:
    return SourceColumn(
        name=name,
        ordinal_position=1 if name == "id" else 2,
        data_type=data_type,
        is_nullable=False,
        column_default=None,
        comment=None,
    )


def _table(name: str, *, columns: tuple[SourceColumn, ...] | None = None) -> SourceTable:
    return SourceTable(
        name=name,
        comment=None,
        columns=columns or (_column(),),
        constraints=(),
    )


def _introspection(
    tables: tuple[SourceTable, ...],
    grants: SourceGrantDrift | None = None,
) -> SourceIntrospection:
    return SourceIntrospection(
        schema_name="public",
        tables=tables,
        grants=grants or SourceGrantDrift(),
    )


def test_complete_without_previous_has_no_drift() -> None:
    report = build_reconciliation(
        declared=frozenset({"orders", "products"}),
        current=_introspection((_table("orders"), _table("products"))),
        previous=None,
    )
    assert report.verdict == VERDICT_COMPLETE
    assert not report.is_blocking()
    assert report.counts == {name: 0 for name in CLASS_ORDER}
    body = report.as_json()
    assert body["version"] == RECONCILIATION_VERSION
    assert body["verdict"] == VERDICT_COMPLETE
    assert body["compared_with"] is None
    assert tuple(body["classes"]) == CLASS_ORDER


def test_declared_missing_and_without_select_block_but_extra_warns() -> None:
    grants = SourceGrantDrift(
        missing_select=("ghost", "secret"),
        absent=("ghost",),
        no_select=("secret",),
        extra_visible=("not_in_registry",),
    )
    report = build_reconciliation(
        declared=frozenset({"orders", "ghost", "secret"}),
        current=_introspection((_table("orders"),), grants),
        previous=None,
    )
    assert report.is_blocking()
    assert report.verdict == VERDICT_INCOMPLETE
    assert report.classes[CLASS_DECLARED_MISSING] == ["ghost", "secret"]
    assert report.classes[CLASS_DECLARED_WITHOUT_SELECT] == ["secret"]
    assert report.classes[CLASS_VISIBLE_OUTSIDE_ALLOWLIST] == ["not_in_registry"]
    # Блокируют только два класса; extra_visible — предупреждение.
    assert report.counts[CLASS_DECLARED_MISSING] == 2
    assert set(BLOCKING_CLASSES) == {CLASS_DECLARED_MISSING, CLASS_DECLARED_WITHOUT_SELECT}


def test_extra_visible_alone_is_not_blocking() -> None:
    report = build_reconciliation(
        declared=frozenset({"orders"}),
        current=_introspection((_table("orders"),), SourceGrantDrift(extra_visible=("x",))),
        previous=None,
    )
    assert report.verdict == VERDICT_COMPLETE
    assert report.classes[CLASS_VISIBLE_OUTSIDE_ALLOWLIST] == ["x"]


def test_drift_against_previous_is_informational() -> None:
    previous = SourceSnapshot(
        ds_id="pg",
        schema_name="public",
        snapshot_id=7,
        revision="v1:old",
        tables=(
            _table("orders", columns=(_column("id"), _column("total", "integer"))),
            _table("legacy"),
        ),
        descriptions=(),
    )
    current = _introspection(
        (
            _table("orders", columns=(_column("id"), _column("total", "numeric"))),
            _table("products"),
        )
    )
    report = build_reconciliation(
        declared=frozenset({"orders", "products"}),
        current=current,
        previous=previous,
    )
    assert report.verdict == VERDICT_COMPLETE  # снятие legacy + добавление products — не блокер
    assert report.classes[CLASS_TABLE_DRIFT] == [
        {"table": "products", "change": "added"},
        {"table": "legacy", "change": "removed"},
    ]
    assert report.classes[CLASS_COLUMN_DRIFT] == [
        {
            "table": "orders",
            "added": [],
            "removed": [],
            "changed": [
                {
                    "column": "total",
                    "field": "data_type",
                    "before": "integer",
                    "after": "numeric",
                }
            ],
        }
    ]
    assert report.compared_with == {"snapshot_id": 7, "revision": "v1:old"}


def test_fidelity_drift_detects_typmod_identity_and_check_predicate() -> None:
    """S89/BL-100: дрейф точности DDL виден — typmod/identity/CHECK-предикат.

    Без этих полей в сравнении смена `numeric(10,2)` → `numeric(12,2)`, identity
    и семантики CHECK прошла бы молча (DDL-доки «свежие», но врут).
    """
    old_column = SourceColumn(
        name="total",
        ordinal_position=2,
        data_type="numeric",
        is_nullable=False,
        column_default=None,
        comment=None,
        type_modifier="numeric(10,2)",
    )
    new_column = SourceColumn(
        name="total",
        ordinal_position=2,
        data_type="numeric",
        is_nullable=False,
        column_default=None,
        comment=None,
        type_modifier="numeric(12,2)",
        is_identity=True,
        identity_generation="ALWAYS",
    )
    old_check = SourceConstraint(
        name="orders_status_check",
        kind="c",
        columns=("status",),
        definition="CHECK ((status = ANY (ARRAY['paid'::text])))",
    )
    new_check = SourceConstraint(
        name="orders_status_check",
        kind="c",
        columns=("status",),
        definition="CHECK ((status = ANY (ARRAY['paid'::text, 'shipped'::text])))",
    )
    previous = SourceSnapshot(
        ds_id="pg",
        schema_name="public",
        snapshot_id=8,
        revision="v2:old",
        tables=(
            SourceTable(
                name="orders", comment=None, columns=(old_column,), constraints=(old_check,)
            ),
        ),
        descriptions=(),
    )
    current = _introspection(
        (
            SourceTable(
                name="orders",
                comment=None,
                columns=(new_column,),
                constraints=(new_check,),
            ),
        )
    )
    report = build_reconciliation(
        declared=frozenset({"orders"}),
        current=current,
        previous=previous,
    )
    changed_fields = {item["field"] for item in report.classes[CLASS_COLUMN_DRIFT][0]["changed"]}
    assert {"type_modifier", "is_identity", "identity_generation"} <= changed_fields
    (constraint_drift,) = report.classes[CLASS_CONSTRAINT_DRIFT]
    assert constraint_drift["removed"][0]["definition"].startswith("CHECK")
    assert "shipped" in constraint_drift["added"][0]["definition"]
    assert report.verdict == VERDICT_COMPLETE


def test_constraint_drift_ignores_rename() -> None:
    old_fk = SourceConstraint(
        name="fk_old_name",
        kind="f",
        columns=("customer_id",),
        referenced_table="customers",
        referenced_columns=("customer_id",),
        on_delete="a",
        on_update="a",
    )
    renamed_fk = SourceConstraint(
        name="fk_new_name",
        kind="f",
        columns=("customer_id",),
        referenced_table="customers",
        referenced_columns=("customer_id",),
        on_delete="a",
        on_update="a",
    )
    previous = SourceSnapshot(
        ds_id="pg",
        schema_name="public",
        snapshot_id=1,
        revision="v1:1",
        tables=(SourceTable("orders", None, (_column(),), (old_fk,)),),
        descriptions=(),
    )
    current = _introspection((SourceTable("orders", None, (_column(),), (renamed_fk,)),))
    report = build_reconciliation(
        declared=frozenset({"orders"}), current=current, previous=previous
    )
    assert report.classes[CLASS_CONSTRAINT_DRIFT] == []


def test_constraint_drift_reports_semantic_change() -> None:
    previous = SourceSnapshot(
        ds_id="pg",
        schema_name="public",
        snapshot_id=1,
        revision="v1:1",
        tables=(
            SourceTable(
                "orders",
                None,
                (_column(),),
                (
                    SourceConstraint(
                        "fk_x", "f", ("customer_id",), "customers", ("customer_id",), "a", "a"
                    ),
                ),
            ),
        ),
        descriptions=(),
    )
    current = _introspection(
        (
            SourceTable(
                "orders",
                None,
                (_column(),),
                (
                    SourceConstraint(
                        "fk_x", "f", ("customer_id",), "customers", ("customer_id",), "c", "a"
                    ),
                ),
            ),
        )
    )
    report = build_reconciliation(
        declared=frozenset({"orders"}), current=current, previous=previous
    )
    assert report.classes[CLASS_CONSTRAINT_DRIFT]
    changed = report.classes[CLASS_CONSTRAINT_DRIFT][0]
    assert changed["table"] == "orders"
    assert changed["added"][0]["on_delete"] == "c"
    assert changed["removed"][0]["on_delete"] == "a"


def test_report_json_is_serializable_and_has_no_business_values() -> None:
    import json

    report = build_reconciliation(
        declared=frozenset({"orders"}),
        current=_introspection((_table("orders"),)),
        previous=None,
    )
    text = json.dumps(report.as_json(), ensure_ascii=False, sort_keys=True)
    assert "version" in text and "verdict" in text
    assert "classes" in text and "counts" in text
