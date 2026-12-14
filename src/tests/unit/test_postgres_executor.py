"""Юнит-тесты классификатора ошибок адаптера (S13, ревью I3): чистая функция без БД.

Каждый класс сбоя должен резолвиться по фактическим MRO psycopg 3 — ветки
READ_ONLY/CONNECTION не исполнялись интеграционными тестами напрямую.
"""

import psycopg
import pytest

from text_to_sql_agent.application.ports.sql_executor import SQLFailureClass
from text_to_sql_agent.infrastructure.persistence.postgres_executor import (
    _DB_ERROR_MESSAGE_MAX_CHARS,
    _classify,
    _shorten,
)


@pytest.mark.parametrize(
    ("exception", "expected"),
    [
        (psycopg.errors.QueryCanceled("timeout"), SQLFailureClass.TIMEOUT),
        (psycopg.errors.ReadOnlySqlTransaction("read-only"), SQLFailureClass.READ_ONLY),
        (psycopg.errors.InsufficientPrivilege("denied"), SQLFailureClass.PERMISSION_DENIED),
        (psycopg.errors.FeatureNotSupported("unsupported"), SQLFailureClass.SYNTAX),
        (psycopg.errors.SyntaxError("bad grammar"), SQLFailureClass.SYNTAX),
        (psycopg.errors.UndefinedTable("no table"), SQLFailureClass.SYNTAX),
        (psycopg.errors.ProgrammingError("program"), SQLFailureClass.SYNTAX),
        (psycopg.OperationalError("connection"), SQLFailureClass.CONNECTION),
        (psycopg.DataError("data"), SQLFailureClass.UNKNOWN),
    ],
)
def test_classify_by_psycopg_mro(exception: psycopg.Error, expected: SQLFailureClass) -> None:
    assert _classify(exception) == expected


def test_shorten_keeps_postgres_line_context_and_hint() -> None:
    """S99041: ошибка БД не обрезается на 300 символах — LINE/позиция и хвост
    сообщения доходят до diagnose/retry (q10: «WHERE (SUM(CASE W…» теряло хвост)."""
    message = (
        "aggregate functions are not allowed in WHERE\nLINE 1: "
        + (
            "SELECT campaigns.name FROM orders INNER JOIN campaigns "
            "ON orders.campaign_id = campaigns.campaign_id "
        )
        * 3
        + "WHERE (SUM(CASE WHEN orders.status IN ('paid', 'shipped') THEN 1 ELSE 0 END) = 0)\n"
        "HINT: use HAVING"
    )
    shortened = _shorten(message)
    assert len(shortened) > 300
    assert shortened.endswith("HINT: use HAVING")
    huge = "x" * (_DB_ERROR_MESSAGE_MAX_CHARS * 2)
    assert len(_shorten(huge)) == _DB_ERROR_MESSAGE_MAX_CHARS
    assert _shorten(huge).endswith("…")
