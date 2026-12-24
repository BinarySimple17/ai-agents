"""Адаптер `AdminCatalog` на PostgreSQL control-плоскости (S11028, ADR-015).

Чтение/запись `agent_data_sources` под `registry_writer` (гранты `ctrl_0003`:
CRUD каталога, SELECT `agent_permissions`/`agent_relationships`, INSERT аудита,
INSERT/UPDATE `agent_refresh_jobs`). Каждая мутация, запись аудита и постановка
refresh (`enqueue_refresh_in_tx`: новый `running`-job или `rerun_requested=true`)
выполняются в **одной транзакции** на одном соединении (ADR-015 §4 п.7).
Удаление запрещено, если на таблицу ссылаются `agent_permissions` или
`agent_relationships` (любой статус) — `AdminConflictError` (409). Сбой БД —
`AdminUnavailableError` с безопасным текстом.
"""

from __future__ import annotations

import psycopg

from text_to_sql_agent.application.ports.admin import (
    ADMIN_ACTION_CATALOG_ADD,
    ADMIN_ACTION_CATALOG_DELETE,
    ADMIN_ACTION_CATALOG_UPDATE,
    ADMIN_OBJECT_TYPE_CATALOG,
    AdminConflictError,
    AdminNotFoundError,
    AdminUnavailableError,
    CatalogMetadata,
    CatalogMutationResult,
)
from text_to_sql_agent.application.ports.sql_executor import CONNECT_TIMEOUT_S
from text_to_sql_agent.infrastructure.memory.errors import shorten_error_message
from text_to_sql_agent.infrastructure.persistence.pg_admin_audit_log import append_audit
from text_to_sql_agent.infrastructure.persistence.pg_refresh_jobs import enqueue_refresh_in_tx

_COLUMNS = "table_name, ds_id, protocol, display_name, description, aliases"
_LIST_SQL = f"SELECT {_COLUMNS} FROM agent_data_sources ORDER BY table_name"
_GET_FOR_UPDATE_SQL = f"SELECT {_COLUMNS} FROM agent_data_sources WHERE table_name = %s FOR UPDATE"
_UPDATE_SQL = (
    "UPDATE agent_data_sources SET display_name = %s, description = %s, aliases = %s "
    "WHERE table_name = %s "
    f"RETURNING {_COLUMNS}"
)
_INSERT_SQL = (
    "INSERT INTO agent_data_sources "
    "(table_name, ds_id, protocol, display_name, description, aliases) "
    "VALUES (%s, %s, %s, %s, %s, %s) "
    "ON CONFLICT (table_name) DO NOTHING "
    f"RETURNING {_COLUMNS}"
)
_DELETE_SQL = "DELETE FROM agent_data_sources WHERE table_name = %s RETURNING table_name"
_PERMISSION_REF_SQL = "SELECT 1 FROM agent_permissions WHERE table_name = %s LIMIT 1"
_RELATIONSHIP_REF_SQL = (
    "SELECT 1 FROM agent_relationships WHERE left_table = %s OR right_table = %s LIMIT 1"
)


def _metadata(row: tuple[object, ...]) -> CatalogMetadata:
    table_name, ds_id, protocol, display_name, description, aliases = row
    raw_aliases = aliases or ()
    if isinstance(raw_aliases, str):
        raw_aliases = [raw_aliases]
    return CatalogMetadata(
        table_name=str(table_name),
        ds_id=str(ds_id),
        protocol=str(protocol),
        display_name=str(display_name) if display_name is not None else None,
        description=str(description) if description is not None else None,
        aliases=tuple(str(alias) for alias in raw_aliases),
    )


def _state(metadata: CatalogMetadata | None) -> dict[str, object] | None:
    if metadata is None:
        return None
    return {
        "ds_id": metadata.ds_id,
        "protocol": metadata.protocol,
        "display_name": metadata.display_name,
        "description": metadata.description,
        "aliases": list(metadata.aliases),
    }


class PgAdminCatalog:
    """Каталог `agent_data_sources` (control-БД, роль `registry_writer`)."""

    def __init__(self, dsn: str) -> None:
        self._dsn = dsn

    def list_metadata(self) -> list[CatalogMetadata]:
        try:
            with psycopg.connect(self._dsn, connect_timeout=CONNECT_TIMEOUT_S) as conn:
                rows = conn.execute(_LIST_SQL).fetchall()
        except psycopg.Error as exc:
            raise AdminUnavailableError(
                f"каталог agent_data_sources недоступен: {shorten_error_message(str(exc))}"
            ) from exc
        return [_metadata(row) for row in rows]

    def update_metadata(
        self,
        *,
        actor_user_id: str,
        table_name: str,
        display_name: str | None,
        description: str | None,
        aliases: tuple[str, ...],
    ) -> CatalogMutationResult:
        try:
            with psycopg.connect(self._dsn, connect_timeout=CONNECT_TIMEOUT_S) as conn:
                with conn.transaction():
                    before_row = conn.execute(_GET_FOR_UPDATE_SQL, (table_name,)).fetchone()
                    if before_row is None:
                        raise AdminNotFoundError("таблица отсутствует в каталоге")
                    before = _metadata(before_row)
                    row = conn.execute(
                        _UPDATE_SQL,
                        (display_name, description, list(aliases), table_name),
                    ).fetchone()
                    if row is None:
                        raise AdminUnavailableError("обновление каталога не вернуло строку")
                    entry = _metadata(row)
                    append_audit(
                        conn,
                        actor_user_id=actor_user_id,
                        action=ADMIN_ACTION_CATALOG_UPDATE,
                        object_type=ADMIN_OBJECT_TYPE_CATALOG,
                        object_id=entry.table_name,
                        before=_state(before),
                        after=_state(entry),
                    )
                    job_id, rerun = enqueue_refresh_in_tx(conn, started_by=actor_user_id)
                    return CatalogMutationResult(
                        metadata=entry,
                        refresh_job_id=job_id,
                        rerun_requested=rerun,
                    )
        except psycopg.Error as exc:
            raise AdminUnavailableError(
                f"обновление каталога недоступно: {shorten_error_message(str(exc))}"
            ) from exc

    def add_table(
        self,
        *,
        actor_user_id: str,
        table_name: str,
        ds_id: str,
        protocol: str,
        display_name: str | None,
        description: str | None,
        aliases: tuple[str, ...],
    ) -> CatalogMutationResult:
        try:
            with psycopg.connect(self._dsn, connect_timeout=CONNECT_TIMEOUT_S) as conn:
                with conn.transaction():
                    row = conn.execute(
                        _INSERT_SQL,
                        (
                            table_name,
                            ds_id,
                            protocol,
                            display_name,
                            description,
                            list(aliases),
                        ),
                    ).fetchone()
                    if row is None:
                        raise AdminConflictError("таблица уже есть в каталоге")
                    entry = _metadata(row)
                    append_audit(
                        conn,
                        actor_user_id=actor_user_id,
                        action=ADMIN_ACTION_CATALOG_ADD,
                        object_type=ADMIN_OBJECT_TYPE_CATALOG,
                        object_id=entry.table_name,
                        before=None,
                        after=_state(entry),
                    )
                    job_id, rerun = enqueue_refresh_in_tx(conn, started_by=actor_user_id)
                    return CatalogMutationResult(
                        metadata=entry,
                        refresh_job_id=job_id,
                        rerun_requested=rerun,
                    )
        except psycopg.Error as exc:
            raise AdminUnavailableError(
                f"добавление таблицы в каталог недоступно: {shorten_error_message(str(exc))}"
            ) from exc

    def delete_table(self, *, actor_user_id: str, table_name: str) -> CatalogMutationResult:
        try:
            with psycopg.connect(self._dsn, connect_timeout=CONNECT_TIMEOUT_S) as conn:
                with conn.transaction():
                    before_row = conn.execute(_GET_FOR_UPDATE_SQL, (table_name,)).fetchone()
                    if before_row is None:
                        raise AdminNotFoundError("таблица отсутствует в каталоге")
                    before = _metadata(before_row)
                    if conn.execute(_PERMISSION_REF_SQL, (table_name,)).fetchone() is not None:
                        raise AdminConflictError(
                            "таблица используется в правах — удаление запрещено"
                        )
                    if (
                        conn.execute(_RELATIONSHIP_REF_SQL, (table_name, table_name)).fetchone()
                        is not None
                    ):
                        raise AdminConflictError(
                            "таблица используется в связях — удаление запрещено"
                        )
                    conn.execute(_DELETE_SQL, (table_name,))
                    append_audit(
                        conn,
                        actor_user_id=actor_user_id,
                        action=ADMIN_ACTION_CATALOG_DELETE,
                        object_type=ADMIN_OBJECT_TYPE_CATALOG,
                        object_id=before.table_name,
                        before=_state(before),
                        after=None,
                    )
                    job_id, rerun = enqueue_refresh_in_tx(conn, started_by=actor_user_id)
                    return CatalogMutationResult(
                        metadata=before,
                        refresh_job_id=job_id,
                        rerun_requested=rerun,
                    )
        except psycopg.Error as exc:
            raise AdminUnavailableError(
                f"удаление таблицы из каталога недоступно: {shorten_error_message(str(exc))}"
            ) from exc


__all__ = ["PgAdminCatalog"]
