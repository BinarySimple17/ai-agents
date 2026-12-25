"""Адаптер `RefreshJobStore` на PostgreSQL control-плоскости (S11028, ADR-015).

Таблица `agent_refresh_jobs` под `registry_writer` (гранты `ctrl_0003`:
`SELECT, INSERT, UPDATE`, без DELETE; последовательность `job_id`). Частичный
уникальный индекс `uq_agent_refresh_jobs_single_running` держит инвариант «не
более одного `running`-job»; постановка/`rerun_requested` в транзакции мутации
сериализованы `pg_advisory_xact_lock` (константа `REFRESH_ENQUEUE_LOCK_KEY`),
чтобы две конкурирующие мутации не получили IntegrityError вместо трактовки
«идёт job → rerun». Сбой БД — `AdminUnavailableError` с безопасным текстом.
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any

import psycopg

from text_to_sql_agent.application.ports.admin import (
    ADMIN_ACTION_REFRESH_START,
    ADMIN_OBJECT_TYPE_REFRESH_JOB,
    ADMIN_REFRESH_JOBS_LIMIT_DEFAULT,
    ADMIN_REFRESH_JOBS_LIMIT_MAX,
    REFRESH_JOB_ERROR_INTERRUPTED,
    REFRESH_JOB_STATUS_DONE,
    REFRESH_JOB_STATUS_FAILED,
    REFRESH_STEPS_INITIAL,
    AdminNotFoundError,
    AdminUnavailableError,
    RefreshActiveError,
    RefreshJob,
)
from text_to_sql_agent.application.ports.sql_executor import CONNECT_TIMEOUT_S
from text_to_sql_agent.infrastructure.memory.errors import shorten_error_message
from text_to_sql_agent.infrastructure.persistence.pg_admin_audit_log import append_audit

# Advisory lock постановки/claim-rerun: одна транзакция проверяет running-job
# и либо INSERT-ит новый, либо выставляет rerun_requested. ASCII 'REFR'.
REFRESH_ENQUEUE_LOCK_KEY = 0x52454652

_COLUMNS = "job_id, status, steps, error, started_by, started_at, finished_at, rerun_requested"
_INSERT_RETURNING = (
    "INSERT INTO agent_refresh_jobs (status, steps, started_by) "
    "VALUES ('running', %s::jsonb, %s) "
    f"RETURNING {_COLUMNS}"
)
_GET_SQL = f"SELECT {_COLUMNS} FROM agent_refresh_jobs WHERE job_id = %s"
_LIST_SQL = f"SELECT {_COLUMNS} FROM agent_refresh_jobs ORDER BY job_id DESC LIMIT %s"
_LATEST_SQL = f"SELECT {_COLUMNS} FROM agent_refresh_jobs ORDER BY job_id DESC LIMIT 1"
_UPDATE_STEPS_SQL = (
    "UPDATE agent_refresh_jobs SET steps = %s::jsonb WHERE job_id = %s AND status = 'running'"
)
_FINISH_SQL = (
    "UPDATE agent_refresh_jobs SET status = %s, error = %s, finished_at = now() "
    "WHERE job_id = %s AND status = 'running' RETURNING job_id"
)
_COMPLETE_SQL = (
    "UPDATE agent_refresh_jobs SET status = %s, error = %s, finished_at = now() "
    "WHERE job_id = %s AND status = 'running' "
    "RETURNING started_by, rerun_requested"
)
_INTERRUPT_SQL = (
    "UPDATE agent_refresh_jobs SET status = 'failed', error = %s, finished_at = now() "
    "WHERE status = 'running' RETURNING job_id"
)


def _steps_json(steps: Any) -> str:
    return json.dumps(steps, ensure_ascii=False, separators=(",", ":"))


def _job(row: tuple[Any, ...]) -> RefreshJob:
    (
        job_id,
        status,
        steps,
        error,
        started_by,
        started_at,
        finished_at,
        rerun_requested,
    ) = row
    if isinstance(steps, str):
        try:
            steps = json.loads(steps)
        except ValueError:
            steps = []
    return RefreshJob(
        job_id=int(job_id),
        status=str(status),
        steps=list(steps) if isinstance(steps, list) else [],
        error=str(error) if error is not None else None,
        started_by=str(started_by),
        started_at=started_at if isinstance(started_at, datetime) else None,
        finished_at=finished_at if isinstance(finished_at, datetime) else None,
        rerun_requested=bool(rerun_requested),
    )


def enqueue_refresh_in_tx(conn: psycopg.Connection, *, started_by: str) -> tuple[int | None, bool]:
    """Постановка refresh в открытой транзакции вызывающего (ADR-015 §4 п.7).

    Активного `running`-job нет → INSERT нового `running`-job (вернуть его id);
    активный есть → `rerun_requested=true` на нём (вернуть `(None, True)`).
    Без собственного commit; xact-лок сериализует проверку между мутациями.
    """
    conn.execute("SELECT pg_advisory_xact_lock(%s)", (REFRESH_ENQUEUE_LOCK_KEY,))
    active = conn.execute(
        "SELECT job_id FROM agent_refresh_jobs WHERE status = 'running' LIMIT 1"
    ).fetchone()
    if active is not None:
        conn.execute(
            "UPDATE agent_refresh_jobs SET rerun_requested = true WHERE job_id = %s",
            (int(active[0]),),
        )
        return None, True
    created = conn.execute(
        "INSERT INTO agent_refresh_jobs (status, steps, started_by) "
        "VALUES ('running', %s::jsonb, %s) RETURNING job_id",
        (_steps_json(REFRESH_STEPS_INITIAL), started_by),
    ).fetchone()
    return int(created[0]), False


class PgRefreshJobs:
    """Хранилище refresh-job (control-БД, роль `registry_writer`)."""

    def __init__(self, dsn: str) -> None:
        self._dsn = dsn

    def create_running(self, *, started_by: str) -> RefreshJob:
        try:
            with psycopg.connect(self._dsn, connect_timeout=CONNECT_TIMEOUT_S) as conn:
                with conn.transaction():
                    conn.execute("SELECT pg_advisory_xact_lock(%s)", (REFRESH_ENQUEUE_LOCK_KEY,))
                    active = conn.execute(
                        "SELECT job_id FROM agent_refresh_jobs WHERE status = 'running' LIMIT 1"
                    ).fetchone()
                    if active is not None:
                        raise RefreshActiveError(int(active[0]))
                    row = conn.execute(
                        _INSERT_RETURNING,
                        (_steps_json(REFRESH_STEPS_INITIAL), started_by),
                    ).fetchone()
                    if row is None:
                        raise AdminUnavailableError("создание refresh-job не вернуло строку")
                    # Ручной запуск — мутация админки: аудит в той же транзакции
                    # (ADR-015 §4 п.5); авто-постановка аудируется мутацией-источником.
                    append_audit(
                        conn,
                        actor_user_id=started_by,
                        action=ADMIN_ACTION_REFRESH_START,
                        object_type=ADMIN_OBJECT_TYPE_REFRESH_JOB,
                        object_id=str(int(row[0])),
                        before=None,
                        after={"status": "running"},
                    )
                return _job(row)
        except psycopg.Error as exc:
            raise AdminUnavailableError(
                f"refresh-job недоступен: {shorten_error_message(str(exc))}"
            ) from exc

    def get_job(self, job_id: int) -> RefreshJob:
        try:
            with psycopg.connect(self._dsn, connect_timeout=CONNECT_TIMEOUT_S) as conn:
                row = conn.execute(_GET_SQL, (job_id,)).fetchone()
        except psycopg.Error as exc:
            raise AdminUnavailableError(
                f"refresh-job недоступен: {shorten_error_message(str(exc))}"
            ) from exc
        if row is None:
            raise AdminNotFoundError("задача обновления не найдена")
        return _job(row)

    def list_jobs(self, limit: int = ADMIN_REFRESH_JOBS_LIMIT_DEFAULT) -> list[RefreshJob]:
        if limit < 1 or limit > ADMIN_REFRESH_JOBS_LIMIT_MAX:
            raise ValueError(f"limit вне диапазона 1..{ADMIN_REFRESH_JOBS_LIMIT_MAX}: {limit}")
        try:
            with psycopg.connect(self._dsn, connect_timeout=CONNECT_TIMEOUT_S) as conn:
                rows = conn.execute(_LIST_SQL, (limit,)).fetchall()
        except psycopg.Error as exc:
            raise AdminUnavailableError(
                f"список refresh-job недоступен: {shorten_error_message(str(exc))}"
            ) from exc
        return [_job(row) for row in rows]

    def latest_job(self) -> RefreshJob | None:
        try:
            with psycopg.connect(self._dsn, connect_timeout=CONNECT_TIMEOUT_S) as conn:
                row = conn.execute(_LATEST_SQL).fetchone()
        except psycopg.Error as exc:
            raise AdminUnavailableError(
                f"refresh-job недоступен: {shorten_error_message(str(exc))}"
            ) from exc
        return _job(row) if row is not None else None

    def update_steps(self, job_id: int, steps: list[dict[str, Any]]) -> None:
        try:
            with psycopg.connect(self._dsn, connect_timeout=CONNECT_TIMEOUT_S) as conn:
                conn.execute(_UPDATE_STEPS_SQL, (_steps_json(steps), job_id))
        except psycopg.Error as exc:
            raise AdminUnavailableError(
                f"обновление шагов refresh-job недоступно: {shorten_error_message(str(exc))}"
            ) from exc

    def finish(self, job_id: int, *, status: str, error: str | None = None) -> None:
        if status not in (REFRESH_JOB_STATUS_DONE, REFRESH_JOB_STATUS_FAILED):
            raise ValueError(f"недопустимый конечный статус refresh-job: {status}")
        try:
            with psycopg.connect(self._dsn, connect_timeout=CONNECT_TIMEOUT_S) as conn:
                row = conn.execute(_FINISH_SQL, (status, error, job_id)).fetchone()
        except psycopg.Error as exc:
            raise AdminUnavailableError(
                f"завершение refresh-job недоступно: {shorten_error_message(str(exc))}"
            ) from exc
        if row is None:
            raise AdminNotFoundError("running-задача обновления не найдена")

    def mark_interrupted(self) -> int:
        try:
            with psycopg.connect(self._dsn, connect_timeout=CONNECT_TIMEOUT_S) as conn:
                rows = conn.execute(_INTERRUPT_SQL, (REFRESH_JOB_ERROR_INTERRUPTED,)).fetchall()
        except psycopg.Error as exc:
            raise AdminUnavailableError(
                f"пометка прерванных refresh-job недоступна: {shorten_error_message(str(exc))}"
            ) from exc
        return len(rows)

    def complete_job(self, job_id: int, *, status: str, error: str | None = None) -> int | None:
        """Завершить job и поставить следующий при `rerun_requested` одной транзакцией.

        Под `pg_advisory_xact_lock` (сериализация с постановкой в транзакции
        мутации): UPDATE running → конечный статус; если стоял `rerun_requested`
        — сброс флага и, когда другого running-job нет, INSERT нового `running`.
        Окна «job завершён, но rerun ещё не поставлен» нет — мутация не теряет
        намерение и не создаёт дубль.
        """
        if status not in (REFRESH_JOB_STATUS_DONE, REFRESH_JOB_STATUS_FAILED):
            raise ValueError(f"недопустимый конечный статус refresh-job: {status}")
        try:
            with psycopg.connect(self._dsn, connect_timeout=CONNECT_TIMEOUT_S) as conn:
                with conn.transaction():
                    conn.execute("SELECT pg_advisory_xact_lock(%s)", (REFRESH_ENQUEUE_LOCK_KEY,))
                    row = conn.execute(_COMPLETE_SQL, (status, error, job_id)).fetchone()
                    if row is None:
                        raise AdminNotFoundError("running-задача обновления не найдена")
                    started_by = str(row[0])
                    rerun_requested = bool(row[1])
                    if not rerun_requested:
                        return None
                    conn.execute(
                        "UPDATE agent_refresh_jobs SET rerun_requested = false WHERE job_id = %s",
                        (job_id,),
                    )
                    active = conn.execute(
                        "SELECT job_id FROM agent_refresh_jobs WHERE status = 'running' LIMIT 1"
                    ).fetchone()
                    if active is not None:
                        return None
                    created = conn.execute(
                        "INSERT INTO agent_refresh_jobs (status, steps, started_by) "
                        "VALUES ('running', %s::jsonb, %s) RETURNING job_id",
                        (_steps_json(REFRESH_STEPS_INITIAL), started_by),
                    ).fetchone()
                    return int(created[0])
        except psycopg.Error as exc:
            raise AdminUnavailableError(
                f"завершение/повтор refresh-job недоступно: {shorten_error_message(str(exc))}"
            ) from exc


__all__ = ["PgRefreshJobs", "REFRESH_ENQUEUE_LOCK_KEY", "enqueue_refresh_in_tx"]
