"""Адаптер `AdminProposals` на PostgreSQL control-плоскости (S11030).

Чтение open-заявок `agent_edge_proposals` и dismiss под `registry_writer`
(гранты `ctrl_0003`: SELECT + UPDATE, **без DELETE/INSERT**; INSERT остаётся
`agent_planner` через `PgEdgeProposalStore`). Dismiss — `UPDATE status='rejected'`
в одной транзакции с аудитом `proposal.dismiss` (before/after только `status`:
`question_sample` — чужие вопросы, в аудит и события не попадает).

Частота пары (`hits`) считается в SQL как `COUNT(*)` open-строк пары
(`COUNT(*) OVER (PARTITION BY left_table, right_table)`): планировщик пишет
строку на случай, колонка `hits` не инкрементится. Сортировка очереди и
`LIMIT` — в SQL, не в Python/UI (R4 canon-check S11030).
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

import psycopg

from text_to_sql_agent.application.ports.admin import (
    ADMIN_ACTION_PROPOSAL_DISMISS,
    ADMIN_OBJECT_TYPE_PROPOSAL,
    ADMIN_PROPOSAL_STATUS_OPEN,
    ADMIN_PROPOSAL_STATUS_REJECTED,
    ADMIN_PROPOSALS_LIMIT_DEFAULT,
    ADMIN_PROPOSALS_LIMIT_MAX,
    AdminConflictError,
    AdminNotFoundError,
    AdminProposal,
    AdminUnavailableError,
)
from text_to_sql_agent.application.ports.sql_executor import CONNECT_TIMEOUT_S
from text_to_sql_agent.infrastructure.memory.errors import shorten_error_message
from text_to_sql_agent.infrastructure.persistence.pg_admin_audit_log import append_audit

_COLUMNS = "proposal_id, left_table, right_table, question_sample, hits, status, created_at"
_LIST_OPEN_SQL = """
SELECT proposal_id, left_table, right_table, question_sample, hits, status, created_at
FROM (
    SELECT proposal_id, left_table, right_table, question_sample,
           COUNT(*) OVER (PARTITION BY left_table, right_table) AS hits,
           status, created_at
    FROM agent_edge_proposals
    WHERE status = %s
) AS open_proposals
ORDER BY hits DESC, created_at DESC, proposal_id DESC
LIMIT %s
"""
_GET_FOR_UPDATE_SQL = (
    f"SELECT {_COLUMNS} FROM agent_edge_proposals WHERE proposal_id = %s FOR UPDATE"
)
_DISMISS_SQL = (
    "UPDATE agent_edge_proposals SET status = %s "
    "WHERE proposal_id = %s AND status = %s "
    f"RETURNING {_COLUMNS}"
)


def _proposal(row: tuple[Any, ...]) -> AdminProposal:
    (
        proposal_id,
        left_table,
        right_table,
        question_sample,
        hits,
        status,
        created_at,
    ) = row
    return AdminProposal(
        proposal_id=int(proposal_id),
        left_table=str(left_table),
        right_table=str(right_table),
        question_sample=str(question_sample),
        hits=int(hits),
        status=str(status),
        created_at=created_at if isinstance(created_at, datetime) else None,
    )


class PgAdminProposals:
    """Очередь заявок `agent_edge_proposals` под `registry_writer`."""

    def __init__(self, dsn: str) -> None:
        self._dsn = dsn

    def list_open(self, *, limit: int = ADMIN_PROPOSALS_LIMIT_DEFAULT) -> list[AdminProposal]:
        if (
            isinstance(limit, bool)
            or not isinstance(limit, int)
            or not 1 <= limit <= ADMIN_PROPOSALS_LIMIT_MAX
        ):
            raise ValueError(f"limit вне диапазона 1..{ADMIN_PROPOSALS_LIMIT_MAX}: {limit}")
        try:
            with psycopg.connect(self._dsn, connect_timeout=CONNECT_TIMEOUT_S) as conn:
                rows = conn.execute(_LIST_OPEN_SQL, (ADMIN_PROPOSAL_STATUS_OPEN, limit)).fetchall()
        except psycopg.Error as exc:
            raise AdminUnavailableError(
                f"очередь заявок недоступна: {shorten_error_message(str(exc))}"
            ) from exc
        return [_proposal(row) for row in rows]

    def dismiss(self, *, actor_user_id: str, proposal_id: int) -> None:
        if isinstance(proposal_id, bool) or not isinstance(proposal_id, int):
            raise ValueError("proposal_id должен быть целым числом")
        try:
            with psycopg.connect(self._dsn, connect_timeout=CONNECT_TIMEOUT_S) as conn:
                with conn.transaction():
                    row = conn.execute(_GET_FOR_UPDATE_SQL, (proposal_id,)).fetchone()
                    if row is None:
                        raise AdminNotFoundError("заявка не найдена")
                    current = _proposal(row)
                    if current.status != ADMIN_PROPOSAL_STATUS_OPEN:
                        raise AdminConflictError("заявка уже обработана")
                    updated_row = conn.execute(
                        _DISMISS_SQL,
                        (
                            ADMIN_PROPOSAL_STATUS_REJECTED,
                            proposal_id,
                            ADMIN_PROPOSAL_STATUS_OPEN,
                        ),
                    ).fetchone()
                    if updated_row is None:
                        raise AdminConflictError("не удалось отклонить заявку")
                    append_audit(
                        conn,
                        actor_user_id=actor_user_id,
                        action=ADMIN_ACTION_PROPOSAL_DISMISS,
                        object_type=ADMIN_OBJECT_TYPE_PROPOSAL,
                        object_id=str(proposal_id),
                        before={"status": ADMIN_PROPOSAL_STATUS_OPEN},
                        after={"status": ADMIN_PROPOSAL_STATUS_REJECTED},
                    )
        except psycopg.Error as exc:
            raise AdminUnavailableError(
                f"очередь заявок недоступна: {shorten_error_message(str(exc))}"
            ) from exc
