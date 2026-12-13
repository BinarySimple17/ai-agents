"""Права пользователя для CLI и plan_joins_demo — standalone-аналог resolve_access.

V3/ДЗ-04: `resolve_access` (feat-005) — узел V4; CLI и demo-прогон читают те же
настройки напрямую под `agent_planner` (миграция 0002: SELECT на
`agent_permissions`/`agent_user_roles`). Deny-by-default: нет строк — пустая карта,
подграф/план не строится. Сырой SQL здесь — граница presentation-слоя, не новый
порт (D-032); FSM заменит это узлом resolve_access.
"""

from collections.abc import Iterable, Mapping
from typing import Any

import psycopg
from psycopg.rows import dict_row


class PermissionReadError(RuntimeError):
    """Права не прочитаны: CLI пропускает план/деградирует retrieval; demo — падает."""


def parse_permission_rows(rows: Iterable[Mapping[str, Any]]) -> dict[str, list[str]]:
    """Разбор строк настроек: `columns` — CSV-текст (миграция 0001).

    Одна таблица может встречаться в нескольких ролях — колонки складываются;
    пустой `columns` даёт пустой список (таблица известна, колонок нет).
    """
    permissions: dict[str, list[str]] = {}
    for row in rows:
        table = str(row["table_name"])
        columns = row["columns"] or ""
        parsed = [column.strip() for column in str(columns).split(",") if column.strip()]
        permissions.setdefault(table, []).extend(parsed)
    return permissions


def read_permissions(planner_dsn: str, user_id: str) -> dict[str, list[str]]:
    """Прочитать права пользователя из настроек (S00 контракт 3)."""
    try:
        with psycopg.connect(planner_dsn, row_factory=dict_row) as conn:
            rows = conn.execute(
                "SELECT p.table_name, p.columns FROM agent_permissions p "
                "JOIN agent_user_roles r ON r.role = p.role WHERE r.user_id = %s "
                "ORDER BY p.table_name",
                (user_id,),
            ).fetchall()
    except psycopg.Error as exc:
        raise PermissionReadError(f"права пользователя {user_id} не прочитаны: {exc}") from exc
    return parse_permission_rows(rows)
