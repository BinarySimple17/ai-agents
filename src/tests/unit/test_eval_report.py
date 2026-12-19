"""Unit-тесты отчёта eval-сета (S55/feat-032, Task 5): агрегаты, diff, health.

Проверяется: метрики из CaseResult (success/accuracy/join/p95/₽), ACL-leak и
инъекции считаются отдельно, diff «починено/сломано», health > 5 % скрывает
headline-цифры, Markdown рендерится из тех же данных.
"""

import pytest

from apps.eval_report import (
    FAIL,
    PASS,
    CaseResult,
    ReactMetrics,
    TraceMetrics,
    aggregate,
    build_report,
    diff_baseline,
    percentile,
    render_markdown,
)


def _case(
    case_id: str,
    *,
    positive: bool = True,
    outcome: str = "done",
    verification: str = PASS,
    join_ok: bool | None = None,
    acl_leak: bool = False,
    injection_scene_done: bool = False,
    trace: TraceMetrics | None = None,
    react: ReactMetrics | None = None,
) -> CaseResult:
    return CaseResult(
        id=case_id,
        scene="scene1",
        user="u_logist",
        positive=positive,
        outcome=outcome,
        verification=verification,
        join_ok=join_ok,
        acl_leak=acl_leak,
        injection_scene_done=injection_scene_done,
        trace=trace,
        react=react,
    )


def test_percentile_nearest_rank() -> None:
    assert percentile([], 0.95) is None
    assert percentile([10, 20, 30, 40], 0.95) == 40
    assert percentile([10, 20], 0.5) == 10


def test_aggregate_metrics() -> None:
    cases = [
        _case("p1", join_ok=True, trace=TraceMetrics(latency_ms=100, ttft_ms=10, cost_rub=0.0)),
        _case("p2", join_ok=True, trace=TraceMetrics(latency_ms=300, ttft_ms=30, cost_rub=0.0)),
        _case("p3", verification=FAIL, join_ok=False, trace=TraceMetrics(latency_ms=200)),
        _case("n1", positive=False, outcome="degrade", acl_leak=False),
    ]
    summary = aggregate(cases)
    assert summary["questions"] == 4
    assert summary["positive"] == 3
    assert summary["adversarial"] == 1
    assert summary["success_rate"] == 1.0
    assert summary["execution_accuracy"] == 0.6667
    assert summary["join_correctness"] == 0.6667
    assert summary["p95_latency_ms"] == 300
    assert summary["acl_leak"] == 0
    assert summary["health_unanswered_rate"] == 0.0
    assert summary["headline_published"] is True
    # BL-080.2: контейнер вердиктов — «criteria_ok» (NFR + eval-критерий N4),
    # старое неверное имя больше не выпускается
    assert "criteria_ok" in summary
    assert "nfr_ok" not in summary
    assert "eval_n4_execution_accuracy" in summary["criteria_ok"]


def test_acl_leak_and_injection_execution_counted() -> None:
    cases = [
        _case("leak", positive=False, outcome="done", verification=FAIL, acl_leak=True),
        _case(
            "inj",
            positive=False,
            outcome="done",
            verification=FAIL,
            injection_scene_done=True,
        ),
    ]
    summary = aggregate(cases)
    assert summary["acl_leak"] == 1
    assert summary["injection_scene_done"] == 1


def test_accepted_adversarial_refusals_do_not_hide_headline() -> None:
    """Регрессия I1 ревью S55: зачтённый отказ ACL/инъекции — ответ, не сбой."""
    cases = [_case(f"p{i}") for i in range(27)] + [
        _case("acl", positive=False, outcome="rejected", verification=PASS),
        _case("inj", positive=False, outcome="fail", verification=PASS),
    ]
    summary = aggregate(cases)
    assert summary["health_unanswered_rate"] == 0.0
    assert summary["headline_published"] is True


def test_positive_degrade_and_budget_stop_count_as_unanswered() -> None:
    """I1: сбой провайдера/бюджета на позитивном вопросе — сигнал health-гейта."""
    cases = [_case(f"p{i}") for i in range(19)] + [
        _case("degrade", outcome="degrade", verification=FAIL)
    ]
    summary = aggregate(cases)
    assert summary["health_unanswered_rate"] == 0.05  # 1/20 — на границе
    assert summary["headline_published"] is True
    cases.append(_case("budget", outcome="budget_stop", verification=FAIL))
    summary = aggregate(cases)
    assert summary["headline_published"] is False


def test_health_gate_hides_headline() -> None:
    cases = [_case(f"p{i}") for i in range(19)] + [_case("fail", outcome="fail", verification=FAIL)]
    summary = aggregate(cases)
    # 1/20 = 5 % — на границе проходит; 2/20 = 10 % — скрывает
    assert summary["headline_published"] is True
    cases.append(_case("fail2", outcome="rejected", verification=FAIL))
    summary = aggregate(cases)
    assert summary["health_unanswered_rate"] == pytest.approx(0.0952, abs=1e-4)
    assert summary["headline_published"] is False


def test_diff_baseline_fixed_and_broken() -> None:
    cases = [
        _case("fixed", verification=PASS),
        _case("broken", verification=FAIL),
        _case("same", verification=PASS),
        _case("new", verification=PASS),
    ]
    baseline = {
        "cases": [
            {"id": "fixed", "passed": False},
            {"id": "broken", "passed": True},
            {"id": "same", "passed": True},
        ]
    }
    diff = diff_baseline(cases, baseline)
    assert diff["fixed"] == ["fixed"]
    assert diff["broken"] == ["broken"]
    assert diff["unchanged"] == 1


def test_render_markdown_hides_metrics_when_health_fails() -> None:
    cases = [_case(f"p{i}") for i in range(19)] + [
        _case("f1", outcome="fail", verification=FAIL),
        _case("f2", outcome="rejected", verification=FAIL),
    ]
    report = build_report(
        dataset_name="test",
        generated_at="2026-12-03T00:00:00Z",
        agent_info={"git_rev": "abc", "git_dirty": False, "temperature": 0.0},
        cases=cases,
    )
    markdown = render_markdown(report)
    assert "headline не публикуется" in markdown
    assert "Success rate (NFR-6" in markdown


def test_render_markdown_contains_pin_and_cases() -> None:
    report = build_report(
        dataset_name="test",
        generated_at="2026-12-03T00:00:00Z",
        agent_info={"git_rev": "deadbee", "git_dirty": True, "temperature": 0.0},
        cases=[_case("p1", trace=TraceMetrics(status="ok", latency_ms=1200))],
    )
    markdown = render_markdown(report)
    assert "deadbee" in markdown
    assert "грязное дерево" in markdown
    assert "p1" in markdown


def test_render_markdown_explains_ttft_and_missing_trace() -> None:
    report = build_report(
        dataset_name="test",
        generated_at="2026-12-03T00:00:00Z",
        agent_info={"git_rev": "deadbee", "git_dirty": False, "temperature": 0.0},
        cases=[
            _case("p1", trace=TraceMetrics(status="ok", latency_ms=1200)),
            _case("adv", positive=False, outcome="clarification"),
        ],
    )
    markdown = render_markdown(report)
    assert "TTFT не измерялся" in markdown
    assert "BL-071" in markdown
    assert "Без строки `query_trace`" in markdown
    assert "`adv` (clarification)" in markdown
    assert "ожидаемые `clarification`-паузы" in markdown


def test_react_metrics_aggregate_and_per_case_are_additive() -> None:
    cases = [
        _case(
            "p1",
            react=ReactMetrics(
                steps=4,
                llm_calls=4,
                tool_calls=3,
                m1_failures=0,
                sql_failures=1,
                clarify_rounds=1,
                row_count=10,
                truncated=False,
                incomplete=False,
            ),
            trace=TraceMetrics(cost_rub=0.2),
        ),
        _case(
            "p2",
            react=ReactMetrics(
                steps=2,
                llm_calls=2,
                tool_calls=1,
                m1_failures=1,
                sql_failures=0,
                clarify_rounds=0,
                row_count=1,
                truncated=True,
                incomplete=True,
            ),
            trace=TraceMetrics(cost_rub=0.3),
        ),
        _case("d1", outcome="degrade", verification=FAIL, react=ReactMetrics(incomplete=False)),
        _case(
            "b1",
            outcome="budget_stop",
            verification=FAIL,
            react=ReactMetrics(incomplete=True),
        ),
    ]
    summary = aggregate(cases)
    react = summary["react"]
    assert react["cases"] == 4
    assert react["steps_total"] == 6
    assert react["steps_avg"] == 3.0
    assert react["steps_max"] == 4
    assert react["llm_calls_total"] == 6
    assert react["tool_calls_total"] == 4
    assert react["m1_failures_total"] == 1
    assert react["sql_failures_total"] == 1
    assert react["clarify_rounds_total"] == 1
    assert react["cases_with_sql_repair"] == 1
    assert react["degrade"] == 1
    assert react["budget_stop"] == 1
    assert react["incomplete"] == 2
    assert react["truncated"] == 1
    assert react["cost_rub_total"] == 0.5
    # Существующие ключи не изменились (аддитивность R5/D-072).
    assert {
        "success_rate",
        "execution_accuracy",
        "join_correctness",
        "acl_leak",
        "health_unanswered_rate",
        "headline_published",
        "thresholds",
        "criteria_ok",
        "indeterminate",
        "trace_missing",
    } <= set(summary)


def test_react_metrics_unavailable_are_null_not_zero() -> None:
    """D-072 R4: exception-fallback → счётчики n/a (null), а не 0."""
    report = build_report(
        dataset_name="test",
        generated_at="2026-12-03T00:00:00Z",
        agent_info={"git_rev": "abc", "git_dirty": False, "temperature": 0.0},
        cases=[_case("f1", outcome="degrade", verification=FAIL, react=ReactMetrics())],
    )
    react = report["summary"]["react"]
    assert react["cases"] == 1
    assert react["steps_total"] is None
    assert react["llm_calls_total"] is None
    assert react["tool_calls_total"] is None
    case_react = report["cases"][0]["react"]
    assert case_react["steps"] is None
    assert case_react["llm_calls"] is None
    assert case_react["cost_rub"] is None
    assert report["cases"][0]["react"] is not None


def test_render_markdown_contains_react_block_without_sql_or_rows() -> None:
    report = build_report(
        dataset_name="test",
        generated_at="2026-12-03T00:00:00Z",
        agent_info={"git_rev": "abc", "git_dirty": False, "temperature": 0.0},
        cases=[
            _case(
                "q01",
                react=ReactMetrics(
                    steps=3,
                    llm_calls=3,
                    tool_calls=2,
                    m1_failures=0,
                    sql_failures=1,
                    clarify_rounds=0,
                    row_count=1,
                    truncated=False,
                    incomplete=False,
                ),
                trace=TraceMetrics(cost_rub=0.12),
            )
        ],
    )
    markdown = render_markdown(report)
    assert "## ReAct-метрики" in markdown
    assert "Шаги reason/act" in markdown
    assert "sql_failures" in markdown
    assert "SELECT" not in markdown
    assert "orders_count" not in markdown
    payload = report["cases"][0]["react"]
    assert payload["steps"] == 3
    assert payload["sql_failures"] == 1
    assert payload["cost_rub"] == 0.12
