"""Сервис frontend: страница входа и страница агента (S52/feat-029; BL-047 этап 2).

Презентационный слой (ADR-012 v1.2): FastAPI + NiceGUI, один процесс/один worker.
Страницы — NiceGUI (`@ui.page`), API-прокси — обычные маршруты FastAPI того же
приложения. Вся сборка — `composition.frontend_runtime.FrontendRuntime`
(граница apps → composition); `infrastructure` приложение не импортирует.

Почему прокси (`/api/*`) серверный, а не браузерный:
- токен в браузере не хранится: cookie — непрозрачный id серверной сессии (R3);
- `EventSource` не умеет POST, а `/ask` и resume — POST; браузер ходит `fetch` +
  ReadStream через тот же origin, прокси отдаёт поток байт-в-байт (R4).
Прокси — временный шов «до S54» (ADDR-012 v1.2): после Envoy `/api/*`
маршрутизируется гейтвеем, фронтенд-прокси снимается.

XSS: поля контракта рендерятся только текстовыми свойствами NiceGUI
(`ui.label`, `ui.expansion`); HTML/Markdown для данных не используются (тест
статически запрещает `ui.html`/`ui.markdown`/`innerHTML`). JS — только транспорт
SSE (`fetch` + ReadStream): он не строит DOM из данных.

Запуск: `python -m apps.frontend` (bind `FRONTEND_HOST`/`FRONTEND_PORT`,
upstream — `AGENT_API_BASE_URL`).
"""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

import anyio
import uvicorn
from fastapi import FastAPI, Path, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, RedirectResponse, Response, StreamingResponse
from nicegui import app as nicegui_app
from nicegui import ui
from pydantic import BaseModel, ConfigDict, Field
from starlette.exceptions import HTTPException as StarletteHTTPException

from apps.frontend_view import (
    answer_blocks,
    cost_text,
    flags_text,
    outcome_text,
    stage_text,
)
from text_to_sql_agent.composition.frontend_runtime import (
    LOGIN_MODE_AUTH,
    LOGIN_MODE_DEV,
    AgentApiUnavailable,
    FrontendRuntime,
    is_loopback_host,
)

_LOGGER = logging.getLogger(__name__)

# Cookie: id серверной сессии (не токен!); cookie токена сервиса auth — имя из
# Settings (AUTH_COOKIE_NAME), одна настройка для auth и frontend (I-6 ревью S53).
COOKIE_SESSION = "frontend_session"
COOKIE_PATH = "/"

# Фиксированные пользовательские тексты (S9/security §3: без деталей инфраструктуры).
UNAUTHORIZED_MESSAGE = "требуется вход"
VALIDATION_MESSAGE = "тело запроса не соответствует контракту"
UPSTREAM_UNAVAILABLE_MESSAGE = "сервис агента недоступен — повторите запрос позже"
INTERNAL_ERROR_MESSAGE = "внутренняя ошибка сервиса"
NOT_FOUND_MESSAGE = "запрошенный ресурс не найден"

# Имена событий/пути — одни и те же в Python и в JS-транспорте (шаблон ниже).
EVENT_AGENT = "agent_event"
API_ASK_PATH = "/api/ask"
API_RESUME_PREFIX = "/api/ask/"

# Сквозные заголовки upstream (R4): SSE-заголовки + Retry-After отказа;
# hop-by-hop и content-length не пробрасываются (их ставит сервер фронтенда).
_PASS_THROUGH_HEADERS = frozenset(
    {"content-type", "cache-control", "x-accel-buffering", "retry-after"}
)

# JS — транспорт SSE (R4). Рендера данных здесь нет: события уходят в Python
# (`emitEvent` → `ui.on`), элементы строит NiceGUI текстом (XSS-граница).
# Подставляются только доверенные константы (имя события, фиксированный текст,
# пути) — данные контракта в шаблон не попадают (json-экранирование значений).
_STREAM_SCRIPT_TEMPLATE = """
async function agentStream(url, body) {
  let response;
  try {
    response = await fetch(url, {
      method: 'POST',
      credentials: 'same-origin',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify(body),
    });
  } catch (error) {
    emitEvent(__EVENT__, {type: 'error', payload: {message: __UNAVAILABLE__}});
    return;
  }
  const contentType = response.headers.get('content-type') || '';
  if (!response.ok || !contentType.includes('text/event-stream')) {
    let data = {};
    try { data = await response.json(); } catch (error) { data = {}; }
    emitEvent(__EVENT__, {type: 'error', payload: data});
    return;
  }
  // Флаг терминального кадра: обрыв потока без result/clarify/error — это сбой,
  // а не «конец ответа»; иначе UI навсегда остался бы в «ждём этапы» (I2 ревью).
  let terminal = false;
  const emit = (event, data) => {
    if (event === 'result' || event === 'clarify' || event === 'error') { terminal = true; }
    emitEvent(__EVENT__, {type: event, payload: data});
  };
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = '';
  try {
    for (;;) {
      const {done, value} = await reader.read();
      if (done) { break; }
      buffer += decoder.decode(value, {stream: true});
      // Кадры SSE разделены пустой строкой; parser tolerates CRLF (M8 ревью).
      let match;
      const boundary = /\\r?\\n\\r?\\n/;
      while ((match = buffer.match(boundary)) !== null) {
        const frame = buffer.slice(0, match.index);
        buffer = buffer.slice(match.index + match[0].length);
        let event = 'message';
        let data = null;
        for (const line of frame.split(/\\r?\\n/)) {
          if (line.startsWith('event: ')) { event = line.slice(7); }
          else if (line.startsWith('data: ')) {
            try { data = JSON.parse(line.slice(6)); } catch (error) { data = null; }
          }
        }
        if (data) { emit(event, data); }
      }
    }
  } catch (error) {
    // Обрыв чтения: terminal сохраняет факт уже показанного терминального кадра —
    // иначе error затрёт полученный результат (finally ниже).
  } finally {
    if (!terminal) {
      emitEvent(__EVENT__, {type: 'error', payload: {message: __UNAVAILABLE__}});
    }
  }
}
function askAgent(question) { agentStream(__ASK_PATH__, {question: question}); }
function resumeAgent(threadId, answer) {
  agentStream(__RESUME_PREFIX__ + encodeURIComponent(threadId) + '/resume', {answer: answer});
}
"""


def _stream_script() -> str:
    """Собрать JS-транспорт: доверенные константы, подставляемые как JS-литералы.

    json.dumps для КАЖДОГО значения (C-new ревью): имя события без кавычек —
    ReferenceError в момент первого события; путь без кавычек (`agentStream(/api/ask)`)
    — SyntaxError, скрипт не парсится вовсе.
    """
    substitutions = {
        "__EVENT__": json.dumps(EVENT_AGENT),
        "__UNAVAILABLE__": json.dumps(UPSTREAM_UNAVAILABLE_MESSAGE, ensure_ascii=False),
        "__ASK_PATH__": json.dumps(API_ASK_PATH),
        "__RESUME_PREFIX__": json.dumps(API_RESUME_PREFIX),
    }
    script = _STREAM_SCRIPT_TEMPLATE
    for placeholder, value in substitutions.items():
        script = script.replace(placeholder, value)
    return script


class AskBody(BaseModel):
    """Тело `/api/ask`: форма контракта `agent-api` (длину решает его guardrail)."""

    model_config = ConfigDict(extra="forbid")

    question: str = Field(min_length=1)


class ResumeBody(BaseModel):
    """Тело `/api/ask/{thread_id}/resume`."""

    model_config = ConfigDict(extra="forbid")

    answer: str = Field(min_length=1)


def create_app(*, runtime: FrontendRuntime | None = None) -> FastAPI:
    """Собрать приложение; `runtime=None` — production-сборка из Settings.

    Один процесс — одно приложение: NiceGUI монтируется в него глобально
    (`ui.run_with`), страницы регистрируются один раз (R5).
    """
    active = runtime or FrontendRuntime.build()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        try:
            yield
        finally:
            await app.state.runtime.aclose()

    app = FastAPI(
        title="Text-to-SQL Agent Frontend",
        lifespan=lifespan,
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
        """Граница прокси: тела отказов — фиксированные, без англ. detail FastAPI.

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

    @app.exception_handler(AgentApiUnavailable)
    async def _on_upstream_unavailable(request: Request, exc: AgentApiUnavailable) -> JSONResponse:
        _LOGGER.warning("frontend: agent-api недоступен на %s", request.url.path)
        return JSONResponse(
            status_code=502,
            content={"code": "upstream_unavailable", "message": UPSTREAM_UNAVAILABLE_MESSAGE},
        )

    @app.exception_handler(Exception)
    async def _on_unhandled(request: Request, exc: Exception) -> JSONResponse:
        _LOGGER.exception("frontend: необработанная ошибка на %s", request.url.path)
        return JSONResponse(
            status_code=500,
            content={"code": "internal_error", "message": INTERNAL_ERROR_MESSAGE},
        )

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
            secure=not is_loopback_host(host_runtime.settings.frontend_host),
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

    # --- серверный прокси `/api/*` → `agent-api` (R4) ---

    @app.post(API_ASK_PATH)
    async def api_ask(payload: AskBody, request: Request) -> Response:
        token = _identity_token(request)
        if token is None:
            return _unauthorized()
        upstream = await _runtime(request).open_ask(payload.question, token=token)
        return _proxy_response(upstream)

    @app.post(API_RESUME_PREFIX + "{thread_id}/resume")
    async def api_resume(
        payload: ResumeBody,
        request: Request,
        thread_id: str = Path(..., pattern=r"^[A-Za-z0-9_-]{1,128}$"),
    ) -> Response:
        token = _identity_token(request)
        if token is None:
            return _unauthorized()
        upstream = await _runtime(request).open_resume(thread_id, payload.answer, token=token)
        return _proxy_response(upstream)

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

    @ui.page("/login")
    def login_page(request: Request) -> Any:
        ui.add_head_html(f"<script>{_stream_script()}</script>")
        host_runtime = _runtime(request)
        if host_runtime.login_mode == LOGIN_MODE_AUTH:
            ui.label("Вход через сервис аутентификации ещё не подключён (S53).")
            return None
        if host_runtime.session_user(_session_id(request)) is not None:
            return RedirectResponse("/", status_code=303)
        with ui.card().classes("mx-auto mt-24"):
            ui.label("Вход").classes("text-2xl")
            if request.query_params.get("error") in {"user", "mode"}:
                ui.label("Пользователь не найден или режим входа недоступен").classes(
                    "text-negative"
                )
            users = host_runtime.dev_users
            if not users:
                ui.label("Вход недоступен: dev-токены не настроены (AGENT_DEV_TOKENS пуст).")
                return None
            ui.label("Выберите пользователя (режим dev):")
            for user in users:
                ui.link(user, f"/auth/dev?user={quote(user)}")
        return None

    @ui.page("/")
    def agent_page(request: Request) -> Any:
        ui.add_head_html(f"<script>{_stream_script()}</script>")
        host_runtime = _runtime(request)
        sid = _session_id(request)
        if host_runtime.identity_token(session_id=sid, auth_cookie=_auth_cookie(request)) is None:
            return RedirectResponse("/login", status_code=303)
        _build_agent_ui(host_runtime, user=host_runtime.session_user(sid) or "пользователь")
        return None


def _build_agent_ui(runtime: FrontendRuntime, *, user: str) -> None:
    """Страница агента: вопрос → события прогона; рендер — текстом (XSS-граница)."""
    with ui.column().classes("w-full max-w-4xl mx-auto p-4 gap-4"):
        with ui.row().classes("w-full items-center justify-between"):
            ui.label("Агент-аналитик данных").classes("text-2xl")
            ui.link(f"Выйти ({user})", "/auth/logout")
        question = ui.input("Вопрос").props("outlined").classes("w-full")
        send = ui.button("Спросить")
        status = ui.label("")
        result = ui.column().classes("w-full gap-2")
        clarify = ui.column().classes("w-full gap-2")

    page = _PageUi(status=status, result=result, clarify=clarify, send=send)
    client = ui.context.client
    # Слушатель — на layout ЭТОГО клиента (C1 ревью): `ui.on` вне клиентского
    # контекста (startup/import) цепляется к фантомному script-клиенту, и события
    # браузера до Python не доходят. Регистрация в контексте страницы — одна на
    # клиента; реконнект тот же клиент — слушатель переживает обрыв.
    ui.on(EVENT_AGENT, _on_agent_event)
    _PAGE_UI[client.id] = page
    # on_delete (финальный teardown), не on_disconnect: disconnect срабатывает и
    # при кратком обрыве с реконнектом — запись исчезла бы, а билдер не повторится.
    client.on_delete(lambda: _PAGE_UI.pop(client.id, None))

    def submit() -> None:
        text = (question.value or "").strip()
        if not text:
            status.set_text("Введите вопрос")
            return
        page.start_run()
        ui.run_javascript(f"askAgent({json.dumps(text, ensure_ascii=True)})")

    send.on_click(submit)


@dataclass(slots=True)
class _PageUi:
    """Элементы страницы одного клиента: события приходят с его client id."""

    status: Any
    result: Any
    clarify: Any
    send: Any

    def start_run(self) -> None:
        self.result.clear()
        self.clarify.clear()
        self.send.set_enabled(False)
        self.status.set_text("Запрос отправлен — ждём этапы прогона…")

    def handle(self, event: dict[str, Any]) -> None:
        event_type = str(event.get("type") or "")
        payload = event.get("payload")
        payload = payload if isinstance(payload, dict) else {}
        if event_type == "status":
            node = str(payload.get("node") or "")
            if node:
                self.status.set_text(stage_text(node))
        elif event_type == "clarify":
            self.show_clarify(payload)
        elif event_type == "result":
            self.show_result(payload)
        elif event_type == "error":
            self.show_error(payload)
        else:
            self.status.set_text("Неизвестное событие прогона")

    def show_clarify(self, payload: dict[str, Any]) -> None:
        """Форма уточнения → resume ТОГО ЖЕ прогона (thread_id из события)."""
        thread_id = str(payload.get("thread_id") or "")
        self.send.set_enabled(True)
        self.status.set_text("Нужно уточнение")
        self.clarify.clear()
        with self.clarify:
            ui.label(str(payload.get("question") or "")).classes("text-lg whitespace-pre-wrap")
            answer = ui.input("Ответ").props("outlined").classes("w-full")
            submit = ui.button("Ответить")

            def resume() -> None:
                text = (answer.value or "").strip()
                if not text or not thread_id:
                    return
                submit.set_enabled(False)
                self.status.set_text("Ответ отправлен — ждём продолжение прогона…")
                ui.run_javascript(
                    f"resumeAgent({json.dumps(thread_id, ensure_ascii=True)}, "
                    f"{json.dumps(text, ensure_ascii=True)})"
                )

            submit.on_click(resume)

    def show_result(self, payload: dict[str, Any]) -> None:
        """Терминальный контракт: ответ, SQL, допущения, флаги, стоимость."""
        self.send.set_enabled(True)
        self.status.set_text("Готово")
        self.clarify.clear()
        self.result.clear()
        answer = payload.get("answer")
        answer = answer if isinstance(answer, dict) else None
        error = payload.get("error")
        error = error if isinstance(error, dict) else None
        with self.result:
            text = outcome_text(payload.get("outcome"), answer, error)
            if text:
                ui.label(text).classes("text-lg whitespace-pre-wrap")
            for block in answer_blocks(answer):
                with ui.expansion(block.title).classes("w-full"):
                    ui.label(block.text).classes("whitespace-pre-wrap font-mono")
            flags = flags_text(answer)
            if flags:
                ui.label(f"Флаги: {flags}").classes("text-orange-700")
            cost = cost_text(answer)
            if cost:
                ui.label(cost).classes("text-gray-600")

    def show_error(self, payload: dict[str, Any]) -> None:
        """Отказ границы (401/422/429/503/502): текст API — уже бизнес-формулировка."""
        self.send.set_enabled(True)
        self.status.set_text("Запрос не выполнен")
        self.clarify.clear()
        self.result.clear()
        message = payload.get("message")
        with self.result:
            ui.label(str(message) if message else UPSTREAM_UNAVAILABLE_MESSAGE).classes(
                "text-negative"
            )


def _on_agent_event(event: Any) -> None:
    """Единый обработчик событий браузера: диспетчеризация по client id."""
    client = ui.context.client
    page = _PAGE_UI.get(client.id)
    if page is None:
        return
    args = getattr(event, "args", None)
    if isinstance(args, list) and args:
        args = args[0]
    if isinstance(args, dict):
        page.handle(args)


_PAGE_UI: dict[str, _PageUi] = {}


def _runtime(request: Request) -> FrontendRuntime:
    return request.app.state.runtime


def _session_id(request: Request) -> str | None:
    return request.cookies.get(COOKIE_SESSION)


def _auth_cookie(request: Request) -> str | None:
    # Имя — из Settings (AUTH_COOKIE_NAME): та же настройка, что у сервиса auth.
    return request.cookies.get(_runtime(request).settings.auth_cookie_name)


def _identity_token(request: Request) -> str | None:
    runtime = _runtime(request)
    return runtime.identity_token(
        session_id=_session_id(request),
        auth_cookie=_auth_cookie(request),
    )


def _unauthorized() -> JSONResponse:
    return JSONResponse(
        status_code=401,
        content={"code": "unauthorized", "message": UNAUTHORIZED_MESSAGE},
    )


def _proxy_response(upstream: Any) -> StreamingResponse:
    """Проброс upstream байт-в-байт: код, тело и заголовки не пересобираются (R4)."""
    headers = {
        name: value
        for name, value in upstream.headers.items()
        if name.lower() in _PASS_THROUGH_HEADERS
    }
    return StreamingResponse(
        _relay(upstream),
        status_code=upstream.status_code,
        headers=headers,
    )


async def _relay(upstream: Any) -> AsyncIterator[bytes]:
    """Тело upstream как есть; disconnect клиента закрывает upstream (R4)."""
    try:
        async for chunk in upstream.aiter_raw():
            yield chunk
    except Exception:  # upstream оборвался — поток закрывается, прогон не отменяем
        _LOGGER.warning("frontend: поток agent-api прерван")
    finally:
        # Отмена streaming-задачи anyio (disconnect) иначе прервёт close на входе
        # в await: shield доводит закрытие upstream до конца (I3 ревью).
        with anyio.CancelScope(shield=True):
            await upstream.aclose()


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
