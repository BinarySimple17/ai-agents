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

from text_to_sql_agent.application.ports.admin import (
    ADMIN_AUDIT_LIMIT_DEFAULT,
    ADMIN_AUDIT_LIMIT_MAX,
    ADMIN_PROPOSALS_LIMIT_DEFAULT,
    AdminProposal,
    AdminUnavailableError,
    AuditEntry,
    CatalogMutationResult,
    CatalogView,
    PermissionEntry,
    RefreshJob,
    Relationship,
    RelationshipFields,
    RelationshipMutationResult,
    SchemaStatus,
)
from text_to_sql_agent.application.ports.auth_provider import AuthenticationError
from text_to_sql_agent.application.ports.eval_rows import EvalRowRecorder
from text_to_sql_agent.composition.admin_runtime import AdminRuntime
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
from text_to_sql_agent.infrastructure.observability.recording_executor import (
    RecordingSQLExecutor,
)
from text_to_sql_agent.infrastructure.observability.sse_sink_tracer import SseSinkTracer
from text_to_sql_agent.infrastructure.persistence.postgres_executor import PostgresExecutor

__all__ = [
    "ADMIN_AUDIT_LIMIT_DEFAULT",
    "ADMIN_AUDIT_LIMIT_MAX",
    "AdminUnavailableError",
    "AppRuntime",
    "AuditEntry",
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
    return container, observability.telemetry


@dataclass(frozen=True, slots=True)
class EvalEnvironment:
    """Сборка eval-раннера (S55/feat-032): контейнер + поля настроек для отчёта.

    `apps` не читает `config` напрямую (граница слоёв, import-linter): раннер
    получает dev-токены, модели и признак аналитического канала из composition.
    `row_recorder` (S11011/D-072) — eval-only захват строк исполнения агента:
    ссылка только в этом окружении, не в `Container`; `apps` вызывает порт
    (`capture`/`take`/`clear`), класс адаптера не импортирует.
    """

    container: Container
    dev_tokens: dict[str, str]
    model_cheap: str
    model_mid: str
    model_strong: str
    llm_base_url: str
    analytics_configured: bool
    row_recorder: EvalRowRecorder


def build_eval_process() -> EvalEnvironment:
    """Собрать контейнер и поля отчёта для `apps/eval_run.py` (без OTel).

    SQL-канал eval-процесса обёрнут eval-only `RecordingSQLExecutor` (S11011):
    декоратор встроен в `build_container(executor=...)` до сборки инструментов
    (тул захватывает executor при сборке — R1/D-072); gold SQL верификатора
    идёт через ту же цепочку, но не записывается — захват вооружён только
    вокруг `run/resume` прогона (R2/D-072).
    """
    settings = load_settings()
    row_recorder = RecordingSQLExecutor(PostgresExecutor(settings.agent_ro_dsn.get_secret_value()))
    return EvalEnvironment(
        container=build_container(settings, executor=row_recorder),
        dev_tokens=settings.dev_token_map,
        model_cheap=settings.model_cheap,
        model_mid=settings.model_mid,
        model_strong=settings.model_strong,
        llm_base_url=settings.llm_base_url,
        analytics_configured=bool(settings.agent_analytics_dsn),
        row_recorder=row_recorder,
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
    admin: AdminRuntime | None = None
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

        def _record_admin_event(event: str, payload: dict[str, Any]) -> None:
            # События админ-контура/refresh-job — через резидентный tracer (S11028):
            # одноразовые контейнеры шагов закрываются и OTel-sink'ов не держат.
            container.tracer.record(Trace(event=event, payload=payload))

        return cls(
            settings=settings,
            container=container,
            event_sink=event_sink,
            telemetry=telemetry,
            version=version,
            input_guard=InputGuard(max_chars=settings.guard_max_input_chars),
            rate_limiter=UserRateLimiter(per_minute=settings.rate_limit_user),
            admin=AdminRuntime.build(
                settings,
                tracer_sinks=observability.tracer_sinks,
                record_event=_record_admin_event,
            ),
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
        admin: AdminRuntime | None = None,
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
            admin=admin,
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

    # --- админ-контур (S11025/ADR-015) ---

    def admin_is_admin(self, user_id: str) -> bool:
        """Членство в `agent_admins`; контур не собран/сбой БД — fail-closed."""
        if self.admin is None:
            raise AdminUnavailableError("админ-контур не собран")
        return self.admin.is_admin(user_id)

    def admin_audit_recent(self, limit: int = ADMIN_AUDIT_LIMIT_DEFAULT) -> list[AuditEntry]:
        """Последние записи append-only журнала действий администраторов."""
        if self.admin is None:
            raise AdminUnavailableError("админ-контур не собран")
        return self.admin.audit_recent(limit)

    # --- бизнес-роли пользователей (S11026) ---

    def _require_admin_runtime(self) -> AdminRuntime:
        if self.admin is None:
            raise AdminUnavailableError("админ-контур не собран")
        return self.admin

    def admin_list_roles(self) -> list[str]:
        return self._require_admin_runtime().list_roles()

    def admin_list_user_roles(self, user_id: str) -> list[str]:
        return self._require_admin_runtime().list_user_roles(user_id)

    def admin_assign_role(self, *, actor_user_id: str, user_id: str, role: str) -> list[str]:
        return self._require_admin_runtime().assign_role(
            actor_user_id=actor_user_id, user_id=user_id, role=role
        )

    def admin_unassign_role(self, *, actor_user_id: str, user_id: str, role: str) -> list[str]:
        return self._require_admin_runtime().unassign_role(
            actor_user_id=actor_user_id, user_id=user_id, role=role
        )

    def admin_unassign_all_roles(self, *, actor_user_id: str, user_id: str) -> list[str]:
        return self._require_admin_runtime().unassign_all_roles(
            actor_user_id=actor_user_id, user_id=user_id
        )

    # --- матрица прав (S11027) ---

    def admin_list_permissions(self, role: str | None = None) -> list[PermissionEntry]:
        return self._require_admin_runtime().list_permissions(role)

    def admin_upsert_permission(
        self,
        *,
        actor_user_id: str,
        role: str,
        table_name: str,
        columns: str,
    ) -> PermissionEntry:
        return self._require_admin_runtime().upsert_permission(
            actor_user_id=actor_user_id,
            role=role,
            table_name=table_name,
            columns=columns,
        )

    def admin_delete_permission(
        self,
        *,
        actor_user_id: str,
        role: str,
        table_name: str,
    ) -> PermissionEntry:
        return self._require_admin_runtime().delete_permission(
            actor_user_id=actor_user_id,
            role=role,
            table_name=table_name,
        )

    # --- каталог и статус свежести (S11028) ---

    def admin_list_catalog(self) -> CatalogView:
        return self._require_admin_runtime().list_catalog()

    def admin_schema_status(self) -> SchemaStatus:
        return self._require_admin_runtime().schema_status()

    def admin_update_catalog(
        self,
        *,
        actor_user_id: str,
        table_name: str,
        display_name: str | None,
        description: str | None,
        aliases: list[str] | tuple[str, ...] | None,
    ) -> CatalogMutationResult:
        return self._require_admin_runtime().update_catalog_table(
            actor_user_id=actor_user_id,
            table_name=table_name,
            display_name=display_name,
            description=description,
            aliases=aliases,
        )

    def admin_add_catalog(
        self,
        *,
        actor_user_id: str,
        table_name: str,
        ds_id: str | None = None,
        protocol: str | None = None,
        display_name: str | None = None,
        description: str | None = None,
        aliases: list[str] | tuple[str, ...] | None = None,
    ) -> CatalogMutationResult:
        return self._require_admin_runtime().add_catalog_table(
            actor_user_id=actor_user_id,
            table_name=table_name,
            ds_id=ds_id,
            protocol=protocol,
            display_name=display_name,
            description=description,
            aliases=aliases,
        )

    def admin_delete_catalog(self, *, actor_user_id: str, table_name: str) -> CatalogMutationResult:
        return self._require_admin_runtime().delete_catalog_table(
            actor_user_id=actor_user_id, table_name=table_name
        )

    # --- реестр связей (S11029) ---

    def admin_list_relationships(
        self,
        *,
        status: str | None = None,
        table: str | None = None,
        domain: str | None = None,
    ) -> list[Relationship]:
        return self._require_admin_runtime().list_relationships(
            status=status, table=table, domain=domain
        )

    def admin_create_relationship(
        self,
        *,
        actor_user_id: str,
        edge_id: str,
        fields: RelationshipFields,
    ) -> RelationshipMutationResult:
        return self._require_admin_runtime().create_relationship(
            actor_user_id=actor_user_id, edge_id=edge_id, fields=fields
        )

    def admin_update_relationship(
        self,
        *,
        actor_user_id: str,
        edge_id: str,
        fields: RelationshipFields,
        new_edge_id: str | None = None,
    ) -> RelationshipMutationResult:
        return self._require_admin_runtime().update_relationship(
            actor_user_id=actor_user_id,
            edge_id=edge_id,
            fields=fields,
            new_edge_id=new_edge_id,
        )

    def admin_activate_relationship(
        self, *, actor_user_id: str, edge_id: str
    ) -> RelationshipMutationResult:
        return self._require_admin_runtime().activate_relationship(
            actor_user_id=actor_user_id, edge_id=edge_id
        )

    def admin_deprecate_relationship(
        self,
        *,
        actor_user_id: str,
        edge_id: str,
        replaced_by: str | None = None,
    ) -> RelationshipMutationResult:
        return self._require_admin_runtime().deprecate_relationship(
            actor_user_id=actor_user_id, edge_id=edge_id, replaced_by=replaced_by
        )

    # --- очередь заявок (S11030) ---

    def admin_list_proposals(
        self, limit: int = ADMIN_PROPOSALS_LIMIT_DEFAULT
    ) -> list[AdminProposal]:
        return self._require_admin_runtime().list_proposals(limit)

    def admin_dismiss_proposal(self, *, actor_user_id: str, proposal_id: int) -> None:
        self._require_admin_runtime().dismiss_proposal(
            actor_user_id=actor_user_id, proposal_id=proposal_id
        )

    # --- refresh-job (S11028) ---

    def admin_list_refresh_jobs(self, limit: int) -> list[RefreshJob]:
        return self._require_admin_runtime().list_refresh_jobs(limit)

    def admin_get_refresh_job(self, job_id: int) -> RefreshJob:
        return self._require_admin_runtime().get_refresh_job(job_id)

    def admin_start_refresh(self, *, actor_user_id: str) -> RefreshJob:
        return self._require_admin_runtime().start_refresh(actor_user_id=actor_user_id)

    def admin_process_refresh_job(self, job_id: int) -> None:
        self._require_admin_runtime().process_refresh_job(job_id)

    def admin_fail_refresh_start(self, job_id: int) -> None:
        self._require_admin_runtime().fail_refresh_start(job_id)

    def admin_on_startup(self) -> int:
        """Lifespan-start хуки админ-контура (S11028): прерванные job → failed.

        Корректно только при одном процессе `agent-api` (ADR-012): другой живой
        процесс мог бы вести свой running-job, но uvicorn запущен в один worker.
        """
        if self.admin is None:
            return 0
        return self.admin.mark_refresh_interrupted()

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
        return self.telemetry.render()

    def record_event(self, event: str, payload: dict[str, Any]) -> None:
        """Операторское событие вне прогона (e.g. чужой resume) — через общий tracer."""
        self.container.tracer.record(Trace(event=event, payload=payload))

    def close(self) -> None:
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
