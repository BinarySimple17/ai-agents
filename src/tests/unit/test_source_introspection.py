"""Скоуп интроспекции и GRANT-дрейф (S78/BL-067 2.2, рулинги R1–R6).

Герметичные unit-тесты: группировка реестра, fail-closed резолв `conn_ref`,
чистая оценка дрейфа и fail-closed пустого скоупа (без БД; живой адаптер —
`test_source_catalog.py`).
"""

import pytest

from tests.unit.fakes import FakePermissionStore
from tests.unit.test_settings import REQUIRED_ENV
from text_to_sql_agent.application.ports.permission_store import (
    EmptySourceScopeError,
    RightsUnavailableError,
    SourceDeclaration,
)
from text_to_sql_agent.composition.source_catalog import (
    UnknownConnectionRefError,
    declared_scopes,
    resolve_introspection_dsn,
)
from text_to_sql_agent.config.settings import Settings
from text_to_sql_agent.infrastructure.persistence.source_introspector import (
    PgSourceIntrospector,
    SourceColumn,
    SourceGrantDrift,
    _group_constraints,
    _identity_generation,
    _require_declared_scope,
    evaluate_grant_drift,
)

_DUMMY_DSN = "postgresql://catalog:catalog@127.0.0.1:5432/agent"


def _settings(**overrides: object) -> Settings:
    """Single-топология герметично (не зависит от текущего `.env` прогона).

    Ключи полей — нижним регистром: init-kwargs pydantic-settings перекрывают
    env; верхний регистр (env-имена) kwargs не задаёт и оставил бы значения
    из `.env` стенда (в split-прогоне — 5433).
    """
    base: dict[str, object] = {name.lower(): value for name, value in REQUIRED_ENV.items()}
    base.update({"db_topology": "single"})
    base.update(overrides)
    return Settings(_env_file=None, **base)  # type: ignore[arg-type]


def _sources(*rows: tuple[str, str, str]) -> tuple[SourceDeclaration, ...]:
    return tuple(
        SourceDeclaration(table_name=table, schema_name=schema, conn_ref=ref)
        for table, schema, ref in rows
    )


# --- R2: скоуп из реестра ---


def test_declared_scopes_groups_by_conn_ref_and_schema() -> None:
    store = FakePermissionStore(
        catalog=frozenset(),
        sources=_sources(
            ("Orders", "Public", "AGENT_RO_DSN"),
            ("customers", "public", "AGENT_RO_DSN"),
            ("events", "analytics", "AGENT_RO_DSN"),
        ),
    )
    scopes = declared_scopes(store, _settings())
    assert [(scope.conn_ref, scope.schema_name) for scope in scopes] == [
        ("AGENT_RO_DSN", "analytics"),
        ("AGENT_RO_DSN", "public"),
    ]
    by_schema = {scope.schema_name: scope for scope in scopes}
    assert by_schema["public"].tables == frozenset({"orders", "customers"})
    assert by_schema["analytics"].tables == frozenset({"events"})


def test_declared_scopes_empty_registry_is_fail_closed() -> None:
    store = FakePermissionStore(catalog=frozenset(), sources=())
    with pytest.raises(EmptySourceScopeError):
        declared_scopes(store, _settings())


def test_declared_scopes_unknown_conn_ref_fails_without_echoing_dsn() -> None:
    sentinel = "S78-SECRET-SENTINEL"
    store = FakePermissionStore(
        catalog=frozenset(),
        sources=_sources(("orders", "public", "POSTGRES_DSN")),
    )
    with pytest.raises(UnknownConnectionRefError) as exc:
        declared_scopes(
            store,
            _settings(postgres_dsn=f"postgresql://postgres:{sentinel}@127.0.0.1:5432/agent"),
        )
    assert "POSTGRES_DSN" in str(exc.value)
    assert sentinel not in str(exc.value)


# --- R3 (S81): резолв conn_ref — роль исполнителя в обеих топологиях ---


def test_resolve_pins_executor_role_in_single() -> None:
    settings = _settings()
    assert (
        resolve_introspection_dsn("AGENT_RO_DSN", settings)
        == settings.agent_ro_dsn.get_secret_value()
    )


def test_resolve_pins_executor_role_in_split() -> None:
    settings = _settings(
        db_topology="split",
        agent_ro_dsn="postgresql://agent_ro:pw@127.0.0.1:5433/agent",
        agent_planner_dsn="postgresql://agent_planner:pw@127.0.0.1:5432/agent",
    )
    assert (
        resolve_introspection_dsn("AGENT_RO_DSN", settings)
        == settings.agent_ro_dsn.get_secret_value()
    )


@pytest.mark.parametrize(
    "ref",
    ["POSTGRES_DSN", "AGENT_PLANNER_DSN", "AGENT_TRACE_DSN", "AGENT_CATALOG_DSN", ""],
)
def test_resolve_rejects_channels_outside_allowlist(ref: str) -> None:
    with pytest.raises(UnknownConnectionRefError):
        resolve_introspection_dsn(ref, _settings())


# --- R4: отчёт дрейфа (чистая оценка) ---


def test_grant_drift_distinguishes_missing_and_extra() -> None:
    drift = evaluate_grant_drift(
        frozenset({"orders", "products"}),
        [("orders", True, True), ("products", True, False)],
        {"orders"},
        ["employees", "orders", ""],
    )
    assert drift.missing_select == ("products",)
    assert drift.extra_visible == ("employees",)
    assert drift.has_drift is True


def test_grant_drift_absent_relation_is_missing_not_extra() -> None:
    drift = evaluate_grant_drift(frozenset({"orders"}), [("orders", False, False)], set(), [])
    assert drift.missing_select == ("orders",)
    assert drift.extra_visible == ()
    # S82/R5: причина различима — отношения нет в источнике.
    assert drift.absent == ("orders",)
    assert drift.no_select == ()


def test_grant_drift_no_select_is_distinguished_from_absent() -> None:
    """S82/R5: отношение есть, но SELECT отозван — другой класс для reconciliation."""
    drift = evaluate_grant_drift(frozenset({"orders"}), [("orders", True, False)], set(), [])
    assert drift.missing_select == ("orders",)
    assert drift.absent == ()
    assert drift.no_select == ("orders",)


def test_grant_drift_without_visible_columns_is_missing() -> None:
    """SELECT есть, но колонок не видно — тоже недостающее (снимок не строится молча)."""
    drift = evaluate_grant_drift(frozenset({"orders"}), [("orders", True, True)], set(), [])
    assert drift.missing_select == ("orders",)


def test_grant_drift_accepts_generator_of_visible_tables() -> None:
    """Iterable-контракт: генератор не «опустеет» между обращениями (две таблицы)."""
    drift = evaluate_grant_drift(
        frozenset({"orders", "products"}),
        [("orders", True, True), ("products", True, True)],
        (name for name in ("orders", "products")),
        [],
    )
    assert drift.missing_select == ()


class TestScopeGuard:
    """R5/NFR-4: страховка скоупа интроспектора (bite-тест самого guard'а)."""

    def test_foreign_row_is_refused(self) -> None:
        with pytest.raises(RightsUnavailableError):
            _require_declared_scope([("foreign",)], frozenset({"orders"}), "комментарии")

    def test_declared_row_passes(self) -> None:
        _require_declared_scope([("orders",)], frozenset({"orders"}), "комментарии")


def test_grant_drift_clean_scope() -> None:
    assert SourceGrantDrift() == evaluate_grant_drift(
        frozenset({"orders"}), [("orders", True, True)], {"orders"}, []
    )
    assert SourceGrantDrift().has_drift is False


# --- R1/R5: DTO и пустой скоуп ---


def test_source_column_is_frozen() -> None:
    column = SourceColumn(
        name="id",
        ordinal_position=1,
        data_type="integer",
        is_nullable=False,
        column_default=None,
        comment=None,
    )
    with pytest.raises((AttributeError, TypeError)):
        column.name = "other"  # type: ignore[misc]


@pytest.mark.parametrize(
    ("schema", "tables"),
    [("public", frozenset()), ("", frozenset({"orders"}))],
)
def test_introspect_empty_scope_fails_before_connecting(
    schema: str, tables: frozenset[str]
) -> None:
    introspector = PgSourceIntrospector(_DUMMY_DSN)
    with pytest.raises(EmptySourceScopeError):
        introspector.introspect(schema, tables)


def test_constraint_identifiers_normalized_like_snapshot_columns() -> None:
    """R3 S79: колонки ограничений — в той же форме, что колонки снимка.

    `information_schema` приводит unquoted-имена к нижнему регистру, quoted —
    сохраняет; без нормализации в Python ключ FK-кандидата разошёлся бы с
    `agent_source_columns` (`CustomerID` vs `customerid`). Порядок ключа — часть
    идентичности и сохраняется.
    """
    rows = [
        (
            "Orders",
            "orders_customer_fk",
            "f",
            ["CustomerID", "LineNo"],
            "Customers",
            ["CustomerID", "LineNo"],
            "a",
            "a",
            None,
        )
    ]
    grouped = _group_constraints(rows)
    assert set(grouped) == {"orders"}
    constraint = grouped["orders"][0]
    assert constraint.columns == ("customerid", "lineno")
    assert constraint.referenced_table == "customers"
    assert constraint.referenced_columns == ("customerid", "lineno")


def test_check_constraint_definition_kept_only_for_check() -> None:
    """S89: предикат CHECK из pg_get_constraintdef — только `contype='c'`."""
    rows = [
        (
            "orders",
            "orders_quantity_check",
            "c",
            ["quantity"],
            None,
            None,
            None,
            None,
            "CHECK ((quantity > 0))",
        ),
        ("orders", "orders_pkey", "p", ["id"], None, None, None, None, "PRIMARY KEY (id)"),
    ]
    constraints = _group_constraints(rows)["orders"]
    by_name = {item.name: item for item in constraints}
    assert by_name["orders_quantity_check"].definition == "CHECK ((quantity > 0))"
    assert by_name["orders_pkey"].definition is None


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("a", "ALWAYS"), ("d", "BY DEFAULT"), ("", None), ("A", "ALWAYS"), (None, None)],
)
def test_identity_generation_mapping(raw: object, expected: str | None) -> None:
    """S89/BL-100: `attidentity` → форма GENERATED; пусто — не identity."""
    assert _identity_generation(raw) == expected
