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
from text_to_sql_agent.composition.observability import build_observability, watch_breaker
from text_to_sql_agent.config.settings import Settings, load_settings
from text_to_sql_agent.domain.entities import Trace
from text_to_sql_agent.infrastructure.guardrails.input_guard import InputGuard
from text_to_sql_agent.infrastructure.guardrails.rate_limiter import UserRateLimiter
from text_to_sql_agent.infrastructure.observability.json_logging import (
    LOG_FORMAT_CONSOLE,
    LOG_FORMAT_JSON,
)
from text_to_sql_agent.infrastructure.observability.otel import OtelTelemetry
from text_to_sql_agent.infrastructure.observability.sse_sink_tracer import SseSinkTracer
from text_to_sql_agent.infrastructure.persistence.pg_capability_probe import CapabilityStatus

__all__ = [
    "AppRuntime",
    "AuthenticationError",
    "EvalEnvironment",
    "build_eval_process",
    "package_version",
]

_PACKAGE_NAME = "text-to-sql-agent"
_FALLBACK_VERSION = "0.1.0-dev"
_SERVICE_NAME = "agent-api"


def package_version() -> str:
    """Версия сборки для `/readyz` и `agent_api_info`; вне установки — dev-метка."""
    try:
        return importlib.metadata.version(_PACKAGE_NAME)
    except importlib.metadata.PackageNotFoundError:
        return _FALLBACK_VERSION


def build_cli_process(*, console_trace: bool) -> tuple[Container, OtelTelemetry]:
    """CLI-контур (S18): тот же OTel-состав, что у API, но `auto` → console.

    `apps` не импортируют `config`/`infrastructure` (import-linter): настройки и
    телеметрию собирает composition; CLI получает контейнер и финализатор.
    """
    settings = load_settings()
    version = package_version()
    observability = build_observability(
        settings,
        service_name="agent-cli",
        service_version=version,
        default_log_format=LOG_FORMAT_CONSOLE,
    )
    container = build_container(
        settings,
        console_trace=console_trace,
        tracer_sinks=observability.tracer_sinks,
        run_finalizers=[observability.telemetry],
    )
    watch_breaker(observability.telemetry, container.llm)
    # Capability-check (S76/R2): CLI — один синхронный прогон без потока;
    # гейт прогона читает последний отчёт в `_run_fsm`.
    container.capability_monitor.refresh_if_enabled()
    # Свежесть снимка (S82/R2): тот же режим «один прогон» перед FSM.
    container.source_freshness_monitor.refresh_once()
    return container, observability.telemetry


@dataclass(frozen=True, slots=True)
class EvalEnvironment:
    """Сборка eval-раннера (S55/feat-032): контейнер + поля настроек для отчёта.

    `apps` не читает `config` напрямую (граница слоёв, import-linter): раннер
    получает dev-токены, модели и признак аналитического канала из composition.
    """

    container: Container
    dev_tokens: dict[str, str]
    model_cheap: str
    model_mid: str
    model_strong: str
    llm_base_url: str
    analytics_configured: bool


def build_eval_process() -> EvalEnvironment:
    """Собрать контейнер и поля отчёта для `apps/eval_run.py` (без OTel)."""
    settings = load_settings()
    container = build_container(settings)
    # Capability-check (S76/R2/R3): eval — один прогон на старте; FAIL гейтит
    # весь набор (источник не read-only/без timeout — прогон бессмыслен и опасен).
    container.capability_monitor.refresh_if_enabled()
    # Свежесть снимка каталога (S82/R2): устаревший/неполный снимок гейтит
    # набор до LLM/SQL тем же правилом, что /ask и CLI.
    container.source_freshness_monitor.refresh_once()
    return EvalEnvironment(
        container=container,
        dev_tokens=settings.dev_token_map,
        model_cheap=settings.model_cheap,
        model_mid=settings.model_mid,
        model_strong=settings.model_strong,
        llm_base_url=settings.llm_base_url,
        analytics_configured=bool(settings.agent_analytics_dsn.get_secret_value().strip()),
    )


@dataclass(slots=True)
class AppRuntime:
    """Собранный процесс: контейнер, SSE-sink, метрики, слот прогона, guardrails."""

    settings: Settings
    container: Container
    event_sink: SseSinkTracer
    telemetry: OtelTelemetry
    version: str
    # Guardrails границы API (S51/feat-028): process-level состояние того же
    # рода, что слот прогона, — живёт здесь, не в Container (его собирает и CLI).
    input_guard: InputGuard
    rate_limiter: UserRateLimiter
    _run_slot: threading.Lock = field(default_factory=threading.Lock)

    @classmethod
    def build(cls, settings: Settings | None = None) -> "AppRuntime":
        """Production-сборка: контейнер, OTel-контур (спаны/метрики/JSON-логи)."""
        settings = settings or load_settings()
        version = package_version()
        # R3: `auto` у долгоживущего процесса → json (stdout); CLI резолвит console.
        observability = build_observability(
            settings,
            service_name=_SERVICE_NAME,
            service_version=version,
            default_log_format=LOG_FORMAT_JSON,
        )
        telemetry = observability.telemetry
        event_sink = SseSinkTracer()
        container = build_container(
            settings,
            tracer_sink=event_sink,
            tracer_sinks=observability.tracer_sinks,
            run_finalizers=[telemetry],
        )
        # R2: gauge `agent_breaker_open` — состояние breaker из адаптера (события
        # «закрыт» в потоке нет); порт LLMProvider геттера не обещает — getattr.
        watch_breaker(telemetry, container.llm)
        # Capability-check (S76/R2): синхронный первый прогон до приёма трафика +
        # daemon-цикл; сбой пробы → UNKNOWN, старт процесса не роняет (R3).
        capability_monitor = getattr(container, "capability_monitor", None)
        if capability_monitor is not None:
            capability_monitor.start()
        # Свежесть снимка каталога (S82/R1/R2): синхронный первый прогон +
        # daemon-цикл; выключателя нет — инвариант пути ответа. Сбой заголовка
        # даёт UNAVAILABLE (гейт блокирует), сбой живой пробы — fail-open.
        source_freshness_monitor = getattr(container, "source_freshness_monitor", None)
        if source_freshness_monitor is not None:
            source_freshness_monitor.start()
        return cls(
            settings=settings,
            container=container,
            event_sink=event_sink,
            telemetry=telemetry,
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
        telemetry: OtelTelemetry | None = None,
        version: str = "test",
        input_guard: InputGuard | None = None,
        rate_limiter: UserRateLimiter | None = None,
    ) -> "AppRuntime":
        """Тестовая сборка: инъекция контейнера/метрик без инфры (прецедент S00-7)."""
        return cls(
            settings=settings,
            container=container,
            event_sink=event_sink or SseSinkTracer(),
            telemetry=telemetry or _inert_telemetry(version),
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
        """PG + Valkey + capability (observability §5; S76/R3).

        FAIL обязательной проверки источника — `not_ready` (503): источник не
        read-only/без timeout/с лишними грантами не должен обслуживать прогоны.
        UNKNOWN (в т.ч. сбой пробы) готовность не блокирует (R3).
        """
        checks = {
            "postgres": _check(getattr(self.container, "executor", None)),
            "valkey": _check(getattr(self.container, "checkpointer", None)),
        }
        status = "ready" if all(value == "ok" for value in checks.values()) else "not_ready"
        body: dict[str, Any] = {"status": status, "checks": checks, "version": self.version}
        monitor = self._capability_monitor()
        report = monitor.latest if monitor is not None else None
        if report is not None:
            body["capability"] = {
                "status": report.overall.value,
                "checks": report.statuses(),
            }
            if report.overall is CapabilityStatus.FAIL:
                body["status"] = "not_ready"
        # S82/R3: статус свежести снимка каталога — отдельным полем; stale/
        # incomplete/missing/unavailable — `not_ready` (503), /livez не трогаем.
        # Блокирующий вердикт перепроверяем: после внешнего `make
        # ingest-source-catalog` монитор иначе держал бы старый отказ до цикла
        # (до 30 мин). Стоимость — одна проба только при отказе.
        freshness = self._source_freshness_monitor()
        freshness_report = freshness.latest if freshness is not None else None
        if freshness is not None and freshness_report is not None and freshness_report.blocks_run():
            # BL-104(1): не чаще окна throttle — полная проба на каждый /readyz
            # стоила бы БД и выстраивала конкурентов в `_refresh_lock`.
            freshness.refresh_throttled()
            freshness_report = freshness.latest
        if freshness_report is not None:
            source_catalog = {"status": freshness_report.status.value}
            if freshness_report.reason is not None:
                source_catalog["reason"] = freshness_report.reason
            body["source_catalog"] = source_catalog
            if freshness_report.blocks_run():
                body["status"] = "not_ready"
        return body

    def capability_blocked(self) -> bool:
        """Гейт прогонов (S76/R3): FAIL обязательной проверки источника."""
        monitor = self._capability_monitor()
        return bool(monitor is not None and monitor.blocks_run())

    def snapshot_blocked(self) -> bool:
        """Гейт прогонов (S82/R2/R3): stale/incomplete/missing/unavailable снимка.

        BL-104(2): блокирующий вердикт перепроверяется тем же throttle — после
        внешнего ingest `/ask` разблокируется без ожидания цикла пробы, но не
        пробой на каждый запрос.
        """
        monitor = self._source_freshness_monitor()
        if monitor is None:
            return False
        if monitor.blocks_run():
            monitor.refresh_throttled()
        return monitor.blocks_run()

    def record_source_catalog_refusal(self) -> None:
        """Событие отказа гейта (S82/R7) — статус/причина, без имён и DSN."""
        monitor = self._source_freshness_monitor()
        if monitor is not None:
            monitor.record_refusal()

    def _source_freshness_monitor(self) -> Any:
        """Монитор — атрибут контейнера; у фейков тестов его может не быть."""
        return getattr(self.container, "source_freshness_monitor", None)

    def _capability_monitor(self) -> Any:
        """Монитор — атрибут контейнера; у фейков тестов его может не быть."""
        return getattr(self.container, "capability_monitor", None)

    def metrics_text(self) -> str:
        return self.telemetry.render()

    def record_event(self, event: str, payload: dict[str, Any]) -> None:
        """Операторское событие вне прогона (e.g. чужой resume) — через общий tracer."""
        self.container.tracer.record(Trace(event=event, payload=payload))

    def close(self) -> None:
        # S76/R2: поток пробы останавливается до закрытия телеметрии — отчёты
        # последнего цикла не должны писать в уже завершённый sink.
        monitor = self._capability_monitor()
        if monitor is not None:
            monitor.stop()
        freshness = self._source_freshness_monitor()
        if freshness is not None:
            freshness.stop()
        close = getattr(self.container, "close", None)
        if callable(close):
            close()
        # Хвост BatchSpanProcessor иначе теряется при остановке процесса.
        self.telemetry.flush()
        self.telemetry.shutdown()


def _inert_telemetry(version: str) -> OtelTelemetry:
    """Метрики тестовой сборки: без экспортёра, `/metrics` детерминирован (S00-7)."""
    return OtelTelemetry(
        traces_endpoint="",
        service_name="agent-api-test",
        service_version=version,
        enabled=False,
    )


def _check(resource: Any) -> str:
    ping = getattr(resource, "ping", None)
    if not callable(ping):
        return "unavailable"
    try:
        ping()
    except Exception:
        return "unavailable"
    return "ok"
