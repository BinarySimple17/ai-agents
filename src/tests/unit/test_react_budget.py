"""Юнит-тесты счётчиков/капов ReAct и политики M1 (S11004, Task 3).

Без БД и без LLM: `ReactBudget` как per-run VO, капы из Settings (composition),
`BudgetGuard` как единственный источник ₽, чистая функция M1-решения.
"""

from __future__ import annotations

import pytest
from pydantic import SecretStr

from text_to_sql_agent.application.services.m1_policy import MAX_ATTEMPTS
from text_to_sql_agent.application.services.react_budget import (
    CAP_BUDGET_RUB,
    CAP_DEADLINE,
    CAP_LLM_CALLS,
    CAP_STEPS,
    M1Decision,
    ReactBudget,
    decide_invalid_action,
)
from text_to_sql_agent.composition.react_runtime import build_react_runtime
from text_to_sql_agent.config.settings import Settings


class FakeClock:
    def __init__(self, start: float = 1000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class FakeBudgetGuard:
    def __init__(self, remaining: float = 2.0) -> None:
        self.remaining = remaining
        self.reset_calls = 0

    def spent_rub(self) -> float:
        return max(0.0, 2.0 - self.remaining)

    def remaining_rub(self) -> float:
        return self.remaining

    def reset(self) -> None:
        self.reset_calls += 1


def _budget(
    *,
    clock: FakeClock | None = None,
    guard: FakeBudgetGuard | None = None,
    max_llm_calls: int = 3,
    deadline_s: float = 90.0,
) -> ReactBudget:
    return ReactBudget(
        max_llm_calls=max_llm_calls,
        deadline_s=deadline_s,
        budget_guard=guard,
        clock=clock or FakeClock(),
    )


class TestReactBudgetCaps:
    def test_initial_state_allows_work(self) -> None:
        budget = _budget()
        assert budget.can_start_step() is True
        assert budget.exhausted_reason() is None
        assert budget.remaining_llm_calls() == 3
        assert budget.max_steps == 3

    def test_constructor_validation(self) -> None:
        with pytest.raises(ValueError):
            ReactBudget(max_llm_calls=0, deadline_s=90.0)
        with pytest.raises(ValueError):
            ReactBudget(max_llm_calls=10, deadline_s=0.0)

    def test_steps_cap_exhaustion(self) -> None:
        budget = _budget(max_llm_calls=2)
        budget.record_step()
        assert budget.exhausted_reason() is None
        budget.record_step()
        assert budget.exhausted_reason() == CAP_STEPS
        assert budget.can_start_step() is False

    def test_llm_calls_cap_exhaustion(self) -> None:
        budget = _budget(max_llm_calls=2)
        budget.record_llm_call()
        assert budget.exhausted_reason() is None
        budget.record_llm_call()
        assert budget.exhausted_reason() == CAP_LLM_CALLS
        assert budget.remaining_llm_calls() == 0

    def test_deadline_exhaustion(self) -> None:
        clock = FakeClock()
        budget = _budget(clock=clock, deadline_s=90.0)
        clock.advance(89.9)
        assert budget.exhausted_reason() is None
        clock.advance(0.1)
        assert budget.exhausted_reason() == CAP_DEADLINE

    def test_budget_guard_exhaustion(self) -> None:
        guard = FakeBudgetGuard(remaining=0.4)
        budget = _budget(guard=guard)
        assert budget.exhausted_reason() is None
        assert budget.remaining_rub() == 0.4
        guard.remaining = 0.0
        assert budget.exhausted_reason() == CAP_BUDGET_RUB

    def test_no_budget_guard_means_unknown_rub(self) -> None:
        budget = _budget(guard=None)
        assert budget.remaining_rub() is None
        assert budget.exhausted_reason() is None

    def test_last_iteration_allows_tool_but_blocks_new_step(self) -> None:
        budget = _budget(max_llm_calls=1)
        assert budget.can_start_step() is True
        assert budget.tool_block_reason() is None
        budget.record_step()
        budget.record_llm_call()
        # Текущая итерация уже оплачена: её act/finish разрешён, новая — нет.
        assert budget.tool_block_reason() is None
        assert budget.exhausted_reason() == CAP_STEPS
        assert budget.can_start_step() is False
        # Фактическое превышение капа (rogue-вызов мимо гейта) шлюз блокирует.
        budget.record_step()
        budget.record_llm_call()
        assert budget.tool_block_reason() == CAP_STEPS

    def test_separate_counters_and_snapshot(self) -> None:
        clock = FakeClock()
        guard = FakeBudgetGuard(remaining=1.5)
        budget = _budget(clock=clock, guard=guard)
        budget.record_step()
        budget.record_llm_call()
        budget.record_tool_call()
        assert budget.record_m1_failure() == 1
        assert budget.record_sql_failure() == 1
        clock.advance(2.5)
        snapshot = budget.snapshot()
        assert snapshot == {
            "steps": 1,
            "llm_calls": 1,
            "tool_calls": 1,
            "m1_failures": 1,
            "sql_failures": 1,
            "elapsed_s": 2.5,
            "remaining_llm_calls": 2,
            "remaining_rub": 1.5,
            "exhausted_reason": None,
        }

    def test_sql_failures_are_separate_restorable_and_resettable(self) -> None:
        budget = _budget()
        assert budget.record_sql_failure() == 1
        assert budget.record_sql_failure() == 2
        assert budget.m1_failures == 0
        restored = ReactBudget.restore(
            budget.counters(),
            max_llm_calls=3,
            deadline_s=90.0,
            clock=FakeClock(),
        )
        assert restored.sql_failures == 2
        assert restored.m1_failures == 0
        restored.reset_sql_failures()
        assert restored.sql_failures == 0
        assert restored.m1_failures == 0
        # Старые снимки без sql_failures дают 0 (обратная совместимость).
        legacy = ReactBudget.restore(
            {"steps": 1, "llm_calls": 1, "tool_calls": 0, "m1_failures": 1, "elapsed_s": 1.0},
            max_llm_calls=3,
            deadline_s=90.0,
            clock=FakeClock(),
        )
        assert legacy.sql_failures == 0


class TestM1Decision:
    def test_retry_before_attempt_limit(self) -> None:
        assert decide_invalid_action(attempt=1, budget_exhausted=False) is M1Decision.RETRY
        assert (
            decide_invalid_action(attempt=MAX_ATTEMPTS - 1, budget_exhausted=False)
            is M1Decision.RETRY
        )

    def test_attempt_limit_degrades(self) -> None:
        assert (
            decide_invalid_action(attempt=MAX_ATTEMPTS, budget_exhausted=False)
            is M1Decision.DEGRADE
        )
        assert (
            decide_invalid_action(attempt=MAX_ATTEMPTS + 1, budget_exhausted=False)
            is M1Decision.DEGRADE
        )

    def test_budget_exhaustion_wins_over_attempt_limit(self) -> None:
        assert decide_invalid_action(attempt=1, budget_exhausted=True) is M1Decision.BUDGET_STOP
        assert (
            decide_invalid_action(attempt=MAX_ATTEMPTS, budget_exhausted=True)
            is M1Decision.BUDGET_STOP
        )

    def test_attempt_must_be_positive(self) -> None:
        with pytest.raises(ValueError):
            decide_invalid_action(attempt=0, budget_exhausted=False)


def _settings(tmp_path, **overrides: object) -> Settings:
    values: dict[str, object] = {
        "_env_file": None,
        "llm_api_key": SecretStr("sk-test"),
        "model_cheap": "cheap",
        "model_mid": "mid",
        "model_strong": "strong",
        "budget_per_request_rub": 2.0,
        "model_cheap_price_in": 0,
        "model_cheap_price_out": 0,
        "model_mid_price_in": 0,
        "model_mid_price_out": 0,
        "model_strong_price_in": 0,
        "model_strong_price_out": 0,
        "embedding_model": "embed-1",
        "postgres_dsn": "postgresql://postgres:pw@127.0.0.1:5432/agent",
        "business_postgres_dsn": "postgresql://postgres:pw@127.0.0.1:5433/business",
        "agent_ro_dsn": "postgresql://agent_ro:pw@127.0.0.1:5433/business",
        "agent_trace_dsn": "postgresql://agent_trace:pw@127.0.0.1:5432/agent",
        "valkey_url": "redis://127.0.0.1:6379/0",
        "neo4j_uri": "bolt://127.0.0.1:7687",
        "neo4j_user": "neo4j",
        "neo4j_password": SecretStr("pw"),
        "agent_ro_password": SecretStr("agent_ro"),
        "agent_planner_password": SecretStr("agent_planner"),
        "agent_trace_password": SecretStr("agent_trace"),
        "registry_writer_password": SecretStr("registry_writer"),
        "trace_jsonl_path": tmp_path / "trace.jsonl",
        "trace_db_enabled": False,
    }
    values.update(overrides)
    return Settings(**values)  # type: ignore[arg-type]


class TestCompositionRuntime:
    def test_budget_caps_come_from_settings_and_are_per_run(self, tmp_path) -> None:
        settings = _settings(tmp_path, fsm_max_llm_calls=7, fsm_deadline_s=45.0)
        guard = FakeBudgetGuard(remaining=1.0)
        clock = FakeClock()
        runtime = build_react_runtime(
            settings=settings, budget_guard=guard, tracer=None, clock=clock
        )
        first = runtime.new_budget()
        first.record_step()
        second = runtime.new_budget()
        assert first.max_llm_calls == 7
        assert first.deadline_s == 45.0
        assert first.budget_guard is guard
        assert second.steps == 0 and second.llm_calls == 0
        assert runtime.catalog.names() == (
            "inspect_schema",
            "search_knowledge",
            "find_join_paths",
            "validate_sql",
            "check_cost",
            "execute_query",
            "ask_clarification",
            "finish",
        )
