"""Порт `QueryCostEstimator` — оценка стоимости SELECT через EXPLAIN (S11008).

Отдельный от `SQLExecutor` порт (D-068 R1): оценка плана не исполняет
пользовательский запрос и не возвращает строки/колонки данных. Реализация
обязана использовать read-only канал (`agent_ro`, second-lock, timeout) и
только `EXPLAIN` без `ANALYZE`; модельный SQL приходит уже после AST-валидации.
Ошибки стыка — существующие `SQLExecutionError`/`SQLFailureClass`.
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field

from text_to_sql_agent.domain.entities import RunContext

# Кап типов узлов плана в компактном DTO: модель получает сводку, не сырой план.
MAX_COST_NODE_TYPES = 16


class QueryCostEstimate(BaseModel):
    """Компактная оценка плана (только агрегаты, без сырого дерева/строк)."""

    model_config = ConfigDict(frozen=True)

    total_cost: float = Field(default=0.0, ge=0.0)
    estimated_rows: int = Field(default=0, ge=0)
    node_count: int = Field(default=0, ge=0)
    node_types: tuple[str, ...] = Field(default_factory=tuple, max_length=MAX_COST_NODE_TYPES)
    warnings_count: int = Field(default=0, ge=0)


@runtime_checkable
class QueryCostEstimator(Protocol):
    """Порт оценки стоимости валидированного SELECT (только EXPLAIN, без ANALYZE)."""

    def estimate(self, sql: str, *, ctx: RunContext) -> QueryCostEstimate: ...
