"""Адаптер `SchemaSnapshotStore` на PostgreSQL control-плоскости (S11003).

Чтение — planner DSN (`agent_planner`, SELECT-грант `ctrl_0002`), запись —
сервисный DSN (`POSTGRES_DSN`, только `make ingest-schema`). Одно соединение
на вызов (прецедент `PgPermissionStore`); ошибки БД — `RightsUnavailableError`
с коротким безопасным сообщением (DSN/пароли не раскрываются).
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import datetime
from typing import Any

import psycopg

from text_to_sql_agent.application.ports.permission_store import RightsUnavailableError
from text_to_sql_agent.application.ports.schema_snapshot import (
    BUSINESS_SOURCE_KEY,
    SchemaSnapshot,
)
from text_to_sql_agent.application.ports.sql_executor import CONNECT_TIMEOUT_S
from text_to_sql_agent.infrastructure.memory.errors import shorten_error_message

_CURRENT_SQL = (
    "SELECT source_key, schema_name, revision_hash, columns, ddl, taken_at "
    "FROM agent_schema_snapshot WHERE source_key = %s"
)
# Идемпотентный upsert: при том же revision_hash строка не переписывается
# (taken_at сохраняет момент реального изменения среза — R1 ARCH-GATE S11003).
_UPSERT_SQL = """
INSERT INTO agent_schema_snapshot
    (source_key, schema_name, revision_hash, columns, ddl, taken_at)
VALUES (%s, %s, %s, %s::jsonb, %s, now())
ON CONFLICT (source_key) DO UPDATE
SET schema_name = EXCLUDED.schema_name,
    revision_hash = EXCLUDED.revision_hash,
    columns = EXCLUDED.columns,
    ddl = EXCLUDED.ddl,
    taken_at = EXCLUDED.taken_at
WHERE agent_schema_snapshot.revision_hash IS DISTINCT FROM EXCLUDED.revision_hash
RETURNING source_key
"""


# Фиксированное сообщение о повреждённой форме снимка: без деталей JSON/стека
# (fail-closed: битый снимок не превращается в «пустой мир»).
_MESSAGE_SNAPSHOT_CORRUPT = "снимок схемы повреждён — columns не объект каталога"


def _columns_mapping(raw: Any) -> Mapping[str, Any]:
    """JSONB columns → объект-маппинг; битая форма/JSON → RightsUnavailableError."""
    try:
        loaded = json.loads(raw) if isinstance(raw, str) else raw
    except (json.JSONDecodeError, TypeError) as exc:
        raise RightsUnavailableError(_MESSAGE_SNAPSHOT_CORRUPT) from exc
    if not isinstance(loaded, Mapping):
        raise RightsUnavailableError(_MESSAGE_SNAPSHOT_CORRUPT)
    return loaded


class PgSchemaSnapshotStore:
    """Чтение/запись текущего снимка схемы в control-БД."""

    def __init__(self, read_dsn: str, write_dsn: str | None = None) -> None:
        self._read_dsn = read_dsn
        self._write_dsn = write_dsn

    def current(self, source_key: str = BUSINESS_SOURCE_KEY) -> SchemaSnapshot | None:
        try:
            with psycopg.connect(self._read_dsn, connect_timeout=CONNECT_TIMEOUT_S) as conn:
                row = conn.execute(_CURRENT_SQL, (source_key,)).fetchone()
        except psycopg.Error as exc:
            raise RightsUnavailableError(
                f"снимок схемы недоступен: {shorten_error_message(str(exc))}"
            ) from exc
        if row is None:
            return None
        key, schema_name, revision_hash, columns, ddl, taken_at = row
        return SchemaSnapshot(
            source_key=str(key),
            schema_name=str(schema_name),
            revision_hash=str(revision_hash),
            columns=_columns_mapping(columns),
            ddl=str(ddl),
            taken_at=taken_at if isinstance(taken_at, datetime) else None,
        )

    def upsert(self, snapshot: SchemaSnapshot) -> bool:
        if self._write_dsn is None:
            raise RuntimeError(
                "запись снимка недоступна: адаптер собран без сервисного DSN (write_dsn=None)"
            )
        columns_json = json.dumps(snapshot.columns, ensure_ascii=False, separators=(",", ":"))
        try:
            with psycopg.connect(self._write_dsn, connect_timeout=CONNECT_TIMEOUT_S) as conn:
                row = conn.execute(
                    _UPSERT_SQL,
                    (
                        snapshot.source_key,
                        snapshot.schema_name,
                        snapshot.revision_hash,
                        columns_json,
                        snapshot.ddl,
                    ),
                ).fetchone()
        except psycopg.Error as exc:
            raise RightsUnavailableError(
                f"запись снимка схемы недоступна: {shorten_error_message(str(exc))}"
            ) from exc
        return row is not None
