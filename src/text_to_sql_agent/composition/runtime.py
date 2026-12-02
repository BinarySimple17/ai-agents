"""Runtime-сборка `agent-api` (S50/feat-027; canon-check R4).

Composition — единственное место сборки (AGENTS.md Boundaries): один `Container`
на процесс (ADR-012 R2), sink-трейсер SSE в цепочке `Tracer`, readiness,
metrics-текст, проверка владельца сессии и обёртки run/resume. `apps/agent_api.py`
видит только этот объект — границы слоёв (apps → composition) не нарушаются.
"""

import importlib.metadata
import queue
import threading
from dataclasses import dataclass, field
from typing import Any

from text_to_sql_agent.application.ports.auth_provider import AuthenticationError
from text_to_sql_agent.composition.container import Container, build_container
from text_to_sql_agent.config.settings import Settings, load_settings
from text_to_sql_agent.domain.entities import Trace
from text_to_sql_agent.infrastructure.guardrails.input_guard import InputGuard
from text_to_sql_agent.infrastructure.guardrails.rate_limiter import UserRateLimiter
from text_to_sql_agent.infrastructure.observability.otel import ProcessMetrics
from text_to_sql_agent.infrastructure.observability.sse_sink_tracer import SseSinkTracer

__all__ = ["AppRuntime", "AuthenticationError", "package_version"]

_PACKAGE_NAME = "text-to-sql-agent"
_FALLBACK_VERSION = "0.1.0-dev"


def package_version() -> str:
    """Версия сборки для `/readyz` и `agent_api_info`; вне установки — dev-метка."""
    try:
        return importlib.metadata.version(_PACKAGE_NAME)
    except importlib.metadata.PackageNotFoundError:
        return _FALLBACK_VERSION


@dataclass(slots=True)
class AppRuntime:
    """Собранный процесс: контейнер, SSE-sink, метрики, слот прогона, guardrails."""

    settings: Settings
    container: Container
    event_sink: SseSinkTracer
    metrics: ProcessMetrics
    version: str
    # Guardrails границы API (S51/feat-028): process-level состояние того же
    # рода, что слот прогона, — живёт здесь, не в Container (его собирает и CLI).
    input_guard: InputGuard
    rate_limiter: UserRateLimiter
    _run_slot: threading.Lock = field(default_factory=threading.Lock)

    @classmethod
    def build(cls, settings: Settings | None = None) -> "AppRuntime":
        """Production-сборка: один контейнер, sink в цепочке Tracer, метрики."""
        settings = settings or load_settings()
        event_sink = SseSinkTracer()
        container = build_container(settings, tracer_sink=event_sink)
        version = package_version()
        return cls(
            settings=settings,
            container=container,
            event_sink=event_sink,
            metrics=ProcessMetrics(version),
            version=version,
            input_guard=InputGuard(max_chars=settings.guard_max_input_chars),
            rate_limiter=UserRateLimiter(per_minute=settings.rate_limit_user),
        )

    @classmethod
    def from_parts(
        cls,
        settings: Settings,
        container: Any,
        *,
        event_sink: SseSinkTracer | None = None,
        metrics: ProcessMetrics | None = None,
        version: str = "test",
        input_guard: InputGuard | None = None,
        rate_limiter: UserRateLimiter | None = None,
    ) -> "AppRuntime":
        """Тестовая сборка: инъекция контейнера/метрик без инфры (прецедент S00-7)."""
        return cls(
            settings=settings,
            container=container,
            event_sink=event_sink or SseSinkTracer(),
            metrics=metrics or ProcessMetrics(version),
            version=version,
            input_guard=input_guard or InputGuard(max_chars=settings.guard_max_input_chars),
            rate_limiter=rate_limiter or UserRateLimiter(per_minute=settings.rate_limit_user),
        )

    # --- identity / прогон ---

    def verify(self, token: str) -> str:
        return self.container.auth_provider.verify(token)

    def run(self, question: str, *, user_id: str, thread_id: str) -> Any:
        return self.container.answer_question.run(question, user_id=user_id, thread_id=thread_id)

    def resume(self, answer: str, *, thread_id: str, question: str | None = None) -> Any:
        return self.container.answer_question.resume(answer, thread_id=thread_id, question=question)

    def session_owner(self, thread_id: str) -> str | None:
        """Владелец чекпоинта; у фейков теста шва может не быть — `None`."""
        runner = getattr(self.container, "fsm_runner", None)
        method = getattr(runner, "session_owner", None)
        if not callable(method):
            return None
        return method(thread_id)

    def bind_events(self, target: queue.Queue[Trace]) -> Any:
        return self.event_sink.bind(target)

    # --- guardrails границы API (S51/feat-028) ---

    def sanitize_input(self, text: str) -> str:
        """I2: невидимые символы сняты до длины и до передачи агенту."""
        return self.input_guard.sanitize(text)

    def input_within_limit(self, text: str) -> bool:
        """I1: длина по кодовым точкам уже очищенного текста."""
        return self.input_guard.within_limit(text)

    def rate_limit_retry_after(self, user_id: str) -> int | None:
        """Token bucket per user: None — можно, иначе Retry-After в секундах."""
        return self.rate_limiter.acquire(user_id)

    # --- слот прогона (ADR-012 R2) ---

    def try_acquire_run(self) -> bool:
        return self._run_slot.acquire(blocking=False)

    def release_run(self) -> None:
        if self._run_slot.locked():
            self._run_slot.release()

    # --- служебные маршруты ---

    def readiness(self) -> dict[str, Any]:
        """PG + Valkey (observability §5): зависимости — только здесь."""
        checks = {
            "postgres": _check(getattr(self.container, "executor", None)),
            "valkey": _check(getattr(self.container, "checkpointer", None)),
        }
        status = "ready" if all(value == "ok" for value in checks.values()) else "not_ready"
        return {"status": status, "checks": checks, "version": self.version}

    def metrics_text(self) -> str:
        return self.metrics.render()

    def record_event(self, event: str, payload: dict[str, Any]) -> None:
        """Операторское событие вне прогона (e.g. чужой resume) — через общий tracer."""
        self.container.tracer.record(Trace(event=event, payload=payload))

    def close(self) -> None:
        close = getattr(self.container, "close", None)
        if callable(close):
            close()
        self.metrics.shutdown()


def _check(resource: Any) -> str:
    ping = getattr(resource, "ping", None)
    if not callable(ping):
        return "unavailable"
    try:
        ping()
    except Exception:
        return "unavailable"
    return "ok"
