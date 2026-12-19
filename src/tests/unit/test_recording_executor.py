"""Unit-тесты eval-only `RecordingSQLExecutor` (S11011/D-072 R1–R3).

Проверяется: захват только вооружённого окна `capture(...)` (gold вне окна не
пишется), фильтр по trace_id, ключ `(trace_id, sql)` и последнее исполнение
того же SQL, одноразовость `take()` с освобождением записей прогона, `clear()`,
отсутствие строк в `repr` DTO, делегирование `ping`/прочих методов адаптера,
ошибки исполнения не записываются.
"""

import pytest
from pydantic import SecretStr

from text_to_sql_agent.application.ports.eval_rows import CapturedRows
from text_to_sql_agent.application.ports.sql_executor import (
    QueryRequest,
    QueryResult,
    SQLExecutionError,
    SQLFailureClass,
)
from text_to_sql_agent.composition import runtime as runtime_module
from text_to_sql_agent.domain.entities import RunContext
from text_to_sql_agent.infrastructure.observability.recording_executor import (
    RecordingSQLExecutor,
)

_TRACE = "trace-1"
_OTHER = "trace-2"


class _InnerExecutor:
    def __init__(self, results: dict[str, QueryResult]) -> None:
        self._results = results
        self.calls: list[str] = []
        self.ping_calls = 0

    def ping(self) -> str:
        self.ping_calls += 1
        return "ok"

    def execute(self, request: QueryRequest, *, ctx: RunContext) -> QueryResult:
        self.calls.append(request.sql)
        outcome = self._results[request.sql]
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def _result(rows: list[dict], *, truncated: bool = False) -> QueryResult:
    return QueryResult(
        columns=list(rows[0].keys()) if rows else ["value"],
        rows=rows,
        row_count=len(rows),
        truncated=truncated,
    )


def _ctx(trace_id: str = _TRACE) -> RunContext:
    return RunContext(trace_id=trace_id, user_id="u_logist")


def _request(sql: str) -> QueryRequest:
    return QueryRequest(kind="sql", sql=sql)


def test_records_only_inside_capture_window() -> None:
    inner = _InnerExecutor(
        {
            "SELECT agent": _result([{"value": 1}]),
            "SELECT gold": _result([{"value": 2}]),
        }
    )
    recorder = RecordingSQLExecutor(inner)
    with recorder.capture():
        recorder.execute(_request("SELECT agent"), ctx=_ctx())
    # Gold исполняется вне окна захвата — не записывается (D-072 R2).
    recorder.execute(_request("SELECT gold"), ctx=_ctx())

    captured = recorder.take(_TRACE, "SELECT agent")
    assert captured is not None
    assert captured.rows == ({"value": 1},)
    assert recorder.take(_TRACE, "SELECT gold") is None


def test_capture_trace_filter_limits_recording() -> None:
    inner = _InnerExecutor({"SELECT agent": _result([{"value": 1}])})
    recorder = RecordingSQLExecutor(inner)
    with recorder.capture(_OTHER):
        recorder.execute(_request("SELECT agent"), ctx=_ctx(_TRACE))
    assert recorder.take(_TRACE, "SELECT agent") is None

    with recorder.capture(_TRACE):
        recorder.execute(_request("SELECT agent"), ctx=_ctx(_TRACE))
    assert recorder.take(_TRACE, "SELECT agent") is not None


def test_take_returns_latest_execution_of_same_sql() -> None:
    inner = _InnerExecutor({"SELECT agent": _result([{"value": 1}])})
    recorder = RecordingSQLExecutor(inner)
    with recorder.capture():
        recorder.execute(_request("SELECT agent"), ctx=_ctx())
        # Повторное исполнение того же SQL (probe → final) отдаёт последнее.
        inner._results["SELECT agent"] = _result([{"value": 2}])
        recorder.execute(_request("SELECT agent"), ctx=_ctx())

    captured = recorder.take(_TRACE, "SELECT agent")
    assert captured is not None
    assert captured.rows == ({"value": 2},)
    assert recorder.take(_TRACE, "SELECT agent") is None


def test_take_is_one_shot_and_releases_stale_sql_of_trace() -> None:
    inner = _InnerExecutor(
        {
            "SELECT old": _result([{"value": 1}]),
            "SELECT new": _result([{"value": 2}]),
        }
    )
    recorder = RecordingSQLExecutor(inner)
    with recorder.capture():
        recorder.execute(_request("SELECT old"), ctx=_ctx())
        recorder.execute(_request("SELECT new"), ctx=_ctx())

    assert recorder.take(_TRACE, "SELECT new") is not None
    # Записи прогона освобождены целиком: stale SQL не достаётся повторно.
    assert recorder.take(_TRACE, "SELECT old") is None


def test_clear_drops_captures_and_disarms() -> None:
    inner = _InnerExecutor({"SELECT agent": _result([{"value": 1}])})
    recorder = RecordingSQLExecutor(inner)
    capture = recorder.capture()
    capture.__enter__()
    recorder.execute(_request("SELECT agent"), ctx=_ctx())
    recorder.clear()
    capture.__exit__(None, None, None)
    assert recorder.take(_TRACE, "SELECT agent") is None


def test_execution_error_is_not_recorded() -> None:
    inner = _InnerExecutor({"SELECT bad": SQLExecutionError("сбой", SQLFailureClass.SYNTAX)})
    recorder = RecordingSQLExecutor(inner)
    with recorder.capture():
        with pytest.raises(SQLExecutionError):
            recorder.execute(_request("SELECT bad"), ctx=_ctx())
    assert recorder.take(_TRACE, "SELECT bad") is None


def test_ping_and_other_attributes_delegate_to_adapter() -> None:
    inner = _InnerExecutor({})
    recorder = RecordingSQLExecutor(inner)
    assert recorder.ping() == "ok"
    assert inner.ping_calls == 1


def test_captured_rows_repr_hides_row_values() -> None:
    captured = CapturedRows(rows=({"secret_value": "top-secret"},), row_count=1, truncated=False)
    assert "top-secret" not in repr(captured)
    assert captured.row_count == 1
    assert captured.truncated is False


def test_build_eval_process_wires_recording_executor_from_agent_ro(monkeypatch) -> None:
    """D-072 R1: eval-executor собран из `agent_ro_dsn` и передан в build_container."""
    from types import SimpleNamespace

    captured: dict[str, object] = {}

    class _FakePostgresExecutor:
        def __init__(self, dsn: str) -> None:
            captured["dsn"] = dsn
            self._dsn = dsn

    def _fake_build_container(settings, *, executor=None, **kwargs):
        captured["executor"] = executor
        captured["settings"] = settings
        return SimpleNamespace(executor=executor)

    settings = SimpleNamespace(
        agent_ro_dsn=SecretStr("postgresql://agent_ro:secret@127.0.0.1:5433/business"),
        dev_token_map={"u_logist": "tok"},
        model_cheap="cheap",
        model_mid="mid",
        model_strong="strong",
        llm_base_url="http://127.0.0.1:1234/v1",
        agent_analytics_dsn="postgresql://agent_analytics@127.0.0.1:5432/agent",
    )
    monkeypatch.setattr(runtime_module, "load_settings", lambda: settings)
    monkeypatch.setattr(runtime_module, "PostgresExecutor", _FakePostgresExecutor)
    monkeypatch.setattr(runtime_module, "build_container", _fake_build_container)

    env = runtime_module.build_eval_process()
    assert isinstance(env.row_recorder, RecordingSQLExecutor)
    assert captured["dsn"] == "postgresql://agent_ro:secret@127.0.0.1:5433/business"
    assert captured["executor"] is env.row_recorder
    assert env.analytics_configured is True
    assert env.container.executor is env.row_recorder
    assert env.dev_tokens == {"u_logist": "tok"}
    assert (env.model_cheap, env.model_mid, env.model_strong) == ("cheap", "mid", "strong")
