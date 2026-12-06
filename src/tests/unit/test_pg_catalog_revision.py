"""Юнит-тесты адаптера A′ `PgCatalogRevision` (S70/BL-067 0.4): контракт без БД.

Проверяем: SQL-параметр схемы мира и списка таблиц (не f-string), двухшаговую
пробу (S75/R1: скоуп — control `agent_data_sources`, колонки — канал каталога;
в single оба DSN совпадают), пин режима видимости (`information_schema.columns`,
`pg_catalog` нет — R5), fail-closed на сбое пробы и на пустом срезе (S00-8),
конформность порту.
"""

import psycopg
import pytest

from text_to_sql_agent.application.ports.catalog_revision import (
    CatalogRevision,
    RightsUnavailableError,
)
from text_to_sql_agent.infrastructure.persistence import pg_catalog_revision
from text_to_sql_agent.infrastructure.persistence.pg_catalog_revision import (
    _REVISION_SQL,
    _SCOPE_SQL,
    PgCatalogRevision,
)


class _Result:
    def __init__(self, rows) -> None:
        self._rows = rows

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def fetchall(self):
        return self._rows


class _Conn:
    """Двойник psycopg-соединения: пишет SQL/параметры, отдаёт строки или ошибку."""

    def __init__(self, rows=None, error: Exception | None = None) -> None:
        self._rows = rows if rows is not None else []
        self._error = error
        self.sql = ""
        self.params = None

    def __enter__(self):
        return self

    def __exit__(self, *exc_info) -> bool:
        return False

    def execute(self, sql: str, params=None):
        self.sql = sql
        self.params = params
        if self._error is not None:
            raise self._error
        return _Result(self._rows)


class _Factory:
    """connect() отдаёт соединения по очереди: скоуп, затем каталог."""

    def __init__(self, *conns: _Conn) -> None:
        self._conns = list(conns)
        self.dsns: list[str] = []

    def __call__(self, dsn, **kwargs):
        self.dsns.append(dsn)
        return self._conns.pop(0)


def _store(monkeypatch, factory: _Factory, **kwargs) -> PgCatalogRevision:
    monkeypatch.setattr(pg_catalog_revision.psycopg, "connect", factory)
    return PgCatalogRevision("postgresql://planner@control/agent", **kwargs)


def test_scope_then_catalog_returns_digest(monkeypatch) -> None:
    scope = _Conn(rows=[("orders",), ("customers",)])
    catalog = _Conn(rows=[("d41d8cd98f00b204e9800998ecf8427e",)])
    factory = _Factory(scope, catalog)
    revision = _store(
        monkeypatch,
        factory,
        catalog_dsn="postgresql://planner@business/agent",
        world_schema="analytics",
    ).revision()
    assert revision == "d41d8cd98f00b204e9800998ecf8427e"
    assert scope.params == ("pg",)  # ds_id — SQL-параметр, не f-string
    assert catalog.params == ("analytics", ["customers", "orders"])
    assert "table_schema = %s" in catalog.sql
    assert factory.dsns == [
        "postgresql://planner@control/agent",
        "postgresql://planner@business/agent",
    ]


def test_single_topology_uses_one_dsn_for_both_steps(monkeypatch) -> None:
    scope = _Conn(rows=[("orders",)])
    catalog = _Conn(rows=[("abc",)])
    factory = _Factory(scope, catalog)
    _store(monkeypatch, factory).revision()
    assert factory.dsns == ["postgresql://planner@control/agent"] * 2
    assert catalog.params == ("public", ["orders"])


def test_empty_scope_raises_not_md5_empty(monkeypatch) -> None:
    # 0 таблиц в скоупе — дефект стыка (S00-8), не md5('')
    scope = _Conn(rows=[])
    catalog = _Conn(rows=[("abc",)])
    with pytest.raises(RightsUnavailableError, match="дефект стыка"):
        _store(monkeypatch, _Factory(scope, catalog)).revision()


def test_empty_columns_raises(monkeypatch) -> None:
    scope = _Conn(rows=[("orders",)])
    catalog = _Conn(rows=[(None,)])
    with pytest.raises(RightsUnavailableError, match="дефект стыка"):
        _store(monkeypatch, _Factory(scope, catalog)).revision()


def test_scope_probe_error_raises(monkeypatch) -> None:
    scope = _Conn(error=psycopg.OperationalError("db down"))
    catalog = _Conn(rows=[("abc",)])
    with pytest.raises(RightsUnavailableError, match="недоступна"):
        _store(monkeypatch, _Factory(scope, catalog)).revision()


def test_catalog_probe_error_raises(monkeypatch) -> None:
    scope = _Conn(rows=[("orders",)])
    catalog = _Conn(error=psycopg.OperationalError("db down"))
    with pytest.raises(RightsUnavailableError, match="недоступна"):
        _store(monkeypatch, _Factory(scope, catalog)).revision()


def test_visibility_pin_information_schema_not_pg_catalog() -> None:
    # R5: pg_catalog не фильтруется привилегиями → GRANT-дрейф не менял бы хэш.
    # S71/S75: скоуп ревизии — тот же ds_id, что у data_catalog.
    revision_sql = _REVISION_SQL.lower()
    scope_sql = _SCOPE_SQL.lower()
    assert "information_schema.columns" in revision_sql
    assert "any(%s)" in revision_sql
    assert "pg_catalog" not in revision_sql
    assert "agent_data_sources" in scope_sql
    assert "s.ds_id = %s" in scope_sql


def test_foreign_ds_id_refused() -> None:
    # R1 ARCH-GATE S71: до волны 2 источник один (R9) — чужой отказ, не пустая проба
    with pytest.raises(ValueError, match="ds_id"):
        PgCatalogRevision("postgresql://planner@db/agent", ds_id="sap")


def test_satisfies_catalog_revision_protocol() -> None:
    assert isinstance(PgCatalogRevision("postgresql://planner@db/agent"), CatalogRevision)
