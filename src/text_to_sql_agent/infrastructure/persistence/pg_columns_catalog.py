"""Адаптер `ColumnsCatalog` — интроспекция колонок из `information_schema` (S71).

Перенесён из `PgPermissionStore.columns_catalog` без изменения семантики (S33 R2):
planner-DSN, схема мира — SQL-параметр `world_schema` из Settings (S70/0.1),
соединение на вызов, пустой `tables` — без соединения. Таблица без GRANT SELECT
планировщику отсутствует в результате — сигнал GRANT-дрейфа, решение принимает
вызывающий (ruling R1 S33).

Фаза: до split — живой каталог; волна 2 (`SourceCatalog`, снимок) заменит этот
адаптер, порт и потребители не меняются. `ds_id` сегодня один (`DEFAULT_DS_ID`,
R9): чужой источник — ValueError, не пустой каталог (R1 ARCH-GATE S71).
"""

import psycopg

from text_to_sql_agent.application.ports.columns_catalog import (
    DEFAULT_DS_ID,
    RightsUnavailableError,
)
from text_to_sql_agent.application.ports.permission_store import require_default_ds_id
from text_to_sql_agent.domain.sql_validation import PUBLIC_SCHEMA

_CONNECT_TIMEOUT_S = 10  # slow-фейл узла лучше висячего соединения (S00 правило 9)

# Фактические колонки (S33 R2 — разворот '*' из прав): information_schema
# фильтруется по привилегиям роли — таблица без GRANT SELECT планировщику
# колонок не отдаст (отсутствие записи в результате — сигнал GRANT-дрейфа,
# ruling R1 S33: дефект стыка, не «пустая таблица»); схема — SQL-параметр из Settings
_COLUMNS_SQL = (
    "SELECT table_name, column_name FROM information_schema.columns "
    "WHERE table_schema = %s AND table_name = ANY(%s) "
    "ORDER BY table_name, ordinal_position"
)


def _shorten(message: object) -> str:
    return " ".join(str(message).split())


class PgColumnsCatalog:
    """Колонки мира из `information_schema.columns` под каналом каталога.

    В single — planner@control (co-located), в split — `AGENT_CATALOG_DSN`
    (planner@business-PG, S75/R1); имя параметра — `catalog_dsn`, чтобы не
    путать канал с правами/трейсом.
    """

    def __init__(self, catalog_dsn: str, *, world_schema: str = PUBLIC_SCHEMA) -> None:
        self._catalog_dsn = catalog_dsn
        self._world_schema = world_schema

    def columns_catalog(
        self, tables: frozenset[str], *, ds_id: str = DEFAULT_DS_ID
    ) -> dict[str, frozenset[str]]:
        """Фактические колонки запрошенных таблиц (нижний регистр, см. порт)."""
        require_default_ds_id(ds_id)
        if not tables:
            return {}
        requested = {str(t).strip().lower() for t in tables if str(t).strip()}
        try:
            with psycopg.connect(self._catalog_dsn, connect_timeout=_CONNECT_TIMEOUT_S) as conn:
                rows = conn.execute(
                    _COLUMNS_SQL, (self._world_schema, sorted(requested))
                ).fetchall()
        except psycopg.Error as exc:
            raise RightsUnavailableError(
                f"каталог колонок information_schema недоступен: {_shorten(exc)}"
            ) from exc
        columns: dict[str, set[str]] = {}
        for table_name, column_name in rows:
            table = str(table_name).strip().lower()
            column = str(column_name).strip().lower()
            if table and column:
                columns.setdefault(table, set()).add(column)
        return {table: frozenset(cols) for table, cols in columns.items()}
