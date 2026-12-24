"""Сервис валидации матрицы прав `agent_permissions` (S11027, ADR-015 v1.1).

Слой `application/services`: только координация/валидация без IO. Два порта:
`AdminPermissions` (запись/чтение прав и каталог `agent_data_sources` под
`registry_writer`) и `SchemaSnapshotStore` (снимок схемы под `agent_planner`).
CSV-кодек инъектируется composition-ом (тело `_normalize_columns` живёт в
`infrastructure/persistence/permission_columns.py`, application его не импортирует).
Ошибка снимка (отсутствует/бит/недоступен) — `AdminUnavailableError` (503), а не
валидационная 422; неизвестная таблица/колонка/формат — `AdminValidationError`.
"""

from __future__ import annotations

import re
from collections.abc import Callable

from text_to_sql_agent.application.ports.admin import (
    ADMIN_PERMISSION_COLUMNS_MAX_CHARS,
    ADMIN_ROLE_MAX_CHARS,
    ADMIN_TABLE_NAME_MAX_CHARS,
    AdminPermissions,
    AdminUnavailableError,
    AdminValidationError,
    PermissionEntry,
)
from text_to_sql_agent.application.ports.permission_store import RightsUnavailableError
from text_to_sql_agent.application.ports.schema_snapshot import (
    SchemaSnapshotStore,
    SnapshotDocumentError,
    parse_snapshot_tables,
)

NormalizeColumns = Callable[[str, str], tuple[str, ...]]
SerializeColumns = Callable[[tuple[str, ...]], str]

# Bare-идентификаторы без `/`, пробелов и `:` (role/table_name; path-параметр DELETE).
_IDENTIFIER_RE = re.compile(r"^[A-Za-z0-9_.-]+$")


def _validate_role(role: str) -> str:
    if (
        not isinstance(role, str)
        or not role
        or len(role) > ADMIN_ROLE_MAX_CHARS
        or not _IDENTIFIER_RE.fullmatch(role)
    ):
        raise AdminValidationError("некорректная роль")
    return role


def _validate_table_name(table_name: str) -> str:
    if (
        not isinstance(table_name, str)
        or not table_name
        or len(table_name) > ADMIN_TABLE_NAME_MAX_CHARS
        or not _IDENTIFIER_RE.fullmatch(table_name)
    ):
        raise AdminValidationError("некорректное имя таблицы")
    # PK (role, schema_name, table_name) регистрозависим — канон хранит lowercase.
    return table_name.lower()


def _validate_columns_input(columns: str) -> str:
    if (
        not isinstance(columns, str)
        or not columns.strip()
        or len(columns) > ADMIN_PERMISSION_COLUMNS_MAX_CHARS
    ):
        raise AdminValidationError("некорректный формат колонок")
    return columns


class AdminPermissionsService:
    """Валидация и операции матрицы прав `agent_permissions` (schema `public`)."""

    def __init__(
        self,
        *,
        permissions: AdminPermissions,
        snapshots: SchemaSnapshotStore,
        normalize_columns: NormalizeColumns,
        serialize_columns: SerializeColumns,
    ) -> None:
        self._permissions = permissions
        self._snapshots = snapshots
        self._normalize_columns = normalize_columns
        self._serialize_columns = serialize_columns

    def list_permissions(self, role: str | None = None) -> list[PermissionEntry]:
        normalized_role = _validate_role(role) if role is not None else None
        return self._permissions.list_permissions(normalized_role)

    def upsert_permission(
        self,
        *,
        actor_user_id: str,
        role: str,
        table_name: str,
        columns: str,
    ) -> PermissionEntry:
        role_name = _validate_role(role)
        table = _validate_table_name(table_name)
        raw_columns = _validate_columns_input(columns)
        try:
            parsed = self._normalize_columns(raw_columns, table)
        except RightsUnavailableError as exc:
            raise AdminValidationError("некорректный формат колонок") from exc
        normalized = tuple(dict.fromkeys(column.lower() for column in parsed))
        canonical = self._serialize_columns(normalized)

        catalog = self._permissions.catalog_tables()
        if table not in catalog:
            raise AdminValidationError("таблица отсутствует в каталоге agent_data_sources")
        snapshot_columns = self._snapshot_table_columns(table)
        if normalized != ("*",) and not set(normalized) <= snapshot_columns:
            raise AdminValidationError("колонка отсутствует в снимке схемы")
        return self._permissions.upsert_permission(
            actor_user_id=actor_user_id,
            role=role_name,
            table_name=table,
            columns=canonical,
        )

    def delete_permission(
        self,
        *,
        actor_user_id: str,
        role: str,
        table_name: str,
    ) -> PermissionEntry:
        # DELETE не расширяет права: каталог/снимок не проверяются (ADR-015/D-087).
        return self._permissions.delete_permission(
            actor_user_id=actor_user_id,
            role=_validate_role(role),
            table_name=_validate_table_name(table_name),
        )

    def _snapshot_table_columns(self, table: str) -> frozenset[str]:
        try:
            snapshot = self._snapshots.current()
        except RightsUnavailableError as exc:
            raise AdminUnavailableError("снимок схемы недоступен") from exc
        if snapshot is None:
            raise AdminUnavailableError("снимок схемы отсутствует")
        try:
            tables = parse_snapshot_tables(snapshot.columns)
        except SnapshotDocumentError as exc:
            raise AdminUnavailableError("снимок схемы повреждён") from exc
        entry = tables.get(table)
        if entry is None:
            raise AdminValidationError("таблица отсутствует в снимке схемы")
        return frozenset(str(column["name"]).strip().lower() for column in entry["columns"])


__all__ = ["AdminPermissionsService", "NormalizeColumns", "SerializeColumns"]
