"""Оркестратор фоновой refresh-задачи (S11028, ADR-015 §4 п.7).

Слой `application/services`: без внешнего IO — порт `RefreshJobStore` и инъецированные
step-callable (composition собирает шаги `ingest_schema_snapshot` →
`index_knowledge` → `sync_graph`); диагностический WARNING (безопасный текст,
без raw traceback/DSN — ruling R2 S11032/BL-121) — при сбое `finish`.
Один воркер на процесс `agent-api`
(`_worker_lock`): последовательно проходит шаги job-а, сохраняет статусы в
`steps`/`error`, по завершении фиксирует `done`/`failed` и, если на job-е
выставлен `rerun_requested` (мутация во время running), сбрасывает флаг и
продолжает цикл на новом `running`-job (ADR-015 §4 п.7).

Ошибки шагов — сокращённым безопасным текстом (без DSN/секретов,
`safe_error_text`); `/readyz` от job не зависит. События `refresh.job.*`
эмитятся через инъецированный callback (резидентный tracer рантайма, не
одноразового контейнера).
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from text_to_sql_agent.application.ports.admin import (
    ADMIN_REFRESH_ERROR_MAX_CHARS,
    REFRESH_JOB_STATUS_DONE,
    REFRESH_JOB_STATUS_FAILED,
    REFRESH_JOB_STATUS_RUNNING,
    AdminActionError,
    AdminNotFoundError,
    AdminUnavailableError,
    RefreshJob,
    RefreshJobStore,
)
from text_to_sql_agent.application.ports.tracer import (
    EVENT_REFRESH_JOB_FAILED,
    EVENT_REFRESH_JOB_FINISHED,
    EVENT_REFRESH_JOB_STARTED,
)
from text_to_sql_agent.application.services.admin_safety import safe_error_text

EventRecorder = Callable[[str, dict[str, Any]], None]
StepDetail = str | None
_LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class RefreshStepSpec:
    """Шаг refresh: имя (SoT — порт admin) и callable, возвращающий сводку."""

    name: str
    run: Callable[[], StepDetail]


def _trim_detail(detail: StepDetail) -> StepDetail:
    if detail is None:
        return None
    text = " ".join(str(detail).split())
    if not text:
        return None
    if len(text) <= ADMIN_REFRESH_ERROR_MAX_CHARS:
        return text
    return text[: ADMIN_REFRESH_ERROR_MAX_CHARS - 1] + "…"


class RefreshJobService:
    """Оркестратор шагов refresh-job; поток запускает сторона `apps`/composition."""

    def __init__(
        self,
        *,
        store: RefreshJobStore,
        steps: Sequence[RefreshStepSpec],
        record_event: EventRecorder | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._store = store
        self._steps = tuple(steps)
        self._event_callback = record_event
        self._clock = clock
        self._worker_lock = threading.Lock()

    # --- операции API ---

    def start_manual(self, *, actor_user_id: str) -> RefreshJob:
        """Ручной запуск: INSERT running; при активном job — `RefreshActiveError`."""
        return self._store.create_running(started_by=actor_user_id)

    def list_jobs(self, limit: int) -> list[RefreshJob]:
        return self._store.list_jobs(limit)

    def get_job(self, job_id: int) -> RefreshJob:
        return self._store.get_job(job_id)

    def fail_started(self, job_id: int) -> None:
        """Старт потока после INSERT не удался — job `failed` (нет «зомби» running).

        Событие `refresh.job.failed` эмитится всегда; если пометка в store не
        удалась (control-БД недоступна) — ошибка поднимается вызывающему, а не
        теряется молча.
        """
        message = "не удалось запустить обработчик обновления"
        finish_error: AdminUnavailableError | AdminActionError | None = None
        try:
            self._store.finish(job_id, status=REFRESH_JOB_STATUS_FAILED, error=message)
        except (AdminUnavailableError, AdminActionError) as exc:
            finish_error = exc
        self._record_event(
            EVENT_REFRESH_JOB_FAILED,
            {
                "job_id": job_id,
                "status": REFRESH_JOB_STATUS_FAILED,
                "duration_ms": 0,
                "steps": [],
                "failed_step": None,
                "error": message,
            },
        )
        if finish_error is not None:
            raise finish_error

    def mark_interrupted(self) -> int:
        """Рестарт процесса `agent-api`: `running` → `failed` (interrupted)."""
        return self._store.mark_interrupted()

    # --- воркер ---

    def process_job(self, job_id: int) -> None:
        """Пройти job и (при `rerun_requested`) следующие прогоны в этом потоке.

        Лок воркера — блокирующий: поток, стартовавший для нового job, пока идёт
        текущая цепочка, дожидается освобождения и обрабатывает его (иначе job
        остался бы `running` без обработчика — гонка finish/запуск потока).
        """
        with self._worker_lock:
            current: int | None = job_id
            while current is not None:
                try:
                    current = self._process_one(current)
                except Exception as exc:  # сбой БД/store — job не оставляем running
                    text = safe_error_text(exc)
                    try:
                        self._store.finish(current, status=REFRESH_JOB_STATUS_FAILED, error=text)
                    except Exception as finish_exc:
                        # Ruling R2 (S11032/BL-121): безопасный WARNING без raw traceback/DSN.
                        _LOGGER.warning(
                            "refresh-job %s: не удалось пометить failed: %s (%s)",
                            current,
                            safe_error_text(finish_exc),
                            type(finish_exc).__name__,
                        )
                    self._record_event(
                        EVENT_REFRESH_JOB_FAILED,
                        {
                            "job_id": current,
                            "status": REFRESH_JOB_STATUS_FAILED,
                            "duration_ms": 0,
                            "steps": [],
                            "failed_step": None,
                            "error": text,
                        },
                    )
                    return

    def _process_one(self, job_id: int) -> int | None:
        try:
            job = self._store.get_job(job_id)
        except AdminNotFoundError:
            return None
        if job.status != REFRESH_JOB_STATUS_RUNNING:
            return None
        started = self._clock()
        self._record_event(
            EVENT_REFRESH_JOB_STARTED,
            {
                "job_id": job_id,
                "status": REFRESH_JOB_STATUS_RUNNING,
                "started_by": job.started_by,
            },
        )
        steps: list[dict[str, Any]] = [
            {"name": spec.name, "status": "pending"} for spec in self._steps
        ]
        self._store.update_steps(job_id, steps)
        for index, spec in enumerate(self._steps):
            steps[index] = {"name": spec.name, "status": "running"}
            self._store.update_steps(job_id, steps)
            try:
                detail = spec.run()
            except Exception as exc:
                error_text = safe_error_text(exc)
                steps[index] = {
                    "name": spec.name,
                    "status": REFRESH_JOB_STATUS_FAILED,
                    "detail": error_text,
                }
                self._store.update_steps(job_id, steps)
                next_job_id = self._store.complete_job(
                    job_id, status=REFRESH_JOB_STATUS_FAILED, error=error_text
                )
                self._record_event(
                    EVENT_REFRESH_JOB_FAILED,
                    {
                        "job_id": job_id,
                        "status": REFRESH_JOB_STATUS_FAILED,
                        "duration_ms": _duration_ms(started, self._clock()),
                        "steps": _steps_summary(steps),
                        "failed_step": spec.name,
                    },
                )
                return next_job_id
            step_done: dict[str, Any] = {"name": spec.name, "status": "done"}
            trimmed = _trim_detail(detail)
            if trimmed is not None:
                step_done["detail"] = trimmed
            steps[index] = step_done
            self._store.update_steps(job_id, steps)
        next_job_id = self._store.complete_job(job_id, status=REFRESH_JOB_STATUS_DONE, error=None)
        self._record_event(
            EVENT_REFRESH_JOB_FINISHED,
            {
                "job_id": job_id,
                "status": REFRESH_JOB_STATUS_DONE,
                "duration_ms": _duration_ms(started, self._clock()),
                "steps": _steps_summary(steps),
            },
        )
        return next_job_id

    def _record_event(self, event: str, payload: dict[str, Any]) -> None:
        if self._event_callback is not None:
            self._event_callback(event, payload)


def _duration_ms(started: float, finished: float) -> int:
    return max(0, int(round((finished - started) * 1000)))


def _steps_summary(steps: Sequence[dict[str, Any]]) -> list[dict[str, str]]:
    """Сводка шагов для события: только имя и статус (без detail/ошибок)."""
    summary: list[dict[str, str]] = []
    for step in steps:
        summary.append({"name": str(step.get("name", "")), "status": str(step.get("status", ""))})
    return summary


__all__ = ["EventRecorder", "RefreshJobService", "RefreshStepSpec"]
