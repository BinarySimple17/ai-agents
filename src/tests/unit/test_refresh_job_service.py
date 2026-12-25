"""Юнит-тесты оркестратора refresh-job (S11028, ADR-015 §4 п.7).

Фейковый `RefreshJobStore` и step-callable без инфры: успешная цепочка,
ошибка шага (сохранение выполненных шагов, безопасный текст без DSN),
`rerun_requested` → следующий прогон в том же потоке, `fail_started`,
`mark_interrupted`, события `refresh.job.*` через callback.
"""

from __future__ import annotations

import threading
import time
from dataclasses import replace
from datetime import UTC, datetime

import pytest

from text_to_sql_agent.application.ports.admin import (
    REFRESH_STEPS_INITIAL,
    AdminNotFoundError,
    AdminUnavailableError,
    RefreshActiveError,
    RefreshJob,
)
from text_to_sql_agent.application.services.refresh_job_service import (
    RefreshJobService,
    RefreshStepSpec,
)

_NOW = datetime(2026, 12, 24, 12, 0, tzinfo=UTC)


class _FakeStore:
    def __init__(self) -> None:
        self.jobs: dict[int, RefreshJob] = {}
        self._next_id = 1
        self.calls: list[tuple[str, object]] = []

    def _new_running(self, started_by: str) -> RefreshJob:
        job = RefreshJob(
            job_id=self._next_id,
            status="running",
            steps=[dict(step) for step in REFRESH_STEPS_INITIAL],
            error=None,
            started_by=started_by,
            started_at=_NOW,
            finished_at=None,
            rerun_requested=False,
        )
        self._next_id += 1
        self.jobs[job.job_id] = job
        return job

    def create_running(self, *, started_by: str) -> RefreshJob:
        for job in self.jobs.values():
            if job.status == "running":
                raise RefreshActiveError(job.job_id)
        return self._new_running(started_by)

    def get_job(self, job_id: int) -> RefreshJob:
        if job_id not in self.jobs:
            raise AdminNotFoundError("задача обновления не найдена")
        return self.jobs[job_id]

    def list_jobs(self, limit: int = 20) -> list[RefreshJob]:
        return sorted(self.jobs.values(), key=lambda job: job.job_id, reverse=True)[:limit]

    def latest_job(self) -> RefreshJob | None:
        if not self.jobs:
            return None
        return self.jobs[max(self.jobs)]

    def update_steps(self, job_id: int, steps: list[dict[str, object]]) -> None:
        self.jobs[job_id] = replace(self.jobs[job_id], steps=[dict(s) for s in steps])
        self.calls.append(("steps", (job_id, [dict(s) for s in steps])))

    def finish(self, job_id: int, *, status: str, error: str | None = None) -> None:
        if self.jobs[job_id].status != "running":
            raise AdminNotFoundError("running-задача обновления не найдена")
        self.jobs[job_id] = replace(self.jobs[job_id], status=status, error=error, finished_at=_NOW)
        self.calls.append(("finish", (job_id, status, error)))

    def complete_job(self, job_id: int, *, status: str, error: str | None = None) -> int | None:
        if status not in ("done", "failed"):
            raise ValueError(f"недопустимый статус: {status}")
        job = self.jobs[job_id]
        if job.status != "running":
            raise AdminNotFoundError("running-задача обновления не найдена")
        self.jobs[job_id] = replace(job, status=status, error=error, finished_at=_NOW)
        self.calls.append(("complete", (job_id, status, error)))
        if not job.rerun_requested:
            return None
        self.jobs[job_id] = replace(self.jobs[job_id], rerun_requested=False)
        if any(other.status == "running" for other in self.jobs.values()):
            return None
        new_job = self._new_running(job.started_by)
        self.calls.append(("rerun", (job_id, new_job.job_id)))
        return new_job.job_id

    def mark_interrupted(self) -> int:
        count = 0
        for job_id, job in list(self.jobs.items()):
            if job.status == "running":
                self.jobs[job_id] = replace(
                    job,
                    status="failed",
                    error="interrupted",
                    finished_at=_NOW,
                )
                count += 1
        return count


def _service(
    store: _FakeStore, steps: list[RefreshStepSpec], events: list[tuple[str, dict]] | None = None
) -> RefreshJobService:
    sink = events if events is not None else []
    return RefreshJobService(
        store=store,
        steps=steps,
        record_event=lambda event, payload: sink.append((event, dict(payload))),
        clock=iter([10.0, 10.5, 20.0, 20.25, 30.0, 30.5, 40.0, 40.25]).__next__,
    )


def test_process_job_success_updates_steps_and_emits_events() -> None:
    store = _FakeStore()
    events: list[tuple[str, dict]] = []
    service = _service(
        store,
        [
            RefreshStepSpec("ingest_schema_snapshot", lambda: "таблиц: 7"),
            RefreshStepSpec("index_knowledge", lambda: "документов: 320"),
            RefreshStepSpec("sync_graph", lambda: "вершин: 7"),
        ],
        events,
    )
    job = service.start_manual(actor_user_id="u_admin")
    assert job.status == "running"
    assert job.steps == list(REFRESH_STEPS_INITIAL)

    service.process_job(job.job_id)

    done = store.get_job(job.job_id)
    assert done.status == "done"
    assert done.error is None
    assert done.finished_at == _NOW
    assert [step["status"] for step in done.steps] == ["done", "done", "done"]
    assert [step["detail"] for step in done.steps] == [
        "таблиц: 7",
        "документов: 320",
        "вершин: 7",
    ]
    step_updates = [call for call in store.calls if call[0] == "steps"]
    assert len(step_updates) == 7  # начальный pending + running→done на каждый шаг
    assert [event for event, _ in events] == ["refresh.job.started", "refresh.job.finished"]
    assert events[0][1] == {"job_id": job.job_id, "status": "running", "started_by": "u_admin"}
    assert events[1][1]["job_id"] == job.job_id
    assert events[1][1]["status"] == "done"
    assert events[1][1]["steps"][0] == {"name": "ingest_schema_snapshot", "status": "done"}
    assert events[1][1]["duration_ms"] == 500


def test_process_job_failure_preserves_done_steps_and_sanitizes_error() -> None:
    store = _FakeStore()
    events: list[tuple[str, dict]] = []

    def _boom() -> str:
        raise RuntimeError("эмбеддер недоступен postgresql://user:secret@db:5432/x")

    service = _service(
        store,
        [
            RefreshStepSpec("ingest_schema_snapshot", lambda: "таблиц: 7"),
            RefreshStepSpec("index_knowledge", _boom),
            RefreshStepSpec("sync_graph", lambda: "не должен вызываться"),
        ],
        events,
    )
    job = service.start_manual(actor_user_id="u_admin")
    service.process_job(job.job_id)

    failed = store.get_job(job.job_id)
    assert failed.status == "failed"
    assert failed.error == "эмбеддер недоступен postgresql://***@db:5432/x"
    assert "secret" not in (failed.error or "")
    assert [step["status"] for step in failed.steps] == ["done", "failed", "pending"]
    assert failed.steps[0]["detail"] == "таблиц: 7"
    assert failed.steps[1]["detail"] == failed.error
    assert events[-1][0] == "refresh.job.failed"
    assert events[-1][1]["failed_step"] == "index_knowledge"
    assert events[-1][1]["steps"] == [
        {"name": "ingest_schema_snapshot", "status": "done"},
        {"name": "index_knowledge", "status": "failed"},
        {"name": "sync_graph", "status": "pending"},
    ]


def test_process_job_rerun_requested_runs_second_job_in_same_thread() -> None:
    store = _FakeStore()
    events: list[tuple[str, dict]] = []
    calls: list[str] = []
    service = _service(
        store,
        [RefreshStepSpec("ingest_schema_snapshot", lambda: calls.append("run") or "ok")],
        events,
    )
    first = service.start_manual(actor_user_id="u_admin")
    store.jobs[first.job_id] = replace(store.jobs[first.job_id], rerun_requested=True)

    service.process_job(first.job_id)

    assert calls == ["run", "run"]
    assert store.jobs[first.job_id].status == "done"
    assert store.jobs[first.job_id].rerun_requested is False
    second_id = next(job_id for job_id in store.jobs if job_id != first.job_id)
    assert store.jobs[second_id].status == "done"
    assert [event for event, _ in events] == [
        "refresh.job.started",
        "refresh.job.finished",
        "refresh.job.started",
        "refresh.job.finished",
    ]
    assert ("rerun", (first.job_id, second_id)) in store.calls


def test_fail_started_marks_job_failed_and_emits_event() -> None:
    store = _FakeStore()
    events: list[tuple[str, dict]] = []
    service = _service(store, [RefreshStepSpec("x", lambda: "ok")], events)
    job = service.start_manual(actor_user_id="u_admin")

    service.fail_started(job.job_id)

    failed = store.get_job(job.job_id)
    assert failed.status == "failed"
    assert failed.error == "не удалось запустить обработчик обновления"
    assert events == [
        (
            "refresh.job.failed",
            {
                "job_id": job.job_id,
                "status": "failed",
                "duration_ms": 0,
                "steps": [],
                "failed_step": None,
                "error": "не удалось запустить обработчик обновления",
            },
        )
    ]


def test_mark_interrupted_marks_running_jobs_failed() -> None:
    store = _FakeStore()
    service = _service(store, [RefreshStepSpec("x", lambda: "ok")])
    job = service.start_manual(actor_user_id="u_admin")
    assert service.mark_interrupted() == 1
    interrupted = store.get_job(job.job_id)
    assert interrupted.status == "failed"
    assert interrupted.error == "interrupted"
    assert service.mark_interrupted() == 0


def test_start_manual_conflict_carries_active_job_id() -> None:
    store = _FakeStore()
    service = _service(store, [RefreshStepSpec("x", lambda: "ok")])
    job = service.start_manual(actor_user_id="u_admin")
    with pytest.raises(RefreshActiveError) as excinfo:
        service.start_manual(actor_user_id="u_admin")
    assert excinfo.value.job_id == job.job_id


def test_process_job_ignores_non_running_missing_and_store_failure() -> None:
    store = _FakeStore()
    events: list[tuple[str, dict]] = []
    service = _service(store, [RefreshStepSpec("x", lambda: "ok")], events)
    service.process_job(999)  # missing — тихий выход
    assert events == []

    job = service.start_manual(actor_user_id="u_admin")
    store.jobs[job.job_id] = replace(store.jobs[job.job_id], status="done")
    service.process_job(job.job_id)
    assert events == []

    # Сбой store во время шага — job помечается failed, поток не падает.
    store2 = _FakeStore()
    events2: list[tuple[str, dict]] = []
    service2 = _service(store2, [RefreshStepSpec("x", lambda: "ok")], events2)
    job2 = service2.start_manual(actor_user_id="u_admin")

    def _broken_update(job_id: int, steps: list[dict[str, object]]) -> None:
        raise RuntimeError("db down postgresql://u:p@h/db")

    store2.update_steps = _broken_update  # type: ignore[method-assign]
    service2.process_job(job2.job_id)
    assert store2.get_job(job2.job_id).status == "failed"
    assert events2[-1][0] == "refresh.job.failed"
    assert events2[-1][1]["error"] == "db down postgresql://***@h/db"
    assert "p@h" not in str(store2.get_job(job2.job_id).error)


def test_complete_job_with_existing_running_resets_flag_and_keeps_running() -> None:
    """Защитный рубеж: если другой running уже есть — флаг сбрасывается, дубль не создаётся."""
    store = _FakeStore()
    service = _service(store, [RefreshStepSpec("x", lambda: "ok")])
    first = service.start_manual(actor_user_id="u_admin")
    store.jobs[first.job_id] = replace(store.jobs[first.job_id], rerun_requested=True)
    other = store._new_running("u_other")

    assert store.complete_job(first.job_id, status="done") is None

    assert store.jobs[first.job_id].status == "done"
    assert store.jobs[first.job_id].rerun_requested is False
    assert [job_id for job_id, job in store.jobs.items() if job.status == "running"] == [
        other.job_id
    ]


def test_process_job_complete_failure_is_visible_and_marks_failed() -> None:
    store = _FakeStore()
    events: list[tuple[str, dict]] = []
    service = _service(store, [RefreshStepSpec("x", lambda: "ok")], events)
    job = service.start_manual(actor_user_id="u_admin")

    def _broken_complete(job_id: int, *, status: str, error: str | None = None) -> int | None:
        raise RuntimeError("db down postgresql://u:p@h/db")

    store.complete_job = _broken_complete  # type: ignore[method-assign]
    service.process_job(job.job_id)

    failed = store.get_job(job.job_id)
    assert failed.status == "failed"
    assert failed.error == "db down postgresql://***@h/db"
    assert events[-1][0] == "refresh.job.failed"
    assert events[-1][1]["error"] == "db down postgresql://***@h/db"


def test_fail_started_store_failure_still_emits_event_and_raises() -> None:
    store = _FakeStore()
    events: list[tuple[str, dict]] = []
    service = _service(store, [RefreshStepSpec("x", lambda: "ok")], events)
    job = service.start_manual(actor_user_id="u_admin")

    def _broken_finish(job_id: int, *, status: str, error: str | None = None) -> None:
        raise AdminUnavailableError("db down")

    store.finish = _broken_finish  # type: ignore[method-assign]
    with pytest.raises(AdminUnavailableError):
        service.fail_started(job.job_id)
    assert events[-1][0] == "refresh.job.failed"
    assert events[-1][1]["job_id"] == job.job_id


def test_fail_started_not_found_still_emits_event_and_raises() -> None:
    """BL-121: job уже не running (AdminNotFoundError) — событие всё равно эмитится."""
    store = _FakeStore()
    events: list[tuple[str, dict]] = []
    service = _service(store, [RefreshStepSpec("x", lambda: "ok")], events)
    job = service.start_manual(actor_user_id="u_admin")
    store.jobs[job.job_id] = replace(store.jobs[job.job_id], status="done")

    with pytest.raises(AdminNotFoundError):
        service.fail_started(job.job_id)
    assert events[-1] == (
        "refresh.job.failed",
        {
            "job_id": job.job_id,
            "status": "failed",
            "duration_ms": 0,
            "steps": [],
            "failed_step": None,
            "error": "не удалось запустить обработчик обновления",
        },
    )


def test_process_job_finish_failure_logs_safe_warning(monkeypatch) -> None:
    """BL-121: сбой finish не глотается молча — WARNING с безопасным текстом без DSN."""
    import logging

    captured: list[tuple[str, tuple[object, ...]]] = []
    monkeypatch.setattr(
        logging.getLogger("text_to_sql_agent.application.services.refresh_job_service"),
        "warning",
        lambda message, *args: captured.append((message, args)),
    )
    store = _FakeStore()
    events: list[tuple[str, dict]] = []
    service = _service(store, [RefreshStepSpec("x", lambda: "ok")], events)
    job = service.start_manual(actor_user_id="u_admin")

    def _broken_update(job_id: int, steps: list[dict[str, object]]) -> None:
        raise RuntimeError("step db down postgresql://u:p@h/db")

    def _broken_finish(job_id: int, *, status: str, error: str | None = None) -> None:
        raise RuntimeError("finish db down postgresql://u:p@h/db")

    store.update_steps = _broken_update  # type: ignore[method-assign]
    store.finish = _broken_finish  # type: ignore[method-assign]
    service.process_job(job.job_id)

    messages = "\n".join(message % args for message, args in captured)
    assert "refresh-job" in messages
    assert "finish db down postgresql://***@h/db" in messages
    assert "p@h" not in messages.replace("***@h", "")
    assert store.get_job(job.job_id).status == "running"
    assert events[-1][0] == "refresh.job.failed"


def test_worker_blocking_lock_prevents_orphan_running_job() -> None:
    """Регрессия ревью Critical: job, созданный в окне завершения A, не остаётся running.

    Поток B стартует, пока поток A ещё держит лок воркера (хук сразу после
    атомарного complete A); блокирующий лок заставляет B дождаться и
    обработать job — на неблокирующем acquire вернулся бы сразу и B завис.
    """
    store = _FakeStore()
    events: list[tuple[str, dict]] = []
    service = _service(store, [RefreshStepSpec("x", lambda: "ok")], events)
    first = service.start_manual(actor_user_id="u_admin")
    finished = threading.Event()
    created: dict[str, int] = {}
    original_complete = store.complete_job

    def _hooked_complete(job_id: int, *, status: str, error: str | None = None) -> int | None:
        result = original_complete(job_id, status=status, error=error)
        if job_id == first.job_id:
            new_job = store._new_running("u_other")
            created["job"] = new_job.job_id

            def _worker_b() -> None:
                service.process_job(new_job.job_id)
                finished.set()

            threading.Thread(target=_worker_b, daemon=True).start()
            time.sleep(0.05)  # дать потоку B дойти до ожидания лока
        return result

    store.complete_job = _hooked_complete  # type: ignore[method-assign]
    service.process_job(first.job_id)

    assert finished.wait(timeout=2.0), "поток B должен дождаться лока и обработать job"
    assert store.jobs[first.job_id].status == "done"
    assert store.jobs[created["job"]].status == "done"
    assert all(job.status != "running" for job in store.jobs.values())
