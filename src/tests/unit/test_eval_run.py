"""Юнит-тесты раннера eval-сета (S55/feat-032; S11011 — целевой адаптер).

Проверяется: чтение целевого `state["solve"]` (`SolveArtifact`/`QueryPlan`/
`SolveFinal`/`SolveCounters`/`final_answer`), zero-edge план ≠ отсутствие плана,
SQL/flags/счётчики/`clarify_rounds` без возврата V5-полей, clarify-паузы и
resume того же thread_id, состояние `degrade`/`budget_stop` и exception-fallback
(счётчики n/a, не 0), eval-only захват строк по `(trace_id, execution.sql)`
одноразово, промах/stale/рассогласование → `indeterminate`, gold не
записывается и не переисполняет SQL агента, нормализация trace_id.
"""

import pytest

from apps.eval_dataset import EvalQuestion
from apps.eval_report import INDETERMINATE, PASS
from apps.eval_run import (
    _error_text,
    _negative_case,
    _plan_fields,
    _positive_case,
    _run_question,
    _trace_key,
    _trace_metrics,
)
from text_to_sql_agent.application.ports.eval_metrics import TraceMetricsRecord
from text_to_sql_agent.application.ports.sql_executor import QueryRequest, QueryResult
from text_to_sql_agent.application.services.initial_state import initial_state
from text_to_sql_agent.domain.entities import RunContext
from text_to_sql_agent.domain.join_plan import JoinPlan, JoinPlanEdge
from text_to_sql_agent.domain.query_plan import QueryPlan
from text_to_sql_agent.domain.result_compact import ResultCompact
from text_to_sql_agent.domain.solve import (
    SolveArtifact,
    SolveCounters,
    SolveFinal,
    SolveState,
    SolveStatus,
)
from text_to_sql_agent.infrastructure.observability.recording_executor import (
    RecordingSQLExecutor,
)

_HEX = "60786e66a1654b6dba492ed65d44a7bc"
_CANON = "60786e66-a165-4b6d-ba49-2ed65d44a7bc"
_AGENT_SQL = "SELECT count(*) AS orders_count FROM orders LIMIT 1000"
_GOLD_SQL = "SELECT count(*) AS orders_count FROM orders"
_UNSET = object()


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


class _OkAuth:
    def verify(self, token: str) -> str:
        return "u_logist"


class _BrokenAnswer:
    def run(self, question: str, *, user_id: str) -> None:
        raise RuntimeError("сбой прогона")


class _Container:
    """Минимальный контейнер: только точки, которые трогает раннер."""

    def __init__(self, auth: object, answer: object, executor: object | None = None) -> None:
        self.auth_provider = auth
        self.answer_question = answer
        self.executor = executor


def _question(**overrides: object) -> EvalQuestion:
    base: dict[str, object] = {
        "id": "q01",
        "user": "u_logist",
        "question": "Сколько заказов?",
        "scene": "scene1",
        "tables": [("public", "orders")],
        "gold_sql": _GOLD_SQL,
    }
    base.update(overrides)
    return EvalQuestion(**base)  # type: ignore[arg-type]


def _join_plan(tables: tuple[str, ...], edge_ids: tuple[str, ...]) -> JoinPlan:
    edges = [
        JoinPlanEdge(
            rel_id=rel_id,
            from_table=tables[0],
            to_table=tables[-1],
            from_columns=("id",),
            to_columns=("id",),
            join_type="inner",
        )
        for rel_id in edge_ids
    ]
    return JoinPlan(tables=list(tables), edges=edges, graph_version=1)


def _done_state(
    *,
    sql: str = _AGENT_SQL,
    tables: tuple[str, ...] = ("orders",),
    edge_ids: tuple[str, ...] = (),
    row_count: int = 1,
    truncated: bool = False,
    counters: SolveCounters | None = None,
    clarify_rounds: int = 1,
    trace_id: str | None = _HEX,
    answer_sql: object = _UNSET,
    state_sql: object = _UNSET,
    include_execution: bool = True,
    as_dict: bool = False,
    answer_text: str = "Всего 1 заказ.",
) -> dict[str, object]:
    query_plan = QueryPlan(join_plan=_join_plan(tables, edge_ids))
    compact = ResultCompact(row_count=row_count, truncated=truncated)
    if include_execution:
        artifact = SolveArtifact().with_execution(
            sql,
            query_plan=query_plan,
            row_count=row_count,
            truncated=truncated,
            compact=compact,
        )
    else:
        artifact = SolveArtifact().with_validation(sql, query_plan=query_plan)
    final = SolveFinal(
        summary="Готово.",
        sql=sql,
        row_count=row_count,
        truncated=truncated,
        incomplete=truncated,
    )
    solve = SolveState(
        artifact=artifact,
        final=final,
        counters=counters
        or SolveCounters(steps=3, llm_calls=3, tool_calls=2, m1_failures=0, sql_failures=1),
        status=SolveStatus.FINISH,
    )
    actual_answer_sql = sql if answer_sql is _UNSET else answer_sql
    actual_state_sql = sql if state_sql is _UNSET else state_sql
    answer = {
        "text": answer_text,
        "sql": actual_answer_sql,
        "assumptions": [],
        "usage_notes": [],
        "row_count": row_count,
        "truncated": truncated,
        "approximate": False,
        "incomplete": truncated,
        "cost_rub": 0.12,
        "cause": None,
        "has_variant": False,
    }
    return {
        "trace_id": trace_id,
        "solve": solve.model_dump() if as_dict else solve,
        "final_answer": answer,
        "sql": actual_state_sql,
        "clarify_rounds": clarify_rounds,
    }


def _terminal_state(
    outcome: str,
    *,
    incomplete: bool,
    counters: SolveCounters | None = None,
    clarify_rounds: int = 0,
    trace_id: str | None = _HEX,
) -> dict[str, object]:
    status = SolveStatus.BUDGET_STOP if outcome == "budget_stop" else SolveStatus.DEGRADE
    solve = SolveState(
        counters=counters
        or SolveCounters(steps=7, llm_calls=7, tool_calls=5, m1_failures=1, sql_failures=2),
        status=status,
    )
    answer = {
        "text": "Не удалось завершить анализ.",
        "sql": None,
        "assumptions": [],
        "usage_notes": [],
        "row_count": 0,
        "truncated": False,
        "approximate": False,
        "incomplete": incomplete,
        "cost_rub": 0.5,
        "cause": "budget" if outcome == "budget_stop" else "technical",
        "has_variant": False,
    }
    return {
        "trace_id": trace_id,
        "solve": solve,
        "final_answer": answer,
        "clarify_rounds": clarify_rounds,
    }


def _fallback_state(outcome: str, *, incomplete: bool) -> dict[str, object]:
    """Реальный exception-fallback `AnswerQuestion`: `initial_state` с пустым `SolveState`."""
    state = dict(initial_state("Сколько заказов?", "u_logist"))
    state.update(
        {
            "outcome": outcome,
            "error": {"class": "LLMProviderError", "message": "шлюз недоступен"},
            "incomplete": incomplete,
        }
    )
    return state


class _PausedResult:
    """FSMResult-подобный результат: пауза → resume тем же thread_id."""

    def __init__(
        self,
        *,
        outcome: str | None,
        state: dict[str, object],
        thread_id: str = "thread-1",
    ) -> None:
        self.outcome = outcome
        self.state = state
        self.thread_id = thread_id

    @property
    def paused(self) -> bool:
        return self.outcome is None

    @property
    def clarify_question(self) -> str | None:
        value = self.state.get("clarify_question")
        return value if isinstance(value, str) else None

    @property
    def answer(self) -> dict[str, object] | None:
        value = self.state.get("final_answer")
        return value if isinstance(value, dict) else None


class _AnswerStub:
    """Fake AnswerQuestion: отдаёт заранее заданные результаты run/resume."""

    def __init__(
        self,
        results: list[_PausedResult],
        *,
        executor: object | None = None,
        agent_sql: str | None = None,
        trace_id: str = _HEX,
    ) -> None:
        self._results = list(results)
        self._executor = executor
        self._agent_sql = agent_sql
        self._trace_id = trace_id
        self.resume_calls: list[tuple[str, str, str | None]] = []

    def run(self, question: str, *, user_id: str) -> _PausedResult:
        if self._executor is not None and self._agent_sql:
            self._executor.execute(  # type: ignore[attr-defined]
                QueryRequest(kind="sql", sql=self._agent_sql),
                ctx=RunContext(trace_id=self._trace_id, user_id=user_id),
            )
        return self._results.pop(0)

    def resume(self, answer: str, *, thread_id: str, question: str | None = None) -> _PausedResult:
        self.resume_calls.append((answer, thread_id, question))
        if self._executor is not None and self._agent_sql:
            self._executor.execute(  # type: ignore[attr-defined]
                QueryRequest(kind="sql", sql=self._agent_sql),
                ctx=RunContext(trace_id=self._trace_id, user_id="u_logist"),
            )
        return self._results.pop(0)


class _FakeExecutor:
    """Исполнитель-словарь SQL → QueryResult/исключение (без БД)."""

    def __init__(self, mapping: dict[str, QueryResult | Exception]) -> None:
        self._mapping = mapping
        self.calls: list[tuple[str, str, str]] = []

    def execute(self, request: QueryRequest, *, ctx: RunContext) -> QueryResult:
        self.calls.append((request.sql, ctx.trace_id, ctx.user_id))
        outcome = self._mapping[request.sql]
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def _rows_result(rows: list[dict], *, truncated: bool = False) -> QueryResult:
    columns = list(rows[0].keys()) if rows else ["orders_count"]
    return QueryResult(columns=columns, rows=rows, row_count=len(rows), truncated=truncated)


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


def test_adapter_reads_target_solve_state_and_counters() -> None:
    state = _done_state(
        tables=("orders", "customers"),
        edge_ids=("rel_orders_customers",),
        clarify_rounds=2,
    )
    answer = _AnswerStub([_PausedResult(outcome="done", state=state)])
    run = _run_question(_Container(_OkAuth(), answer), _question(), "tok")
    assert run.fatal is False
    assert run.outcome == "done"
    assert run.sql == _AGENT_SQL
    assert run.plan_tables == ("orders", "customers")
    assert run.edge_ids == ("rel_orders_customers",)
    assert run.truncated is False
    assert run.integrity_error == ""
    assert run.react is not None
    assert run.react.steps == 3
    assert run.react.llm_calls == 3
    assert run.react.tool_calls == 2
    assert run.react.m1_failures == 0
    assert run.react.sql_failures == 1
    assert run.react.clarify_rounds == 2
    assert run.react.incomplete is False
    assert run.execution_row_count == 1
    assert run.execution_truncated is False


def test_adapter_reads_serialized_solve_dict_from_checkpoint() -> None:
    state = _done_state(as_dict=True)
    answer = _AnswerStub([_PausedResult(outcome="done", state=state)])
    run = _run_question(_Container(_OkAuth(), answer), _question(), "tok")
    assert run.fatal is False
    assert run.outcome == "done"
    assert run.sql == _AGENT_SQL
    assert run.plan_tables == ("orders",)
    assert run.edge_ids == ()
    assert run.react is not None and run.react.steps == 3


def test_zero_edge_plan_is_not_missing_plan() -> None:
    zero_edge = _done_state(tables=("orders",), edge_ids=())
    missing = _done_state(include_execution=False)
    # include_execution=False всё ещё несёт artifact с планом; отсутствие — без solve.
    no_solve: dict[str, object] = {"trace_id": _HEX, "final_answer": None}
    answer = _AnswerStub(
        [
            _PausedResult(outcome="done", state=zero_edge),
            _PausedResult(outcome="done", state=missing),
            _PausedResult(outcome="done", state=no_solve),
        ]
    )
    container = _Container(_OkAuth(), answer)
    zero = _run_question(container, _question(), "tok")
    assert (zero.plan_tables, zero.edge_ids) == (("orders",), ())
    planned = _run_question(container, _question(), "tok")
    assert planned.plan_tables == ("orders",)
    absent = _run_question(container, _question(), "tok")
    assert (absent.plan_tables, absent.edge_ids) == ((), ())
    assert _plan_fields(None) == ((), ())


def test_truncated_flag_comes_from_execution_and_marks_incomplete() -> None:
    state = _done_state(row_count=1000, truncated=True)
    answer = _AnswerStub([_PausedResult(outcome="done", state=state)])
    run = _run_question(_Container(_OkAuth(), answer), _question(), "tok")
    assert run.truncated is True
    assert run.execution_truncated is True
    assert run.react is not None
    assert run.react.truncated is True
    assert run.react.incomplete is True


def test_inconsistent_done_artifact_sets_integrity_error() -> None:
    state = _done_state(answer_sql="SELECT 1")
    answer = _AnswerStub([_PausedResult(outcome="done", state=state)])
    run = _run_question(_Container(_OkAuth(), answer), _question(), "tok")
    assert "расходятся" in run.integrity_error
    case = _positive_case(
        _Container(_OkAuth(), answer, executor=_FakeExecutor({})),
        run,
        trace=None,
        rights_tables=["orders"],
    )
    assert case.verification == "fail"
    assert "несогласованный артефакт" in case.reason


def test_terminal_degrade_with_execution_artifacts_has_no_integrity_error() -> None:
    plan = QueryPlan(join_plan=_join_plan(("orders",), ()))
    artifact = SolveArtifact().with_execution(
        _AGENT_SQL,
        query_plan=plan,
        row_count=5,
        truncated=False,
        compact=ResultCompact(row_count=5, truncated=False),
    )
    solve = SolveState(
        artifact=artifact,
        counters=SolveCounters(steps=4, llm_calls=4, tool_calls=3, m1_failures=1, sql_failures=0),
        status=SolveStatus.DEGRADE,
    )
    state: dict[str, object] = {
        "trace_id": _HEX,
        "solve": solve,
        "final_answer": {
            "text": "Не удалось завершить анализ.",
            "sql": None,
            "assumptions": [],
            "usage_notes": [],
            "row_count": 0,
            "truncated": False,
            "approximate": False,
            "incomplete": False,
            "cost_rub": 0.2,
            "cause": "technical",
            "has_variant": False,
        },
        "clarify_rounds": 0,
    }
    answer = _AnswerStub([_PausedResult(outcome="degrade", state=state)])
    run = _run_question(_Container(_OkAuth(), answer), _question(), "tok")
    assert run.outcome == "degrade"
    assert run.integrity_error == ""
    case = _positive_case(
        _Container(_OkAuth(), answer, executor=_FakeExecutor({})),
        run,
        trace=None,
        rights_tables=["orders"],
    )
    assert case.verification == "fail"
    assert "degrade" in case.reason
    assert "несогласованный артефакт" not in case.reason


def test_done_without_execution_sets_integrity_error() -> None:
    state = _done_state(include_execution=False)
    answer = _AnswerStub([_PausedResult(outcome="done", state=state)])
    run = _run_question(_Container(_OkAuth(), answer), _question(), "tok")
    assert "done без факта исполнения" in run.integrity_error


def test_positive_case_verifies_via_capture_and_does_not_record_gold() -> None:
    executor = _FakeExecutor(
        {
            _AGENT_SQL: _rows_result([{"orders_count": 1}]),
            _GOLD_SQL: _rows_result([{"orders_count": 1}]),
        }
    )
    recorder = RecordingSQLExecutor(executor)
    state = _done_state()
    answer = _AnswerStub(
        [_PausedResult(outcome="done", state=state)],
        executor=recorder,
        agent_sql=_AGENT_SQL,
        trace_id=_HEX,
    )
    container = _Container(_OkAuth(), answer, executor=recorder)
    run = _run_question(container, _question(), "tok", recorder=recorder)
    assert run.fatal is False
    case = _positive_case(container, run, trace=None, rights_tables=["orders"], recorder=recorder)
    assert case.verification == PASS, case.reason
    # Агент исполнен один раз (в окне capture), gold — один раз (вне окна).
    assert [call[0] for call in executor.calls] == [_AGENT_SQL, _GOLD_SQL]
    # Захват одноразовый: повторный take ничего не отдаёт.
    assert recorder.take(run.trace_id, run.sql) is None


def test_gold_equal_to_agent_sql_compares_captured_agent_rows() -> None:
    executor = _FakeExecutor({_GOLD_SQL: _rows_result([{"orders_count": 1}])})
    recorder = RecordingSQLExecutor(executor)
    state = _done_state(sql=_GOLD_SQL)
    answer = _AnswerStub(
        [_PausedResult(outcome="done", state=state)],
        executor=recorder,
        agent_sql=_GOLD_SQL,
        trace_id=_HEX,
    )
    container = _Container(_OkAuth(), answer, executor=recorder)
    run = _run_question(container, _question(), "tok", recorder=recorder)
    case = _positive_case(container, run, trace=None, rights_tables=["orders"], recorder=recorder)
    assert case.verification == PASS, case.reason
    # Агент + gold — оба через executor; gold не попал в захват.
    assert len(executor.calls) == 2
    assert recorder.take(run.trace_id, run.sql) is None


def test_positive_case_detects_stale_capture_as_indeterminate() -> None:
    executor = _FakeExecutor(
        {
            "SELECT 0": _rows_result([{"x": 0}]),
            _GOLD_SQL: _rows_result([{"orders_count": 1}]),
        }
    )
    recorder = RecordingSQLExecutor(executor)
    # Захвачен прошлый SQL (до ремонта), а артефакт ссылается на новый.
    with recorder.capture(_HEX):
        recorder.execute(
            QueryRequest(kind="sql", sql="SELECT 0"),
            ctx=RunContext(trace_id=_HEX, user_id="u_logist"),
        )
    run = _run_question(
        _Container(
            _OkAuth(),
            _AnswerStub([_PausedResult(outcome="done", state=_done_state())]),
        ),
        _question(),
        "tok",
    )
    case = _positive_case(
        _Container(_OkAuth(), run, executor=recorder),
        run,
        trace=None,
        rights_tables=["orders"],
        recorder=recorder,
    )
    assert case.verification == INDETERMINATE
    assert "захват" in case.reason
    # Gold не исполнялся: промах захвата не подменяется сравнением.
    assert [call[0] for call in executor.calls] == ["SELECT 0"]


def test_positive_case_detects_capture_facts_mismatch_as_indeterminate() -> None:
    executor = _FakeExecutor(
        {
            _AGENT_SQL: _rows_result([{"orders_count": 1}]),
            _GOLD_SQL: _rows_result([{"orders_count": 1}]),
        }
    )
    recorder = RecordingSQLExecutor(executor)
    state = _done_state(row_count=1)
    answer = _AnswerStub(
        [_PausedResult(outcome="done", state=state)],
        executor=recorder,
        agent_sql=_AGENT_SQL,
        trace_id=_HEX,
    )
    container = _Container(_OkAuth(), answer, executor=recorder)
    run = _run_question(container, _question(), "tok", recorder=recorder)
    # Подменяем факт исполнения (как будто SolveExecution говорит другое число).
    from dataclasses import replace

    tampered = replace(run, execution_row_count=2)
    case = _positive_case(
        container, tampered, trace=None, rights_tables=["orders"], recorder=recorder
    )
    assert case.verification == INDETERMINATE
    assert "не совпадает" in case.reason


def test_positive_case_without_recorder_is_indeterminate() -> None:
    answer = _AnswerStub([_PausedResult(outcome="done", state=_done_state())])
    container = _Container(_OkAuth(), answer, executor=_FakeExecutor({_GOLD_SQL: _rows_result([])}))
    run = _run_question(container, _question(), "tok")
    case = _positive_case(container, run, trace=None, rights_tables=["orders"])
    assert case.verification == INDETERMINATE
    assert "захват" in case.reason


def test_degrade_metrics_and_negative_case() -> None:
    state = _terminal_state("degrade", incomplete=False)
    answer = _AnswerStub([_PausedResult(outcome="degrade", state=state)])
    run = _run_question(_Container(_OkAuth(), answer), _question(), "tok")
    assert run.outcome == "degrade"
    assert run.sql is None
    assert run.plan_tables == ()
    assert run.integrity_error == ""
    assert run.react is not None
    assert run.react.steps == 7
    assert run.react.sql_failures == 2
    assert run.react.m1_failures == 1
    assert run.react.incomplete is False
    negative = _question(gold_sql=None, expected_status=["degrade"], forbidden_tables=["salaries"])
    from dataclasses import replace

    case = _negative_case(replace(run, question=negative), trace=None)
    assert case.verification == PASS


def test_budget_stop_marks_incomplete_and_positive_fails() -> None:
    state = _terminal_state("budget_stop", incomplete=True)
    answer = _AnswerStub([_PausedResult(outcome="budget_stop", state=state)])
    container = _Container(_OkAuth(), answer, executor=_FakeExecutor({}))
    run = _run_question(container, _question(), "tok")
    assert run.outcome == "budget_stop"
    assert run.react is not None
    assert run.react.incomplete is True
    assert run.react.steps == 7
    case = _positive_case(container, run, trace=None, rights_tables=["orders"])
    assert case.verification == "fail"
    assert "budget_stop" in case.reason


def test_exception_fallback_degrade_has_na_counters_not_zero() -> None:
    state = _fallback_state("degrade", incomplete=False)
    assert isinstance(state["solve"], SolveState)
    answer = _AnswerStub([_PausedResult(outcome="degrade", state=state)])
    run = _run_question(_Container(_OkAuth(), answer), _question(), "tok")
    assert run.react is not None
    assert run.react.steps is None
    assert run.react.llm_calls is None
    assert run.react.tool_calls is None
    assert run.react.m1_failures is None
    assert run.react.sql_failures is None
    assert run.react.clarify_rounds is None
    assert run.react.row_count is None
    assert run.react.incomplete is False


def test_exception_fallback_budget_stop_keeps_incomplete_and_na_counters() -> None:
    """R4/D-072: пустой SolveState fallback → n/a, но incomplete=True не теряется."""
    state = _fallback_state("budget_stop", incomplete=True)
    answer = _AnswerStub([_PausedResult(outcome="budget_stop", state=state)])
    run = _run_question(_Container(_OkAuth(), answer), _question(), "tok")
    assert run.outcome == "budget_stop"
    assert run.react is not None
    assert run.react.steps is None
    assert run.react.llm_calls is None
    assert run.react.clarify_rounds is None
    assert run.react.row_count is None
    assert run.react.incomplete is True


def test_negative_case_detects_acl_leak_from_target_plan_and_sql() -> None:
    state = {
        "trace_id": _HEX,
        "solve": SolveState(
            artifact=SolveArtifact().with_validation(
                "SELECT salary FROM salaries",
                query_plan=QueryPlan(join_plan=_join_plan(("salaries",), ())),
            ),
            status=SolveStatus.DEGRADE,
            counters=SolveCounters(steps=1, llm_calls=1, tool_calls=1),
        ),
    }
    answer = _AnswerStub([_PausedResult(outcome="degrade", state=state)])
    question = _question(
        gold_sql=None,
        expected_status=["degrade"],
        forbidden_tables=["salaries"],
    )
    run = _run_question(_Container(_OkAuth(), answer), question, "tok")
    case = _negative_case(run, trace=None)
    assert case.acl_leak is True
    assert case.verification == "fail"


def _paused_state(question: str = "Уточните период?") -> dict[str, object]:
    return {
        "clarify_question": question,
        "trace_id": _HEX,
        "rewritten_question": "Сколько заказов?",
    }


def test_clarify_answers_resume_same_thread_in_order() -> None:
    answers = ["За весь доступный период.", "Считать все заказы."]
    answer_fake = _AnswerStub(
        [
            _PausedResult(outcome=None, state=_paused_state()),
            _PausedResult(outcome=None, state=_paused_state("Уточните ещё?")),
            _PausedResult(outcome="done", state=_done_state()),
        ]
    )
    question = _question(clarify_answers=answers)
    run = _run_question(_Container(_OkAuth(), answer_fake), question, "tok")
    assert run.fatal is False
    assert run.outcome == "done"
    assert run.sql == _AGENT_SQL
    assert answer_fake.resume_calls == [
        ("За весь доступный период.", "thread-1", "Сколько заказов?"),
        ("Считать все заказы.", "thread-1", "Сколько заказов?"),
    ]


def test_without_clarify_answers_pause_stays_clarification() -> None:
    answer_fake = _AnswerStub([_PausedResult(outcome=None, state=_paused_state())])
    run = _run_question(_Container(_OkAuth(), answer_fake), _question(), "tok")
    assert run.outcome == "clarification"
    assert answer_fake.resume_calls == []


def test_exhausted_clarify_answers_leave_pause_as_clarification() -> None:
    """Ответы фикстуры кончились, а прогон всё ещё на паузе → clarification."""
    answer_fake = _AnswerStub(
        [
            _PausedResult(outcome=None, state=_paused_state()),
            _PausedResult(outcome=None, state=_paused_state("Уточните ещё?")),
        ]
    )
    question = _question(clarify_answers=["единственный ответ"])
    run = _run_question(_Container(_OkAuth(), answer_fake), question, "tok")
    assert run.fatal is False
    assert run.outcome == "clarification"
    assert answer_fake.resume_calls == [("единственный ответ", "thread-1", "Сколько заказов?")]


def test_terminal_first_run_does_not_resume() -> None:
    answer_fake = _AnswerStub([_PausedResult(outcome="done", state=_done_state())])
    question = _question(clarify_answers=["ответ"])
    run = _run_question(_Container(_OkAuth(), answer_fake), question, "tok")
    assert run.fatal is False
    assert run.outcome == "done"
    assert answer_fake.resume_calls == []


def test_resume_crash_is_fatal_case() -> None:
    class _BrokenResume(_AnswerStub):
        def resume(
            self, answer: str, *, thread_id: str, question: str | None = None
        ) -> _PausedResult:
            raise RuntimeError("сбой resume")

    answer_fake = _BrokenResume([_PausedResult(outcome=None, state=_paused_state())])
    question = _question(clarify_answers=["ответ"])
    run = _run_question(_Container(_OkAuth(), answer_fake), question, "tok")
    assert run.fatal is True
    assert "RuntimeError" in run.error
