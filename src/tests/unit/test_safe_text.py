"""Юнит-тесты общего санитайзера бизнес-текста (S11012)."""

from __future__ import annotations

from text_to_sql_agent.application.services.safe_text import (
    contains_internal_marker,
    sanitize_visible_text,
)


def test_sanitize_separates_glued_digits_words_and_bullets() -> None:
    # S11012/q8: модель склеила «45Итого» и «117•» — ответ читается и
    # размечается (regex-паттерны mini-eval/word-boundary) только после разделения.
    cleaned = sanitize_visible_text("заказов 45Итого за год• Сентябрь — 117• Октябрь")
    assert cleaned == "заказов 45 Итого за год • Сентябрь — 117 • Октябрь"
    assert "45" in cleaned.split()
    assert contains_internal_marker("Через execute_query получено 2 строки.") is True
    assert contains_internal_marker("Итог по заказам получен.") is False
