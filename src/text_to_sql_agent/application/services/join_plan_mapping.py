"""Маппинг ребра графа пути → ребро JoinPlan (общий код S11005 → S11007).

Выделено из `plan_joins_service` (S11005, ruling R1 canon-check): тем же
маппингом пользуется код-сборка `JoinPlan` для инструментов solve
(`SolveSqlValidationService`). Политика — из семантики реестра (`EdgeSemantics`),
не из SQL/модели.
"""

from __future__ import annotations

from text_to_sql_agent.application.ports.schema_graph_store import EdgeSemantics, JoinEdge

__all__ = ["columns_for_direction", "fanout_one_side"]


def fanout_one_side(sem: EdgeSemantics) -> str:
    """Сторона «1» fan-out ребра из cardinality (feat-023, ruling R3 ARCH-GATE
    S32): «1:n» — левая таблица, «n:1» — правая; guard=False — "" (проверка
    fan-out не применяется). Guard на «n:m»/«1:1»/пустой cardinality — дрейф
    реестра: сторона «1» не определена, политика validate_sql была бы
    невычислимой — fail-closed ValueError (прецедент BL-050(c)), честный FAIL
    плана, не «не проверили → пропустили».
    """
    if not sem.fanout_guard:
        return ""
    if sem.cardinality == "1:n":
        return sem.left_table
    if sem.cardinality == "n:1":
        return sem.right_table
    raise ValueError(
        f"ребро {sem.rel_id}: fanout_guard=true при cardinality {sem.cardinality!r} — "
        "сторона «1» не определена; guard-ребро реестра обязано нести cardinality 1:n/n:1"
    )


def columns_for_direction(
    edge: JoinEdge, sem: EdgeSemantics
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Ключи джойна по направлению обхода: from_columns принадлежат from_table.

    Для inner направление обхода может быть развёрнуто против left/right реестра
    (джойн физически симметричен); left-рёбра нормализуются до плана (BL-049).
    Расхождение таблиц пути и семантики — дрейф, fail-closed ValueError
    (семантика только что прочитана из реестра).
    """
    if edge.from_table == sem.left_table and edge.to_table == sem.right_table:
        return sem.left_columns, sem.right_columns
    if edge.from_table == sem.right_table and edge.to_table == sem.left_table:
        return sem.right_columns, sem.left_columns
    raise ValueError(
        f"ребро {edge.rel_id}: направление пути {edge.from_table}→{edge.to_table} "
        f"не совпадает с реестром {sem.left_table}/{sem.right_table}"
    )
