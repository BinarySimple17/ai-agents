"""Юнит-тесты писателя query_trace/agent_audit (S49/feat-026, Tasks 2-3).

БД не нужна: запись проверяется двойником `psycopg.connect` (перехват SQL и
параметров), fail-open — двойником, бросающим OperationalError. Проверяется:
- node/attempt восстанавливаются по graph.node (сервисы не правятся);
- ttft стрима / None буфера, стоимость, статус done→ok;
- Decimal не валит jsonb (BL-059), допущения — pydantic-модели;
- agent_audit пишется только при отказе (denied/validator/identity),
  дубли события+state дедуплицируются;
- недоступная БД → событие trace_write_failed, прогон не падает;
- composition-обёртка не пишет строку на interrupt-паузе.
"""

from decimal import Decimal

import psycopg
import pytest

from text_to_sql_agent.application.ports.tracer import (
    EVENT_LLM_COMPLETE,
    EVENT_LLM_TIMEOUT,
    EVENT_SOLVE_TOOL,
    EVENT_TRACE_WRITE_FAILED,
)
from text_to_sql_agent.composition.trace_finalizer_runner import TraceFinalizerRunner
from text_to_sql_agent.domain.entities import Assumption, Trace
from text_to_sql_agent.domain.join_plan import JoinPlan, JoinPlanEdge
from text_to_sql_agent.domain.query_plan import QueryPlan
from text_to_sql_agent.domain.result_compact import ResultCompact
from text_to_sql_agent.domain.solve import (
    SolveArtifact,
    SolveCounters,
    SolveExecution,
    SolveFinal,
    SolveState,
)
from text_to_sql_agent.infrastructure.observability.pg_trace_writer import PgTraceWriter

_DSN = "postgresql://agent_trace:secret@127.0.0.1:5432/agent"
_TRACE_ID = "0123456789abcdef0123456789abcdef"


class _RecordingTracer:
    def __init__(self) -> None:
        self.events: list[Trace] = []

    def record(self, trace: Trace) -> None:
        self.events.append(trace)


class _FakeCursor:
    def __init__(self, log: list[tuple[str, tuple]]) -> None:
        self._log = log

    def execute(self, sql: str, params: tuple) -> None:
        self._log.append((sql, params))

    def __enter__(self) -> "_FakeCursor":
        return self

    def __exit__(self, *exc: object) -> None:
        return None


class _FakeConnection:
    def __init__(self, log: list[tuple[str, tuple]]) -> None:
        self._log = log

    def cursor(self) -> _FakeCursor:
        return _FakeCursor(self._log)

    def __enter__(self) -> "_FakeConnection":
        return self

    def __exit__(self, *exc: object) -> None:
        return None


@pytest.fixture()
def executed(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, tuple]]:
    log: list[tuple[str, tuple]] = []
    monkeypatch.setattr(
        "text_to_sql_agent.infrastructure.observability.pg_trace_writer.psycopg.connect",
        lambda _dsn, **_kwargs: _FakeConnection(log),
    )
    return log


def _state(**overrides: object) -> dict:
    state: dict = {
        "trace_id": _TRACE_ID,
        "user_id": "u_analyst",
        "question": "Сколько заказов у клиентов из РФ?",
        "assumptions": [Assumption(source="user_answer", text="за 2026 год")],
        "join_plan": {
            "edges": [{"edge_id": "e_orders_items"}, {"edge_id": "e_orders_customers"}],
            "tables": ["orders", "order_items", "customers"],
        },
        "graph_version": 3,
        "query_plan": None,
        "sql": "SELECT count(*) FROM orders",
        "retry_count": 1,
        "budget_used": {"llm_calls": 3, "rub": 0.42},
        "row_count": 400,
        "truncated": False,
        "approximate": False,
        "incomplete": False,
        "validation": None,
        "outcome": "done",
    }
    state.update(overrides)
    return state


def _feed_call(writer: PgTraceWriter, *, node: str = "reason", ttft: int | None = None) -> None:
    writer.record(Trace(event="graph.node", payload={"node": node}))
    writer.record(
        Trace(
            event=EVENT_LLM_COMPLETE,
            payload={
                "role": "mid",
                "model": "mid-1",
                "ttft_ms": ttft,
                "latency_ms": 5200,
                "tokens_in": 3100,
                "tokens_out": 210,
                "cost_rub": 0.18,
            },
        )
    )


class TestQueryTraceRow:
    def test_one_insert_status_cost_and_join_plan(self, executed) -> None:
        writer = PgTraceWriter(_DSN)
        _feed_call(writer, ttft=1400)
        writer.write_run(_state(), latency_ms=6000)

        assert len(executed) == 1  # без отказа — только query_trace
        params = executed[0][1]
        assert str(params[0]) == "01234567-89ab-cdef-0123-456789abcdef"
        assert params[1] == "u_analyst"
        assert params[2] == "Сколько заказов у клиентов из РФ?"
        assert params[3].obj == [{"source": "user_answer", "text": "за 2026 год"}]
        assert params[4].obj == {
            "edge_ids": ["e_orders_items", "e_orders_customers"],
            "tables": ["orders", "order_items", "customers"],
        }
        assert params[5] == "3"
        assert params[9] == 6000  # latency_ms
        assert params[10] == 1400  # ttft первого llm.complete
        assert params[11] == Decimal("0.42")
        assert params[17] == "ok"  # done → ok (CHECK query_trace)

    def test_node_and_attempt_restored_from_graph_node(self, executed) -> None:
        writer = PgTraceWriter(_DSN)
        writer.record(Trace(event="graph.node", payload={"node": "reason"}))
        for _ in range(2):  # два llm.* в одном визите узла
            writer.record(
                Trace(
                    event=EVENT_LLM_COMPLETE,
                    payload={"role": "mid", "model": "mid-1", "latency_ms": 100},
                )
            )
        writer.write_run(_state())
        timings = executed[0][1][12].obj
        assert [timing["node"] for timing in timings] == ["reason", "reason"]
        assert [timing["attempt"] for timing in timings] == [1, 2]

    def test_timeout_entry_and_null_ttft(self, executed) -> None:
        writer = PgTraceWriter(_DSN)
        writer.record(Trace(event="graph.node", payload={"node": "act"}))
        writer.record(
            Trace(
                event=EVENT_LLM_TIMEOUT,
                payload={"role": "mid", "elapsed_ms": 15000, "timeout_s": 15.0},
            )
        )
        writer.write_run(_state(outcome="degrade"))
        params = executed[0][1]
        assert params[10] is None  # ttft не измерен — NULL, не 0
        timing = params[12].obj[0]
        assert timing["timeout"] is True
        assert timing["timeout_s"] == 15.0
        assert params[17] == "degrade"

    def test_decimal_in_state_does_not_break_jsonb(self, executed) -> None:
        # BL-059: Decimal в payload валит json.dumps — маппинг типов на границе
        writer = PgTraceWriter(_DSN)
        writer.write_run(_state(query_plan={"estimated_cost": Decimal("1.25")}))
        assert executed[0][1][6].obj == {"estimated_cost": 1.25}


class TestAuditRow:
    def test_solve_tool_policy_denied_writes_audit(self, executed) -> None:
        writer = PgTraceWriter(_DSN)
        writer.record(
            Trace(
                event=EVENT_SOLVE_TOOL,
                payload={
                    "tool": "execute_query",
                    "step": 2,
                    "status": "denied",
                    "latency_ms": 0.2,
                    "retryable": False,
                    "policy_denied": True,
                    "truncated": False,
                    "remaining_llm_calls": 7,
                    "remaining_rub": 1.2,
                    "error_class": "policy_denied",
                },
            )
        )
        writer.write_run(_state(outcome="degrade", validation=None, budget_used={}))
        assert len(executed) == 2  # trace + audit
        refusals = executed[1][1][6].obj
        assert [item["class"] for item in refusals] == ["acl_denied"]

    def test_identity_reject_writes_audit(self, executed) -> None:
        writer = PgTraceWriter(_DSN)
        writer.write_run(_state(outcome="rejected", validation=None, budget_used={}))
        assert len(executed) == 2
        assert [item["class"] for item in executed[1][1][6].obj] == ["identity_rejected"]

    def test_clean_run_has_no_audit(self, executed) -> None:
        writer = PgTraceWriter(_DSN)
        writer.write_run(_state())
        assert len(executed) == 1


class TestTargetSolveMapping:
    """S11013: целевой solve.artifact/execution/final — источник плана, SQL, фактов."""

    def _target_state(self, **overrides: object) -> dict:
        sql = "SELECT orders.customer_id FROM orders LIMIT 1000"
        edge = JoinPlanEdge(
            rel_id="rel_orders_customers",
            from_table="orders",
            to_table="customers",
            from_columns=("customer_id",),
            to_columns=("id",),
            join_type="inner",
        )
        plan = JoinPlan(tables=["orders", "customers"], edges=[edge], graph_version=7)
        query_plan = QueryPlan(join_plan=plan)
        execution = SolveExecution(sql=sql, row_count=5, truncated=True)
        artifact = SolveArtifact(
            validated_sql=sql,
            query_plan=query_plan,
            execution=execution,
        )
        solve = SolveState(
            artifact=artifact,
            counters=SolveCounters(steps=2, llm_calls=3, tool_calls=2, sql_failures=2),
        )
        state: dict = {
            "trace_id": _TRACE_ID,
            "user_id": "u_analyst",
            "question": "Сколько заказов у клиентов из РФ?",
            "assumptions": [],
            "budget_used": {"llm_calls": 3, "rub": 0.42},
            "outcome": "done",
            "solve": solve,
            "truncated": False,
            "approximate": False,
            "incomplete": False,
        }
        state.update(overrides)
        return state

    def test_row_reads_artifact_plan_execution_and_sql_failures(self, executed) -> None:
        writer = PgTraceWriter(_DSN)
        writer.write_run(self._target_state(), latency_ms=1200)

        assert len(executed) == 1
        params = executed[0][1]
        assert params[4].obj == {
            "edge_ids": ["rel_orders_customers"],
            "tables": ["orders", "customers"],
        }
        assert params[5] == "7"
        assert params[6].obj["join_plan"]["tables"] == ["orders", "customers"]
        assert params[7] == "SELECT orders.customer_id FROM orders LIMIT 1000"
        assert params[8] == 2  # solve.counters.sql_failures
        assert params[14] is True  # execution.truncated важнее верхнего дефолта False
        assert params[17] == "ok"

    def test_row_reads_final_incomplete_without_top_level_flag(self, executed) -> None:
        state = self._target_state(incomplete=False)
        solve = state["solve"]
        state["solve"] = solve.model_copy(
            update={
                "final": SolveFinal(
                    summary="Часть строк.",
                    sql="SELECT orders.customer_id FROM orders LIMIT 1000",
                    row_count=5,
                    truncated=True,
                    incomplete=True,
                )
            }
        )
        writer = PgTraceWriter(_DSN)
        writer.write_run(state)
        params = executed[0][1]
        assert params[16] is True  # final.incomplete при верхнем incomplete=False

    def test_row_reads_approximate_from_execution_compact(self, executed) -> None:
        state = self._target_state()
        solve = state["solve"]
        artifact = solve.artifact
        compact = ResultCompact(
            row_count=5,
            sample=[],
            aggregates={},
            truncated=True,
            approximate=True,
        )
        execution = artifact.execution.model_copy(update={"compact": compact})
        artifact = artifact.model_copy(update={"execution": execution})
        state["solve"] = solve.model_copy(update={"artifact": artifact})
        writer = PgTraceWriter(_DSN)
        writer.write_run(state)
        assert executed[0][1][15] is True  # compact.approximate при верхнем False

    def test_row_terminal_degrade_without_interpret_reads_artifact(self, executed) -> None:
        state = self._target_state(outcome="degrade")
        writer = PgTraceWriter(_DSN)
        writer.write_run(state)
        params = executed[0][1]
        assert params[7] == "SELECT orders.customer_id FROM orders LIMIT 1000"
        assert params[14] is True  # execution.truncated без interpret
        assert params[17] == "degrade"

    def test_audit_reads_artifact_plan_sql_and_row_count(self, executed) -> None:
        writer = PgTraceWriter(_DSN)
        writer.record(
            Trace(
                event=EVENT_SOLVE_TOOL,
                payload={
                    "tool": "execute_query",
                    "step": 2,
                    "status": "denied",
                    "policy_denied": True,
                },
            )
        )
        writer.write_run(self._target_state(outcome="degrade"))

        assert len(executed) == 2
        audit = executed[1][1]
        assert audit[2] == "SELECT orders.customer_id FROM orders LIMIT 1000"
        assert audit[3] == "rel_orders_customers"
        assert audit[4] == "7"
        assert audit[5] == 5
        assert [item["class"] for item in audit[6].obj] == ["acl_denied"]


class TestFailOpen:
    def test_mapping_error_is_fail_open_and_resets_buffer(self, monkeypatch) -> None:
        # Ревью S49 Important-1: построение строки тоже под fail-open; иначе
        # Decimal/форма state роняют прогон и буфер клеится к следующей строке.
        fallback = _RecordingTracer()
        writer = PgTraceWriter(_DSN, fallback_tracer=fallback)
        _feed_call(writer)

        def _boom(*_args: object, **_kwargs: object) -> None:
            raise ValueError("unmappable state")

        monkeypatch.setattr(writer, "_build_row", _boom)
        writer.write_run(_state())  # не бросает
        assert [trace.event for trace in fallback.events] == [EVENT_TRACE_WRITE_FAILED]
        assert writer._node_timings == []  # finally: буфер сброшен
        assert writer._node is None

    def test_unavailable_db_emits_event_and_does_not_raise(self, monkeypatch) -> None:
        fallback = _RecordingTracer()

        def _down(_dsn: str, **_kwargs: object) -> None:
            raise psycopg.OperationalError("trace db down")

        monkeypatch.setattr(
            "text_to_sql_agent.infrastructure.observability.pg_trace_writer.psycopg.connect",
            _down,
        )
        writer = PgTraceWriter(_DSN, fallback_tracer=fallback)
        writer.write_run(_state())  # не бросает — fail-open (security §2.2)
        events = [trace.event for trace in fallback.events]
        assert events == [EVENT_TRACE_WRITE_FAILED]


class _FakeWriter:
    def __init__(self) -> None:
        self.calls: list[tuple[dict, int | None]] = []

    def write_run(self, state: dict, *, latency_ms: int | None = None) -> None:
        self.calls.append((state, latency_ms))


class _FakeRunner:
    def __init__(self, result: dict, *, resume_result: dict | None = None) -> None:
        self._result = result
        self._resume_result = resume_result if resume_result is not None else result

    def run(self, state, *, thread_id=None):
        return self._result

    def resume(self, answer, *, thread_id, question=None):
        return self._resume_result


class _FakeClock:
    """Модульные часы обёртки: только monotonic (S63 I-1)."""

    def __init__(self, now: float = 100.0) -> None:
        self.t = now

    def monotonic(self) -> float:
        return self.t


class TestTraceFinalizerRunner:
    def test_interrupt_does_not_write(self) -> None:
        writer = _FakeWriter()
        runner = TraceFinalizerRunner(_FakeRunner({"interrupted": True}), writer)  # type: ignore[arg-type]
        runner.run({"question": "q"})
        assert writer.calls == []

    def test_terminal_writes_with_latency(self) -> None:
        writer = _FakeWriter()
        result = _state()
        runner = TraceFinalizerRunner(_FakeRunner(result), writer)  # type: ignore[arg-type]
        runner.run({"question": "q"})
        assert len(writer.calls) == 1
        assert writer.calls[0][0]["trace_id"] == _TRACE_ID
        assert isinstance(writer.calls[0][1], int)

    def test_ttl_resume_keeps_trace_id_and_user_id(self) -> None:
        # Ревью S49 Important-2: TTL-ветка resume синтезирует state без trace_id —
        # обёртка возвращает identity приостановленного прогона (тот же trace_id).
        writer = _FakeWriter()
        paused = {"interrupted": True, "trace_id": _TRACE_ID, "user_id": "u_analyst"}
        expired = {"outcome": "clarification", "question": "q"}  # чекпоинта нет
        runner = TraceFinalizerRunner(
            _FakeRunner(paused, resume_result=expired),  # type: ignore[arg-type]
            writer,
        )
        runner.run({"question": "q"}, thread_id="thread-1")
        assert writer.calls == []  # пауза строку не пишет
        runner.resume("поздний ответ", thread_id="thread-1", question="q")
        assert len(writer.calls) == 1
        written = writer.calls[0][0]
        assert written["trace_id"] == _TRACE_ID  # тот же прогон, не новый uuid
        assert written["user_id"] == "u_analyst"

    def test_terminal_without_trace_id_is_not_written(self) -> None:
        # TTL-resume в другом процессе: identity прогона нет — строку не пишем
        # (случайный uuid хуже отсутствия строки, ревью S49 I2).
        writer = _FakeWriter()
        expired = {"outcome": "clarification", "question": "q"}
        runner = TraceFinalizerRunner(_FakeRunner(expired), writer)  # type: ignore[arg-type]
        runner.resume("поздний ответ", thread_id="unknown-thread", question="q")
        assert writer.calls == []

    def test_late_resume_after_checkpoint_ttl_keeps_trace_id(self, monkeypatch) -> None:
        # S63 I-1: память паузы нужна именно для resume ПОСЛЕ истечения чекпоинта
        # (state синтезируется без trace_id, S49 I2) — retention обязан быть шире TTL.
        writer = _FakeWriter()
        paused = {"interrupted": True, "trace_id": _TRACE_ID, "user_id": "u_analyst"}
        expired = {"outcome": "clarification", "question": "q"}
        clock = _FakeClock()
        monkeypatch.setattr("text_to_sql_agent.composition.trace_finalizer_runner.time", clock)
        checkpoint_ttl_s = 10.0
        runner = TraceFinalizerRunner(
            _FakeRunner(paused, resume_result=expired),  # type: ignore[arg-type]
            writer,
            checkpoint_ttl_s=checkpoint_ttl_s,
        )
        runner.run({"question": "q"}, thread_id="thread-1")
        clock.t += checkpoint_ttl_s + 1  # чекпоинта уже нет, память — ещё жива
        runner.resume("поздний ответ", thread_id="thread-1", question="q")
        assert len(writer.calls) == 1
        assert writer.calls[0][0]["trace_id"] == _TRACE_ID
        assert writer.calls[0][0]["user_id"] == "u_analyst"

    def test_paused_memory_is_swept_after_retention(self, monkeypatch) -> None:
        """BL-073.4: брошенная clarify-пауза не копится дольше retention."""
        writer = _FakeWriter()
        paused = {"interrupted": True, "trace_id": _TRACE_ID, "user_id": "u"}
        expired = {"outcome": "clarification", "question": "q"}
        clock = _FakeClock()
        monkeypatch.setattr("text_to_sql_agent.composition.trace_finalizer_runner.time", clock)
        checkpoint_ttl_s = 10.0
        runner = TraceFinalizerRunner(
            _FakeRunner(paused, resume_result=expired),  # type: ignore[arg-type]
            writer,
            checkpoint_ttl_s=checkpoint_ttl_s,
        )
        runner.run({"question": "q"}, thread_id="thread-1")
        assert "thread-1" in runner._paused_runs  # noqa: SLF001 — инвариант паузы
        clock.t += checkpoint_ttl_s * 2 + 1  # retention (2×TTL) истёк
        runner.run({"question": "q2"}, thread_id="thread-2")  # sweep перед прогоном
        assert "thread-1" not in runner._paused_runs  # noqa: SLF001 — retention снял
        runner.resume("поздний ответ", thread_id="thread-1", question="q")
        assert writer.calls == []  # identity не восстановлена — строку не пишем

    def test_failing_finalizer_is_fail_open(self) -> None:
        """Регресс I4: сбой одного финализатора не рвёт прогон и не глушит второй."""
        good = _FakeWriter()

        class _ExplodingWriter:
            def write_run(self, state: dict, *, latency_ms: int | None = None) -> None:
                raise RuntimeError("telemetry backend down")

        result = _state()
        runner = TraceFinalizerRunner(
            _FakeRunner(result),  # type: ignore[arg-type]
            _ExplodingWriter(),
            good,
        )
        with pytest.warns(RuntimeWarning, match="write_run"):
            returned = runner.run({"question": "q"})
        assert returned["trace_id"] == _TRACE_ID
        assert len(good.calls) == 1  # второй финализатор отработал

    def test_pause_resume_notifies_lifecycle_hooks(self) -> None:
        """Регресс I6: финализатор получает pause_run/resume_run до событий resume."""
        calls: list[tuple[str, str]] = []

        class _HookWriter(_FakeWriter):
            def pause_run(self, trace_id: str) -> None:
                calls.append(("pause", trace_id))

            def resume_run(self, trace_id: str) -> None:
                calls.append(("resume", trace_id))

        paused = {"interrupted": True, "trace_id": _TRACE_ID, "user_id": "u"}
        terminal = _state()
        writer = _HookWriter()
        runner = TraceFinalizerRunner(
            _FakeRunner(paused, resume_result=terminal),  # type: ignore[arg-type]
            writer,
        )
        runner.run({"question": "q"}, thread_id="thread-1")
        runner.resume("ответ", thread_id="thread-1", question="q")
        assert calls == [("pause", _TRACE_ID), ("resume", _TRACE_ID)]
