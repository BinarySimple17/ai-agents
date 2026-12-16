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
