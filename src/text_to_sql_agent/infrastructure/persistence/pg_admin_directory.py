"""Адаптер `AdminDirectory` на PostgreSQL control-плоскости (S11025, ADR-015).

Чтение `agent_admins` (SELECT-грант есть у `registry_writer` и `auth_owner`):
в `agent-api` адаптер получает `registry_writer_dsn`, в процессе `auth` —
`auth_owner_dsn` (`composition/auth_runtime.py`). Одно соединение на вызов
(прецедент `PgPermissionStore`); членство проверяется на каждый админ-запрос
(ADR-015 §4 п.1). Сбой БД — `AdminUnavailableError` с коротким безопасным
сообщением (DSN/пароли не раскрываются), не тихий `False`.
"""

from __future__ import annotations

import psycopg

from text_to_sql_agent.application.ports.admin import AdminUnavailableError
from text_to_sql_agent.application.ports.sql_executor import CONNECT_TIMEOUT_S
from text_to_sql_agent.infrastructure.memory.errors import shorten_error_message

_ADMIN_SQL = "SELECT 1 FROM agent_admins WHERE user_id = %s"


class PgAdminDirectory:
    """Членство в `agent_admins` (control-БД; DSN/роль задаёт composition)."""

    def __init__(self, dsn: str) -> None:
        self._dsn = dsn

    def is_admin(self, user_id: str) -> bool:
        if not user_id or not user_id.strip():
            return False
        try:
            with psycopg.connect(self._dsn, connect_timeout=CONNECT_TIMEOUT_S) as conn:
                row = conn.execute(_ADMIN_SQL, (user_id,)).fetchone()
        except psycopg.Error as exc:
            raise AdminUnavailableError(
                f"проверка администратора недоступна: {shorten_error_message(str(exc))}"
            ) from exc
        return row is not None
