"""Общие помощники админ-контура для HTTP-точек входа (S11026, ADR-015 v1.1).

Содержит:
- точное правило CSRF/Origin для cookie-мутаций: same-origin
  `Origin == {x-forwarded-proto}://{Host}`, `Origin: null` → отказ; при
  отсутствии `Origin` — `Referer`, нормализованный до `scheme://host`;
  обязательный заголовок `X-Admin-CSRF: 1`; GET/HEAD не требуют (D-086);
- общий админ-гард (`require_admin`): verified identity → членство в
  `agent_admins` (fail-closed, 401/403/503 с событиями) — используется и
  `agent-api`, и `auth` (без копирования приватных хелперов);
- маппинг бизнес-ошибок админ-действий в безопасные 4xx и событие
  `admin.mutation`.

Слой: `apps` (HTTP-транспорт). Значения origin/host берутся из заголовков
запроса; `apps` не импортирует config/infrastructure напрямую.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit

from fastapi import Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from text_to_sql_agent.application.ports.admin import (
    AdminConflictError,
    AdminLastAdminError,
    AdminNotFoundError,
    AdminUnavailableError,
    AdminValidationError,
    RefreshActiveError,
)
from text_to_sql_agent.application.ports.auth_provider import AuthenticationError

ADMIN_CSRF_HEADER = "X-Admin-CSRF"
ADMIN_CSRF_VALUE = "1"

ADMIN_FORBIDDEN_CODE = "forbidden"
ADMIN_FORBIDDEN_MESSAGE = "доступ запрещён"
ADMIN_UNAVAILABLE_CODE = "admin_unavailable"
ADMIN_UNAVAILABLE_MESSAGE = "админ-контур временно недоступен"
ADMIN_NOT_FOUND_CODE = "not_found"
ADMIN_CONFLICT_CODE = "conflict"
ADMIN_VALIDATION_CODE = "validation_error"
ADMIN_LAST_ADMIN_CODE = "last_admin"

# События админ-контура (observability.md): 403 не-админу — существующее
# identity_rejected с reason=admin_required; CSRF-отказ — admin.access_denied;
# успешная мутация — admin.mutation; недоступность control-БД — admin.unavailable.
ADMIN_ACCESS_DENIED_EVENT = "identity_rejected"
ADMIN_ACCESS_DENIED_REASON = "admin_required"
ADMIN_CSRF_DENIED_EVENT = "admin.access_denied"
ADMIN_CSRF_DENIED_REASON = "csrf_failed"
ADMIN_MUTATION_EVENT = "admin.mutation"
ADMIN_UNAVAILABLE_EVENT = "admin.unavailable"

_SAFE_METHODS = frozenset({"GET", "HEAD"})
_X_FORWARDED_PROTO = "x-forwarded-proto"
_ALLOWED_SCHEMES = frozenset({"http", "https"})


def error_response(status_code: int, code: str, message: str) -> JSONResponse:
    """Единый безопасный JSON-ответ (без деталей инфраструктуры)."""
    return JSONResponse(status_code=status_code, content={"code": code, "message": message})


def _normalize_origin(value: str | None) -> str | None:
    """`scheme://host[:port]` (lower) из Origin/Referer; `null`/мусор → None."""
    if value is None:
        return None
    raw = value.strip()
    if not raw or raw.lower() == "null":
        return None
    try:
        parts = urlsplit(raw)
    except ValueError:
        return None
    scheme = parts.scheme.lower()
    if scheme not in _ALLOWED_SCHEMES or not parts.netloc:
        return None
    return f"{scheme}://{parts.netloc.lower()}"


def expected_origin(request: Request) -> str | None:
    """Ожидаемый origin запроса: `{x-forwarded-proto}://{Host}`."""
    host = request.headers.get("host")
    if not host:
        return None
    proto_header = request.headers.get(_X_FORWARDED_PROTO, "")
    # Envoy может прислать список через запятую (цепочка прокси) — берём первый.
    proto = proto_header.split(",")[0].strip().lower() or request.url.scheme.lower()
    if proto not in _ALLOWED_SCHEMES:
        return None
    return _normalize_origin(f"{proto}://{host}")


def csrf_allowed(
    *,
    method: str,
    csrf_header: str | None,
    origin: str | None,
    referer: str | None,
    expected_origin_value: str | None,
) -> bool:
    """Чистая проверка CSRF/Origin (GET/HEAD exempt; `Origin: null` → False)."""
    if method.upper() in _SAFE_METHODS:
        return True
    if (csrf_header or "").strip() != ADMIN_CSRF_VALUE:
        return False
    if expected_origin_value is None:
        return False
    if origin is not None:
        return _normalize_origin(origin) == expected_origin_value
    return _normalize_origin(referer) == expected_origin_value


def csrf_ok(request: Request) -> bool:
    """CSRF-чек по HTTP-запросу (заголовки Origin/Referer/Host/X-Forwarded-Proto)."""
    return csrf_allowed(
        method=request.method,
        csrf_header=request.headers.get(ADMIN_CSRF_HEADER),
        origin=request.headers.get("origin"),
        referer=request.headers.get("referer"),
        expected_origin_value=expected_origin(request),
    )


def verified_user_from_request(request: Request, runtime: Any) -> str:
    """Cookie `auth_token` (приоритет двери) → verified user_id; иначе Bearer.

    Повторяет правило agent-api (S53/ADR-012): cookie приоритетнее Bearer,
    отсутствие/подделка → `AuthenticationError` (401 через обработчик приложения).
    """
    cookie_token = request.cookies.get(runtime.settings.auth_cookie_name, "").strip()
    if cookie_token:
        return runtime.verify(cookie_token)
    header = request.headers.get("authorization", "")
    scheme, _, token = header.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise AuthenticationError("требуется токен входа — запрос отклонён (fail-closed)")
    return runtime.verify(token.strip())


def admin_unavailable_response(runtime: Any, *, user_id: str, path: str) -> JSONResponse:
    """503 при недоступности control-БД + событие `admin.unavailable` без деталей."""
    runtime.record_event(
        ADMIN_UNAVAILABLE_EVENT,
        {"user_id": user_id, "path": path, "error_class": AdminUnavailableError.__name__},
    )
    return error_response(503, ADMIN_UNAVAILABLE_CODE, ADMIN_UNAVAILABLE_MESSAGE)


async def require_admin(request: Request, runtime: Any) -> tuple[str, JSONResponse | None]:
    """Админ-гард: verified identity → членство в `agent_admins` (fail-closed)."""
    user_id = verified_user_from_request(request, runtime)
    try:
        is_admin = await run_in_threadpool(runtime.admin_is_admin, user_id)
    except AdminUnavailableError:
        return user_id, admin_unavailable_response(runtime, user_id=user_id, path=request.url.path)
    if not is_admin:
        runtime.record_event(
            ADMIN_ACCESS_DENIED_EVENT,
            {"reason": ADMIN_ACCESS_DENIED_REASON, "user_id": user_id, "path": request.url.path},
        )
        return user_id, error_response(403, ADMIN_FORBIDDEN_CODE, ADMIN_FORBIDDEN_MESSAGE)
    return user_id, None


def csrf_rejection(request: Request, runtime: Any, *, user_id: str) -> JSONResponse | None:
    """403 + событие `admin.access_denied`, если мутация не прошла CSRF-чек."""
    if csrf_ok(request):
        return None
    runtime.record_event(
        ADMIN_CSRF_DENIED_EVENT,
        {"reason": ADMIN_CSRF_DENIED_REASON, "user_id": user_id, "path": request.url.path},
    )
    return error_response(403, ADMIN_FORBIDDEN_CODE, ADMIN_FORBIDDEN_MESSAGE)


def business_error_response(exc: Exception) -> JSONResponse | None:
    """Безопасный 4xx для бизнес-ошибок админ-действий; иначе None."""
    if isinstance(exc, AdminLastAdminError):
        return error_response(409, ADMIN_LAST_ADMIN_CODE, str(exc))
    if isinstance(exc, AdminValidationError):
        return error_response(422, ADMIN_VALIDATION_CODE, str(exc))
    if isinstance(exc, AdminNotFoundError):
        return error_response(404, ADMIN_NOT_FOUND_CODE, str(exc))
    if isinstance(exc, RefreshActiveError):
        return JSONResponse(
            status_code=409,
            content={
                "code": ADMIN_CONFLICT_CODE,
                "message": str(exc),
                "job_id": exc.job_id,
            },
        )
    if isinstance(exc, AdminConflictError):
        return error_response(409, ADMIN_CONFLICT_CODE, str(exc))
    return None


def record_admin_mutation(
    runtime: Any,
    *,
    actor_user_id: str,
    action: str,
    object_type: str,
    object_id: str | None = None,
    role: str | None = None,
    table_name: str | None = None,
    new_edge_id: str | None = None,
) -> None:
    """Событие `admin.mutation` (SoT — append-only аудит; тут только метаданные)."""
    fields = {
        "actor_user_id": actor_user_id,
        "action": action,
        "object_type": object_type,
        "object_id": object_id,
    }
    if role is not None:
        fields["role"] = role
    if table_name is not None:
        fields["table_name"] = table_name
    if new_edge_id is not None:
        fields["new_edge_id"] = new_edge_id
    runtime.record_event(ADMIN_MUTATION_EVENT, fields)
