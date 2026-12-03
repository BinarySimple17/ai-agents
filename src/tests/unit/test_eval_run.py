"""Юнит-тесты раннера eval-сета (S55/feat-032): нормализация trace_id.

Регрессия живого прогона 2026-12-04: `trace_missing=29` при заполненной БД —
FSM кладёт `uuid4().hex` (без дефисов), читатель отдаёт канонический `str(UUID)`,
прямой lookup по исходной строке не находил метрики.
"""

import pytest

from apps.eval_dataset import EvalQuestion
from apps.eval_run import _run_question, _trace_key

_HEX = "60786e66a1654b6dba492ed65d44a7bc"
_CANON = "60786e66-a165-4b6d-ba49-2ed65d44a7bc"


@pytest.mark.parametrize("trace_id", [_HEX, _CANON, _HEX.upper()])
def test_hex_and_canonical_forms_share_key(trace_id: str) -> None:
    assert _trace_key(trace_id) == _CANON


@pytest.mark.parametrize("trace_id", [None, "", "not-a-uuid"])
def test_missing_or_invalid_id_is_not_canonicalized(trace_id: str | None) -> None:
    expected = trace_id or ""
    assert _trace_key(trace_id) == expected


class _BrokenAuth:
    def verify(self, token: str) -> str:
        raise ValueError("битый токен")


class _BrokenAnswer:
    def run(self, question: str, *, user_id: str) -> None:
        raise RuntimeError("сбой прогона")


class _OkAuth:
    def verify(self, token: str) -> str:
        return "u_logist"


class _Container:
    """Минимальный контейнер: только точки, которые трогает `_run_question`."""

    def __init__(self, auth: object, answer: object) -> None:
        self.auth_provider = auth
        self.answer_question = answer


def _question() -> EvalQuestion:
    return EvalQuestion(
        id="q01",
        user="u_logist",
        question="Сколько заказов?",
        scene="scene1",
        tables=[("public", "orders")],
        gold_sql="SELECT 1",
    )


def test_answer_crash_is_fatal_not_fatal_for_the_set() -> None:
    """Регрессия I3 ревью S55: crash одного вопроса → fatal-кейс, не исключение."""
    run = _run_question(_Container(_OkAuth(), _BrokenAnswer()), _question(), "tok")
    assert run.fatal is True
    assert run.user_id == "u_logist"
    assert "RuntimeError" in run.error


def test_identity_verification_crash_is_fatal_case() -> None:
    run = _run_question(_Container(_BrokenAuth(), _BrokenAnswer()), _question(), "tok")
    assert run.fatal is True
    assert run.user_id == "u_logist"
    assert "ValueError" in run.error
