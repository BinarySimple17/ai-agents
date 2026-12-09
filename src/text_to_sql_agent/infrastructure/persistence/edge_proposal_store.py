"""Адаптер `EdgeProposalStore` — INSERT заявки в agent_edge_proposals (S09 Task 4).

Канал записи — ruling Q1 ARCH-GATE S09: DSN `agent_planner`; миграция 0009
выдала INSERT на таблицу + USAGE на serial-последовательность (без USAGE на
sequence INSERT падает с permission denied). SELECT/UPDATE/DELETE не выданы:
append-only через отсутствие грантов (прецедент 0002:92), без RETURNING —
заявка пишется вслепую, факт успеха = отсутствие исключения.

Заявка — settings-plane write кодом узла (не пользовательский SQL): MUST
«read-only agent_ro» не затрагивается; приватность «question_sample — чужие
вопросы» (0002) не задета — INSERT не читает чужие строки.
"""

import psycopg

from text_to_sql_agent.application.ports.edge_proposal_store import EdgeProposalError
from text_to_sql_agent.application.ports.sql_executor import CONNECT_TIMEOUT_S
from text_to_sql_agent.domain.entities import RunContext
from text_to_sql_agent.infrastructure.errors import shorten_message

# Приватность сэмпла вопроса (ADR-006 §4.4): политика отдельная от диагностики
# стыков, хотя значение совпадает — менять по требованиям сэмпла (review S87 M4).
_QUESTION_SAMPLE_MAX_CHARS = 300

_INSERT_SQL = """
INSERT INTO agent_edge_proposals (left_table, right_table, question_sample)
VALUES (%s, %s, %s)
"""


class PgEdgeProposalStore:
    """Заявки в PostgreSQL под agent_planner; соединение на вызов (заявки редки)."""

    def __init__(self, planner_dsn: str) -> None:
        self._planner_dsn = planner_dsn

    def record_missing_edge(
        self,
        *,
        left_table: str,
        right_table: str,
        question_sample: str,
        ctx: RunContext,
    ) -> None:
        del ctx  # identity владельца очереди — planner-канал; trace_id — V4 (FSM-трейсинг)
        if not left_table or not right_table:
            raise ValueError("left_table/right_table обязательны")
        sample = shorten_message(question_sample, max_chars=_QUESTION_SAMPLE_MAX_CHARS)
        if not sample:
            raise ValueError("question_sample пуст (нормализация whitespace)")
        try:
            with psycopg.connect(
                self._planner_dsn,
                connect_timeout=CONNECT_TIMEOUT_S,
            ) as conn:
                conn.execute(_INSERT_SQL, (left_table, right_table, sample))
        except psycopg.Error as exc:
            raise EdgeProposalError(
                f"заявку записать не удалось: {shorten_message(str(exc))}"
            ) from exc
