"""Адаптер `AdminAuditLog` на PostgreSQL control-плоскости (S11025, ADR-015).

Пишет/читает `agent_admin_audit_log` под `registry_writer` (гранты `ctrl_0003`:
`SELECT, INSERT`, без UPDATE/DELETE; append-only дополнительно держит триггер).
Одно соединение на вызов (прецедент `PgPermissionStore`); сбой БД —
`AdminUnavailableError` с коротким безопасным сообщением (DSN/пароли не
раскрываются). `before`/`after` — JSON-сериализуемые значения без секретов,
паролей/хэшей и DSN (ответственность вызывающего кода).

`append_audit(conn, ...)` (S11026) — общий writer для атомарных админ-методов:
выполняет INSERT в открытой транзакции/соединении вызывающего (и `auth_owner`,
и `registry_writer`) без `RETURNING` (у `auth_owner` нет SELECT на аудит) и без
собственного commit. `record()` — standalone-запись вне транзакции мутации;
для мутаций админки не применяется (D-086).
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any

import psycopg

from text_to_sql_agent.application.ports.admin import (
    ADMIN_AUDIT_LIMIT_DEFAULT,
    ADMIN_AUDIT_LIMIT_MAX,
    AdminUnavailableError,
    AuditEntry,
)
from text_to_sql_agent.application.ports.sql_executor import CONNECT_TIMEOUT_S
from text_to_sql_agent.infrastructure.memory.errors import shorten_error_message

_INSERT_SQL = """
INSERT INTO agent_admin_audit_log
    (actor_user_id, action, object_type, object_id, before, after)
VALUES (%s, %s, %s, %s, %s::jsonb, %s::jsonb)
"""

_SELECT_SQL = """
SELECT log_id, actor_user_id, action, object_type, object_id, before, after, created_at
FROM agent_admin_audit_log
ORDER BY created_at DESC, log_id DESC
LIMIT %s
"""


def _json_or_none(value: Any, field: str) -> str | None:
    if value is None:
        return None
    try:
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    except (TypeError, ValueError) as exc:
        raise ValueError(f"admin audit {field} не сериализуется в JSON") from exc


def append_audit(
    conn: psycopg.Connection,
    *,
    actor_user_id: str,
    action: str,
    object_type: str,
    object_id: str | None = None,
    before: Any = None,
    after: Any = None,
) -> None:
    """INSERT аудита в транзакции вызывающего (без `RETURNING` и без commit).

    Вызывающий код отвечает за атомарность: мутация и эта запись — в одной
    транзакции на одном соединении (D-086). Секреты/пароли/хэши в `before`/
    `after` не передаются.
    """
    if not actor_user_id or not actor_user_id.strip():
        raise ValueError("actor_user_id обязателен")
    if not action or not action.strip():
        raise ValueError("action обязателен")
    if not object_type or not object_type.strip():
        raise ValueError("object_type обязателен")
    before_json = _json_or_none(before, "before")
    after_json = _json_or_none(after, "after")
    conn.execute(
        _INSERT_SQL,
        (actor_user_id, action, object_type, object_id, before_json, after_json),
    )


class PgAdminAuditLog:
    """Append-only журнал действий администраторов (control-БД)."""

    def __init__(self, dsn: str) -> None:
        self._dsn = dsn

    def record(
        self,
        *,
        actor_user_id: str,
        action: str,
        object_type: str,
        object_id: str | None = None,
        before: Any = None,
        after: Any = None,
    ) -> None:
        """Standalone-запись (не для транзакции мутации — см. `append_audit`)."""
        try:
            with psycopg.connect(self._dsn, connect_timeout=CONNECT_TIMEOUT_S) as conn:
                append_audit(
                    conn,
                    actor_user_id=actor_user_id,
                    action=action,
                    object_type=object_type,
                    object_id=object_id,
                    before=before,
                    after=after,
                )
        except psycopg.Error as exc:
            raise AdminUnavailableError(
                f"запись аудита недоступна: {shorten_error_message(str(exc))}"
            ) from exc

    def list_recent(self, limit: int = ADMIN_AUDIT_LIMIT_DEFAULT) -> list[AuditEntry]:
        if limit < 1 or limit > ADMIN_AUDIT_LIMIT_MAX:
            raise ValueError(f"limit вне диапазона 1..{ADMIN_AUDIT_LIMIT_MAX}: {limit}")
        try:
            with psycopg.connect(self._dsn, connect_timeout=CONNECT_TIMEOUT_S) as conn:
                rows = conn.execute(_SELECT_SQL, (limit,)).fetchall()
        except psycopg.Error as exc:
            raise AdminUnavailableError(
                f"журнал действий недоступен: {shorten_error_message(str(exc))}"
            ) from exc
        entries: list[AuditEntry] = []
        for (
            log_id,
            actor_user_id,
            action,
            object_type,
            object_id,
            before,
            after,
            created_at,
        ) in rows:
            created = created_at if isinstance(created_at, datetime) else None
            entries.append(
                AuditEntry(
                    log_id=int(log_id),
                    actor_user_id=str(actor_user_id),
                    action=str(action),
                    object_type=str(object_type),
                    object_id=str(object_id) if object_id is not None else None,
                    before=before,
                    after=after,
                    created_at=created,
                )
            )
        return entries
