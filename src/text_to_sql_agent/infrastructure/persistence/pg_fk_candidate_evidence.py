"""Чтение очереди FK-кандидатов и запись evidence (S90/BL-105).

Очередь `agent_fk_candidates` (`ctrl_0005`) — control plane, сервисный
`POSTGRES_DSN`; evidence — append-only `agent_fk_candidate_evidence` (`ctrl_0011`).
Чтение только open-строк по `(ds_id, schema_name)`: allowlist проверяет
composition, а не SQL — отсутствующая в реестре таблица должна дать явную
причину (`table_not_allowlisted`), а не «0 кандидатов».

Идемпотентность записи — на уникальности `(candidate_id, snapshot_revision,
fingerprint)` и `ON CONFLICT … DO NOTHING` (R2): повторный прогон на тех же
данных не плодит строк и не двигает историю; смена данных даёт новую строку.
Текст ошибок безопасен (sqlstate/класс), DSN и значений ключей нет.
"""

import json
from collections.abc import Iterable

import psycopg

from text_to_sql_agent.application.ports.sql_executor import CONNECT_TIMEOUT_S
from text_to_sql_agent.domain.fk_candidates import CandidateEvidence, FkCandidateRow

_OPEN_STATUS = "open"

_READ_OPEN_SQL = """
SELECT candidate_id, ds_id, schema_name, left_table, left_columns,
       right_table, right_columns
FROM agent_fk_candidates
WHERE status = %s AND ds_id = %s AND schema_name = %s
ORDER BY candidate_id
"""

_WRITE_EVIDENCE_SQL = """
INSERT INTO agent_fk_candidate_evidence
    (candidate_id, snapshot_revision, fingerprint, verdict, checks, cost, errors)
VALUES (%s, %s, %s, %s, %s::jsonb, %s::jsonb, %s::jsonb)
ON CONFLICT ON CONSTRAINT uq_agent_fk_candidate_evidence_identity DO NOTHING
"""


class FkCandidateStoreError(RuntimeError):
    """Очередь/evidence недоступны; текст безопасен (без DSN/host/user)."""


def _error_reason(exc: psycopg.Error) -> str:
    sqlstate = getattr(exc, "sqlstate", None) or "unknown"
    return f"sqlstate={sqlstate}, {type(exc).__name__}"


def _as_tuple(value: Iterable[object] | None) -> tuple[str, ...]:
    return tuple(str(item).strip().lower() for item in (value or ()))


class PgFkCandidateStore:
    """Open-кандидаты и append-only evidence — сервисным DSN (R1/R2)."""

    def __init__(self, dsn: str, *, connect_timeout_s: float = CONNECT_TIMEOUT_S) -> None:
        self._dsn = dsn
        self._connect_timeout_s = connect_timeout_s

    def read_open(self, ds_id: str, schema_name: str) -> tuple[FkCandidateRow, ...]:
        """Open-кандидаты источника; пустая очередь — пустой кортеж, не ошибка."""
        schema = str(schema_name).strip().lower()
        if not schema:
            raise FkCandidateStoreError("схема очереди не задана — дефект стыка")
        try:
            with psycopg.connect(self._dsn, connect_timeout=self._connect_timeout_s) as conn:
                rows = conn.execute(_READ_OPEN_SQL, (_OPEN_STATUS, ds_id, schema)).fetchall()
        except psycopg.Error as exc:
            raise FkCandidateStoreError(
                f"очередь FK-кандидатов недоступна ({_error_reason(exc)})"
            ) from exc
        return tuple(
            FkCandidateRow(
                candidate_id=int(row[0]),
                ds_id=str(row[1]),
                schema_name=str(row[2]),
                left_table=str(row[3]).strip().lower(),
                left_columns=_as_tuple(row[4]),
                right_table=str(row[5]).strip().lower(),
                right_columns=_as_tuple(row[6]),
            )
            for row in rows
        )

    def write_evidence(self, evidence: CandidateEvidence) -> str:
        """Записать evidence; возврат `written` | `unchanged` (тот же fingerprint)."""
        payload = evidence.db_payload()
        try:
            with psycopg.connect(self._dsn, connect_timeout=self._connect_timeout_s) as conn:
                cursor = conn.execute(
                    _WRITE_EVIDENCE_SQL,
                    (
                        payload["candidate_id"],
                        payload["snapshot_revision"],
                        payload["fingerprint"],
                        payload["verdict"],
                        json.dumps(payload["checks"], ensure_ascii=False, sort_keys=True),
                        json.dumps(payload["cost"], ensure_ascii=False, sort_keys=True),
                        json.dumps(payload["errors"], ensure_ascii=False, sort_keys=True),
                    ),
                )
                return "written" if cursor.rowcount else "unchanged"
        except psycopg.Error as exc:
            raise FkCandidateStoreError(
                f"запись evidence кандидата не удалась ({_error_reason(exc)})"
            ) from exc


__all__ = ["FkCandidateStoreError", "PgFkCandidateStore"]
