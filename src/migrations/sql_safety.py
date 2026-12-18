"""Безопасная сборка SQL-фрагментов для baseline-миграций (S11002).

Пароль роли приходит из `.env` и вставляется в `DO $$ ... $$`: если пароль
содержит `$$`, dollar-quote закрывается раньше времени и ломает/инъецирует
тело блока. `dollar_quote` выбирает тег `$q$`/`$q1$`/..., которого нет в
теле, и только экранирует одинарные кавычки литералом.
"""

from __future__ import annotations

_BASE_TAG = "q"


def dollar_quote(body: str) -> str:
    """Обернуть тело в dollar-quote с тегом, отсутствующим в теле."""
    tag = _BASE_TAG
    suffix = 0
    while f"${tag}$" in body:
        suffix += 1
        tag = f"{_BASE_TAG}{suffix}"
    return f"${tag}${body}${tag}$"


def sql_string_literal(value: str) -> str:
    """Экранирование строкового литерала PostgreSQL (single-quote)."""
    return "'" + value.replace("'", "''") + "'"
