"""Адаптер `QueryCostEstimator` на psycopg 3: EXPLAIN (FORMAT JSON) без ANALYZE.

S11008/D-068 R1: отдельный от `SQLExecutor` read-only канал оценки стоимости.
Соединение — строго `AGENT_RO_DSN` с общей read-only преамбулой пакета
(`_pg_readonly`): second-lock, `statement_timeout`, RLS-GUC, `prepare=True`.
Наружу уходит только агрегатная сводка плана; сырое дерево/строки данных,
а также префикс `ANALYZE` не покидают адаптер и не формируются никогда.
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping
from typing import Any

import psycopg

from text_to_sql_agent.application.ports.query_cost import (
    MAX_COST_NODE_TYPES,
    QueryCostEstimate,
)
from text_to_sql_agent.application.ports.sql_executor import (
    ROW_LIMIT,
    STATEMENT_TIMEOUT_S,
    SQLExecutionError,
    SQLFailureClass,
)
from text_to_sql_agent.domain.entities import RunContext
from text_to_sql_agent.infrastructure.persistence._pg_readonly import (
    classify_pg_error,
    readonly_transaction,
    shorten_db_message,
    wrap_select,
)

# Префикс EXPLAIN единственный: ANALYZE не добавляется ни при каких условиях.
_EXPLAIN_PREFIX = "EXPLAIN (FORMAT JSON) "
# Защитные пределы разбора плана: сводка остаётся компактной и на большом дереве.
# 64 — с запасом на штатные Node Type PostgreSQL; 256 узлов — практический потолок
# плана бизнес-запроса, при превышении обход прекращается (payload не раздувается).
_MAX_NODE_TYPE_CHARS = 64
_MAX_PLAN_NODES = 256


def build_explain_sql(sql: str, row_limit: int = ROW_LIMIT) -> str:
    """Собрать `EXPLAIN (FORMAT JSON)` над обёрнутым SELECT (никогда не ANALYZE)."""
    return f"{_EXPLAIN_PREFIX}{wrap_select(sql, row_limit)}"


def _number(value: Any) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 0.0
    if not math.isfinite(number) or number < 0:
        return 0.0
    return number


def _plan_mapping(value: Any) -> Mapping[str, Any] | None:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (TypeError, ValueError):
            return None
    if isinstance(value, list):
        if not value:
            return None
        value = value[0]
    if not isinstance(value, Mapping):
        return None
    plan = value.get("Plan")
    return plan if isinstance(plan, Mapping) else None


def parse_explain_estimate(value: Any) -> QueryCostEstimate:
    """Разобрать JSON-план EXPLAIN в компактные агрегаты (без сырых строк)."""
    root = _plan_mapping(value)
    if root is None:
        raise SQLExecutionError("EXPLAIN вернул неожиданный формат плана", SQLFailureClass.UNKNOWN)
    total_cost = _number(root.get("Total Cost"))
    estimated_rows = int(_number(root.get("Plan Rows")))
    node_types: list[str] = []
    node_count = 0
    warnings = 0
    stack: list[Any] = [root]
    while stack and node_count < _MAX_PLAN_NODES:
        node = stack.pop()
        if not isinstance(node, Mapping):
            continue
        node_count += 1
        node_type = str(node.get("Node Type") or "").strip()
        if node_type and node_type not in node_types and len(node_types) < MAX_COST_NODE_TYPES:
            node_types.append(node_type[:_MAX_NODE_TYPE_CHARS])
        raw_warnings = node.get("Warnings")
        if isinstance(raw_warnings, list):
            warnings += len(raw_warnings)
        children = node.get("Plans")
        if isinstance(children, list):
            for child in reversed(children):
                stack.append(child)
    return QueryCostEstimate(
        total_cost=total_cost,
        estimated_rows=estimated_rows,
        node_count=node_count,
        node_types=tuple(node_types),
        warnings_count=warnings,
    )


class PostgresQueryCostEstimator:
    """Реализация `QueryCostEstimator`: только EXPLAIN, без исполнения запроса."""

    def __init__(
        self,
        dsn: str,
        *,
        row_limit: int = ROW_LIMIT,
        statement_timeout_s: int = STATEMENT_TIMEOUT_S,
    ) -> None:
        self._dsn = dsn
        self._row_limit = row_limit
        self._statement_timeout_s = statement_timeout_s

    def estimate(self, sql: str, *, ctx: RunContext) -> QueryCostEstimate:
        explain_sql = build_explain_sql(sql, self._row_limit)
        try:
            with readonly_transaction(
                self._dsn, ctx=ctx, statement_timeout_s=self._statement_timeout_s
            ) as conn:
                cursor = conn.execute(explain_sql, prepare=True)
                row = cursor.fetchone()
        except psycopg.Error as exc:
            error_class = classify_pg_error(exc)
            raise SQLExecutionError(
                f"БД отклонила EXPLAIN ({error_class.value}): {shorten_db_message(str(exc))}",
                error_class,
            ) from exc
        if not isinstance(row, Mapping):
            raise SQLExecutionError("EXPLAIN не вернул строку плана", SQLFailureClass.UNKNOWN)
        value = row.get("QUERY PLAN")
        if value is None and row:
            value = next(iter(row.values()))
        return parse_explain_estimate(value)
