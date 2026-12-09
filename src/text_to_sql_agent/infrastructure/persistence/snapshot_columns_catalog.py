"""Адаптер `ColumnsCatalog`/`CatalogRevision` поверх снимка каталога (S81/BL-067 2.6).

Рулинги ARCH-GATE S81 (ADR-013 §4a.7):

- **R1 — режимов нет.** После 2.6 снимок — единственный runtime-источник в обеих
  топологиях; нет текущего снимка / он пуст / чтение недоступно —
  `RightsUnavailableError` с подсказкой `make ingest-source-catalog`, не live-
  fallback и не «пустой каталог» (S80 R6).
- **R2 — control plane под planner-DSN.** Снимок — control-объекты; planner имеет
  SELECT на `agent_source_snapshots/tables/columns` (ctrl_0003). `agent_source_
  constraints` не читаем (не грантован); сервисный `POSTGRES_DSN` в runtime не
  расширяем. Ключ снимка — `(DEFAULT_DS_ID, Settings.world_schema)`: расхождение
  с реестром — fail-closed, проверяет reconciliation (S82, ADR-013 §4a.8).
- **R5 — A-lite.** Кэш `{revision: {table: cols}}` в процессе; на каждый вызов
  читается текущая ревизия (дешёвый control-запрос), смена ревизии — сброс.
  Негативного кэша нет: отсутствующие таблицы не запоминаются — вызов с ними
  перепроверяет снимок. Заполнение — ревизия и колонки из ОДНОЙ
  `READ ONLY REPEATABLE READ` транзакции, запись под ревизией этой транзакции
  (гонка переключателя указателя, S79 R2). NFR-4: выдача только по запрошенным
  ключам, без перечисления мира.
- **R6 — события** `source_catalog.cache_hit|miss`: ревизия и счётчики, без DSN
  и текстов исключений; Prometheus-счётчик `agent_source_catalog_events_total`
  и панель/алерт — S82 (ADR-013 §4a.8).
"""

import threading
from dataclasses import dataclass
from typing import Protocol

import psycopg
from psycopg import sql as pgsql

from text_to_sql_agent.application.ports.columns_catalog import (
    DEFAULT_DS_ID,
    RightsUnavailableError,
)
from text_to_sql_agent.application.ports.permission_store import require_default_ds_id
from text_to_sql_agent.application.ports.sql_executor import CONNECT_TIMEOUT_S, STATEMENT_TIMEOUT_S
from text_to_sql_agent.application.ports.tracer import (
    EVENT_SOURCE_CATALOG_CACHE_HIT,
    EVENT_SOURCE_CATALOG_CACHE_MISS,
    PAYLOAD_CATALOG_REVISION,
    PAYLOAD_FRESH_TABLES_COUNT,
    PAYLOAD_REASON,
    PAYLOAD_TABLES_COUNT,
    Tracer,
)
from text_to_sql_agent.domain.entities import Trace
from text_to_sql_agent.domain.sql_validation import PUBLIC_SCHEMA

_MS_PER_SECOND = 1000

_SNAPSHOT_SQL = "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"

# Заголовок снимка: `snapshot_id` и ревизия из одного чтения (ключ кэша и данные
# заполнения — один срез, R5). Ключ — объявленный мир: ds_id + схема Settings.
_HEADER_SQL = (
    "SELECT snapshot_id, revision FROM agent_source_snapshots "
    "WHERE ds_id = %s AND schema_name = %s AND is_current"
)

_COLUMNS_SQL = (
    "SELECT table_name, column_name FROM agent_source_columns "
    "WHERE snapshot_id = %s AND table_name = ANY(%s) "
    "ORDER BY table_name, ordinal_position"
)

# Запрошенных таблиц нет в снимке — различаем «объявленной таблицы нет» (семантика
# S33: отсутствие, не ошибка) и «снимок пуст» (дефект ingest, fail-closed).
_HAS_TABLES_SQL = "SELECT 1 FROM agent_source_tables WHERE snapshot_id = %s LIMIT 1"

# S82/R2: состояние текущего снимка для гейта устаревания — статус, возраст
# на часах БД и отчёт reconciliation; имена таблиц — для сверки с реестром.
_SNAPSHOT_STATE_SQL = (
    "SELECT snapshot_id, revision, status, "
    "EXTRACT(EPOCH FROM (now() - taken_at))::float8, reconciliation "
    "FROM agent_source_snapshots "
    "WHERE ds_id = %s AND schema_name = %s AND is_current"
)
_ALL_TABLE_NAMES_SQL = "SELECT table_name FROM agent_source_tables WHERE snapshot_id = %s"
# R5 S82: служебная `incomplete`-строка новее текущего complete — указатель не
# сдвинут, но мир изменился; гейт обязан отказать, а не молча жить на старом.
_NEWER_INCOMPLETE_SQL = (
    "SELECT 1 FROM agent_source_snapshots "
    "WHERE ds_id = %s AND schema_name = %s AND status <> 'complete' "
    "AND snapshot_id > %s ORDER BY snapshot_id DESC LIMIT 1"
)

_INGEST_HINT = "выполните `make ingest-source-catalog`"


@dataclass(frozen=True, slots=True)
class SnapshotState:
    """Состояние текущего снимка для pre-flight гейта (S82/R2/R6).

    `age_s` — на часах control-БД; `reconciliation` — отчёт S82 (None у
    снимков до S82); `tables` — видимые таблицы снимка для сверки с реестром.
    """

    snapshot_id: int
    revision: str
    status: str
    age_s: float
    reconciliation: dict[str, object] | None
    tables: frozenset[str]
    # Есть более новый служебный `incomplete`-снимок (R5 S82): последний ingest
    # не сдвинул указатель, но физика/реестр разошлись — гейт блокирует.
    newer_incomplete: bool = False


def _error_reason(exc: psycopg.Error) -> str:
    """Безопасная причина сбоя: sqlstate/класс, без host/user из `str(exc)`."""
    sqlstate = getattr(exc, "sqlstate", None) or "unknown"
    return f"sqlstate={sqlstate}, {type(exc).__name__}"


class SnapshotCatalogReader(Protocol):
    """Шов чтения снимка (R5): SQL — в `PgSnapshotCatalogReader`, кэш — выше.

    `revision_and_columns` обязан вернуть ревизию и колонки из одного
    read-only снимка управления (одна транзакция), иначе ключ кэша мог бы
    относиться к другому содержимому.
    """

    def current_revision(self) -> str: ...

    def revision_and_columns(
        self, tables: frozenset[str]
    ) -> tuple[str, dict[str, frozenset[str]]]: ...


class PgSnapshotCatalogReader:
    """Читает текущий снимок control plane под каналом planner (R2)."""

    def __init__(
        self,
        dsn: str,
        *,
        world_schema: str = PUBLIC_SCHEMA,
        ds_id: str = DEFAULT_DS_ID,
        connect_timeout_s: float = CONNECT_TIMEOUT_S,
        statement_timeout_s: float = STATEMENT_TIMEOUT_S,
    ) -> None:
        require_default_ds_id(ds_id)
        self._dsn = dsn
        self._world_schema = world_schema
        self._ds_id = ds_id
        self._connect_timeout_s = connect_timeout_s
        self._statement_timeout_s = statement_timeout_s

    def current_revision(self) -> str:
        """Ревизия текущего снимка; нет снимка/сбой — `RightsUnavailableError`."""
        try:
            with psycopg.connect(self._dsn, connect_timeout=self._connect_timeout_s) as conn:
                conn.execute(_SNAPSHOT_SQL)
                self._bound_statement_timeout(conn)
                _, revision = self._header(conn)
        except psycopg.Error as exc:
            raise RightsUnavailableError(
                f"ревизия снимка каталога недоступна ({_error_reason(exc)})"
            ) from exc
        return revision

    def current_state(self) -> SnapshotState | None:
        """Статус/возраст/отчёт/таблицы текущего снимка (S82/R2).

        `None` — текущего снимка нет (не ошибка чтения: гейт различает
        `missing` и `unavailable`). Сбой соединения/чтения —
        `RightsUnavailableError` (fail-closed: недоступный control не «свеж»).
        """
        try:
            with psycopg.connect(self._dsn, connect_timeout=self._connect_timeout_s) as conn:
                conn.execute(_SNAPSHOT_SQL)
                self._bound_statement_timeout(conn)
                row = conn.execute(
                    _SNAPSHOT_STATE_SQL, (self._ds_id, self._world_schema)
                ).fetchone()
                if row is None:
                    return None
                snapshot_id = int(row[0])
                table_rows = conn.execute(_ALL_TABLE_NAMES_SQL, (snapshot_id,)).fetchall()
                newer = conn.execute(
                    _NEWER_INCOMPLETE_SQL, (self._ds_id, self._world_schema, snapshot_id)
                ).fetchone()
        except psycopg.Error as exc:
            raise RightsUnavailableError(
                f"состояние снимка каталога недоступно ({_error_reason(exc)})"
            ) from exc
        reconciliation = row[4] if isinstance(row[4], dict) else None
        return SnapshotState(
            snapshot_id=snapshot_id,
            revision=str(row[1]),
            status=str(row[2]),
            age_s=float(row[3]),
            reconciliation=reconciliation,
            tables=frozenset(str(item[0]).strip().lower() for item in table_rows if item[0]),
            newer_incomplete=newer is not None,
        )

    def revision_and_columns(self, tables: frozenset[str]) -> tuple[str, dict[str, frozenset[str]]]:
        """Ревизия + колонки запрошенных таблиц из одной read-only транзакции."""
        requested = tuple(sorted({str(table).strip().lower() for table in tables if str(table)}))
        if not requested:
            raise ValueError("revision_and_columns: пустой список таблиц — ошибка вызова")
        try:
            with psycopg.connect(self._dsn, connect_timeout=self._connect_timeout_s) as conn:
                conn.execute(_SNAPSHOT_SQL)
                self._bound_statement_timeout(conn)
                snapshot_id, revision = self._header(conn)
                rows = conn.execute(_COLUMNS_SQL, (snapshot_id, list(requested))).fetchall()
                if not rows and conn.execute(_HAS_TABLES_SQL, (snapshot_id,)).fetchone() is None:
                    raise RightsUnavailableError(
                        f"текущий снимок {snapshot_id} не содержит таблиц — дефект ingest/стыка, "
                        f"не пустой мир; {_INGEST_HINT}"
                    )
        except psycopg.Error as exc:
            raise RightsUnavailableError(
                f"снимок каталога недоступен ({_error_reason(exc)})"
            ) from exc
        columns: dict[str, set[str]] = {}
        for table_name, column_name in rows:
            table = str(table_name).strip().lower()
            column = str(column_name).strip().lower()
            if table and column:
                columns.setdefault(table, set()).add(column)
        return revision, {table: frozenset(cols) for table, cols in columns.items()}

    def _header(self, conn: psycopg.Connection) -> tuple[int, str]:
        row = conn.execute(_HEADER_SQL, (self._ds_id, self._world_schema)).fetchone()
        if row is None:
            raise RightsUnavailableError(
                f"нет текущего снимка каталога (ds_id={self._ds_id!r}, "
                f"схема={self._world_schema!r}); {_INGEST_HINT}"
            )
        snapshot_id, revision = row
        text = str(revision) if revision is not None else ""
        if not text.strip():
            raise RightsUnavailableError(
                f"текущий снимок {snapshot_id} без ревизии — дефект ingest/стыка; {_INGEST_HINT}"
            )
        return int(snapshot_id), text

    def _bound_statement_timeout(self, conn: psycopg.Connection) -> None:
        """`SET LOCAL` внутри read-only транзакции снимка (security §2.1)."""
        milliseconds = max(1, int(self._statement_timeout_s * _MS_PER_SECOND))
        conn.execute(
            pgsql.SQL("SET LOCAL statement_timeout = {}").format(pgsql.Literal(f"{milliseconds}ms"))
        )


class SnapshotCatalogCache:
    """Оба порта каталога поверх снимка + in-process A-lite (R1/R5/R6).

    Потокобезопасность: один экземпляр на процесс; чтение снимка и запись кэша
    сериализованы, кэш у каждого воркера свой (единого кэша не обещаем).
    """

    def __init__(self, reader: SnapshotCatalogReader, *, tracer: Tracer | None = None) -> None:
        self._reader = reader
        self._tracer = tracer
        self._lock = threading.Lock()
        self._revision: str | None = None
        self._columns: dict[str, frozenset[str]] = {}

    def revision(self) -> str:
        """Текущая ревизия снимка — ключ A-lite; сбой не маскируется (R1)."""
        return self._reader.current_revision()

    def columns_catalog(
        self, tables: frozenset[str], *, ds_id: str = DEFAULT_DS_ID
    ) -> dict[str, frozenset[str]]:
        """Колонки запрошенных таблиц из снимка; отсутствие таблицы — не ошибка."""
        require_default_ds_id(ds_id)
        requested = frozenset(
            table for table in (str(item).strip().lower() for item in tables) if table
        )
        if not requested:
            return {}
        with self._lock:
            revision = self._reader.current_revision()
            reason = self._sync_revision(revision)
            missing = requested.difference(self._columns)
            if not missing:
                self._emit(
                    EVENT_SOURCE_CATALOG_CACHE_HIT,
                    revision,
                    requested_count=len(requested),
                    fresh_count=0,
                )
            else:
                fill_revision, filled = self._reader.revision_and_columns(missing)
                if fill_revision != self._revision:
                    # Указатель переключился между пробой и заполнением: `missing`
                    # считался по срезу прошлой ревизии — запрашиваем ВСЁ заново
                    # под ревизией заполнения. Иначе уже кэшированные запрошенные
                    # таблицы выпали бы из результата (ложный `columns_catalog_miss`
                    # → fail-closed, ревью S81 I1).
                    reason = self._sync_revision(fill_revision) or "revision_change"
                    fill_revision, filled = self._reader.revision_and_columns(requested)
                    if fill_revision != self._revision:
                        # Ещё один флип: данные повторного чтения целостны для
                        # своей ревизии — ключ и кэш ставим по ней.
                        reason = self._sync_revision(fill_revision) or reason
                self._columns.update(filled)
                self._emit(
                    EVENT_SOURCE_CATALOG_CACHE_MISS,
                    fill_revision,
                    requested_count=len(requested),
                    fresh_count=len(filled),
                    reason=reason or "partial",
                )
            return {table: self._columns[table] for table in requested if table in self._columns}

    def _sync_revision(self, revision: str) -> str | None:
        """Сброс кэша при смене ревизии; причина события (None — ревизия та же)."""
        if self._revision == revision:
            return None
        reason = "new" if self._revision is None else "revision_change"
        self._revision = revision
        self._columns = {}
        return reason

    def _emit(
        self,
        event: str,
        revision: str,
        *,
        requested_count: int,
        fresh_count: int,
        reason: str | None = None,
    ) -> None:
        if self._tracer is None:
            return
        payload: dict[str, object] = {
            PAYLOAD_CATALOG_REVISION: revision,
            PAYLOAD_TABLES_COUNT: requested_count,
            PAYLOAD_FRESH_TABLES_COUNT: fresh_count,
        }
        if reason is not None:
            payload[PAYLOAD_REASON] = reason
        self._tracer.record(Trace(event=event, payload=payload))


__all__ = [
    "PgSnapshotCatalogReader",
    "SnapshotCatalogCache",
    "SnapshotCatalogReader",
    "SnapshotState",
]
