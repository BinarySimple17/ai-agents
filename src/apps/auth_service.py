"""HTTP-сервис `auth` (S53/feat-030; BL-047 этап 3, ADR-005).

Только маршруты: `POST /auth/login` (form-encoded → cookie `auth_token`),
`GET /auth/jwks.json` (публичный ключ для agent-api и Envoy), `GET /auth/livez`.
Логика входа — `composition.auth_runtime.AuthRuntime`; apps не импортирует
infrastructure/config напрямую (import-linter).

Тексты отказов одинаковы для неизвестного логина и неверного пароля (BL-047 п.3);
перебор ограничен двумя бакетами (R4). Наружу сервис не публикуется — только
Envoy (S54), bind 127.0.0.1.
"""

import uvicorn
from fastapi import FastAPI, Form, Request
from fastapi.responses import JSONResponse, RedirectResponse

from text_to_sql_agent.composition.auth_runtime import (
    LOGIN_FAILED_REDIRECT,
    LOGIN_SUCCESS_REDIRECT,
    AuthRuntime,
)

# Пользовательские тексты отказов: фиксированные, без деталей инфраструктуры.
RATE_LIMITED_MESSAGE = "слишком много попыток входа — повторите позже"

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


def create_app(runtime: AuthRuntime) -> FastAPI:
    app = FastAPI(
        title="auth",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )

    @app.get(_LIVEZ_PATH)
    async def livez() -> dict[str, str]:
        return {"status": "ok"}

    @app.get(_JWKS_PATH)
    async def jwks() -> JSONResponse:
        return JSONResponse(runtime.jwks())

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
