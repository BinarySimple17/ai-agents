"""Юнит-тесты нормализации прав на границе адаптера (S05, ruling R5; ревью I3).

`_normalize_columns`/`_merge_columns` — единственная fail-closed реализация
CSV-парсинга и слияния ролей в рантайм-контуре: пустой/повреждённый CSV —
отказ (`RightsUnavailableError`), не тихое сужение прав; `'*'` сильнее любого
списка; дедупликация с сохранением порядка. Без БД — чистые функции адаптера.
"""

import pytest

from text_to_sql_agent.application.ports.permission_store import RightsUnavailableError
from text_to_sql_agent.infrastructure.persistence import pg_permission_store
from text_to_sql_agent.infrastructure.persistence.pg_permission_store import (
    PgPermissionStore,
    _merge_columns,
    _normalize_columns,
)


class TestNormalizeColumns:
    def test_star_stays_literal(self) -> None:
        # Разворот '*' в конкретные колонки требует DDL-интроспекции — S11/S09,
        # не S05 (ruling R5)
        assert _normalize_columns("*", "orders") == ("*",)

    def test_csv_to_tuple_preserves_order(self) -> None:
        assert _normalize_columns("employee_id,name,department", "employees") == (
            "employee_id",
            "name",
            "department",
        )

    def test_surrounding_whitespace_stripped(self) -> None:
        assert _normalize_columns(" a , b ,c ", "t") == ("a", "b", "c")

    def test_duplicates_deduplicated_in_order(self) -> None:
        assert _normalize_columns("id,name,id,dept", "t") == ("id", "name", "dept")

    def test_star_among_columns_absorbs_list(self) -> None:
        assert _normalize_columns("id,*,name", "t") == ("*",)

    @pytest.mark.parametrize("raw", ["", "   "])
    def test_empty_value_refused(self, raw: str) -> None:
        # Пустой CSV — админ-ошибка данных: отказ, а не «колонок нет = deny» —
        # отказ честнее: заставляет починить данные, не легализует молчаливый deny
        with pytest.raises(RightsUnavailableError, match="пуст"):
            _normalize_columns(raw, "orders")

    @pytest.mark.parametrize("raw", ["a,,b", ",a", "a, ,b"])
    def test_empty_entry_refused(self, raw: str) -> None:
        # Пустой элемент — повреждённая строка: отказ, не тихое сужение прав
        with pytest.raises(RightsUnavailableError, match="повреждён"):
            _normalize_columns(raw, "orders")


class TestMergeColumns:
    def test_new_table_stored(self) -> None:
        acc: dict[str, tuple[str, ...]] = {}
        _merge_columns(acc, "orders", ("id",))
        assert acc == {"orders": ("id",)}

    def test_lists_union_deduplicated(self) -> None:
        acc: dict[str, tuple[str, ...]] = {"orders": ("id", "name")}
        _merge_columns(acc, "orders", ("name", "total"))
        assert acc["orders"] == ("id", "name", "total")

    def test_star_beats_list(self) -> None:
        acc: dict[str, tuple[str, ...]] = {"orders": ("id",)}
        _merge_columns(acc, "orders", ("*",))
        assert acc["orders"] == ("*",)

    def test_list_after_star_stays_star(self) -> None:
        acc: dict[str, tuple[str, ...]] = {"orders": ("*",)}
        _merge_columns(acc, "orders", ("id",))
        assert acc["orders"] == ("*",)  # '*'-расширение не сужается вторым списком

    def test_merge_across_roles_star_and_lists(self) -> None:
        # Сценарий Boris (S09): две роли на одну таблицу — список + '*'
        acc: dict[str, tuple[str, ...]] = {}
        _merge_columns(acc, "orders", ("id",))
        _merge_columns(acc, "orders", ("*",))
        _merge_columns(acc, "orders", ("total",))
        assert acc["orders"] == ("*",)


class _Result:
    def __init__(self, rows) -> None:
        self._rows = rows

    def fetchall(self):
        return self._rows


class _RecordingConn:
    """Двойник psycopg-соединения: пишет (sql, params), отдаёт строки по запросу."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, object]] = []

    def __enter__(self):
        return self

    def __exit__(self, *exc_info) -> bool:
        return False

    def execute(self, sql: str, params=None):
        self.calls.append((sql, params))
        # BL-097(2): адаптер ставит bound канала перед чтением — не запрос данных.
        if sql.startswith("SET LOCAL statement_timeout"):
            return _Result([])
        if "settings_version" in sql:
            return _Result([("permissions", 1), ("user_roles", 1)])
        if "agent_user_roles" in sql:
            return _Result([("analyst",)])
        if "agent_permissions" in sql:
            return _Result([("orders", "id,name")])
        if "schema_name, conn_ref" in sql:
            return _Result(
                [
                    ("Orders", "Public", "AGENT_RO_DSN"),
                    ("order_items", "public", "AGENT_RO_DSN"),
                ]
            )
        if "agent_data_sources" in sql:
            return _Result([("Orders",), ("order_items",)])
        raise AssertionError(f"неожиданный SQL: {sql}")


def _store(monkeypatch, conn: _RecordingConn, world_schema: str):
    monkeypatch.setattr(pg_permission_store.psycopg, "connect", lambda dsn, **kwargs: conn)
    return PgPermissionStore("postgresql://planner@db/agent", world_schema=world_schema)


class TestWorldSchemaParameterization:
    """S70/0.1 (review I-1): имя схемы — SQL-параметр, не литерал 'public'.

    Регрессия обратно к литералу должна падать: единственный существующий
    integration-тест строит стор с дефолтом public и такой разницы не видит.
    """

    def test_fetch_rights_passes_world_schema(self, monkeypatch) -> None:
        conn = _RecordingConn()
        rights = _store(monkeypatch, conn, "analytics").fetch_rights("u_analyst")
        permissions_params = [params for sql, params in conn.calls if "agent_permissions" in sql]
        assert permissions_params and permissions_params[0][0] == "analytics"
        assert rights.tables == {"orders": ("id", "name")}


class TestCatalogDsIdParameterization:
    """S71/0.2: источник мира — SQL-параметр `ds_id`, не литерал в запросе.

    Удаление `WHERE ds_id = %s` обязано ронять этот тест: иначе чужой источник
    бесшумно попадал бы в мир агента (canon-check S71, integration-регресс — в
    test_resolve_access).
    """

    def test_data_catalog_passes_ds_id(self, monkeypatch) -> None:
        conn = _RecordingConn()
        world = _store(monkeypatch, conn, "public").data_catalog()
        sql, params = conn.calls[-1]
        assert "WHERE ds_id = %s" in sql
        assert params == ("pg",)  # DEFAULT_DS_ID
        assert world == frozenset({"orders", "order_items"})  # нормализация нижнего регистра

    def test_foreign_ds_id_refused_without_connection(self, monkeypatch) -> None:
        # R1 ARCH-GATE S71: чужой источник — ValueError (R9), не пустой мир
        conn = _RecordingConn()
        with pytest.raises(ValueError, match="ds_id"):
            _store(monkeypatch, conn, "public").data_catalog("sap")
        assert conn.calls == []


class TestDataSourcesScope:
    """S78/R2: скоуп снимка — полная строка реестра (схема-декларация + канал)."""

    def test_data_sources_reads_schema_and_conn_ref(self, monkeypatch) -> None:
        conn = _RecordingConn()
        sources = _store(monkeypatch, conn, "public").data_sources()
        sql, params = conn.calls[-1]
        assert "schema_name, conn_ref" in sql and "WHERE ds_id = %s" in sql
        assert params == ("pg",)  # DEFAULT_DS_ID
        assert [(item.table_name, item.schema_name, item.conn_ref) for item in sources] == [
            ("orders", "public", "AGENT_RO_DSN"),
            ("order_items", "public", "AGENT_RO_DSN"),
        ]

    def test_foreign_ds_id_refused_without_connection(self, monkeypatch) -> None:
        conn = _RecordingConn()
        with pytest.raises(ValueError, match="ds_id"):
            _store(monkeypatch, conn, "public").data_sources("sap")
        assert conn.calls == []
