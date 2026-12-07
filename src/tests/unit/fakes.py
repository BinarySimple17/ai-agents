"""Общие двойники юнит-тестов S13 — моки вместо БД (S00 правило 7, один файл = один компонент)."""

from collections.abc import Mapping

from text_to_sql_agent.application.ports.permission_store import (
    DEFAULT_DS_ID,
    RightsUnavailableError,
    SourceDeclaration,
    UserRights,
    require_default_ds_id,
)
from text_to_sql_agent.application.ports.sql_executor import (
    QueryResult,
    SQLExecutionError,
)
from text_to_sql_agent.domain.entities import RunContext, Trace

UNIT_CTX = RunContext(trace_id="unit-s13", user_id="tester")


class FakeExecutor:
    """Двойник `SQLExecutor`: пишет запросы/контексты, отдаёт результат или ошибку."""

    def __init__(
        self,
        result: QueryResult | None = None,
        error: SQLExecutionError | None = None,
    ) -> None:
        self.result = result or QueryResult(columns=["id"], rows=[{"id": 1}], row_count=1)
        self.error = error
        self.requests = []
        self.ctxs = []

    def execute(self, request, *, ctx):  # сигнатура порта; типизация — в протоколе
        self.requests.append(request)
        self.ctxs.append(ctx)
        if self.error is not None:
            raise self.error
        return self.result


class RecordingTracer:
    """Двойник `Tracer`: собирает события — проверки последовательности и payload."""

    def __init__(self) -> None:
        self.events: list[Trace] = []

    def record(self, trace: Trace) -> None:
        self.events.append(trace)

    def names(self) -> list[str]:
        return [trace.event for trace in self.events]


class FakePermissionStore:
    """Двойник `PermissionStore` (S31): снапшот прав + каталог мира без БД.

    Дефолтный мир — tester видит orders/customers целиком ('*'): ok-путь тула.
    ``error`` — RightsUnavailableError у чтений прав/каталога (fail-closed
    тула); ``known=False`` — verified-пользователь вне agent_user_roles (R6 S05).
    Интроспекция колонок — отдельный двойник `FakeColumnsCatalog` (S71/BL-067 0.3).
    """

    def __init__(
        self,
        tables: Mapping[str, tuple[str, ...]] | None = None,
        *,
        catalog: frozenset[str] | None = None,
        known: bool = True,
        error: Exception | None = None,
        sources: tuple[SourceDeclaration, ...] | None = None,
    ) -> None:
        self._tables = (
            dict(tables) if tables is not None else {"orders": ("*",), "customers": ("*",)}
        )
        self._catalog = catalog if catalog is not None else frozenset(self._tables)
        self._known = known
        self._error = error
        self._sources = sources
        self.calls: list[str] = []
        self.ds_ids: list[str] = []  # источник вызова (S71: R9-пин)

    def settings_versions(self) -> dict[str, int]:
        return {"permissions": 1, "user_roles": 1}

    def fetch_rights(self, user_id: str) -> UserRights:
        self.calls.append(user_id)
        if self._error is not None:
            raise self._error
        return UserRights(
            user_id=user_id,
            user_known=self._known,
            roles=("tester-role",),
            tables=self._tables,
            versions=self.settings_versions(),
        )

    def data_catalog(self, ds_id: str = DEFAULT_DS_ID) -> frozenset[str]:
        require_default_ds_id(ds_id)
        self.ds_ids.append(ds_id)
        if isinstance(self._error, RightsUnavailableError):
            raise self._error
        return self._catalog

    def data_sources(self, ds_id: str = DEFAULT_DS_ID) -> tuple[SourceDeclaration, ...]:
        """S78/R2: объявленный мир полной строкой — схема public, канал data plane."""
        require_default_ds_id(ds_id)
        self.ds_ids.append(ds_id)
        if isinstance(self._error, RightsUnavailableError):
            raise self._error
        if self._sources is not None:
            return self._sources
        return tuple(
            SourceDeclaration(table_name=name, schema_name="public", conn_ref="AGENT_RO_DSN")
            for name in sorted(self._catalog)
        )


class FakeColumnsCatalog:
    """Двойник `ColumnsCatalog` (S71/BL-067 0.3): фактические колонки без БД.

    ``columns`` — фактические колонки (S33 R2; дефолт — зеркальные правам:
    '*' видит всё); GRANT-дрейф моделируется исключением таблицы из `columns`
    (адаптер отдаёт только видимые планировщику — ruling R1 S33). ``error`` —
    RightsUnavailableError чтения (fail-closed). ``columns_calls``/``ds_ids``
    пинят шов: что читали и под каким источником (R9 — только DEFAULT_DS_ID).
    """

    def __init__(
        self,
        columns: Mapping[str, tuple[str, ...]] | None = None,
        *,
        error: Exception | None = None,
    ) -> None:
        self._columns = (
            dict(columns)
            if columns is not None
            else {"orders": ("id", "customer_id", "total"), "customers": ("id", "name")}
        )
        self._error = error
        self.columns_calls: list[frozenset[str]] = []  # шов columns_catalog (S33 R2-пины)
        self.ds_ids: list[str] = []  # источник вызова (S71: R9-пин)

    def columns_catalog(
        self, tables: frozenset[str], *, ds_id: str = DEFAULT_DS_ID
    ) -> dict[str, frozenset[str]]:
        require_default_ds_id(ds_id)
        self.columns_calls.append(frozenset(tables))
        self.ds_ids.append(ds_id)
        if isinstance(self._error, RightsUnavailableError):
            raise self._error
        requested = {str(t).strip().lower() for t in tables}
        return {
            table: frozenset(cols)
            for table, cols in self._columns.items()
            if table in requested and cols
        }


class FakeCatalogRevision:
    """Двойник `CatalogRevision` (S70/0.4): фиксированная ревизия + счётчик проб.

    ``error`` — сбой пробы (fail-closed контракта порта); ``calls`` пинит
    „только в '*'-сцене“ (wiring-тест узла validate_sql).
    """

    def __init__(self, revision: str = "rev-0001", error: Exception | None = None) -> None:
        self._revision = revision
        self._error = error
        self.calls = 0

    def revision(self) -> str:
        self.calls += 1
        if self._error is not None:
            raise self._error
        return self._revision
