"""Общая read-only преамбула PG-адаптеров бизнес-БД (S11008, D-068 R1c).

Единый второй замок read-only, `statement_timeout`, GUC-контекст RLS и
`prepare_threshold` для исполнения (`PostgresExecutor`) и EXPLAIN-оценки
(`PostgresQueryCostEstimator`): преамбула не дублируется и не разъезжается.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import psycopg
from psycopg import sql as pgsql
from psycopg.rows import dict_row

from text_to_sql_agent.application.ports.sql_executor import (
    CONNECT_TIMEOUT_S,
    SQLFailureClass,
)
from text_to_sql_agent.domain.entities import RunContext

DB_ERROR_MESSAGE_MAX_CHARS = 1200  # 300 резало LINE-контекст запроса и подсказку БД
# Явный пин порога psycopg (дефолт 5): ниже него драйвер уходит в simple
# protocol, и multi-command SQL не отвергается до исполнения (S13/S11008).
_PREPARE_THRESHOLD = 5


def classify_pg_error(exc: psycopg.Error) -> SQLFailureClass:
    """psycopg 3-иерархия → класс сбоя: от специфичных к общим (порядок важен).

    psycopg 3 отличен от psycopg 2: SyntaxError ⊂ ProgrammingError, а не
    SyntaxOrAccessError; ReadOnlySqlTransaction ⊂ InternalError, а не
    OperationalError — ветки проверены по фактическим MRO.
    """
    if isinstance(exc, psycopg.errors.QueryCanceled):
        return SQLFailureClass.TIMEOUT
    if isinstance(exc, psycopg.errors.ReadOnlySqlTransaction):
        return SQLFailureClass.READ_ONLY
    if isinstance(exc, psycopg.errors.InsufficientPrivilege):
        return SQLFailureClass.PERMISSION_DENIED
    if isinstance(exc, psycopg.errors.FeatureNotSupported):
        # writable CTE в подзапросе и т.п.: SQL не принят каналом — как синтаксис
        return SQLFailureClass.SYNTAX
    # Undefined* ⊂ ProgrammingError — раньше общей ветки: «объекта нет» —
    # семантика выборки (переписать по фактическим колонкам мира), не грамматика
    # (аудит 2026-11-23 A4/S33; регенерация при temperature 0 с прежним классом
    # SYNTAX повторяла тот же запрос детерминированно)
    if isinstance(
        exc,
        (
            psycopg.errors.UndefinedColumn,
            psycopg.errors.UndefinedTable,
            psycopg.errors.UndefinedFunction,
        ),
    ):
        return SQLFailureClass.SEMANTICS
    if isinstance(exc, psycopg.errors.ProgrammingError):
        return SQLFailureClass.SYNTAX
    if isinstance(exc, psycopg.OperationalError):
        return SQLFailureClass.CONNECTION
    return SQLFailureClass.UNKNOWN


def shorten_db_message(message: str) -> str:
    """Ограничить сообщение БД, сохранив LINE/HINT-контекст (S99041)."""
    message = " ".join(message.split())
    if len(message) <= DB_ERROR_MESSAGE_MAX_CHARS:
        return message
    return message[: DB_ERROR_MESSAGE_MAX_CHARS - 1] + "…"


def allowed_tables_value(scope: dict[str, Any] | None) -> str:
    """`ctx.scope` → значение `app.allowed_tables` для RLS-политики 0011.

    Формат — имена через запятую без пробелов: SQL-сторона (`string_to_array`)
    элементы не тримит, `' orders'` ≠ `'orders'` — пробел дал бы тихие 0 строк
    (canon-check S35 note). Имена — из проверенных прав (state.permissions), не
    из текста SQL. Отсутствующий/битый scope или пустой список → пустая строка:
    fail-closed (0 строк), не «всё разрешено» (S00-8). Имя с запятой/пробелом
    внутри отбрасывается (fail-closed): иначе один элемент стал бы двумя.
    """
    if not isinstance(scope, dict):
        return ""
    raw = scope.get("tables")
    if not isinstance(raw, (list, tuple, set, frozenset)):
        return ""
    names = {
        name.strip() for name in raw if isinstance(name, str) and name.strip() and "," not in name
    }
    return ",".join(sorted(names))


def wrap_select(sql: str, row_limit: int) -> str:
    """Обернуть SELECT внешним `LIMIT row_limit + 1` (общий сборщик S13/S11008).

    Нормализация: хвостовые `;` — пустые операторы, внутри подзапроса невалидны
    (LLM-выдача их регулярно вешает); это не правка текста запроса — срез
    только хвостовых разделителей (S13 ловушка 8).
    """
    normalized = sql.strip().rstrip(";").strip()
    return f"SELECT * FROM ({normalized}) AS q LIMIT {row_limit + 1}"


@contextmanager
def readonly_transaction(
    dsn: str, *, ctx: RunContext, statement_timeout_s: int
) -> Iterator[psycopg.Connection]:
    """Соединение read-only роли + `SET LOCAL` преамбула транзакции запроса.

    Второй замок read-only (`SET LOCAL transaction_read_only = on`) не зависит
    от дрейфа role-дефолта/смены DSN-роли; RLS-GUC выставляются utility-SET с
    `Literal` (не `set_config`, отозванным миграцией 0012).
    """
    with psycopg.connect(
        dsn,
        row_factory=dict_row,
        connect_timeout=CONNECT_TIMEOUT_S,
        # prepare=True ниже обязан уходить в extended protocol (multi-command
        # отвергнут до исполнения); prepare_threshold=None деградировал бы в
        # simple protocol молча — пин явно (ревью S13 Minor-2).
        prepare_threshold=_PREPARE_THRESHOLD,
    ) as conn:
        conn.execute(
            pgsql.SQL("SET LOCAL statement_timeout = {}").format(
                pgsql.Literal(f"{statement_timeout_s}s")
            )
        )
        conn.execute("SET LOCAL transaction_read_only = on")
        conn.execute(pgsql.SQL("SET LOCAL app.user_id = {}").format(pgsql.Literal(ctx.user_id)))
        conn.execute(pgsql.SQL("SET LOCAL app.trace_id = {}").format(pgsql.Literal(ctx.trace_id)))
        conn.execute(
            pgsql.SQL("SET LOCAL app.allowed_tables = {}").format(
                pgsql.Literal(allowed_tables_value(ctx.scope))
            )
        )
        yield conn
