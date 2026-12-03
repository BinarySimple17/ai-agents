"""Юнит-тесты guardrails времени выполнения (S51/feat-028; security §3).

I1/I2 — чистая логика `infrastructure/guardrails`; rate limit — на управляемых
часах, без сна и инфры (S00 правило 7).
"""

import pytest

from text_to_sql_agent.infrastructure.guardrails.input_guard import InputGuard, sanitize_text
from text_to_sql_agent.infrastructure.guardrails.rate_limiter import UserRateLimiter

_ZERO_WIDTH = "\u200b"
_BIDI = "\u202e"
_COMBINING_ACUTE = "\u0301"


class _Clock:
    """Управляемые монотонные часы: тест не спит."""

    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


# --- I2: санитайзер ---


def test_sanitizer_removes_zero_width_and_bidi() -> None:
    assert sanitize_text(f"во{_ZERO_WIDTH}прос{_BIDI}!") == "вопрос!"


def test_sanitizer_removes_control_chars_but_keeps_separators() -> None:
    assert sanitize_text("a\tb\nc\rd\x00\x1f\x7f") == "a\tb\nc\rd"


def test_sanitizer_keeps_combining_acute() -> None:
    # U+0301 — рабочий инструмент retrieval-нормализации S26, не «скрытый» символ.
    stressed = f"е{_COMBINING_ACUTE}"
    assert sanitize_text(stressed) == stressed


def test_sanitizer_removes_lrm_and_tag_chars() -> None:
    hidden = "\u200e\u061c\U000e0020"
    assert sanitize_text(f"x{hidden}y") == "xy"


# --- I1: длина ---


def test_limit_counts_code_points_not_bytes() -> None:
    guard = InputGuard(max_chars=8000)
    cyrillic = "я" * 8000  # 16 000 байт, но 8000 кодовых точек
    assert guard.within_limit(cyrillic)
    assert not guard.within_limit(cyrillic + "я")


def test_limit_is_measured_after_sanitizing() -> None:
    guard = InputGuard(max_chars=8000)
    raw = "я" * 7995 + _ZERO_WIDTH * 10  # 8005 код-точек до очистки
    assert guard.within_limit(sanitize_text(raw))


# --- rate limit ---


def test_burst_allows_capacity_then_retry_after() -> None:
    clock = _Clock()
    limiter = UserRateLimiter(per_minute=2, clock=clock)
    assert limiter.acquire("u_analyst") is None
    assert limiter.acquire("u_analyst") is None
    assert limiter.acquire("u_analyst") == 30  # 1 токен / (2/60 в секунду)


def test_refill_restores_token() -> None:
    clock = _Clock()
    limiter = UserRateLimiter(per_minute=2, clock=clock)
    assert limiter.acquire("u_analyst") is None
    assert limiter.acquire("u_analyst") is None
    clock.advance(30.0)
    assert limiter.acquire("u_analyst") is None


def test_other_user_is_not_affected() -> None:
    clock = _Clock()
    limiter = UserRateLimiter(per_minute=1, clock=clock)
    assert limiter.acquire("u_analyst") is None
    assert limiter.acquire("u_analyst") == 60
    assert limiter.acquire("u_logist") is None


def test_retry_after_is_at_least_one_second() -> None:
    clock = _Clock()
    limiter = UserRateLimiter(per_minute=600, clock=clock)  # 10 токенов/с
    for _ in range(600):
        assert limiter.acquire("u_analyst") is None
    assert limiter.acquire("u_analyst") == 1


def test_max_buckets_bounds_untrusted_keys() -> None:
    """I-3 ревью S53: ключи из недоверенной формы не копятся без границы (FIFO)."""
    clock = _Clock()
    limiter = UserRateLimiter(per_minute=1, clock=clock, max_buckets=2)
    assert limiter.acquire("u_one") is None  # бакет u_one исчерпан (per_minute=1)
    assert limiter.acquire("u_two") is None
    assert limiter.acquire("u_three") is None  # вытесняет старейший — u_one
    assert len(limiter._buckets) == 2  # noqa: SLF001 — инвариант памяти и есть предмет
    # u_one вытеснен: повтор — свежий бакет (полная ёмкость) → None; без
    # вытеснения он вернул бы Retry-After (бакет исчерпан).
    assert limiter.acquire("u_one") is None


def test_max_buckets_validation() -> None:
    with pytest.raises(ValueError, match="max_buckets"):
        UserRateLimiter(per_minute=1, max_buckets=0)
