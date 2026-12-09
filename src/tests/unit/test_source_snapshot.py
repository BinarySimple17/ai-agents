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

from tests.unit.fakes import RecordingTracer
from text_to_sql_agent.application.ports.columns_catalog import RightsUnavailableError
from text_to_sql_agent.application.ports.tracer import (
    EVENT_SOURCE_CATALOG_CACHE_HIT,
    EVENT_SOURCE_CATALOG_CACHE_MISS,
    PAYLOAD_CATALOG_REVISION,
    PAYLOAD_REASON,
    PAYLOAD_TABLES_COUNT,
)
from text_to_sql_agent.infrastructure.persistence.snapshot_columns_catalog import (
    SnapshotCatalogCache,
)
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
    ACTION_INCOMPLETE,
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
    type_modifier: str | None = None,
    is_identity: bool = False,
    identity_generation: str | None = None,
) -> SourceColumn:
    return SourceColumn(
        name=name,
        ordinal_position=ordinal,
        data_type=data_type,
        is_nullable=is_nullable,
        column_default=column_default,
        comment=comment,
        type_modifier=type_modifier,
        is_identity=is_identity,
        identity_generation=identity_generation,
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
    # S89/BL-100: состав hash-контракта расширен (typmod/identity/CHECK) —
    # новая ревизия того же мира, а не тихое сравнение разных форм.
    assert revision.startswith("v2:")
    assert len(revision) == len("v2:") + 64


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
        # S89/BL-100: точность DDL — часть hash-контракта v2.
        _introspection((_table(columns=(_column(type_modifier="numeric(12, 2)"),)),)),
        _introspection(
            (_table(columns=(_column(is_identity=True, identity_generation="ALWAYS"),)),)
        ),
        _introspection(
            (
                _table(
                    constraints=(
                        SourceConstraint(
                            name="orders_quantity_check",
                            kind="c",
                            columns=("quantity",),
                            definition="CHECK ((quantity > 0))",
                        ),
                    )
                ),
            )
        ),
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
    assert set(get_args(action_type)) == {
        ACTION_CREATED,
        ACTION_REACTIVATED,
        ACTION_NOOP,
        ACTION_INCOMPLETE,
    }


# --- S81/BL-067 2.6: A-lite кэш по ревизии снимка (R5/R6) ---


class _FakeSnapshotReader:
    """Двойник шва чтения: управляемая ревизия и содержимое без БД."""

    def __init__(self, revision: str = "rev-1", columns: dict | None = None) -> None:
        self.revision = revision
        self.columns = {table: frozenset(cols) for table, cols in (columns or {}).items()}
        self.fill_revision: str | None = None
        self.revision_calls = 0
        self.fill_calls: list[frozenset[str]] = []
        self.fail_revision = False

    def current_revision(self) -> str:
        self.revision_calls += 1
        if self.fail_revision:
            raise RightsUnavailableError("ревизия снимка недоступна")
        return self.revision

    def revision_and_columns(self, tables: frozenset[str]) -> tuple[str, dict[str, frozenset[str]]]:
        self.fill_calls.append(frozenset(tables))
        if self.fail_revision:
            raise RightsUnavailableError("снимок каталога недоступен")
        revision = self.fill_revision or self.revision
        # Указатель переключился внутри транзакции заполнения (S79 R2).
        self.revision = revision
        return revision, {t: self.columns[t] for t in tables if t in self.columns}


def test_cache_fills_once_then_hits() -> None:
    reader = _FakeSnapshotReader("rev-1", {"orders": {"id", "customer_id"}})
    tracer = RecordingTracer()
    cache = SnapshotCatalogCache(reader, tracer=tracer)

    first = cache.columns_catalog(frozenset({"orders"}))
    second = cache.columns_catalog(frozenset({"orders"}))

    assert first == {"orders": frozenset({"id", "customer_id"})}
    assert second == first
    assert reader.fill_calls == [frozenset({"orders"})]
    assert tracer.names() == [EVENT_SOURCE_CATALOG_CACHE_MISS, EVENT_SOURCE_CATALOG_CACHE_HIT]
    assert tracer.events[0].payload[PAYLOAD_REASON] == "new"
    assert tracer.events[0].payload[PAYLOAD_CATALOG_REVISION] == "rev-1"
    assert tracer.events[0].payload[PAYLOAD_TABLES_COUNT] == 1
    assert tracer.events[1].payload[PAYLOAD_CATALOG_REVISION] == "rev-1"


def test_revision_change_invalidates_cache() -> None:
    reader = _FakeSnapshotReader("rev-1", {"orders": {"id"}})
    tracer = RecordingTracer()
    cache = SnapshotCatalogCache(reader, tracer=tracer)
    cache.columns_catalog(frozenset({"orders"}))

    reader.revision = "rev-2"
    reader.columns = {"orders": frozenset({"id", "total"})}
    result = cache.columns_catalog(frozenset({"orders"}))

    assert result == {"orders": frozenset({"id", "total"})}
    assert len(reader.fill_calls) == 2
    assert tracer.names()[-1] == EVENT_SOURCE_CATALOG_CACHE_MISS
    assert tracer.events[-1].payload[PAYLOAD_REASON] == "revision_change"
    assert tracer.events[-1].payload[PAYLOAD_CATALOG_REVISION] == "rev-2"


def test_absent_table_not_cached_as_absent() -> None:
    """Отсутствие не кэшируется: «нет при R1» не значит «нет при R2» (R5)."""
    reader = _FakeSnapshotReader("rev-1", {"orders": {"id"}})
    tracer = RecordingTracer()
    cache = SnapshotCatalogCache(reader, tracer=tracer)

    first = cache.columns_catalog(frozenset({"orders", "ghost"}))
    assert first == {"orders": frozenset({"id"})}
    # Повторный запрос отсутствующей таблицы снова идёт в снимок (negative cache нет).
    assert cache.columns_catalog(frozenset({"ghost"})) == {}
    assert reader.fill_calls == [frozenset({"orders", "ghost"}), frozenset({"ghost"})]
    assert tracer.events[-1].payload[PAYLOAD_REASON] == "partial"

    reader.revision = "rev-2"
    reader.columns = {"orders": frozenset({"id"}), "ghost": frozenset({"id"})}
    assert cache.columns_catalog(frozenset({"ghost"})) == {"ghost": frozenset({"id"})}


def test_fill_revision_wins_over_probe() -> None:
    """Гонка переключателя: кэш пишется под ревизией транзакции заполнения."""
    reader = _FakeSnapshotReader("rev-1", {"orders": {"id"}})
    reader.fill_revision = "rev-2"
    tracer = RecordingTracer()
    cache = SnapshotCatalogCache(reader, tracer=tracer)

    result = cache.columns_catalog(frozenset({"orders"}))

    assert result == {"orders": frozenset({"id"})}
    assert tracer.events[-1].payload[PAYLOAD_CATALOG_REVISION] == "rev-2"
    assert tracer.events[-1].payload[PAYLOAD_REASON] == "revision_change"


def test_revision_flip_during_fill_returns_full_requested_set() -> None:
    """Ревью S81 I1 (регресс): флип указателя не теряет уже кэшированные таблицы.

    `orders` закэширована под rev-1; заполнение `products` идёт уже под rev-2.
    Наивный код писал бы под rev-2 только `missing` и ронял `orders` из выдачи —
    потребитель (validate_sql) увидел бы живую таблицу как отсутствующую.
    """
    reader = _FakeSnapshotReader("rev-1", {"orders": {"id"}})
    cache = SnapshotCatalogCache(reader)
    assert cache.columns_catalog(frozenset({"orders"})) == {"orders": frozenset({"id"})}

    # Заполнение пойдёт под rev-2: содержимое сменилось, указатель переключился.
    reader.fill_revision = "rev-2"
    reader.columns = {
        "orders": frozenset({"id", "total"}),
        "products": frozenset({"id", "sku"}),
    }
    result = cache.columns_catalog(frozenset({"orders", "products"}))

    assert result == {
        "orders": frozenset({"id", "total"}),
        "products": frozenset({"id", "sku"}),
    }


def test_cache_read_failure_is_fail_closed_without_stale() -> None:
    reader = _FakeSnapshotReader("rev-1", {"orders": {"id"}})
    cache = SnapshotCatalogCache(reader)
    assert cache.columns_catalog(frozenset({"orders"})) == {"orders": frozenset({"id"})}

    reader.fail_revision = True
    with pytest.raises(RightsUnavailableError):
        cache.columns_catalog(frozenset({"orders"}))


def test_cache_empty_tables_do_not_touch_reader() -> None:
    reader = _FakeSnapshotReader()
    cache = SnapshotCatalogCache(reader)
    assert cache.columns_catalog(frozenset()) == {}
    assert reader.revision_calls == 0
    assert reader.fill_calls == []


def test_cache_rejects_foreign_ds_id() -> None:
    cache = SnapshotCatalogCache(_FakeSnapshotReader())
    with pytest.raises(ValueError, match="ds_id"):
        cache.columns_catalog(frozenset({"orders"}), ds_id="sap")
