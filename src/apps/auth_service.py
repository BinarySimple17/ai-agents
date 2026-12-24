"""HTTP-сервис `auth` (S53/feat-030; BL-047 этап 3, ADR-005).

Только маршруты: `POST /auth/login` (form-encoded → cookie `auth_token`),
`GET /auth/jwks.json` (публичный ключ для agent-api и Envoy), `GET /auth/livez`,
админ-методы пользователей `/auth/admin/users*` (S11026, ADR-015 v1.1).
Логика входа — `composition.auth_runtime.AuthRuntime`; apps не импортирует
infrastructure/config напрямую (import-linter).

Тексты отказов одинаковы для неизвестного логина и неверного пароля (BL-047 п.3);
перебор ограничен двумя бакетами (R4). Наружу сервис не публикуется — только
Envoy (S54), bind 127.0.0.1.

Админ-методы: verified JWT → членство в `agent_admins` (`require_admin` из
`apps.admin_common`), CSRF/Origin-чек на мутациях, аудит в той же транзакции;
хэши/пароли не возвращаются и не логируются.
"""

from typing import Any

import uvicorn
from fastapi import FastAPI, Form, Path, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool

from apps.admin_common import (
    admin_unavailable_response,
    business_error_response,
    csrf_rejection,
    record_admin_mutation,
    require_admin,
)
from text_to_sql_agent.application.ports.admin import (
    ADMIN_PASSWORD_MAX_CHARS,
    ADMIN_USER_ID_MAX_CHARS,
    AdminActionError,
    AdminConflictError,
    AdminLastAdminError,
    AdminNotFoundError,
    AdminUnavailableError,
    AdminValidationError,
)
from text_to_sql_agent.application.ports.auth_provider import AuthenticationError
from text_to_sql_agent.composition.auth_runtime import (
    LOGIN_FAILED_REDIRECT,
    LOGIN_SUCCESS_REDIRECT,
    AuthRuntime,
)

# Пользовательские тексты отказов: фиксированные, без деталей инфраструктуры.
RATE_LIMITED_MESSAGE = "слишком много попыток входа — повторите позже"
# 422 без эха ввода: pydantic по умолчанию кладёт `input` в тело, а для пароля
# это утечка credential в ответ/логи прокси (I-важное re-review S53).
INVALID_REQUEST_MESSAGE = "запрос не соответствует контракту входа"

# Верхние границы полей формы (I-3 ревью): недоверенный логин не должен
# становиться ключом бакета/запросом без ограничения длины. 320 — максимум
# email по RFC 5321; 1024 — запас для парольных фраз (argon2 от длины не зависит
# линейно, но многомегабайтные поля не принимаем).
MAX_USERNAME_CHARS = 320
MAX_PASSWORD_CHARS = 1024

_LOGIN_PATH = "/auth/login"
_JWKS_PATH = "/auth/jwks.json"
_LIVEZ_PATH = "/auth/livez"
_HTTP_SEE_OTHER = 303
_HTTP_TOO_MANY_REQUESTS = 429
_ADMIN_USERS_PATH = "/auth/admin/users"

# Тексты админ-отказов (фиксированные, без деталей инфраструктуры/существования).
ADMIN_USER_NOT_FOUND_MESSAGE = "пользователь не найден"
ADMIN_USER_EXISTS_MESSAGE = "пользователь уже существует"
ADMIN_LAST_ADMIN_MESSAGE = "нельзя деактивировать последнего администратора"


class CreateUserRequest(BaseModel):
    """Тело `POST /auth/admin/users` (без эха пароля в ошибках валидации)."""

    model_config = ConfigDict(extra="forbid")

    user_id: str = Field(min_length=1, max_length=ADMIN_USER_ID_MAX_CHARS)
    password: str = Field(min_length=1, max_length=ADMIN_PASSWORD_MAX_CHARS)


class ResetPasswordRequest(BaseModel):
    """Тело `POST /auth/admin/users/{user_id}/password`."""

    model_config = ConfigDict(extra="forbid")

    password: str = Field(min_length=1, max_length=ADMIN_PASSWORD_MAX_CHARS)


class SetActiveRequest(BaseModel):
    """Тело `POST /auth/admin/users/{user_id}/active`."""

    model_config = ConfigDict(extra="forbid")

    active: bool


def _admin_error(exc: AdminActionError) -> JSONResponse:
    """Безопасный 4xx для бизнес-отказов админ-методов `auth`."""
    if isinstance(exc, AdminLastAdminError):
        return JSONResponse(
            status_code=409,
            content={"code": "last_admin", "message": ADMIN_LAST_ADMIN_MESSAGE},
        )
    if isinstance(exc, AdminNotFoundError):
        return JSONResponse(
            status_code=404,
            content={"code": "not_found", "message": ADMIN_USER_NOT_FOUND_MESSAGE},
        )
    if isinstance(exc, AdminConflictError):
        return JSONResponse(
            status_code=409,
            content={"code": "conflict", "message": ADMIN_USER_EXISTS_MESSAGE},
        )
    if isinstance(exc, AdminValidationError):
        response = business_error_response(exc)
        if response is None:
            raise exc
        return response
    response = business_error_response(exc)
    if response is None:
        raise exc
    return response


def _user_payload(user: Any) -> dict[str, Any]:
    return {"user_id": user.user_id, "is_active": user.is_active}


def create_app(runtime: AuthRuntime) -> FastAPI:
    app = FastAPI(
        title="auth",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )

    @app.exception_handler(RequestValidationError)
    async def _on_validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
        # Без эха присланного ввода: пароль не должен попасть в тело 422.
        return JSONResponse(
            status_code=422,
            content={"code": "validation_error", "message": INVALID_REQUEST_MESSAGE},
        )

    @app.exception_handler(AuthenticationError)
    async def _on_auth_error(request: Request, exc: AuthenticationError) -> JSONResponse:
        return JSONResponse(status_code=401, content={"code": "unauthorized", "message": str(exc)})

    @app.get(_LIVEZ_PATH)
    async def livez() -> dict[str, str]:
        return {"status": "ok"}

    @app.get(_JWKS_PATH)
    async def jwks() -> JSONResponse:
        return JSONResponse(runtime.jwks())

    @app.get(_ADMIN_USERS_PATH)
    async def admin_list_users(request: Request) -> Any:
        actor, denied = await require_admin(request, runtime)
        if denied is not None:
            return denied
        try:
            users = await run_in_threadpool(runtime.admin_list_users)
        except AdminUnavailableError:
            return admin_unavailable_response(runtime, user_id=actor, path=request.url.path)
        return {"users": [_user_payload(user) for user in users]}

    @app.post(_ADMIN_USERS_PATH)
    async def admin_create_user(request: Request, payload: CreateUserRequest) -> Any:
        actor, denied = await require_admin(request, runtime)
        if denied is not None:
            return denied
        rejected = csrf_rejection(request, runtime, user_id=actor)
        if rejected is not None:
            return rejected
        try:
            user = await run_in_threadpool(
                runtime.admin_create_user,
                actor_user_id=actor,
                user_id=payload.user_id,
                password=payload.password,
            )
        except AdminUnavailableError:
            return admin_unavailable_response(runtime, user_id=actor, path=request.url.path)
        except AdminActionError as exc:
            return _admin_error(exc)
        record_admin_mutation(
            runtime,
            actor_user_id=actor,
            action="user.create",
            object_type="user",
            object_id=user.user_id,
        )
        return JSONResponse(status_code=201, content=_user_payload(user))

    @app.post(f"{_ADMIN_USERS_PATH}/{{user_id}}/password")
    async def admin_reset_password(
        request: Request,
        payload: ResetPasswordRequest,
        user_id: str = Path(..., min_length=1, max_length=ADMIN_USER_ID_MAX_CHARS),
    ) -> Any:
        actor, denied = await require_admin(request, runtime)
        if denied is not None:
            return denied
        rejected = csrf_rejection(request, runtime, user_id=actor)
        if rejected is not None:
            return rejected
        try:
            await run_in_threadpool(
                runtime.admin_set_password,
                actor_user_id=actor,
                user_id=user_id,
                password=payload.password,
            )
        except AdminUnavailableError:
            return admin_unavailable_response(runtime, user_id=actor, path=request.url.path)
        except AdminActionError as exc:
            return _admin_error(exc)
        record_admin_mutation(
            runtime,
            actor_user_id=actor,
            action="user.password_reset",
            object_type="user",
            object_id=user_id,
        )
        return {"user_id": user_id, "password_reset": True}

    @app.post(f"{_ADMIN_USERS_PATH}/{{user_id}}/active")
    async def admin_set_active(
        request: Request,
        payload: SetActiveRequest,
        user_id: str = Path(..., min_length=1, max_length=ADMIN_USER_ID_MAX_CHARS),
    ) -> Any:
        actor, denied = await require_admin(request, runtime)
        if denied is not None:
            return denied
        rejected = csrf_rejection(request, runtime, user_id=actor)
        if rejected is not None:
            return rejected
        try:
            user = await run_in_threadpool(
                runtime.admin_set_active,
                actor_user_id=actor,
                user_id=user_id,
                active=payload.active,
            )
        except AdminUnavailableError:
            return admin_unavailable_response(runtime, user_id=actor, path=request.url.path)
        except AdminActionError as exc:
            return _admin_error(exc)
        record_admin_mutation(
            runtime,
            actor_user_id=actor,
            action="user.activate" if payload.active else "user.deactivate",
            object_type="user",
            object_id=user_id,
        )
        return _user_payload(user)

    @app.post(_LOGIN_PATH, response_model=None)
    def login(
        request: Request,
        username: str = Form(..., max_length=MAX_USERNAME_CHARS),
        password: str = Form(..., max_length=MAX_PASSWORD_CHARS),
    ) -> JSONResponse | RedirectResponse:
        # Синхронный handler: Starlette выполняет его в threadpool — argon2 и
        # psycopg не блокируют event loop (livez/jwks остаются живы; I-2 ревью).
        client_ip = request.client.host if request.client is not None else ""
        result = runtime.login(user_id=username, password=password, client_ip=client_ip)
        if result.retry_after_s is not None:
            return JSONResponse(
                status_code=_HTTP_TOO_MANY_REQUESTS,
                content={"code": "too_many_attempts", "message": RATE_LIMITED_MESSAGE},
                headers={"Retry-After": str(result.retry_after_s)},
            )
        if result.token is None:
            # Одинаковый ответ на «нет пользователя» и «неверный пароль».
            return RedirectResponse(LOGIN_FAILED_REDIRECT, status_code=_HTTP_SEE_OTHER)
        response = RedirectResponse(LOGIN_SUCCESS_REDIRECT, status_code=_HTTP_SEE_OTHER)
        response.set_cookie(
            key=runtime.settings.auth_cookie_name,
            value=result.token,
            max_age=runtime.settings.auth_token_ttl_s,
            httponly=True,
            samesite="lax",
            secure=runtime.settings.auth_cookie_secure,
            path="/",
        )
        return response

    return app


def main() -> int:
    """`python -m apps.auth_service` — процесс сервиса auth (один worker)."""
    runtime = AuthRuntime.build()
    app = create_app(runtime=runtime)
    uvicorn.run(
        app,
        host=runtime.settings.auth_host,
        port=runtime.settings.auth_port,
        log_config=None,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
