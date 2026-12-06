"""Юнит-тесты адаптера A′ `PgCatalogRevision` (S70/BL-067 0.4): контракт без БД.

Проверяем: SQL-параметр схемы мира (не f-string), пин режима видимости
(`information_schema.columns` в скоупе `agent_data_sources`; `pg_catalog` нет —
R5), fail-closed на сбое пробы и на 0 строк (S00-8), конформность порту.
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
    PgCatalogRevision,
)


class _Result:
    def __init__(self, row) -> None:
        self._row = row

    def fetchone(self):
        return self._row


class _Conn:
    """Двойник psycopg-соединения: пишет SQL/параметры, отдаёт строку или ошибку."""

    def __init__(self, row=None, error: Exception | None = None) -> None:
        self._row = row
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
        return _Result(self._row)


def _store(monkeypatch, conn: _Conn, *, world_schema: str | None = None) -> PgCatalogRevision:
    monkeypatch.setattr(pg_catalog_revision.psycopg, "connect", lambda dsn, **kwargs: conn)
    if world_schema is None:
        return PgCatalogRevision("postgresql://planner@db/agent")
    return PgCatalogRevision("postgresql://planner@db/agent", world_schema=world_schema)


def test_returns_digest_and_passes_world_schema(monkeypatch) -> None:
    conn = _Conn(row=("d41d8cd98f00b204e9800998ecf8427e",))
    revision = _store(monkeypatch, conn, world_schema="analytics").revision()
    assert revision == "d41d8cd98f00b204e9800998ecf8427e"
    assert conn.params == ("analytics", "pg")  # SQL-параметры (схема, ds_id), не f-string
    assert "table_schema = %s" in conn.sql


def test_default_world_schema_is_public(monkeypatch) -> None:
    conn = _Conn(row=("abc",))
    _store(monkeypatch, conn).revision()
    assert conn.params == ("public", "pg")


def test_empty_scope_raises_not_md5_empty(monkeypatch) -> None:
    # 0 строк в скоупе — дефект стыка (S00-8), не md5('')
    conn = _Conn(row=(None,))
    with pytest.raises(RightsUnavailableError, match="дефект стыка"):
        _store(monkeypatch, conn).revision()


def test_no_row_raises(monkeypatch) -> None:
    conn = _Conn(row=None)
    with pytest.raises(RightsUnavailableError, match="дефект стыка"):
        _store(monkeypatch, conn).revision()


def test_probe_error_raises(monkeypatch) -> None:
    conn = _Conn(error=psycopg.OperationalError("db down"))
    with pytest.raises(RightsUnavailableError, match="недоступна"):
        _store(monkeypatch, conn).revision()


def test_visibility_pin_information_schema_not_pg_catalog() -> None:
    # R5: pg_catalog не фильтруется привилегиями → GRANT-дрейф не менял бы хэш.
    # S71: скоуп ревизии — тот же ds_id, что у data_catalog (пин R5/D-050(4)).
    sql = _REVISION_SQL.lower()
    assert "information_schema.columns" in sql
    assert "agent_data_sources" in sql
    assert "s.ds_id = %s" in sql
    assert "pg_catalog" not in sql


def test_foreign_ds_id_refused() -> None:
    # R1 ARCH-GATE S71: до волны 2 источник один (R9) — чужой отказ, не пустая проба
    with pytest.raises(ValueError, match="ds_id"):
        PgCatalogRevision("postgresql://planner@db/agent", ds_id="sap")


def test_satisfies_catalog_revision_protocol() -> None:
    assert isinstance(PgCatalogRevision("postgresql://planner@db/agent"), CatalogRevision)
