"""Сборка приложения frontend: FastAPI + NiceGUI, вход (`/auth/*`) и регистрация страниц.

Страницы вынесены по модулям: `frontend_login`, `frontend_agent`, `frontend_admin`
(общие части — `frontend_common`, чистые view-хелперы — `frontend_view`).
Презентационный слой (ADR-012 v1.5): один процесс/один worker; `/api/*` ходит через
Envoy (S54), identity — HttpOnly-cookie. Запуск: `python -m apps.frontend`.

XSS: поля контракта рендерятся только текстовыми свойствами NiceGUI
(`ui.label`, `ui.expansion`); HTML/Markdown для данных не используются (тест
статически запрещает `ui.html`/`ui.markdown`/`innerHTML` для всех `frontend*.py`).
"""

from __future__ import annotations

import logging
from typing import Any

import uvicorn
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, RedirectResponse, Response
from nicegui import app as nicegui_app
from nicegui import ui
from starlette.exceptions import HTTPException as StarletteHTTPException

from apps.frontend_admin import register_admin_page
from apps.frontend_agent import register_agent_page
from apps.frontend_common import (
    COOKIE_PATH,
    COOKIE_SESSION,
    INTERNAL_ERROR_MESSAGE,
    NOT_FOUND_MESSAGE,
    VALIDATION_MESSAGE,
    _auth_cookie,
    _runtime,
)
from apps.frontend_login import register_login_page
from text_to_sql_agent.composition.frontend_runtime import (
    LOGIN_MODE_AUTH,
    LOGIN_MODE_DEV,
    FrontendRuntime,
)

_LOGGER = logging.getLogger(__name__)


def create_app(*, runtime: FrontendRuntime | None = None) -> FastAPI:
    """Собрать приложение; `runtime=None` — production-сборка из Settings.

    Один процесс — одно приложение: NiceGUI монтируется в него глобально
    (`ui.run_with`), страницы регистрируются один раз (R5).
    """
    active = runtime or FrontendRuntime.build()

    app = FastAPI(
        title="Text-to-SQL Agent Frontend",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.runtime = active
    # Страницы NiceGUI читают рантайм из своего app (mount "/" — это core.app).
    nicegui_app.state.runtime = active

    @app.exception_handler(RequestValidationError)
    async def _on_validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
        return JSONResponse(
            status_code=422,
            content={"code": "validation_error", "message": VALIDATION_MESSAGE},
        )

    @app.exception_handler(StarletteHTTPException)
    async def _on_http_error(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        """Тела отказов — фиксированные, без англ. detail FastAPI.

        Битый UTF-8 в теле FastAPI превращает в `HTTPException(400)` с английским
        текстом («There was an error parsing the body») — наружу он не идёт.
        """
        if exc.status_code == 400:
            message, code = VALIDATION_MESSAGE, "validation_error"
        elif exc.status_code in {404, 405}:
            message, code = NOT_FOUND_MESSAGE, "not_found"
        else:
            message, code = INTERNAL_ERROR_MESSAGE, "internal_error"
        return JSONResponse(
            status_code=exc.status_code,
            content={"code": code, "message": message},
            headers=exc.headers,
        )

    @app.exception_handler(Exception)
    async def _on_unhandled(request: Request, exc: Exception) -> JSONResponse:
        _LOGGER.exception("frontend: необработанная ошибка на %s", request.url.path)
        return JSONResponse(
            status_code=500,
            content={"code": "internal_error", "message": INTERNAL_ERROR_MESSAGE},
        )

    @app.middleware("http")
    async def _settings_session(request: Request, call_next: Any) -> Response:
        """auth-режим (S58, ruling Q3): ленивая сессия настроек для `/`.

        Cookie `frontend_session` ставится при наличии identity (`auth_token`):
        в сессии живут только переключатели страницы, токен не сохраняется.
        В dev-режиме сессию создаёт сам вход (`/auth/dev`) — здесь ничего.
        """
        runtime: FrontendRuntime = request.app.state.runtime
        sid: str | None = None
        if (
            runtime.login_mode == LOGIN_MODE_AUTH
            and request.method == "GET"
            and request.url.path == "/"
            and _auth_cookie(request)
            and runtime.sessions.get(request.cookies.get(COOKIE_SESSION)) is None
        ):
            sid = runtime.sessions.create(user_id="", token="")
            # Страница этого запроса читает sid из state: cookie приедет с ответом.
            request.state.frontend_settings_sid = sid
        response = await call_next(request)
        if sid is not None:
            response.set_cookie(
                COOKIE_SESSION,
                sid,
                max_age=runtime.settings.frontend_session_ttl_s,
                path=COOKIE_PATH,
                httponly=True,
                samesite="lax",
                secure=runtime.settings.frontend_cookie_secure,
            )
        return response

    # --- вход (R3) ---

    @app.get("/auth/dev")
    async def dev_login(request: Request, user: str = "") -> Response:
        """Dev-вход: выбранный из списка пользователь → серверная сессия.

        GET осознанно: это dev-режим на loopback (R3); сервис auth (S53) придёт
        POST-формой с паролем. Пользователя по умолчанию нет — без `user` отказ.
        """
        host_runtime = _runtime(request)
        if host_runtime.login_mode != LOGIN_MODE_DEV:
            return RedirectResponse("/login?error=mode", status_code=303)
        sid = host_runtime.create_dev_session(user)
        if sid is None:
            return RedirectResponse("/login?error=user", status_code=303)
        response = RedirectResponse("/", status_code=303)
        response.set_cookie(
            COOKIE_SESSION,
            sid,
            max_age=host_runtime.settings.frontend_session_ttl_s,
            path=COOKIE_PATH,
            httponly=True,
            samesite="lax",
            # Одна cookie — один механизм флага (S58): настройка Settings, а не
            # производная от bind-хоста (иначе dev и auth ставят флаг по-разному).
            secure=host_runtime.settings.frontend_cookie_secure,
        )
        return response

    @app.get("/auth/logout")
    async def logout(request: Request) -> Response:
        runtime = _runtime(request)
        runtime.revoke_session(request.cookies.get(COOKIE_SESSION))
        response = RedirectResponse("/login", status_code=303)
        response.delete_cookie(COOKIE_SESSION, path=COOKIE_PATH)
        # Режим auth (S53): cookie токена тоже снимается — иначе «Выйти» не выходит.
        response.delete_cookie(runtime.settings.auth_cookie_name, path=COOKIE_PATH)
        return response

    # --- страницы NiceGUI (после маршрутов: mount "/" не должен их проглотить) ---

    _register_pages()
    ui.run_with(
        app,
        mount_path="/",
        title="Агент-аналитик",
        show_welcome_message=False,
    )
    return app


def _register_pages() -> None:
    """Страницы регистрируются на глобальном core.app — один раз на процесс (R5)."""
    if getattr(_register_pages, "_done", False):
        return
    _register_pages._done = True  # type: ignore[attr-defined]
    register_login_page()
    register_agent_page()
    register_admin_page()


def main() -> int:
    """`python -m apps.frontend` — один worker (R5): сессии и страницы в памяти."""
    runtime = FrontendRuntime.build()
    app = create_app(runtime=runtime)
    uvicorn.run(
        app,
        host=runtime.settings.frontend_host,
        port=runtime.settings.frontend_port,
        log_config=None,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
