"""HTTP-вход `agent-api` v1 (S50/feat-027; BL-047 этап 1, ADR-012).

Первый долгоживущий процесс: `POST /ask` (SSE-прогон FSM), `POST /ask/{thread_id}/resume`,
`GET /livez`, `GET /readyz` (PG + Valkey), `GET /metrics` (OTel Prometheus);
админ-роутер `/admin/whoami`, `/admin/audit` (S11025/ADR-015; за Envoy — `/api/admin/*`).
Контракт — `docs/api/agent-api-v1.openapi.yaml` (источник истины; живая схема
FastAPI не публикуется, чтобы не держать вторую копию).

Правила этапа (ADR-012):
- verify identity ДО запуска графа; исходы FSM — валидные 200, HTTP-ошибки только
  identity/валидация/занятость слота/guardrails;
- guardrails времени выполнения (S51/feat-028): после identity — санитайзер I2,
  лимит длины I1, token bucket per user; отказ не запускает граф и не занимает слот;
- один контейнер на процесс, один прогон одновременно (canon-check R2): занятый
  слот — 503 + Retry-After до заголовков потока;
- принадлежность resume — `user_id` из чекпоинта (R3), чужой thread → 404;
- catch-all границы API → контракт `fail`, не зависший поток.

Слой: приложение и хендлеры. Вся сборка — `composition.runtime.AppRuntime`
(границы apps → composition); guardrails хендлер получает facade-методами
рантайма и `infrastructure` не импортирует.
"""

import json
import logging
import queue
import threading
from collections.abc import Iterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any
from uuid import uuid4

import uvicorn
from fastapi import FastAPI, Path, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, PlainTextResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool

from apps.admin_common import (
    ADMIN_ACCESS_DENIED_EVENT,
    ADMIN_ACCESS_DENIED_REASON,
    ADMIN_FORBIDDEN_CODE,
    ADMIN_FORBIDDEN_MESSAGE,
    ADMIN_UNAVAILABLE_CODE,
    ADMIN_UNAVAILABLE_EVENT,
    ADMIN_UNAVAILABLE_MESSAGE,
    admin_unavailable_response,
    business_error_response,
    csrf_rejection,
    error_response,
    record_admin_mutation,
    require_admin,
    verified_user_from_request,
)
from text_to_sql_agent.application.ports.admin import (
    ADMIN_ACTION_CATALOG_ADD,
    ADMIN_ACTION_CATALOG_DELETE,
    ADMIN_ACTION_CATALOG_UPDATE,
    ADMIN_ACTION_PERMISSION_DELETE,
    ADMIN_ACTION_PERMISSION_UPSERT,
    ADMIN_ACTION_PROPOSAL_DISMISS,
    ADMIN_ACTION_REFRESH_START,
    ADMIN_ACTION_RELATIONSHIP_ACTIVATE,
    ADMIN_ACTION_RELATIONSHIP_CREATE,
    ADMIN_ACTION_RELATIONSHIP_DEPRECATE,
    ADMIN_ACTION_RELATIONSHIP_REPLACE,
    ADMIN_ACTION_RELATIONSHIP_UPDATE,
    ADMIN_ACTION_USER_ROLE_ASSIGN,
    ADMIN_ACTION_USER_ROLE_UNASSIGN,
    ADMIN_CATALOG_ALIASES_MAX_COUNT,
    ADMIN_CATALOG_DESCRIPTION_MAX_CHARS,
    ADMIN_CATALOG_NAME_MAX_CHARS,
    ADMIN_EDGE_ID_MAX_CHARS,
    ADMIN_OBJECT_TYPE_CATALOG,
    ADMIN_OBJECT_TYPE_PERMISSION,
    ADMIN_OBJECT_TYPE_PROPOSAL,
    ADMIN_OBJECT_TYPE_REFRESH_JOB,
    ADMIN_OBJECT_TYPE_RELATIONSHIP,
    ADMIN_PERMISSION_COLUMNS_MAX_CHARS,
    ADMIN_PROPOSAL_STATUS_REJECTED,
    ADMIN_PROPOSALS_LIMIT_DEFAULT,
    ADMIN_PROPOSALS_LIMIT_MAX,
    ADMIN_REFRESH_JOBS_LIMIT_DEFAULT,
    ADMIN_REFRESH_JOBS_LIMIT_MAX,
    ADMIN_RELATIONSHIP_KEY_COLUMNS_MAX_COUNT,
    ADMIN_RELATIONSHIP_NOTE_MAX_CHARS,
    ADMIN_RELATIONSHIP_TAGS_MAX_COUNT,
    ADMIN_RELATIONSHIP_TEXT_MAX_CHARS,
    ADMIN_ROLE_MAX_CHARS,
    ADMIN_TABLE_NAME_MAX_CHARS,
    ADMIN_USER_ID_MAX_CHARS,
    AdminActionError,
    AdminProposal,
    AdminUnavailableError,
    CatalogMetadata,
    CatalogMutationResult,
    CatalogTable,
    CatalogView,
    PermissionEntry,
    RefreshJob,
    Relationship,
    RelationshipFields,
    RelationshipMutationResult,
    SchemaStatus,
)
from text_to_sql_agent.composition.answer_contract import (
    API_BOUNDARY_ERROR_CODE,
    API_BOUNDARY_ERROR_MESSAGE,
    API_BOUNDARY_FAIL_EVENT,
    GRAPH_NODE_EVENT,
    GUARDRAIL_BLOCK_EVENT,
    RATE_LIMITED_EVENT,
    SESSION_OWNER_REJECTED_EVENT,
    build_answer_contract,
    build_fail_contract,
)
from text_to_sql_agent.composition.run_events import build_step_event
from text_to_sql_agent.composition.runtime import (
    ADMIN_AUDIT_LIMIT_DEFAULT,
    ADMIN_AUDIT_LIMIT_MAX,
    AppRuntime,
    AuditEntry,
    AuthenticationError,
)

__all__ = [
    "ADMIN_ACCESS_DENIED_EVENT",
    "ADMIN_ACCESS_DENIED_REASON",
    "ADMIN_FORBIDDEN_CODE",
    "ADMIN_FORBIDDEN_MESSAGE",
    "ADMIN_UNAVAILABLE_CODE",
    "ADMIN_UNAVAILABLE_EVENT",
    "ADMIN_UNAVAILABLE_MESSAGE",
    "create_app",
]

_LOGGER = logging.getLogger(__name__)

# Пользовательские тексты guardrail-отказов (S9/security §3: фиксированные, без
# деталей инфраструктуры; порог и категория — только в событии аудита).
EMPTY_INPUT_MESSAGE = "тело запроса не соответствует контракту"
INPUT_TOO_LONG_MESSAGE = "текст запроса превышает допустимую длину — сократите формулировку"
RATE_LIMITED_MESSAGE = "слишком много запросов — повторите позже"

# SSE: имена событий и служебные кадры (контракт yaml, `x-sse-events`)
EVENT_STATUS = "status"
EVENT_STEP = "step"
EVENT_CLARIFY = "clarify"
EVENT_RESULT = "result"
EVENT_ERROR = "error"
_HEARTBEAT_FRAME = ": keep-alive\n\n"
_SSE_HEADERS = {
    "Cache-Control": "no-cache",
    "X-Accel-Buffering": "no",
}
_SSE_MEDIA_TYPE = "text/event-stream"
_METRICS_MEDIA_TYPE = "text/plain; version=0.0.4; charset=utf-8"
_SENTINEL = object()


class AskRequest(BaseModel):
    """Тело `POST /ask` (контракт `AskRequest`).

    Длину не ограничиваем здесь (R1 canon-check S51): pydantic отклонил бы 8001
    символ до identity и без события аудита, а лимит считается по тексту ПОСЛЕ
    санитайзера — это решение хендлера (`AppRuntime.input_within_limit`).
    """

    model_config = ConfigDict(extra="forbid")

    question: str = Field(min_length=1)


class AssignRoleRequest(BaseModel):
    """Тело `POST /admin/users/{user_id}/roles` (S11026)."""

    model_config = ConfigDict(extra="forbid")

    role: str = Field(min_length=1, max_length=ADMIN_ROLE_MAX_CHARS)


class UpsertPermissionRequest(BaseModel):
    """Тело `PUT /admin/permissions` (S11027): CSV-колонки через общий кодек."""

    model_config = ConfigDict(extra="forbid")

    role: str = Field(min_length=1, max_length=ADMIN_ROLE_MAX_CHARS)
    table_name: str = Field(min_length=1, max_length=ADMIN_TABLE_NAME_MAX_CHARS)
    columns: str = Field(min_length=1, max_length=ADMIN_PERMISSION_COLUMNS_MAX_CHARS)


class UpdateCatalogRequest(BaseModel):
    """Тело `PUT /admin/catalog/{table}` (S11028): полная замена метаданных."""

    model_config = ConfigDict(extra="forbid")

    display_name: str | None = Field(default=None, max_length=ADMIN_CATALOG_NAME_MAX_CHARS)
    description: str | None = Field(default=None, max_length=ADMIN_CATALOG_DESCRIPTION_MAX_CHARS)
    aliases: list[str] = Field(default_factory=list, max_length=ADMIN_CATALOG_ALIASES_MAX_COUNT)


class AddCatalogRequest(BaseModel):
    """Тело `POST /admin/catalog` (S11028): таблица из снимка + метаданные."""

    model_config = ConfigDict(extra="forbid")

    table_name: str = Field(min_length=1, max_length=ADMIN_TABLE_NAME_MAX_CHARS)
    ds_id: str | None = Field(default=None, max_length=ADMIN_CATALOG_NAME_MAX_CHARS)
    protocol: str | None = Field(default=None, max_length=ADMIN_CATALOG_NAME_MAX_CHARS)
    display_name: str | None = Field(default=None, max_length=ADMIN_CATALOG_NAME_MAX_CHARS)
    description: str | None = Field(default=None, max_length=ADMIN_CATALOG_DESCRIPTION_MAX_CHARS)
    aliases: list[str] = Field(default_factory=list, max_length=ADMIN_CATALOG_ALIASES_MAX_COUNT)


class RelationshipFieldsRequest(BaseModel):
    """Редактируемые поля ребра реестра (S11029, ADR-006 §4.1; без серверных полей)."""

    model_config = ConfigDict(extra="forbid")

    left_table: str = Field(min_length=1, max_length=ADMIN_TABLE_NAME_MAX_CHARS)
    left_columns: list[str] = Field(
        min_length=1, max_length=ADMIN_RELATIONSHIP_KEY_COLUMNS_MAX_COUNT
    )
    right_table: str = Field(min_length=1, max_length=ADMIN_TABLE_NAME_MAX_CHARS)
    right_columns: list[str] = Field(
        min_length=1, max_length=ADMIN_RELATIONSHIP_KEY_COLUMNS_MAX_COUNT
    )
    join_operator: str = Field(default="=", max_length=16)
    join_type: str = Field(default="inner", max_length=16)
    cardinality: str = Field(min_length=1, max_length=16)
    fanout_guard: bool = False
    mandatory_predicates: dict[str, Any] = Field(default_factory=dict)
    temporal: dict[str, Any] | None = None
    meaning: str = Field(min_length=1, max_length=ADMIN_RELATIONSHIP_TEXT_MAX_CHARS)
    intent_tags: list[str] = Field(
        default_factory=list, max_length=ADMIN_RELATIONSHIP_TAGS_MAX_COUNT
    )
    usage_notes: str | None = Field(default=None, max_length=ADMIN_RELATIONSHIP_NOTE_MAX_CHARS)
    weight: float = 1.0
    domain: str = Field(min_length=1, max_length=ADMIN_RELATIONSHIP_TEXT_MAX_CHARS)
    owner: str = Field(min_length=1, max_length=ADMIN_RELATIONSHIP_TEXT_MAX_CHARS)


class CreateRelationshipRequest(RelationshipFieldsRequest):
    """Тело `POST /admin/relationships`: черновик с клиентским `edge_id`."""

    edge_id: str = Field(min_length=1, max_length=ADMIN_EDGE_ID_MAX_CHARS)


class UpdateRelationshipRequest(RelationshipFieldsRequest):
    """Тело `PUT /admin/relationships/{edge_id}`; `new_edge_id` — для замены активного."""

    new_edge_id: str | None = Field(default=None, max_length=ADMIN_EDGE_ID_MAX_CHARS)


class DeprecateRelationshipRequest(BaseModel):
    """Тело `POST /admin/relationships/{edge_id}/deprecate` (опциональное)."""

    model_config = ConfigDict(extra="forbid")

    replaced_by: str | None = Field(default=None, max_length=ADMIN_EDGE_ID_MAX_CHARS)


class ResumeRequest(BaseModel):
    """Тело `POST /ask/{thread_id}/resume` (контракт `ResumeRequest`)."""

    model_config = ConfigDict(extra="forbid")
    answer: str = Field(min_length=1)


def create_app(*, runtime: AppRuntime | None = None) -> FastAPI:
    """Собрать приложение; `runtime=None` — production-сборка из Settings."""

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> Iterator[None]:
        # S11028: рестарт процесса — прерванные running-job → failed (interrupted).
        # Сбой control-БД на старте не валит API: админ-маршруты ответят 503.
        startup_hook = getattr(app.state.runtime, "admin_on_startup", None)
        if callable(startup_hook):
            try:
                await run_in_threadpool(startup_hook)
            except Exception:  # noqa: BLE001 — старт API не зависит от админ-БД
                _LOGGER.exception("agent-api: не удалось пометить прерванные refresh-job")
        try:
            yield
        finally:
            app.state.runtime.close()

    app = FastAPI(
        title="Text-to-SQL Agent API",
        version=(runtime.version if runtime is not None else "dev"),
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.runtime = runtime or AppRuntime.build()

    @app.exception_handler(AuthenticationError)
    async def _on_auth_error(request: Request, exc: AuthenticationError) -> JSONResponse:
        return JSONResponse(
            status_code=401,
            content={"code": "unauthorized", "message": str(exc)},
        )

    @app.exception_handler(RequestValidationError)
    async def _on_validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
        # Без эха присланного ввода (security §3): только фиксированный текст.
        return JSONResponse(
            status_code=422,
            content={"code": "validation_error", "message": EMPTY_INPUT_MESSAGE},
        )

    @app.exception_handler(Exception)
    async def _on_unhandled(request: Request, exc: Exception) -> JSONResponse:
        _LOGGER.exception("agent-api: необработанная ошибка на %s", request.url.path)
        return JSONResponse(
            status_code=500,
            content={"code": "internal_error", "message": "внутренняя ошибка API"},
        )

    @app.get("/livez")
    async def livez() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/readyz")
    async def readyz(request: Request) -> JSONResponse:
        state = await run_in_threadpool(_runtime(request).readiness)
        status_code = 200 if state["status"] == "ready" else 503
        return JSONResponse(status_code=status_code, content=state)

    @app.get("/metrics")
    async def metrics(request: Request) -> PlainTextResponse:
        return PlainTextResponse(_runtime(request).metrics_text(), media_type=_METRICS_MEDIA_TYPE)

    @app.get("/admin/whoami")
    async def admin_whoami(request: Request) -> Any:
        active = _runtime(request)
        user_id, denied = await require_admin(request, active)
        if denied is not None:
            return denied
        return {"user_id": user_id, "is_admin": True}

    @app.get("/admin/audit")
    async def admin_audit(
        request: Request,
        limit: int = Query(
            default=ADMIN_AUDIT_LIMIT_DEFAULT,
            ge=1,
            le=ADMIN_AUDIT_LIMIT_MAX,
        ),
    ) -> Any:
        active = _runtime(request)
        user_id, denied = await require_admin(request, active)
        if denied is not None:
            return denied
        try:
            entries = await run_in_threadpool(active.admin_audit_recent, limit)
        except AdminUnavailableError:
            return admin_unavailable_response(active, user_id=user_id, path=request.url.path)
        return {"entries": [_audit_entry_payload(entry) for entry in entries]}

    @app.get("/admin/roles")
    async def admin_list_roles(request: Request) -> Any:
        active = _runtime(request)
        actor, denied = await require_admin(request, active)
        if denied is not None:
            return denied
        try:
            roles = await run_in_threadpool(active.admin_list_roles)
        except AdminUnavailableError:
            return admin_unavailable_response(active, user_id=actor, path=request.url.path)
        return {"roles": roles}

    @app.get("/admin/users/{user_id}/roles")
    async def admin_user_roles(
        request: Request,
        user_id: str = Path(..., min_length=1, max_length=ADMIN_USER_ID_MAX_CHARS),
    ) -> Any:
        active = _runtime(request)
        actor, denied = await require_admin(request, active)
        if denied is not None:
            return denied
        try:
            roles = await run_in_threadpool(active.admin_list_user_roles, user_id)
        except AdminUnavailableError:
            return admin_unavailable_response(active, user_id=actor, path=request.url.path)
        except AdminActionError as exc:
            response = business_error_response(exc)
            if response is None:
                raise
            return response
        return {"user_id": user_id, "roles": roles}

    @app.post("/admin/users/{user_id}/roles")
    async def admin_assign_user_role(
        request: Request,
        payload: AssignRoleRequest,
        user_id: str = Path(..., min_length=1, max_length=ADMIN_USER_ID_MAX_CHARS),
    ) -> Any:
        active = _runtime(request)
        actor, denied = await require_admin(request, active)
        if denied is not None:
            return denied
        rejected = csrf_rejection(request, active, user_id=actor)
        if rejected is not None:
            return rejected
        try:
            roles = await run_in_threadpool(
                active.admin_assign_role,
                actor_user_id=actor,
                user_id=user_id,
                role=payload.role,
            )
        except AdminUnavailableError:
            return admin_unavailable_response(active, user_id=actor, path=request.url.path)
        except AdminActionError as exc:
            response = business_error_response(exc)
            if response is None:
                raise
            return response
        record_admin_mutation(
            active,
            actor_user_id=actor,
            action=ADMIN_ACTION_USER_ROLE_ASSIGN,
            object_type="user_role",
            object_id=user_id,
            role=payload.role,
        )
        return {"user_id": user_id, "roles": roles}

    @app.delete("/admin/users/{user_id}/roles")
    async def admin_unassign_all_user_roles(
        request: Request,
        user_id: str = Path(..., min_length=1, max_length=ADMIN_USER_ID_MAX_CHARS),
    ) -> Any:
        active = _runtime(request)
        actor, denied = await require_admin(request, active)
        if denied is not None:
            return denied
        rejected = csrf_rejection(request, active, user_id=actor)
        if rejected is not None:
            return rejected
        try:
            roles = await run_in_threadpool(
                active.admin_unassign_all_roles,
                actor_user_id=actor,
                user_id=user_id,
            )
        except AdminUnavailableError:
            return admin_unavailable_response(active, user_id=actor, path=request.url.path)
        except AdminActionError as exc:
            response = business_error_response(exc)
            if response is None:
                raise
            return response
        record_admin_mutation(
            active,
            actor_user_id=actor,
            action=ADMIN_ACTION_USER_ROLE_UNASSIGN,
            object_type="user_role",
            object_id=user_id,
        )
        return {"user_id": user_id, "roles": roles}

    @app.delete("/admin/users/{user_id}/roles/{role}")
    async def admin_unassign_user_role(
        request: Request,
        user_id: str = Path(..., min_length=1, max_length=ADMIN_USER_ID_MAX_CHARS),
        role: str = Path(..., min_length=1, max_length=ADMIN_ROLE_MAX_CHARS),
    ) -> Any:
        active = _runtime(request)
        actor, denied = await require_admin(request, active)
        if denied is not None:
            return denied
        rejected = csrf_rejection(request, active, user_id=actor)
        if rejected is not None:
            return rejected
        try:
            roles = await run_in_threadpool(
                active.admin_unassign_role,
                actor_user_id=actor,
                user_id=user_id,
                role=role,
            )
        except AdminUnavailableError:
            return admin_unavailable_response(active, user_id=actor, path=request.url.path)
        except AdminActionError as exc:
            response = business_error_response(exc)
            if response is None:
                raise
            return response
        record_admin_mutation(
            active,
            actor_user_id=actor,
            action=ADMIN_ACTION_USER_ROLE_UNASSIGN,
            object_type="user_role",
            object_id=user_id,
            role=role,
        )
        return {"user_id": user_id, "roles": roles}

    @app.get("/admin/permissions")
    async def admin_list_permissions(
        request: Request,
        role: str | None = Query(
            default=None,
            min_length=1,
            max_length=ADMIN_ROLE_MAX_CHARS,
        ),
    ) -> Any:
        active = _runtime(request)
        actor, denied = await require_admin(request, active)
        if denied is not None:
            return denied
        try:
            entries = await run_in_threadpool(active.admin_list_permissions, role)
        except AdminUnavailableError:
            return admin_unavailable_response(active, user_id=actor, path=request.url.path)
        except AdminActionError as exc:
            response = business_error_response(exc)
            if response is None:
                raise
            return response
        return {"permissions": [_permission_payload(entry) for entry in entries]}

    @app.put("/admin/permissions")
    async def admin_upsert_permission(
        request: Request,
        payload: UpsertPermissionRequest,
    ) -> Any:
        active = _runtime(request)
        actor, denied = await require_admin(request, active)
        if denied is not None:
            return denied
        rejected = csrf_rejection(request, active, user_id=actor)
        if rejected is not None:
            return rejected
        try:
            entry = await run_in_threadpool(
                active.admin_upsert_permission,
                actor_user_id=actor,
                role=payload.role,
                table_name=payload.table_name,
                columns=payload.columns,
            )
        except AdminUnavailableError:
            return admin_unavailable_response(active, user_id=actor, path=request.url.path)
        except AdminActionError as exc:
            response = business_error_response(exc)
            if response is None:
                raise
            return response
        record_admin_mutation(
            active,
            actor_user_id=actor,
            action=ADMIN_ACTION_PERMISSION_UPSERT,
            object_type=ADMIN_OBJECT_TYPE_PERMISSION,
            object_id=f"{entry.role}:{entry.table_name}",
            role=entry.role,
            table_name=entry.table_name,
        )
        return _permission_payload(entry)

    @app.delete("/admin/permissions/{role}/{table_name}")
    async def admin_delete_permission(
        request: Request,
        role: str = Path(..., min_length=1, max_length=ADMIN_ROLE_MAX_CHARS),
        table_name: str = Path(..., min_length=1, max_length=ADMIN_TABLE_NAME_MAX_CHARS),
    ) -> Any:
        active = _runtime(request)
        actor, denied = await require_admin(request, active)
        if denied is not None:
            return denied
        rejected = csrf_rejection(request, active, user_id=actor)
        if rejected is not None:
            return rejected
        try:
            entry = await run_in_threadpool(
                active.admin_delete_permission,
                actor_user_id=actor,
                role=role,
                table_name=table_name,
            )
        except AdminUnavailableError:
            return admin_unavailable_response(active, user_id=actor, path=request.url.path)
        except AdminActionError as exc:
            response = business_error_response(exc)
            if response is None:
                raise
            return response
        record_admin_mutation(
            active,
            actor_user_id=actor,
            action=ADMIN_ACTION_PERMISSION_DELETE,
            object_type=ADMIN_OBJECT_TYPE_PERMISSION,
            object_id=f"{entry.role}:{entry.table_name}",
            role=entry.role,
            table_name=entry.table_name,
        )
        return {"role": entry.role, "table_name": entry.table_name, "deleted": True}

    @app.get("/admin/catalog")
    async def admin_list_catalog(request: Request) -> Any:
        active = _runtime(request)
        actor, denied = await require_admin(request, active)
        if denied is not None:
            return denied
        try:
            view = await run_in_threadpool(active.admin_list_catalog)
        except AdminUnavailableError:
            return admin_unavailable_response(active, user_id=actor, path=request.url.path)
        return _catalog_payload(view)

    @app.put("/admin/catalog/{table_name}")
    async def admin_update_catalog(
        request: Request,
        payload: UpdateCatalogRequest,
        table_name: str = Path(..., min_length=1, max_length=ADMIN_TABLE_NAME_MAX_CHARS),
    ) -> Any:
        active = _runtime(request)
        actor, denied = await require_admin(request, active)
        if denied is not None:
            return denied
        rejected = csrf_rejection(request, active, user_id=actor)
        if rejected is not None:
            return rejected
        try:
            result = await run_in_threadpool(
                active.admin_update_catalog,
                actor_user_id=actor,
                table_name=table_name,
                display_name=payload.display_name,
                description=payload.description,
                aliases=payload.aliases,
            )
        except AdminUnavailableError:
            return admin_unavailable_response(active, user_id=actor, path=request.url.path)
        except AdminActionError as exc:
            response = business_error_response(exc)
            if response is None:
                raise
            return response
        record_admin_mutation(
            active,
            actor_user_id=actor,
            action=ADMIN_ACTION_CATALOG_UPDATE,
            object_type=ADMIN_OBJECT_TYPE_CATALOG,
            object_id=result.metadata.table_name,
            table_name=result.metadata.table_name,
        )
        _launch_refresh_if_created(active, result)
        return _catalog_mutation_payload(result)

    @app.post("/admin/catalog")
    async def admin_add_catalog(request: Request, payload: AddCatalogRequest) -> Any:
        active = _runtime(request)
        actor, denied = await require_admin(request, active)
        if denied is not None:
            return denied
        rejected = csrf_rejection(request, active, user_id=actor)
        if rejected is not None:
            return rejected
        try:
            result = await run_in_threadpool(
                active.admin_add_catalog,
                actor_user_id=actor,
                table_name=payload.table_name,
                ds_id=payload.ds_id,
                protocol=payload.protocol,
                display_name=payload.display_name,
                description=payload.description,
                aliases=payload.aliases,
            )
        except AdminUnavailableError:
            return admin_unavailable_response(active, user_id=actor, path=request.url.path)
        except AdminActionError as exc:
            response = business_error_response(exc)
            if response is None:
                raise
            return response
        record_admin_mutation(
            active,
            actor_user_id=actor,
            action=ADMIN_ACTION_CATALOG_ADD,
            object_type=ADMIN_OBJECT_TYPE_CATALOG,
            object_id=result.metadata.table_name,
            table_name=result.metadata.table_name,
        )
        _launch_refresh_if_created(active, result)
        return _catalog_mutation_payload(result)

    @app.delete("/admin/catalog/{table_name}")
    async def admin_delete_catalog(
        request: Request,
        table_name: str = Path(..., min_length=1, max_length=ADMIN_TABLE_NAME_MAX_CHARS),
    ) -> Any:
        active = _runtime(request)
        actor, denied = await require_admin(request, active)
        if denied is not None:
            return denied
        rejected = csrf_rejection(request, active, user_id=actor)
        if rejected is not None:
            return rejected
        try:
            result = await run_in_threadpool(
                active.admin_delete_catalog,
                actor_user_id=actor,
                table_name=table_name,
            )
        except AdminUnavailableError:
            return admin_unavailable_response(active, user_id=actor, path=request.url.path)
        except AdminActionError as exc:
            response = business_error_response(exc)
            if response is None:
                raise
            return response
        record_admin_mutation(
            active,
            actor_user_id=actor,
            action=ADMIN_ACTION_CATALOG_DELETE,
            object_type=ADMIN_OBJECT_TYPE_CATALOG,
            object_id=result.metadata.table_name,
            table_name=result.metadata.table_name,
        )
        _launch_refresh_if_created(active, result)
        return {
            "table_name": result.metadata.table_name,
            "deleted": True,
            "refresh_job_id": result.refresh_job_id,
            "rerun_requested": result.rerun_requested,
        }

    @app.get("/admin/schema/status")
    async def admin_schema_status(request: Request) -> Any:
        active = _runtime(request)
        actor, denied = await require_admin(request, active)
        if denied is not None:
            return denied
        try:
            status = await run_in_threadpool(active.admin_schema_status)
        except AdminUnavailableError:
            return admin_unavailable_response(active, user_id=actor, path=request.url.path)
        return _schema_status_payload(status)

    @app.get("/admin/relationships")
    async def admin_list_relationships(
        request: Request,
        status: str | None = Query(default=None, max_length=32),
        table: str | None = Query(default=None, max_length=ADMIN_TABLE_NAME_MAX_CHARS),
        domain: str | None = Query(default=None, max_length=ADMIN_RELATIONSHIP_TEXT_MAX_CHARS),
    ) -> Any:
        active = _runtime(request)
        actor, denied = await require_admin(request, active)
        if denied is not None:
            return denied
        try:
            relationships = await run_in_threadpool(
                active.admin_list_relationships,
                status=status,
                table=table,
                domain=domain,
            )
        except AdminUnavailableError:
            return admin_unavailable_response(active, user_id=actor, path=request.url.path)
        except AdminActionError as exc:
            response = business_error_response(exc)
            if response is None:
                raise
            return response
        return {"relationships": [_relationship_payload(item) for item in relationships]}

    @app.post("/admin/relationships")
    async def admin_create_relationship(
        request: Request,
        payload: CreateRelationshipRequest,
    ) -> Any:
        active = _runtime(request)
        actor, denied = await require_admin(request, active)
        if denied is not None:
            return denied
        rejected = csrf_rejection(request, active, user_id=actor)
        if rejected is not None:
            return rejected
        try:
            result = await run_in_threadpool(
                active.admin_create_relationship,
                actor_user_id=actor,
                edge_id=payload.edge_id,
                fields=_relationship_fields(payload),
            )
        except AdminUnavailableError:
            return admin_unavailable_response(active, user_id=actor, path=request.url.path)
        except AdminActionError as exc:
            response = business_error_response(exc)
            if response is None:
                raise
            return response
        record_admin_mutation(
            active,
            actor_user_id=actor,
            action=ADMIN_ACTION_RELATIONSHIP_CREATE,
            object_type=ADMIN_OBJECT_TYPE_RELATIONSHIP,
            object_id=result.relationship.edge_id,
        )
        return _relationship_mutation_payload(result)

    @app.put("/admin/relationships/{edge_id}")
    async def admin_update_relationship(
        request: Request,
        payload: UpdateRelationshipRequest,
        edge_id: str = Path(..., min_length=1, max_length=ADMIN_EDGE_ID_MAX_CHARS),
    ) -> Any:
        active = _runtime(request)
        actor, denied = await require_admin(request, active)
        if denied is not None:
            return denied
        rejected = csrf_rejection(request, active, user_id=actor)
        if rejected is not None:
            return rejected
        try:
            result = await run_in_threadpool(
                active.admin_update_relationship,
                actor_user_id=actor,
                edge_id=edge_id,
                fields=_relationship_fields(payload),
                new_edge_id=payload.new_edge_id,
            )
        except AdminUnavailableError:
            return admin_unavailable_response(active, user_id=actor, path=request.url.path)
        except AdminActionError as exc:
            response = business_error_response(exc)
            if response is None:
                raise
            return response
        is_replace = result.replaced_edge_id is not None
        record_admin_mutation(
            active,
            actor_user_id=actor,
            action=(
                ADMIN_ACTION_RELATIONSHIP_REPLACE
                if is_replace
                else ADMIN_ACTION_RELATIONSHIP_UPDATE
            ),
            object_type=ADMIN_OBJECT_TYPE_RELATIONSHIP,
            object_id=result.replaced_edge_id or result.relationship.edge_id,
            new_edge_id=result.relationship.edge_id if is_replace else None,
        )
        _launch_refresh_if_created(active, result)
        return _relationship_mutation_payload(result)

    @app.post("/admin/relationships/{edge_id}/activate")
    async def admin_activate_relationship(
        request: Request,
        edge_id: str = Path(..., min_length=1, max_length=ADMIN_EDGE_ID_MAX_CHARS),
    ) -> Any:
        active = _runtime(request)
        actor, denied = await require_admin(request, active)
        if denied is not None:
            return denied
        rejected = csrf_rejection(request, active, user_id=actor)
        if rejected is not None:
            return rejected
        try:
            result = await run_in_threadpool(
                active.admin_activate_relationship,
                actor_user_id=actor,
                edge_id=edge_id,
            )
        except AdminUnavailableError:
            return admin_unavailable_response(active, user_id=actor, path=request.url.path)
        except AdminActionError as exc:
            response = business_error_response(exc)
            if response is None:
                raise
            return response
        record_admin_mutation(
            active,
            actor_user_id=actor,
            action=ADMIN_ACTION_RELATIONSHIP_ACTIVATE,
            object_type=ADMIN_OBJECT_TYPE_RELATIONSHIP,
            object_id=result.relationship.edge_id,
        )
        _launch_refresh_if_created(active, result)
        return _relationship_mutation_payload(result)

    @app.post("/admin/relationships/{edge_id}/deprecate")
    async def admin_deprecate_relationship(
        request: Request,
        payload: DeprecateRelationshipRequest | None = None,
        edge_id: str = Path(..., min_length=1, max_length=ADMIN_EDGE_ID_MAX_CHARS),
    ) -> Any:
        active = _runtime(request)
        actor, denied = await require_admin(request, active)
        if denied is not None:
            return denied
        rejected = csrf_rejection(request, active, user_id=actor)
        if rejected is not None:
            return rejected
        try:
            result = await run_in_threadpool(
                active.admin_deprecate_relationship,
                actor_user_id=actor,
                edge_id=edge_id,
                replaced_by=payload.replaced_by if payload is not None else None,
            )
        except AdminUnavailableError:
            return admin_unavailable_response(active, user_id=actor, path=request.url.path)
        except AdminActionError as exc:
            response = business_error_response(exc)
            if response is None:
                raise
            return response
        record_admin_mutation(
            active,
            actor_user_id=actor,
            action=ADMIN_ACTION_RELATIONSHIP_DEPRECATE,
            object_type=ADMIN_OBJECT_TYPE_RELATIONSHIP,
            object_id=result.relationship.edge_id,
        )
        _launch_refresh_if_created(active, result)
        return _relationship_mutation_payload(result)

    @app.get("/admin/proposals")
    async def admin_list_proposals(
        request: Request,
        limit: int = Query(
            default=ADMIN_PROPOSALS_LIMIT_DEFAULT,
            ge=1,
            le=ADMIN_PROPOSALS_LIMIT_MAX,
        ),
    ) -> Any:
        active = _runtime(request)
        actor, denied = await require_admin(request, active)
        if denied is not None:
            return denied
        try:
            proposals = await run_in_threadpool(active.admin_list_proposals, limit=limit)
        except AdminUnavailableError:
            return admin_unavailable_response(active, user_id=actor, path=request.url.path)
        except AdminActionError as exc:
            response = business_error_response(exc)
            if response is None:
                raise
            return response
        return {"proposals": [_proposal_payload(item) for item in proposals]}

    @app.post("/admin/proposals/{proposal_id}/dismiss")
    async def admin_dismiss_proposal(
        request: Request,
        proposal_id: int = Path(..., ge=1),
    ) -> Any:
        active = _runtime(request)
        actor, denied = await require_admin(request, active)
        if denied is not None:
            return denied
        rejected = csrf_rejection(request, active, user_id=actor)
        if rejected is not None:
            return rejected
        try:
            await run_in_threadpool(
                active.admin_dismiss_proposal,
                actor_user_id=actor,
                proposal_id=proposal_id,
            )
        except AdminUnavailableError:
            return admin_unavailable_response(active, user_id=actor, path=request.url.path)
        except AdminActionError as exc:
            response = business_error_response(exc)
            if response is None:
                raise
            return response
        record_admin_mutation(
            active,
            actor_user_id=actor,
            action=ADMIN_ACTION_PROPOSAL_DISMISS,
            object_type=ADMIN_OBJECT_TYPE_PROPOSAL,
            object_id=str(proposal_id),
        )
        return {"proposal_id": proposal_id, "status": ADMIN_PROPOSAL_STATUS_REJECTED}

    @app.post("/admin/refresh")
    async def admin_start_refresh(request: Request) -> Any:
        active = _runtime(request)
        actor, denied = await require_admin(request, active)
        if denied is not None:
            return denied
        rejected = csrf_rejection(request, active, user_id=actor)
        if rejected is not None:
            return rejected
        try:
            job = await run_in_threadpool(active.admin_start_refresh, actor_user_id=actor)
        except AdminUnavailableError:
            return admin_unavailable_response(active, user_id=actor, path=request.url.path)
        except AdminActionError as exc:
            response = business_error_response(exc)
            if response is None:
                raise
            return response
        record_admin_mutation(
            active,
            actor_user_id=actor,
            action=ADMIN_ACTION_REFRESH_START,
            object_type=ADMIN_OBJECT_TYPE_REFRESH_JOB,
            object_id=str(job.job_id),
        )
        if not _start_refresh_thread(active, job.job_id):
            active.record_event(
                ADMIN_UNAVAILABLE_EVENT,
                {
                    "user_id": actor,
                    "path": request.url.path,
                    "error_class": AdminUnavailableError.__name__,
                },
            )
            return error_response(503, ADMIN_UNAVAILABLE_CODE, ADMIN_UNAVAILABLE_MESSAGE)
        return JSONResponse(status_code=202, content=_job_payload(job))

    @app.get("/admin/refresh/jobs")
    async def admin_list_refresh_jobs(
        request: Request,
        limit: int = Query(
            default=ADMIN_REFRESH_JOBS_LIMIT_DEFAULT,
            ge=1,
            le=ADMIN_REFRESH_JOBS_LIMIT_MAX,
        ),
    ) -> Any:
        active = _runtime(request)
        actor, denied = await require_admin(request, active)
        if denied is not None:
            return denied
        try:
            jobs = await run_in_threadpool(active.admin_list_refresh_jobs, limit)
        except AdminUnavailableError:
            return admin_unavailable_response(active, user_id=actor, path=request.url.path)
        return {"jobs": [_job_payload(job) for job in jobs]}

    @app.get("/admin/refresh/jobs/{job_id}")
    async def admin_get_refresh_job(
        request: Request,
        job_id: int = Path(..., ge=1),
    ) -> Any:
        active = _runtime(request)
        actor, denied = await require_admin(request, active)
        if denied is not None:
            return denied
        try:
            job = await run_in_threadpool(active.admin_get_refresh_job, job_id)
        except AdminUnavailableError:
            return admin_unavailable_response(active, user_id=actor, path=request.url.path)
        except AdminActionError as exc:
            response = business_error_response(exc)
            if response is None:
                raise
            return response
        return _job_payload(job)

    @app.post("/ask")
    async def ask(payload: AskRequest, request: Request) -> Any:
        active = _runtime(request)
        user_id = verified_user_from_request(request, active)
        # Guardrails — до слота: отказ не занимает слот и не запускает граф.
        question = active.sanitize_input(payload.question)
        rejection = _guard_rejection(active, user_id=user_id, text=question)
        if rejection is not None:
            return rejection
        if not active.try_acquire_run():
            return _busy_response(active)
        thread_id = uuid4().hex
        # Поток прогона стартует СРАЗУ (до ответа): освобождение слота не зависит
        # от того, прочитает ли клиент тело (C1 ревью S50 — disconnect до первого
        # чанка иначе оставлял слот занятым навсегда).
        handle = _start_run(
            active,
            thread_id=thread_id,
            user_id=user_id,
            question=question,
        )
        return StreamingResponse(
            _stream_run(handle, active, thread_id=thread_id),
            media_type=_SSE_MEDIA_TYPE,
            headers=_SSE_HEADERS,
        )

    @app.post("/ask/{thread_id}/resume")
    async def resume(
        payload: ResumeRequest,
        request: Request,
        thread_id: str = Path(..., pattern=r"^[A-Za-z0-9_-]{1,128}$"),
    ) -> Any:
        active = _runtime(request)
        user_id = verified_user_from_request(request, active)
        # Порядок R1 canon-check S51: identity → санитайзер → длина → бакет →
        # владелец (404) → слот. Бакет ограничивает и чтение чекпоинта.
        answer = active.sanitize_input(payload.answer)
        rejection = _guard_rejection(active, user_id=user_id, text=answer, thread_id=thread_id)
        if rejection is not None:
            return rejection
        owner = await run_in_threadpool(active.session_owner, thread_id)
        if owner is not None and owner != user_id:
            # security §3: отказ не раскрывает существование; оператору — событие.
            active.record_event(
                SESSION_OWNER_REJECTED_EVENT,
                {"user_id": user_id, "thread_id": thread_id},
            )
            return JSONResponse(
                status_code=404,
                content={"code": "not_found", "message": "сессия не найдена"},
            )
        if not active.try_acquire_run():
            return _busy_response(active)
        handle = _start_run(
            active,
            thread_id=thread_id,
            user_id=user_id,
            resume_answer=answer,
        )
        return StreamingResponse(
            _stream_run(handle, active, thread_id=thread_id),
            media_type=_SSE_MEDIA_TYPE,
            headers=_SSE_HEADERS,
        )

    return app


def _runtime(request: Request) -> AppRuntime:
    return request.app.state.runtime


def _busy_response(runtime: AppRuntime) -> JSONResponse:
    retry_after = runtime.settings.api_run_retry_after_s
    return JSONResponse(
        status_code=503,
        content={
            "code": "run_slot_busy",
            "message": "процесс занят другим прогоном — повторите позже",
        },
        headers={"Retry-After": str(retry_after)},
    )


def _permission_payload(entry: PermissionEntry) -> dict[str, Any]:
    """Запись матрицы прав → JSON (updated_at — ISO-8601 или null)."""
    updated = entry.updated_at
    return {
        "role": entry.role,
        "table_name": entry.table_name,
        "columns": entry.columns,
        "updated_by": entry.updated_by,
        "updated_at": updated.isoformat() if updated is not None else None,
    }


def _audit_entry_payload(entry: AuditEntry) -> dict[str, Any]:
    """Запись аудита → JSON-контракт (`created_at` — ISO-8601; JSONB как есть)."""
    created = entry.created_at
    return {
        "log_id": entry.log_id,
        "actor_user_id": entry.actor_user_id,
        "action": entry.action,
        "object_type": entry.object_type,
        "object_id": entry.object_id,
        "before": entry.before,
        "after": entry.after,
        "created_at": created.isoformat() if created is not None else None,
    }


def _catalog_metadata_payload(meta: CatalogMetadata | None) -> dict[str, Any] | None:
    if meta is None:
        return None
    return {
        "table_name": meta.table_name,
        "ds_id": meta.ds_id,
        "protocol": meta.protocol,
        "display_name": meta.display_name,
        "description": meta.description,
        "aliases": list(meta.aliases),
    }


def _catalog_table_payload(table: CatalogTable) -> dict[str, Any]:
    return {
        "table_name": table.table_name,
        "in_snapshot": table.in_snapshot,
        "in_catalog": table.in_catalog,
        "snapshot_description": table.snapshot_description,
        "columns": [
            {
                "name": column.name,
                "data_type": column.data_type,
                "nullable": column.nullable,
                "description": column.description,
            }
            for column in table.columns
        ],
        "metadata": _catalog_metadata_payload(table.metadata),
    }


def _catalog_payload(view: CatalogView) -> dict[str, Any]:
    return {
        "tables": [_catalog_table_payload(table) for table in view.tables],
        "snapshot_present": view.snapshot_present,
        "revision_hash": view.revision_hash,
        "taken_at": view.taken_at.isoformat() if view.taken_at is not None else None,
    }


def _catalog_mutation_payload(result: CatalogMutationResult) -> dict[str, Any]:
    meta = result.metadata
    return {
        "table_name": meta.table_name,
        "ds_id": meta.ds_id,
        "protocol": meta.protocol,
        "display_name": meta.display_name,
        "description": meta.description,
        "aliases": list(meta.aliases),
        "refresh_job_id": result.refresh_job_id,
        "rerun_requested": result.rerun_requested,
    }


def _relationship_fields(payload: RelationshipFieldsRequest) -> RelationshipFields:
    return RelationshipFields(
        left_table=payload.left_table,
        left_columns=tuple(payload.left_columns),
        right_table=payload.right_table,
        right_columns=tuple(payload.right_columns),
        join_operator=payload.join_operator,
        join_type=payload.join_type,
        cardinality=payload.cardinality,
        fanout_guard=payload.fanout_guard,
        mandatory_predicates=dict(payload.mandatory_predicates),
        temporal=dict(payload.temporal) if payload.temporal is not None else None,
        meaning=payload.meaning,
        intent_tags=tuple(payload.intent_tags),
        usage_notes=payload.usage_notes,
        weight=payload.weight,
        domain=payload.domain,
        owner=payload.owner,
    )


def _relationship_payload(relationship: Relationship) -> dict[str, Any]:
    fields = relationship.fields
    return {
        "edge_id": relationship.edge_id,
        "version": relationship.version,
        "status": relationship.status,
        "replaced_by": relationship.replaced_by,
        "left_table": fields.left_table,
        "left_columns": list(fields.left_columns),
        "right_table": fields.right_table,
        "right_columns": list(fields.right_columns),
        "join_operator": fields.join_operator,
        "join_type": fields.join_type,
        "cardinality": fields.cardinality,
        "fanout_guard": fields.fanout_guard,
        "mandatory_predicates": dict(fields.mandatory_predicates),
        "temporal": fields.temporal,
        "meaning": fields.meaning,
        "intent_tags": list(fields.intent_tags),
        "usage_notes": fields.usage_notes,
        "weight": fields.weight,
        "domain": fields.domain,
        "owner": fields.owner,
        "reviewed_at": (
            relationship.reviewed_at.isoformat() if relationship.reviewed_at is not None else None
        ),
        "ci_report": relationship.ci_report,
        "created_at": (
            relationship.created_at.isoformat() if relationship.created_at is not None else None
        ),
    }


def _relationship_mutation_payload(result: RelationshipMutationResult) -> dict[str, Any]:
    return {
        "relationship": _relationship_payload(result.relationship),
        "replaced_edge_id": result.replaced_edge_id,
        "refresh_job_id": result.refresh_job_id,
        "rerun_requested": result.rerun_requested,
    }


def _proposal_payload(proposal: AdminProposal) -> dict[str, Any]:
    return {
        "proposal_id": proposal.proposal_id,
        "left_table": proposal.left_table,
        "right_table": proposal.right_table,
        "question_sample": proposal.question_sample,
        "hits": proposal.hits,
        "status": proposal.status,
        "created_at": (
            proposal.created_at.isoformat() if proposal.created_at is not None else None
        ),
    }


def _job_payload(job: RefreshJob) -> dict[str, Any]:
    return {
        "job_id": job.job_id,
        "status": job.status,
        "steps": job.steps,
        "error": job.error,
        "started_by": job.started_by,
        "started_at": job.started_at.isoformat() if job.started_at is not None else None,
        "finished_at": job.finished_at.isoformat() if job.finished_at is not None else None,
        "rerun_requested": job.rerun_requested,
    }


def _schema_status_payload(status: SchemaStatus) -> dict[str, Any]:
    return {
        "status": status.status,
        "fresh": status.fresh,
        "snapshot_revision_hash": status.snapshot_revision_hash,
        "live_revision_hash": status.live_revision_hash,
        "tables_count": status.tables_count,
        "columns_count": status.columns_count,
        "taken_at": status.taken_at.isoformat() if status.taken_at is not None else None,
        "live_error": status.live_error,
        "last_job": _job_payload(status.last_job) if status.last_job is not None else None,
    }


def _launch_refresh_if_created(
    runtime: Any,
    result: CatalogMutationResult | RelationshipMutationResult,
) -> None:
    """Авто-постановка refresh в транзакции мутации уже создала job — стартовать поток.

    При провале старта потока `_start_refresh_thread` уже пометил job `failed`
    (и записал `refresh.job.failed`); здесь — WARNING с `job_id` (ruling R1,
    S11032/BL-121: `admin.unavailable` остаётся только у 503, payload 200 не
    меняется).
    """
    if result.refresh_job_id is not None and not _start_refresh_thread(
        runtime, result.refresh_job_id
    ):
        _LOGGER.warning(
            "agent-api: не удалось стартовать поток refresh-job %s после авто-мутации",
            result.refresh_job_id,
        )


def _start_refresh_thread(runtime: Any, job_id: int) -> bool:
    """Фоновый воркер refresh-job в `agent-api`; False — старт не удался (job failed)."""

    def worker() -> None:
        try:
            runtime.admin_process_refresh_job(job_id)
        except Exception:
            _LOGGER.exception("agent-api: сбой обработчика refresh-job %s", job_id)
            try:
                runtime.admin_fail_refresh_start(job_id)
            except Exception:
                _LOGGER.exception("agent-api: не удалось пометить refresh-job %s failed", job_id)

    thread = threading.Thread(target=worker, name=f"agent-api-refresh-{job_id}", daemon=True)
    try:
        thread.start()
    except Exception:
        _LOGGER.exception("agent-api: не удалось стартовать поток refresh-job %s", job_id)
        try:
            runtime.admin_fail_refresh_start(job_id)
        except Exception:
            _LOGGER.exception("agent-api: не удалось пометить refresh-job %s failed", job_id)
        return False
    return True


def _guard_rejection(
    runtime: AppRuntime,
    *,
    user_id: str,
    text: str,
    thread_id: str | None = None,
) -> JSONResponse | None:
    """Отказ guardrails до слота и графа: пусто → длина → бакет (порядок R1).

    События аудита — через порт `Tracer` (payload без текста вопроса, R4):
    `guardrail_block` с `category="length"`, `rate_limited` с `retry_after_s`.
    """
    if not text:
        # Вопрос из одних zero-width проходит `min_length=1` — в граф пустым не идёт.
        return _error_response(422, "validation_error", EMPTY_INPUT_MESSAGE)
    if not runtime.input_within_limit(text):
        runtime.record_event(
            GUARDRAIL_BLOCK_EVENT,
            _event_payload(
                {
                    "category": "length",
                    "user_id": user_id,
                    "length": len(text),
                    "limit": runtime.settings.guard_max_input_chars,
                },
                thread_id,
            ),
        )
        return _error_response(422, "input_too_long", INPUT_TOO_LONG_MESSAGE)
    retry_after = runtime.rate_limit_retry_after(user_id)
    if retry_after is not None:
        runtime.record_event(
            RATE_LIMITED_EVENT,
            _event_payload(
                {"user_id": user_id, "retry_after_s": retry_after},
                thread_id,
            ),
        )
        return JSONResponse(
            status_code=429,
            content={"code": "rate_limited", "message": RATE_LIMITED_MESSAGE},
            headers={"Retry-After": str(retry_after)},
        )
    return None


def _event_payload(payload: dict[str, Any], thread_id: str | None) -> dict[str, Any]:
    """thread_id — только у resume (у нового /ask его ещё нет)."""
    if thread_id is not None:
        payload["thread_id"] = thread_id
    return payload


def _error_response(status_code: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(status_code=status_code, content={"code": code, "message": message})


@dataclass(slots=True)
class _RunHandle:
    """Стартованный прогон: очередь событий, результат/ошибка, поток."""

    events: queue.Queue[Any]
    outcome: dict[str, Any]
    thread: threading.Thread | None


def _start_run(
    runtime: AppRuntime,
    *,
    thread_id: str,
    user_id: str,
    question: str | None = None,
    resume_answer: str | None = None,
) -> _RunHandle:
    """Стартовать поток прогона СРАЗУ (слот уже захвачен вызывающим).

    C1 ревью S50: владелец слота — поток прогона, а не SSE-генератор; поток
    стартует в хендлере, поэтому `release_run` в его `finally` выполнится, даже
    если клиент отключится до первого чанка и тело не будет прочитано.
    """
    events: queue.Queue[Any] = queue.Queue()
    outcome: dict[str, Any] = {}

    def worker() -> None:
        try:
            with runtime.bind_events(events):
                if resume_answer is None:
                    outcome["result"] = runtime.run(
                        question or "", user_id=user_id, thread_id=thread_id
                    )
                else:
                    outcome["result"] = runtime.resume(resume_answer, thread_id=thread_id)
        except BaseException as exc:  # noqa: BLE001 — catch-all границы API (BL-047)
            outcome["error"] = exc
            # I2 ревью S50 / BL-072.7: трейсбек — только операторский лог
            # (arg-ы без вопроса/строк); событие — без message/PII
            _LOGGER.exception("agent-api: прогон упал на границе API (thread_id=%s)", thread_id)
            _record_boundary_fail(runtime, thread_id, exc)
        finally:
            events.put(_SENTINEL)
            runtime.release_run()

    thread = threading.Thread(target=worker, name="agent-api-run", daemon=True)
    try:
        thread.start()
    except Exception as exc:  # старт не удался — слот освободить, отдать fail
        outcome["error"] = exc
        # BL-072.6: «след на любой границе» — сбой старта тоже операторское событие
        _LOGGER.exception("agent-api: не удалось стартовать прогон (thread_id=%s)", thread_id)
        _record_boundary_fail(runtime, thread_id, exc)
        events.put(_SENTINEL)
        runtime.release_run()
        thread = None
    return _RunHandle(events=events, outcome=outcome, thread=thread)


def _stream_run(handle: _RunHandle, runtime: AppRuntime, *, thread_id: str) -> Iterator[str]:
    """Sync-генератор SSE: разбирает очередь уже стартовавшего прогона.

    Терминальный кадр — `result`/`clarify`; если сам кадр собрать не удалось —
    `error` (контракт: последний шанс, I1 ревью S50).
    """
    heartbeat_s = runtime.settings.api_sse_heartbeat_s
    try:
        while True:
            try:
                item = handle.events.get(timeout=heartbeat_s)
            except queue.Empty:
                yield _HEARTBEAT_FRAME
                continue
            if item is _SENTINEL:
                break
            frame = _status_frame(item)
            if frame is not None:
                yield frame
            step = _step_frame(item)
            if step is not None:
                yield step
        if handle.thread is not None:
            handle.thread.join(timeout=1.0)
        yield _terminal_frame(handle.outcome, thread_id=thread_id)
    except Exception:  # терминальный кадр не собрался — последний шанс контракта
        _LOGGER.exception("agent-api: не удалось собрать терминальный SSE-кадр")
        yield _sse_frame(
            EVENT_ERROR,
            {"code": API_BOUNDARY_ERROR_CODE, "message": API_BOUNDARY_ERROR_MESSAGE},
        )


def _record_boundary_fail(runtime: AppRuntime, thread_id: str, exc: BaseException) -> None:
    try:
        runtime.record_event(
            API_BOUNDARY_FAIL_EVENT,
            {"error_class": type(exc).__name__, "thread_id": thread_id},
        )
    except Exception:  # best-effort: трейс не должен мешать ответу
        return


def _status_frame(trace: Any) -> str | None:
    """`graph.node` → событие `status`; прочие события наружу не идут."""
    if getattr(trace, "event", None) != GRAPH_NODE_EVENT:
        return None
    payload = getattr(trace, "payload", None) or {}
    node = payload.get("node")
    if not isinstance(node, str) or not node:
        return None
    return _sse_frame(EVENT_STATUS, {"node": node})


def _step_frame(trace: Any) -> str | None:
    """Трейс → событие `step` (белый список полей — composition.run_events)."""
    step = build_step_event(trace)
    if step is None:
        return None
    return _sse_frame(EVENT_STEP, step)


def _terminal_frame(outcome: dict[str, Any], *, thread_id: str) -> str:
    """Терминальный кадр: `clarify` (пауза) либо `result` (включая catch-all fail)."""
    error = outcome.get("error")
    if error is not None:
        return _sse_frame(
            EVENT_RESULT,
            build_fail_contract(thread_id=thread_id, error_class=type(error).__name__),
        )
    result = outcome.get("result")
    if result is None:
        return _sse_frame(
            EVENT_RESULT,
            build_fail_contract(thread_id=thread_id, error_class="missing_result"),
        )
    if result.paused:
        return _sse_frame(
            EVENT_CLARIFY,
            {
                "thread_id": result.thread_id,
                "trace_id": result.state.get("trace_id"),
                "question": result.clarify_question or "",
            },
        )
    if result.outcome is None:
        # Защита от будущих типов результата (BL-072.1): сегодня `paused` уже
        # покрывает outcome=None, но `ResultEvent.outcome` контрактно терминален
        # и не-null — ветка страхует инвариант честным fail, а не кадром null.
        return _sse_frame(
            EVENT_RESULT,
            build_fail_contract(thread_id=thread_id, error_class="missing_outcome"),
        )
    return _sse_frame(EVENT_RESULT, build_answer_contract(result))


def _sse_frame(event: str, data: dict[str, Any]) -> str:
    payload = json.dumps({"type": event, **data}, ensure_ascii=False, default=str)
    return f"event: {event}\ndata: {payload}\n\n"


def main() -> int:
    """`python -m apps.agent_api` — production-процесс (один worker, ADR-012)."""
    active = AppRuntime.build()
    app = create_app(runtime=active)
    # R3 S18: логи uvicorn — тот же dictConfig приложения (JSON в stdout);
    # `log_config=None` не даёт uvicorn подменить корневые handlers.
    uvicorn.run(
        app,
        host=active.settings.api_host,
        port=active.settings.api_port,
        log_config=None,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
