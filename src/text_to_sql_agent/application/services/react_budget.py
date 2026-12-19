"""Счётчики и капы ReAct-эпизода solve (ADR-014 §4.5; S11004).

Per-run value object: живёт в state прогона, а не в инстансе шлюза (шлюз
stateless — ruling R4 canon-check S11004). Значения капов приходят из
composition (`Settings.fsm_max_llm_calls`/`fsm_deadline_s` и `BudgetGuard`), сам
application-слой `Settings` не читает.

Модель счётчиками не управляет: итерация ReAct = один LLM-вызов `reason`,
поэтому потолок итераций — остаток `fsm_max_llm_calls`; отдельные счётчики
(`steps`/`llm_calls`/`tool_calls`) ведутся для трассы и раннего стопа. Стоимость
₽ — только из `BudgetGuard` (единственный источник). Политика M1 для
невалидного/отсутствующего действия опирается на `m1_policy.MAX_ATTEMPTS`
(без дубля числа) и решается чистой функцией `decide_invalid_action`.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from text_to_sql_agent.application.ports.budget_guard import BudgetGuard
from text_to_sql_agent.application.services.m1_policy import MAX_ATTEMPTS

# Причины исчерпания капов (стабильные имена для наблюдений/трассы)
CAP_STEPS = "steps"
CAP_LLM_CALLS = "llm_calls"
CAP_DEADLINE = "deadline"
CAP_BUDGET_RUB = "budget_rub"

# Точность round в snapshot (секунды/рубли) — для читаемой трассы, не логика.
_SNAPSHOT_S_DIGITS = 3
_SNAPSHOT_RUB_DIGITS = 6


class M1Decision(StrEnum):
    """Кодовое решение после невалидного/отсутствующего действия модели."""

    RETRY = "retry"
    DEGRADE = "degrade"
    BUDGET_STOP = "budget_stop"


def decide_invalid_action(*, attempt: int, budget_exhausted: bool) -> M1Decision:
    """Правило «повтор по M1 или терминал» (ADR-007 M1; ADR-014 §4.5).

    `attempt` — номер завершившейся неуспешной попытки (1-based; 1..3).
    Исчерпание бюджета важнее исчерпания M1: неполный прогон честно помечается
    `budget_stop` (incomplete), а не общим `degrade`. Модель решение не
    выбирает — только код по счётчику и факту бюджета.
    """
    if attempt < 1:
        raise ValueError("attempt обязан быть >= 1 (номер завершившейся попытки)")
    if budget_exhausted:
        return M1Decision.BUDGET_STOP
    if attempt >= MAX_ATTEMPTS:
        return M1Decision.DEGRADE
    return M1Decision.RETRY


@dataclass
class ReactBudget:
    """Per-run счётчики и проверки капов ReAct-эпизода (не singleton)."""

    max_llm_calls: int
    deadline_s: float
    budget_guard: BudgetGuard | None = None
    clock: Callable[[], float] = time.monotonic
    started_at: float = field(init=False)
    steps: int = field(default=0, init=False)
    llm_calls: int = field(default=0, init=False)
    tool_calls: int = field(default=0, init=False)
    m1_failures: int = field(default=0, init=False)
    # S11008 (D-068 R3): последовательные неудачные SQL-попытки (validate/
    # check_cost/execute); отдельно от накопительного m1_failures, сбрасывается
    # успехом SQL-инструмента.
    sql_failures: int = field(default=0, init=False)

    def __post_init__(self) -> None:
        if self.max_llm_calls < 1:
            raise ValueError("ReactBudget.max_llm_calls обязан быть >= 1")
        if self.deadline_s <= 0:
            raise ValueError("ReactBudget.deadline_s обязан быть > 0")
        self.started_at = self.clock()

    @classmethod
    def restore(
        cls,
        counters: dict[str, Any] | None,
        *,
        max_llm_calls: int,
        deadline_s: float,
        budget_guard: BudgetGuard | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> ReactBudget:
        """Восстановить счётчики из сериализуемого снимка state (S11005, ruling R2).

        Снимок — сырые счётчики (`steps`/`llm_calls`/`tool_calls`/`m1_failures`/
        `sql_failures`/`elapsed_s`), не `snapshot()`: `elapsed_s` перевзводит
        `started_at` от текущего monotonic-часа (дедлайн — кап обработки,
        прецедент ruling R6 S08). `budget_guard` и `clock` приходят из
        composition, не из state.
        """
        counters = counters or {}
        budget = cls(
            max_llm_calls=max_llm_calls,
            deadline_s=deadline_s,
            budget_guard=budget_guard,
            clock=clock,
        )
        elapsed = max(0.0, float(counters.get("elapsed_s", 0.0)))
        budget.started_at = budget.clock() - elapsed
        budget.steps = max(0, int(counters.get("steps", 0)))
        budget.llm_calls = max(0, int(counters.get("llm_calls", 0)))
        budget.tool_calls = max(0, int(counters.get("tool_calls", 0)))
        budget.m1_failures = max(0, int(counters.get("m1_failures", 0)))
        budget.sql_failures = max(0, int(counters.get("sql_failures", 0)))
        return budget

    def counters(self) -> dict[str, Any]:
        """Сырые счётчики для state (восстанавливаются `restore`, S11005)."""
        return {
            "steps": self.steps,
            "llm_calls": self.llm_calls,
            "tool_calls": self.tool_calls,
            "m1_failures": self.m1_failures,
            "sql_failures": self.sql_failures,
            "elapsed_s": self.elapsed_s(),
        }

    @property
    def max_steps(self) -> int:
        """Потолок итераций ReAct = потолок LLM-вызовов `reason` (1 итерация = 1 вызов)."""
        return self.max_llm_calls

    def elapsed_s(self) -> float:
        """Прошедшее с начала прогона время, секунды (не меньше нуля)."""
        return max(0.0, self.clock() - self.started_at)

    def remaining_llm_calls(self) -> int:
        """Остаток LLM-вызовов до капа (не меньше нуля)."""
        return max(0, self.max_llm_calls - self.llm_calls)

    def remaining_rub(self) -> float | None:
        """Остаток ₽ из BudgetGuard (None — гвард не подключён в этом контуре)."""
        if self.budget_guard is None:
            return None
        return max(0.0, self.budget_guard.remaining_rub())

    def exhausted_reason(self) -> str | None:
        """Первый исчерпанный кап (`CAP_*`) для НОВОЙ работы или None.

        ``steps >= max_steps`` / ``llm_calls >= max_llm_calls`` — запрет начинать
        следующую итерацию/LLM-вызов. Для инструмента в уже начатой итерации
        используйте ``tool_block_reason()`` (её вызов уже оплачен).
        """
        if self.steps >= self.max_steps:
            return CAP_STEPS
        if self.llm_calls >= self.max_llm_calls:
            return CAP_LLM_CALLS
        if self.elapsed_s() >= self.deadline_s:
            return CAP_DEADLINE
        if self.budget_guard is not None and self.budget_guard.remaining_rub() <= 0:
            return CAP_BUDGET_RUB
        return None

    def tool_block_reason(self) -> str | None:
        """Причина отказа инструменту ДО вызова (дедлайн/₽ и превышение капов).

        В отличие от ``exhausted_reason`` (запрет новой итерации), текущая уже
        начатая итерация не считается исчерпанием: её LLM-вызов ``reason`` и
        ``record_step`` уже учтены, поэтому ``act``/``finish`` этой итерации
        разрешены даже при ``llm_calls == max_llm_calls`` (иначе при капе 1
        единственный вызов модели не мог бы позвать ни одного инструмента).
        Блокируем только фактическое превышение капа (rogue-вызов мимо гейта)
        и общие дедлайн/₽.
        """
        if self.steps > self.max_steps:
            return CAP_STEPS
        if self.llm_calls > self.max_llm_calls:
            return CAP_LLM_CALLS
        if self.elapsed_s() >= self.deadline_s:
            return CAP_DEADLINE
        if self.budget_guard is not None and self.budget_guard.remaining_rub() <= 0:
            return CAP_BUDGET_RUB
        return None

    def can_start_step(self) -> bool:
        """Можно ли начать очередную итерацию `reason` (капы/дедлайн/₽)."""
        return self.exhausted_reason() is None

    def record_step(self) -> None:
        """Отметить начатую итерацию ReAct (для трассы и early stop)."""
        self.steps += 1

    def record_llm_call(self) -> None:
        """Отметить фактический LLM-вызов (расход капа)."""
        self.llm_calls += 1

    def record_tool_call(self) -> None:
        """Отметить фактический вызов инструмента через ToolGateway."""
        self.tool_calls += 1

    def record_m1_failure(self) -> int:
        """Учесть невалидное/отсутствующее действие; вернуть номер попытки (1-based)."""
        self.m1_failures += 1
        return self.m1_failures

    def record_sql_failure(self) -> int:
        """Учесть неудачную SQL-попытку (validate/check_cost/execute); вернуть номер."""
        self.sql_failures += 1
        return self.sql_failures

    def reset_sql_failures(self) -> None:
        """Сбросить счётчик последовательных SQL-неудач (успех SQL-инструмента)."""
        self.sql_failures = 0

    def snapshot(self) -> dict[str, Any]:
        """Факты счётчиков для трассы/событий (без сырых данных)."""
        remaining_rub = self.remaining_rub()
        return {
            "steps": self.steps,
            "llm_calls": self.llm_calls,
            "tool_calls": self.tool_calls,
            "m1_failures": self.m1_failures,
            "sql_failures": self.sql_failures,
            "elapsed_s": round(self.elapsed_s(), _SNAPSHOT_S_DIGITS),
            "remaining_llm_calls": self.remaining_llm_calls(),
            "remaining_rub": (
                round(remaining_rub, _SNAPSHOT_RUB_DIGITS) if remaining_rub is not None else None
            ),
            "exhausted_reason": self.exhausted_reason(),
        }
