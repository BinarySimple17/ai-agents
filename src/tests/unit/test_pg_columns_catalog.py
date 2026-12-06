"""Юнит-тесты адаптера `PgColumnsCatalog` (S71/BL-067 0.3): параметры SQL без БД.

Схема мира и источник — SQL-параметры, не литералы: регрессия к литералу должна
ронять тест (прецедент S70 review I-1). Интеграционные инварианты (покрытие
каталога, GRANT-дрейф) — `test_resolve_access.py`.
"""

import psycopg
import pytest

from text_to_sql_agent.application.ports.columns_catalog import RightsUnavailableError
from text_to_sql_agent.infrastructure.persistence import pg_columns_catalog
from text_to_sql_agent.infrastructure.persistence.pg_columns_catalog import PgColumnsCatalog


class _Result:
    def __init__(self, rows) -> None:
        self._rows = rows

    def fetchall(self):
        return self._rows


class _RecordingConn:
    """Двойник psycopg-соединения: пишет (sql, params), отдаёт колонки."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, object]] = []

    def __enter__(self):
        return self

    def __exit__(self, *exc_info) -> bool:
        return False

    def execute(self, sql: str, params=None):
        self.calls.append((sql, params))
        if "information_schema.columns" in sql:
            return _Result([("orders", "id"), ("orders", "name")])
        raise AssertionError(f"неожиданный SQL: {sql}")


def _catalog(monkeypatch, conn: _RecordingConn, world_schema: str = "public") -> PgColumnsCatalog:
    monkeypatch.setattr(pg_columns_catalog.psycopg, "connect", lambda dsn, **kwargs: conn)
    return PgColumnsCatalog("postgresql://planner@db/agent", world_schema=world_schema)


class TestWorldSchemaParameterization:
    """S71/0.3: схема мира — SQL-параметр из Settings (перенесено из S70/0.1)."""

    def test_columns_catalog_passes_world_schema(self, monkeypatch) -> None:
        conn = _RecordingConn()
        catalog = _catalog(monkeypatch, conn, "analytics").columns_catalog(frozenset({"orders"}))
        sql, params = conn.calls[-1]
        assert "table_schema = %s" in sql
        assert params == ("analytics", ["orders"])
        assert catalog == {"orders": frozenset({"id", "name"})}

    def test_default_world_schema_is_public(self, monkeypatch) -> None:
        conn = _RecordingConn()
        _catalog(monkeypatch, conn).columns_catalog(frozenset({"orders"}))
        assert conn.calls[-1][1] == ("public", ["orders"])


class TestDsIdSeam:
    """S71/0.3: чужой источник — ValueError (R9), не пустой каталог (R1)."""

    def test_foreign_ds_id_refused_without_connection(self, monkeypatch) -> None:
        conn = _RecordingConn()
        with pytest.raises(ValueError, match="ds_id"):
            _catalog(monkeypatch, conn).columns_catalog(frozenset({"orders"}), ds_id="sap")
        assert conn.calls == []

    def test_empty_tables_no_connection(self, monkeypatch) -> None:
        conn = _RecordingConn()
        assert _catalog(monkeypatch, conn).columns_catalog(frozenset()) == {}
        assert conn.calls == []


class TestFailureIsFailClosed:
    """Сбой чтения — RightsUnavailableError, не «пустой каталог» (S00-8)."""

    def test_probe_error_raises_rights_unavailable(self, monkeypatch) -> None:
        class _ErrorConn(_RecordingConn):
            def execute(self, sql: str, params=None):
                raise psycopg.OperationalError("db down")

        with pytest.raises(RightsUnavailableError, match="недоступен"):
            _catalog(monkeypatch, _ErrorConn()).columns_catalog(frozenset({"orders"}))
