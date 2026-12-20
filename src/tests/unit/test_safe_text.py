"""Юнит-тесты общего санитайзера бизнес-текста (S11012)."""

from __future__ import annotations

from text_to_sql_agent.application.services.safe_text import (
    contains_internal_marker,
    normalize_visible_text,
    sanitize_visible_text,
)


def test_normalize_keeps_tokens_and_sanitize_only_splits_glued_words_bullets() -> None:
    # Проверка до разделения: схема/коды с цифрами остаются единым токеном,
    # чтобы guard схемных имён и бизнес-токены (B2B, KPI2024) не ломались.
    raw = "Таблица events2024, B2B и KPI2024 — \x1b[31m45Итого\x1b[0m 117•Сентябрь"
    assert normalize_visible_text(raw) == (
        "Таблица events2024, B2B и KPI2024 — 45Итого 117•Сентябрь"
    )
    cleaned = sanitize_visible_text(raw)
    assert cleaned == "Таблица events2024, B2B и KPI2024 — 45 Итого 117 • Сентябрь"
    assert "events2024" in cleaned and "B2B" in cleaned and "KPI2024" in cleaned
    assert "45" in cleaned.split()
    assert contains_internal_marker("Через execute_query получено 2 строки.") is True
    assert contains_internal_marker("Итог по заказам получен.") is False


def test_sanitize_splits_english_glued_tokens_and_keeps_codes() -> None:
    # BL-110: английские склеенные токены разделяются, коды/схемные имена целы.
    raw = "45Total 117Orders B2B KPI2024 events2024 3D"
    assert sanitize_visible_text(raw) == ("45 Total 117 Orders B2B KPI2024 events2024 3D")
