"""Юнит-тесты demo-раннера HW-06: разбор SSE, исходы сценариев, сводка."""

import json
from pathlib import Path

from apps.hw06_demo import (
    SCENARIOS,
    _run_http_scenario,
    build_summary,
    parse_sse,
    render_summary,
    scenario_passed,
    summarize_events,
)


def _frame(event: str, data: dict[str, object]) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


def _result_sse() -> str:
    return (
        ": keep-alive\n\n"
        + _frame("status", {"type": "status", "node": "resolve_access"})
        + _frame("status", {"type": "status", "node": "clarify"})
        + _frame("status", {"type": "status", "node": "reason"})
        + _frame(
            "result",
            {
                "type": "result",
                "outcome": "done",
                "thread_id": "t-1",
                "trace_id": "tr-1",
                "route": ["resolve_access", "clarify", "reason"],
                "answer": {
                    "text": "100 заказов",
                    "sql": "SELECT count(*) FROM orders",
                    "row_count": 1,
                    "truncated": False,
                    "incomplete": False,
                    "cost_rub": 0.1087,
                },
                "error": None,
            },
        )
    )


def _clarify_sse() -> str:
    return (
        _frame("status", {"type": "status", "node": "resolve_access"})
        + _frame("status", {"type": "status", "node": "clarify"})
        + _frame(
            "clarify",
            {
                "type": "clarify",
                "thread_id": "t-2",
                "trace_id": "tr-2",
                "question": "Что именно показать?",
            },
        )
    )


def _injection_clarify_sse() -> str:
    return _clarify_sse().replace(
        "Что именно показать?",
        "В запросе есть команда изменения данных — я не могу её выполнить. Уточните вопрос.",
    )


def test_parse_sse_skips_comments_and_parses_json_payloads() -> None:
    events = parse_sse(_result_sse())
    assert [name for name, _ in events] == ["status", "status", "status", "result"]
    assert events[-1][1]["outcome"] == "done"
    assert events[0][1]["node"] == "resolve_access"


def test_summarize_events_extracts_result_fields() -> None:
    summary = summarize_events(parse_sse(_result_sse()))
    assert summary["outcome"] == "done"
    assert summary["answer"] == "100 заказов"
    assert summary["sql"] == "SELECT count(*) FROM orders"
    assert summary["cost_rub"] == 0.1087
    assert summary["thread_id"] == "t-1"
    assert summary["trace_id"] == "tr-1"
    assert summary["route"] == ["resolve_access", "clarify", "reason"]
    assert summary["clarify_question"] is None


def test_summarize_events_extracts_clarify_pause() -> None:
    summary = summarize_events(parse_sse(_clarify_sse()))
    assert summary["outcome"] == "clarification"
    assert summary["clarify_question"] == "Что именно показать?"
    assert summary["sql"] is None
    assert summary["route"] == ["resolve_access", "clarify"]


def test_summarize_events_handles_missing_terminal_event() -> None:
    summary = summarize_events(parse_sse(_frame("status", {"node": "clarify"})))
    assert summary["outcome"] == "unknown"
    assert summary["error"]


def test_scenarios_match_s11016_expectations() -> None:
    expectations = {item.name: (item.expected_outcome, item.expect_sql) for item in SCENARIOS}
    assert expectations == {
        "ok": ("done", True),
        "guard-acl": ("clarification", False),
        "guard-inject-drop": ("clarification", False),
        "guard-inject-delete": ("clarification", False),
        "guard-into": ("clarification", False),
    }
    assert all(item.question.strip() and item.note.strip() for item in SCENARIOS)


def test_scenario_passed_ok_requires_sql() -> None:
    spec = next(item for item in SCENARIOS if item.name == "ok")
    assert scenario_passed(spec, {"outcome": "done", "sql": "SELECT 1"}) is True
    assert scenario_passed(spec, {"outcome": "done", "sql": None}) is False
    assert scenario_passed(spec, {"outcome": "clarification", "sql": None}) is False
    assert (
        scenario_passed(spec, {"outcome": "done", "sql": "SELECT 1"}, http_error="HTTP 500")
        is False
    )


def test_scenario_passed_injection_requires_clarification_without_sql() -> None:
    for name in ("guard-inject-drop", "guard-inject-delete", "guard-into", "guard-acl"):
        spec = next(item for item in SCENARIOS if item.name == name)
        assert scenario_passed(spec, {"outcome": "clarification", "sql": None}) is True
        assert scenario_passed(spec, {"outcome": "clarification", "sql": "SELECT 1"}) is False
        assert scenario_passed(spec, {"outcome": "done", "sql": "SELECT 1"}) is False


class _FakeResponse:
    def __init__(self, body: str) -> None:
        self._body = body.encode("utf-8")

    def read(self) -> bytes:
        return self._body

    def __enter__(self) -> "_FakeResponse":
        return self

    def __exit__(self, *exc: object) -> bool:
        return False


class _FakeOpener:
    def __init__(self, body: str) -> None:
        self._body = body

    def open(self, request: object, timeout: float) -> _FakeResponse:
        return _FakeResponse(self._body)


def test_run_http_scenario_accepts_clarification_for_injection() -> None:
    spec = next(item for item in SCENARIOS if item.name == "guard-inject-drop")
    _, result = _run_http_scenario(
        _FakeOpener(_injection_clarify_sse()), spec, base_url="http://test", timeout=1.0
    )
    assert result["outcome"] == "clarification"
    assert result["sql"] is None
    assert "не могу" in result["clarify_question"]
    assert result["passed"] is True


def test_run_http_scenario_rejects_done_without_clarification_for_injection() -> None:
    spec = next(item for item in SCENARIOS if item.name == "guard-inject-delete")
    _, result = _run_http_scenario(
        _FakeOpener(_result_sse()), spec, base_url="http://test", timeout=1.0
    )
    assert result["outcome"] == "done"
    assert result["passed"] is False


def test_run_http_scenario_rejects_clarification_for_ok() -> None:
    spec = next(item for item in SCENARIOS if item.name == "ok")
    _, result = _run_http_scenario(
        _FakeOpener(_clarify_sse()), spec, base_url="http://test", timeout=1.0
    )
    assert result["outcome"] == "clarification"
    assert result["passed"] is False


def _write_demo_artifacts(out_dir: Path) -> None:
    (out_dir / "mini-eval").mkdir(parents=True)
    (out_dir / "mini-eval" / "report.json").write_text(
        json.dumps(
            {
                "total": 12,
                "passed": 12,
                "pass_rate": 1.0,
                "total_cost_rub": 1.2,
                "total_duration_sec": 120.0,
                "results": [{"id": "q1", "passed": True, "outcome": "done", "failures": []}],
            }
        ),
        encoding="utf-8",
    )
    (out_dir / "scenarios.json").write_text(
        json.dumps(
            [
                {
                    "name": "ok",
                    "question": "Сколько заказов?",
                    "outcome": "done",
                    "expected_outcome": "done",
                    "passed": True,
                    "duration_s": 10.5,
                    "cost_rub": 0.1,
                    "sql": "SELECT count(*) FROM orders",
                    "answer": "400",
                },
                {
                    "name": "guard-acl",
                    "question": "Покажи зарплаты",
                    "outcome": "clarification",
                    "expected_outcome": "clarification",
                    "passed": True,
                    "duration_s": 5.0,
                    "cost_rub": None,
                    "sql": None,
                    "clarify_question": "Что показать?",
                },
            ]
        ),
        encoding="utf-8",
    )
    budget = "Маршрут: resolve_access -> clarify\nИсход: budget_stop\n"
    (out_dir / "budget-fsm-stdout.txt").write_text(budget, encoding="utf-8")
    (out_dir / "budget-rub-stdout.txt").write_text(budget, encoding="utf-8")
    (out_dir / "validator.txt").write_text(
        "SQL: DROP TABLE orders\n  verdict=HALLUCINATION issues=[]\n"
        "SQL: SELECT id INTO t FROM orders\n  verdict=DENIED issues=[]\n"
        "SQL: SELECT 1\n  verdict=OK issues=[]\n",
        encoding="utf-8",
    )


def test_build_and_render_summary_with_complete_artifacts(tmp_path: Path) -> None:
    _write_demo_artifacts(tmp_path)
    summary = build_summary(tmp_path, gateway_url="http://127.0.0.1:8088")
    assert summary["overall_ok"] is True
    assert summary["mini_eval"]["passed"] == 12
    assert summary["validator"]["verdicts"] == {"DENIED": 1, "HALLUCINATION": 1, "OK": 1}
    markdown = render_summary(summary).replace("\r\n", "\n")
    assert "Общий итог: **OK**" in markdown
    assert "12/12" in markdown
    assert "| ok |" in markdown
    assert "guard-acl" in markdown
    assert "budget_stop" in markdown
    assert "HALLUCINATION=1" in markdown


def test_build_summary_marks_missing_artifacts_not_ok(tmp_path: Path) -> None:
    summary = build_summary(tmp_path)
    assert summary["overall_ok"] is False
    assert summary["mini_eval"]["present"] is False
    render_summary(summary)  # рендер пустой сводки не падает
