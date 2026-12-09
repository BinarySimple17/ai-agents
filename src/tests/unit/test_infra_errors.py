"""Единый хелпер усечения текста стыков (BL-094: одна копия вместо четырёх)."""

import pytest

from text_to_sql_agent.infrastructure.errors import MESSAGE_MAX_CHARS, shorten_message


def test_shorten_message_collapses_whitespace() -> None:
    assert shorten_message("a\n  b\t c") == "a b c"


def test_shorten_message_keeps_short_text_intact() -> None:
    exact = "x" * MESSAGE_MAX_CHARS
    assert shorten_message(exact) == exact


def test_shorten_message_truncates_to_limit_with_ellipsis() -> None:
    result = shorten_message("x" * (MESSAGE_MAX_CHARS + 50))
    assert len(result) == MESSAGE_MAX_CHARS
    assert result.endswith("…")


def test_shorten_message_accepts_separate_policy_limit() -> None:
    """Review S87 M4: лимит сэмпла вопроса — своя ручка, а не глобальная."""
    assert shorten_message("abcdef", max_chars=4) == "abc…"


def test_shorten_message_rejects_degenerate_limit() -> None:
    """Review S87 M2: max_chars < 2 удлинял бы текст — guard, а не тихое усечение."""
    with pytest.raises(ValueError):
        shorten_message("abcdef", max_chars=1)
