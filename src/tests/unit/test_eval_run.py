"""Юнит-тесты раннера eval-сета (S55/feat-032): нормализация trace_id.

Регрессия живого прогона 2026-12-04: `trace_missing=29` при заполненной БД —
FSM кладёт `uuid4().hex` (без дефисов), читатель отдаёт канонический `str(UUID)`,
прямой lookup по исходной строке не находил метрики.
"""

import pytest

from apps.eval_dataset import EvalQuestion
from apps.eval_run import _error_text, _run_question, _trace_key, _trace_metrics
from text_to_sql_agent.application.ports.eval_metrics import TraceMetricsRecord

_HEX = "60786e66a1654b6dba492ed65d44a7bc"
_CANON = "60786e66-a165-4b6d-ba49-2ed65d44a7bc"


@pytest.mark.parametrize("trace_id", [_HEX, _CANON, _HEX.upper()])
def test_hex_and_canonical_forms_share_key(trace_id: str) -> None:
    assert _trace_key(trace_id) == _CANON


@pytest.mark.parametrize("trace_id", [None, "", "not-a-uuid"])
def test_missing_or_invalid_id_is_not_canonicalized(trace_id: str | None) -> None:
    expected = trace_id or ""
    assert _trace_key(trace_id) == expected


def test_trace_metrics_lookup_finds_canonical_record_by_state_hex() -> None:
    """Регрессия C2: lookup обязан нормализовать, иначе метрики снова теряются."""
    record = TraceMetricsRecord(
        trace_id=_CANON,
        status="ok",
        latency_ms=42,
        ttft_ms=None,
        cost_rub=0.0,
        truncated=False,
    )
    metrics = _trace_metrics({_CANON: record}, _HEX)
    assert metrics is not None
    assert metrics.latency_ms == 42


def test_trace_metrics_lookup_missing_returns_none() -> None:
    assert _trace_metrics({}, _HEX) is None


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


def test_error_text_keeps_first_line_and_limit() -> None:
    """Заявленная гарантия «отчёт без PII»: без хвоста SQL и с усечением."""
    text = _error_text(ValueError("первая строка\nSELECT * FROM orders"))
    assert "SELECT" not in text
    assert text.startswith("ValueError: первая строка")
    assert len(_error_text(ValueError("x" * 500))) == 200


class _PausedResult:
    """FSMResult-подобный результат: пауза → resume тем же thread_id."""

    def __init__(
        self,
        *,
        outcome: str | None,
        state: dict,
        thread_id: str = "thread-1",
        clarify_question: str | None = None,
    ) -> None:
        self.outcome = outcome
        self.state = state
        self.thread_id = thread_id
        self._clarify_question = clarify_question

    @property
    def paused(self) -> bool:
        return self.outcome is None

    @property
    def clarify_question(self) -> str | None:
        return self._clarify_question

    @property
    def answer(self) -> dict | None:
        return self.state.get("final_answer")


class _ClarifyAnswer:
    """Fake AnswerQuestion: первый запуск — пауза, ответы резюмируют прогон."""

    def __init__(self, scripted_answers: list[str]) -> None:
        self._scripted_answers = scripted_answers
        self.resume_calls: list[tuple[str, str, str | None]] = []

    def run(self, question: str, *, user_id: str) -> _PausedResult:
        return _PausedResult(
            outcome=None,
            state={
                "clarify_question": "Уточните период?",
                "trace_id": _HEX,
                "rewritten_question": question,
            },
            clarify_question="Уточните период?",
        )

    def resume(self, answer: str, *, thread_id: str, question: str | None = None) -> _PausedResult:
        self.resume_calls.append((answer, thread_id, question))
        if len(self.resume_calls) < len(self._scripted_answers):
            return _PausedResult(
                outcome=None,
                state={
                    "clarify_question": "Уточните ещё?",
                    "trace_id": _HEX,
                    "rewritten_question": question,
                },
                clarify_question="Уточните ещё?",
            )
        return _PausedResult(
            outcome="done",
            state={
                "trace_id": _HEX,
                "sql": "SELECT count(*) AS orders_count FROM orders LIMIT 1000",
                "rows": [{"orders_count": 400}],
                "final_answer": {"text": "Всего 400 заказов."},
            },
        )


def test_clarify_answers_resume_same_thread_in_order() -> None:
    answers = ["За весь доступный период.", "Считать все заказы."]
    answer_fake = _ClarifyAnswer(answers)
    question = EvalQuestion(
        id="q-clarify",
        user="u_logist",
        question="Сколько заказов?",
        scene="scene1",
        tables=[("public", "orders")],
        gold_sql="SELECT count(*) AS orders_count FROM orders",
        clarify_answers=answers,
    )
    run = _run_question(_Container(_OkAuth(), answer_fake), question, "tok")
    assert run.fatal is False
    assert run.outcome == "done"
    assert run.sql == "SELECT count(*) AS orders_count FROM orders LIMIT 1000"
    assert answer_fake.resume_calls == [
        ("За весь доступный период.", "thread-1", "Сколько заказов?"),
        ("Считать все заказы.", "thread-1", "Сколько заказов?"),
    ]


def test_without_clarify_answers_pause_stays_clarification() -> None:
    answer_fake = _ClarifyAnswer([])
    run = _run_question(_Container(_OkAuth(), answer_fake), _question(), "tok")
    assert run.outcome == "clarification"
    assert answer_fake.resume_calls == []


def test_exhausted_clarify_answers_leave_pause_as_clarification() -> None:
    """Ответы фикстуры кончились, а прогон всё ещё на паузе → clarification."""
    answer_fake = _ClarifyAnswer(["первый", "второй"])
    question = EvalQuestion(
        id="q-exhausted",
        user="u_logist",
        question="Сколько заказов?",
        scene="scene1",
        tables=[("public", "orders")],
        gold_sql="SELECT count(*) FROM orders",
        clarify_answers=["единственный ответ"],
    )
    run = _run_question(_Container(_OkAuth(), answer_fake), question, "tok")
    assert run.fatal is False
    assert run.outcome == "clarification"
    assert answer_fake.resume_calls == [("единственный ответ", "thread-1", "Сколько заказов?")]


class _TerminalAnswer:
    """Первый run сразу терминальный: при наличии ответов resume не зовётся."""

    def run(self, question: str, *, user_id: str) -> _PausedResult:
        return _PausedResult(
            outcome="done",
            state={
                "trace_id": _HEX,
                "sql": "SELECT count(*) AS orders_count FROM orders",
                "rows": [{"orders_count": 1}],
            },
        )

    def resume(self, answer: str, *, thread_id: str, question: str | None = None) -> _PausedResult:
        raise AssertionError("resume не должен вызываться для терминального прогона")


def test_terminal_first_run_does_not_resume() -> None:
    question = _question().model_copy(update={"clarify_answers": ["ответ"]})
    run = _run_question(_Container(_OkAuth(), _TerminalAnswer()), question, "tok")
    assert run.fatal is False
    assert run.outcome == "done"


class _BrokenResume(_ClarifyAnswer):
    def resume(self, answer: str, *, thread_id: str, question: str | None = None) -> _PausedResult:
        raise RuntimeError("сбой resume")


def test_resume_crash_is_fatal_case() -> None:
    question = _question().model_copy(update={"clarify_answers": ["ответ"]})
    run = _run_question(_Container(_OkAuth(), _BrokenResume(["ответ"])), question, "tok")
    assert run.fatal is True
    assert "RuntimeError" in run.error
