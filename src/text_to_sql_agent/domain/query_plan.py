"""QueryPlan — типизированный код-артефакт планирования solve (S11007, ADR-014 §4.2).

Единый план: `JoinPlan` (таблицы/рёбра/версия графа/допущения/якоря) +
обязательные таблицы планирования (сущности вопроса и якоря глоссария).
Поля `JoinPlan` не дублируются: `tables`/`single_table`/`graph_version`/
`assumptions` — производные свойства. Однотабличный zero-edge план — валидный
`JoinPlan` без рёбер (`single_table=True`), а не отсутствие плана.

Без IO, без LLM (границы domain): входы валидатора/сверки — чистые данные.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, field_validator

from text_to_sql_agent.domain.join_plan import JoinPlan

__all__ = ["QueryPlan", "query_plan_matches_join_plan"]


class QueryPlan(BaseModel):
    """Единый код-артефакт планирования solve (кандидат `find_join_paths`/SQL-план).

    ``join_plan`` — код-собранный план по активному графу (рёбра не из текста
    модели). ``required_tables`` — обязательные таблицы планирования (явные
    сущности вопроса + якоря глоссария): кандидат обязан их покрывать
    (`find_join_paths` отдаёт только покрывающие кандидаты), для SQL-плана это
    диагностика выбранного кандидата, а не дополнительный план.
    """

    model_config = ConfigDict(frozen=True)

    join_plan: JoinPlan
    required_tables: tuple[str, ...] = Field(default_factory=tuple)

    @field_validator("required_tables")
    @classmethod
    def _required_tables_normalized(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        normalized: list[str] = []
        for table in value:
            name = str(table).strip()
            if not name:
                raise ValueError("QueryPlan.required_tables содержит пустое имя таблицы")
            if name not in normalized:
                normalized.append(name)
        return tuple(normalized)

    @property
    def tables(self) -> list[str]:
        """Таблицы плана (производное от `join_plan`, без дублирования)."""
        return self.join_plan.tables

    @property
    def single_table(self) -> bool:
        """Однотабличный zero-edge план (валидный `JoinPlan` без JOIN)."""
        return len(self.join_plan.edges) == 0 and len(self.join_plan.tables) == 1

    @property
    def graph_version(self) -> int:
        """Ревизия графа, по которой собран план (пин `join_plan`)."""
        return self.join_plan.graph_version

    @property
    def assumptions(self) -> list[str]:
        """Допущения плана (`usage_notes`/temporal — из `join_plan`)."""
        return self.join_plan.assumptions

    def covers_required(self) -> bool:
        """Покрывает ли план все обязательные таблицы планирования."""
        return set(self.required_tables) <= set(self.join_plan.tables)


def query_plan_matches_join_plan(query_plan: QueryPlan, join_plan: JoinPlan) -> bool:
    """Совпадение SQL-плана с кандидатом (R1 canon-check S11007).

    Сверяется множество таблиц и `graph_version`: SQL-план, построенный кодом
    из графа, обязан соответствовать одному из код-кандидатов `find_join_paths`.
    """
    return (
        frozenset(query_plan.join_plan.tables) == frozenset(join_plan.tables)
        and query_plan.join_plan.graph_version == join_plan.graph_version
    )
