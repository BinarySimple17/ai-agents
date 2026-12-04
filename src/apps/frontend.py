"""Сервис frontend: страница входа и страница агента (S52/feat-029; BL-047 этап 2).

Презентационный слой (ADR-012 v1.4): FastAPI + NiceGUI, один процесс/один worker.
Страницы — NiceGUI (`@ui.page`), сборка — `composition.frontend_runtime.FrontendRuntime`
(граница apps → composition); `infrastructure` приложение не импортирует.

С S58 (feat-033) `/` — живая консоль прогона: слева дерево этапов FSM (состояния,
тайминги, дуга ретрая), в центре вопрос/уточнение/ответ, справа инспектор с
переключателями и панелями. Данные процесса приходят кадром `step` по белому
списку (composition.run_events); переключатели живут в серверной сессии.

С S54 (feat-031) серверный прокси `/api/*` снят (ADR-012 §3.6): браузер ходит
`fetch` + ReadStream по тому же origin, `/api/*` маршрутизирует Envoy на agent-api;
identity — cookie `auth_token`, которую выставляет сервис auth и проверяют Envoy
и agent-api. Токен в браузер не попадает как data-поле: это HttpOnly-cookie.

XSS: поля контракта рендерятся только текстовыми свойствами NiceGUI
(`ui.label`, `ui.expansion`); HTML/Markdown для данных не используются (тест
статически запрещает `ui.html`/`ui.markdown`/`innerHTML` для полей контракта).
JS — только транспорт SSE (`fetch` + ReadStream) и статическая дуга ретрая:
ни один скрипт не строит DOM из данных.

Запуск: `python -m apps.frontend` (bind `FRONTEND_HOST`/`FRONTEND_PORT`).
"""

from __future__ import annotations

import json
import logging
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote

import uvicorn
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, RedirectResponse, Response
from nicegui import app as nicegui_app
from nicegui import ui
from starlette.exceptions import HTTPException as StarletteHTTPException

from apps.frontend_view import (
    ESCALATION_NODE,
    FAILED_OUTCOMES,
    STAGE_DONE,
    STAGE_ORDER,
    answer_blocks,
    cost_text,
    duration_text,
    flags_text,
    outcome_text,
    stage_rows,
    stage_text,
)
from text_to_sql_agent.composition.frontend_runtime import (
    LOGIN_MODE_AUTH,
    LOGIN_MODE_DEV,
    FrontendRuntime,
)

_LOGGER = logging.getLogger(__name__)

# Cookie: id серверной сессии (не токен!); cookie токена сервиса auth — имя из
# Settings (AUTH_COOKIE_NAME), одна настройка для auth и frontend (I-6 ревью S53).
COOKIE_SESSION = "frontend_session"
COOKIE_PATH = "/"

# Фиксированные пользовательские тексты (S9/security §3: без деталей инфраструктуры).
VALIDATION_MESSAGE = "тело запроса не соответствует контракту"
UPSTREAM_UNAVAILABLE_MESSAGE = "сервис агента недоступен — повторите запрос позже"
INTERNAL_ERROR_MESSAGE = "внутренняя ошибка сервиса"
NOT_FOUND_MESSAGE = "запрошенный ресурс не найден"

# Имена событий/пути — одни и те же в Python и в JS-транспорте (шаблон ниже).
# Пути same-origin: за дверью их маршрутизирует Envoy на agent-api (S54).
EVENT_AGENT = "agent_event"
API_ASK_PATH = "/api/ask"
API_RESUME_PREFIX = "/api/ask/"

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
  // 401 двери (jwt_authn) приходит plain-text без {code,message} — сессия
  // истекла; показывать «недоступно» неверно, нужен повторный вход (BL-077 п.4).
  if (response.status === 401) {
    window.location.assign('/login');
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


# Разделы правого инспектора (S58/feat-033): ключ → подпись. Значения — статическая
# конфигурация страницы, не данные контракта; «дерево» скрывает левую колонку,
# остальные — свои панели. Выключенный раздел убирается из раскладки
# (`set_visibility`), а не оставляет пустое место.
INSPECTOR_SECTIONS: tuple[tuple[str, str], ...] = (
    ("tree", "Дерево этапов"),
    ("log", "Лог"),
    ("tables", "Таблицы"),
    ("joins", "Связи"),
    ("fields", "Поля"),
    ("decisions", "Решения"),
    ("cost", "Стоимость"),
)

# Статические стили страницы агента (без подстановки данных). Палитра и каркас —
# по прототипу владельца `.reference/REF-agent-runtime-console.html`: рейлы с фоном,
# дерево на вертикальном спайне с точками состояний, компактные переключатели,
# ответ-карточка, моно-лог. Классы `run-tree`/`run-main`/`run-inspector` — якоря
# раскладки для тестов и `set_visibility` (S58), переименовывать нельзя.
_PAGE_STYLE = """
.console-page {
  --bg: #f2f0eb; --panel: #fbfaf7; --panel2: #f0eee8;
  --ink: #1c1e21; --ink2: #5c6066; --line: #dedad1; --line2: #c9c4b8;
  --accent: #b45309; --accent-ink: #fff7ed; --ok: #15803d; --bad: #b91c1c;
  --warn: #b45309; --soft: rgba(180, 83, 9, 0.09);
  --mono: ui-monospace, SFMono-Regular, Menlo, Consolas, "Liberation Mono", monospace;
  background: var(--bg); color: var(--ink); font-size: 14px; line-height: 1.45;
  font-family: -apple-system, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif;
}
/* ---------- top bar ---------- */
.console-page .topbar { display: flex; align-items: center; justify-content: space-between;
  gap: 14px; flex-wrap: wrap; padding: 10px 16px; background: var(--panel);
  border-bottom: 1px solid var(--line); }
.brand { min-width: 0; }
.brand-title { font-size: 15px; font-weight: 500; letter-spacing: -0.01em; }
.brand-sub { font-size: 11px; color: var(--ink2); }
.topbar-meta { display: flex; align-items: center; gap: 14px; flex-wrap: wrap; }
.cost-value { font-family: var(--mono); font-size: 11.5px; color: var(--ink2); }
.chip-status { display: inline-flex; align-items: center; gap: 6px; padding: 3px 9px;
  border-radius: 99px; border: 1px solid var(--line2); background: var(--panel2);
  font-size: 11px; color: var(--ink2); white-space: nowrap; }
.chip-status .dot { width: 6px; height: 6px; border-radius: 50%; background: var(--ink2); }
.logout { font-size: 12px; color: var(--ink2); text-decoration: underline dotted;
  white-space: nowrap; }
/* ---------- workspace ---------- */
.workspace { display: grid; grid-template-columns: 300px minmax(0, 1fr) 322px;
  align-items: stretch; min-height: calc(100vh - 56px); }
.rail-left { padding: 14px 13px 14px 10px; background: var(--panel);
  border-right: 1px solid var(--line); min-width: 0; }
.rail-right { padding: 14px; background: var(--panel); border-left: 1px solid var(--line);
  min-width: 0; }
.conversation { padding: 18px 20px 20px; min-width: 0; display: flex;
  flex-direction: column; gap: 12px; }
.panel-head { display: flex; align-items: baseline; justify-content: space-between;
  gap: 8px; font-size: 11px; letter-spacing: 0.08em; text-transform: uppercase;
  color: var(--ink2); padding: 0 4px; }
.panel-sub { font-family: var(--mono); font-size: 11px; letter-spacing: 0;
  text-transform: none; }
/* ---------- tree ---------- */
.stages { position: relative; margin-top: 12px; }
.stages::before { content: ""; position: absolute; left: 27px; top: 16px; bottom: 18px;
  width: 1px; background: var(--line); }
.run-tree-rows { gap: 0; }
.stage-row { position: relative; z-index: 1; display: grid;
  grid-template-columns: minmax(0, 1fr) auto; column-gap: 8px;
  padding: 7px 18px 7px 44px; border-left: 0; border-radius: 9px; min-height: 44px;
  font-size: 13px; transition: background 0.2s ease; }
.stage-dot { position: absolute; left: 15px; top: 8px; display: grid; place-items: center;
  width: 25px; height: 25px; border-radius: 50%; border: 1px solid var(--line2);
  background: var(--panel); color: var(--ink2);
  transition: color 0.2s ease, border-color 0.2s ease, background 0.2s ease; }
.stage-dot::after { content: ""; width: 7px; height: 7px; border-radius: 50%;
  background: currentColor; }
.stage-row.state-idle { opacity: 0.52; }
.stage-row.state-active { background: linear-gradient(90deg, var(--soft), transparent 78%); }
.stage-row.state-active .stage-dot { color: var(--accent); border-color: var(--accent);
  background: var(--soft); }
.stage-row.state-active .stage-dot::before { content: ""; position: absolute; inset: -4px;
  border-radius: 50%; border: 1px solid var(--accent);
  animation: stage-ring 1.4s ease-out infinite; }
@keyframes stage-ring { 0% { transform: scale(0.72); opacity: 0.75; }
  100% { transform: scale(1.55); opacity: 0; } }
.stage-row.state-active .stage-name { font-weight: 600; }
.stage-row.state-done .stage-dot { color: var(--ok); border-color: var(--ok); }
.stage-row.state-fail .stage-dot { color: var(--bad); border-color: var(--bad); }
.stage-row.state-fail .stage-name { color: var(--bad); }
.stage-row.state-escalated { background: var(--soft);
  box-shadow: inset 2px 0 0 var(--accent); }
.stage-row.state-escalated .stage-dot { color: var(--accent); border-color: var(--accent); }
.stage-row.state-retry .stage-dot { color: var(--accent); border-color: var(--accent);
  border-style: dashed; }
.stage-name-row { display: flex; align-items: center; gap: 6px; min-width: 0; }
.stage-name { font-size: 13px; font-weight: 500; color: var(--ink); min-width: 0;
  overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.stage-badge { flex: none; font-family: var(--mono); font-size: 11px; padding: 1px 5px;
  border-radius: 4px; background: var(--soft); color: var(--accent);
  border: 1px solid var(--accent); }
.stage-meta { font-family: var(--mono); font-size: 11px; color: var(--ink2);
  white-space: nowrap; }
.stage-detail { grid-column: 1 / -1; font-size: 11.5px; color: var(--ink2);
  min-height: 14px; overflow-wrap: anywhere; }
.stage-row.state-active .stage-detail { color: var(--accent); }
.stage-row.state-fail .stage-detail { color: var(--bad); }
.retry-arc { position: absolute; inset: 0; width: 100%; height: 100%;
  overflow: visible; pointer-events: none; }
.retry-arc path { fill: none; stroke: var(--accent); stroke-width: 1.4;
  stroke-dasharray: 3 3; animation: arc-dash 1.2s linear infinite; }
@keyframes arc-dash { to { stroke-dashoffset: -12; } }
/* ---------- routes ---------- */
.routes { margin-top: 12px; padding: 10px 4px 0; border-top: 1px solid var(--line); }
.routes-head { font-size: 11px; letter-spacing: 0.08em; text-transform: uppercase;
  color: var(--ink2); margin-bottom: 4px; }
.route { display: flex; align-items: center; gap: 7px; padding: 4px 0;
  font-size: 11.5px; color: var(--ink2); }
.route-label { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis;
  white-space: nowrap; }
.route-count { font-family: var(--mono); font-size: 11px; min-width: 16px;
  text-align: right; }
/* ---------- conversation ---------- */
.msg-user { align-self: flex-end; max-width: 92%; padding: 10px 14px;
  border-radius: 14px 14px 4px 14px; background: var(--panel2);
  border: 1px solid var(--line); font-size: 13.5px; white-space: pre-wrap; }
.composer { display: flex; gap: 8px; align-items: center; width: 100%; }
.composer .q-field { flex: 1; min-width: 0; }
.composer .q-field__control { height: 38px; border-radius: 10px; }
.btn-ask { height: 38px; border-radius: 10px !important; background: var(--accent) !important;
  color: var(--accent-ink) !important; white-space: nowrap; }
.answer-card { border: 1px solid var(--line); background: var(--panel);
  border-radius: 14px; padding: 15px 17px 13px; }
.clarify-card { border: 1px solid var(--line2); border-left: 3px solid var(--accent);
  background: var(--soft); border-radius: 12px; padding: 12px 14px; }
/* ---------- inspector ---------- */
.console-page .q-toggle { font-size: 24px; }
.console-page .q-toggle__label { font-size: 12.5px; }
.switch-master .q-toggle__label { font-weight: 500; }
.switch-sep { border: 0; border-top: 1px solid var(--line); margin: 8px 0; width: 100%; }
.inspector-panel { margin-top: 12px; padding-top: 11px; border: 0;
  border-top: 1px solid var(--line); border-radius: 0; width: 100%; }
.inspector-title { font-size: 11px; letter-spacing: 0.07em; text-transform: uppercase;
  color: var(--ink2); font-weight: 600; }
.inspector-body { gap: 3px; }
.inspector-line { font-size: 11.5px; line-height: 1.4; }
.inspector-line.font-mono { font-family: var(--mono); white-space: nowrap;
  overflow: hidden; text-overflow: ellipsis; }
.inspector-empty { color: #9ca3af; font-size: 11.5px; }
/* ---------- narrow screens ---------- */
@media (max-width: 1120px) {
  .workspace { grid-template-columns: minmax(0, 1fr); }
  .rail-left { order: 2; border-right: 0; border-top: 1px solid var(--line); }
  .conversation { order: 1; }
  .rail-right { order: 3; border-left: 0; border-top: 1px solid var(--line); }
  .stages { max-width: 420px; }
}
@media (prefers-reduced-motion: reduce) {
  .stage-row, .stage-dot, .retry-arc path,
  .stage-row.state-active .stage-dot::before { animation: none !important;
    transition: none !important; }
}
"""

# Дуга ретрая `diagnose_error → generate_sql`: статический скрипт (без данных)
# считает координаты строк и рисует SVG-путь справа от дерева. Перерисовка — на
# resize и по вызову из Python после каждого обновления дерева; DOM-данные
# контракта здесь не участвуют (только id строк-констант).
_RETRY_ARC_SCRIPT = """
(function () {
  var SVG_NS = 'http://www.w3.org/2000/svg';
  var HOST_ID = 'run-tree';
  var FROM_ID = 'stage-diagnose_error';
  var TO_ID = 'stage-generate_sql';
  var INITIAL_DELAYS_MS = [50, 300, 900, 1800];
  function drawRetryArc() {
    var host = document.getElementById(HOST_ID);
    var from = document.getElementById(FROM_ID);
    var to = document.getElementById(TO_ID);
    if (!host || !from || !to) { return; }
    var box = host.getBoundingClientRect();
    if (!box.height) { return; }
    var svg = document.getElementById('retry-arc');
    if (!svg) {
      svg = document.createElementNS(SVG_NS, 'svg');
      svg.setAttribute('id', 'retry-arc');
      svg.setAttribute('class', 'retry-arc');
      host.appendChild(svg);
    }
    var path = svg.firstChild;
    if (!path) {
      path = document.createElementNS(SVG_NS, 'path');
      svg.appendChild(path);
    }
    var a = from.getBoundingClientRect();
    var b = to.getBoundingClientRect();
    var x = box.width - 6;
    var y1 = a.top - box.top + a.height / 2;
    var y2 = b.top - box.top + b.height / 2;
    var bulge = Math.min(24, Math.abs(y1 - y2) / 2);
    path.setAttribute(
      'd',
      'M ' + x + ' ' + y1 +
      ' C ' + (x + bulge) + ' ' + (y1 - bulge) + ', ' +
      (x + bulge) + ' ' + (y2 + bulge) + ', ' + x + ' ' + y2
    );
  }
  window.__drawRetryArc = drawRetryArc;
  INITIAL_DELAYS_MS.forEach(function (delay) { setTimeout(drawRetryArc, delay); });
  window.addEventListener('resize', drawRetryArc);
})();
"""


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

    @ui.page("/login")
    def login_page(request: Request) -> Any:
        ui.add_head_html(f"<script>{_stream_script()}</script>")
        host_runtime = _runtime(request)
        if host_runtime.login_mode == LOGIN_MODE_AUTH:
            # Форма входа сервиса auth (S54): нативный POST form-encoded через
            # дверь (Envoy → /auth/login); auth ставит cookie auth_token и
            # редиректит на `/`. Разметка — элементами NiceGUI (XSS-граница:
            # никаких ui.html/динамической разметки для данных контракта).
            with ui.card().classes("mx-auto mt-24"):
                ui.label("Вход").classes("text-2xl")
                if request.query_params.get("error") == "invalid":
                    ui.label("Неверный логин или пароль").classes("text-negative")
                with ui.element("form").props("method=post action=/auth/login"):
                    ui.element("input").props(
                        "name=username type=text placeholder=Логин autocomplete=username required"
                    ).classes("w-full p-2 border rounded")
                    ui.element("input").props(
                        "name=password type=password placeholder=Пароль "
                        "autocomplete=current-password required"
                    ).classes("w-full p-2 border rounded mt-2")
                    ui.button("Войти").props("type=submit").classes("mt-4")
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
        ui.add_head_html(f"<style>{_PAGE_STYLE}</style>")
        ui.add_head_html(f"<script>{_RETRY_ARC_SCRIPT}</script>")
        host_runtime = _runtime(request)
        sid = _session_id(request) or getattr(request.state, "frontend_settings_sid", None)
        if host_runtime.identity_token(session_id=sid, auth_cookie=_auth_cookie(request)) is None:
            return RedirectResponse("/login", status_code=303)
        _build_agent_ui(
            host_runtime,
            user=host_runtime.session_user(sid) or "пользователь",
            session_id=sid,
            settings=host_runtime.sessions.settings_for(sid),
        )
        return None


def _build_agent_ui(
    runtime: FrontendRuntime,
    *,
    user: str,
    session_id: str | None = None,
    settings: dict[str, bool] | None = None,
) -> None:
    """Страница агента: дерево этапов слева, ответ в центре, инспектор справа.

    Рендер — текстом (XSS-граница): метки, состояния и тайминги идут текстовыми
    свойствами NiceGUI; HTML — только статические стили и скрипт дуги.
    Переключатели читаются из серверной сессии и пишутся в неё по изменению
    (S58): настройки переживают перезагрузку в пределах TTL сессии.
    """
    saved = settings or {}

    def enabled(key: str) -> bool:
        return bool(saved.get(key, True))

    with ui.column().classes("console-page w-full gap-0 p-0"):
        with ui.row().classes("topbar w-full"):
            with ui.column().classes("brand gap-0"):
                ui.label("Агент-аналитик данных").classes("brand-title")
                ui.label("Text-to-SQL · живая схема прогона").classes("brand-sub")
            with ui.row().classes("topbar-meta"):
                cost_label = ui.label("").classes("cost-value")
                with ui.row().classes("chip-status"):
                    ui.element("span").classes("dot")
                    status = ui.label("ожидание")
                ui.link(f"Выйти ({user})", "/auth/logout").classes("logout")
        with ui.element("div").classes("workspace"):
            tree_col = ui.column().classes("rail-left run-tree")
            with tree_col:
                with ui.row().classes("panel-head w-full"):
                    ui.label("Двигатель прогона")
                    tree_counter = ui.label(f"0 / {len(STAGE_ORDER)}").classes("panel-sub")
                tree_rows = ui.column().classes("stages run-tree-rows")
                tree_rows.props("id=run-tree")
                rows: dict[str, _StageRowUi] = {}
                with tree_rows:
                    for node in STAGE_ORDER:
                        rows[node] = _create_stage_row(node)
                with ui.column().classes("routes w-full gap-0"):
                    ui.label("Маршруты").classes("routes-head")
                    route_escalation = _create_route_row("эскалация → пользователь")
                    route_cycle = _create_route_row("цикл ретрая")
                    route_stop = _create_route_row("аварийный стоп")
            with ui.column().classes("conversation run-main"):
                bubble = ui.label("").classes("msg-user")
                bubble.set_visibility(False)
                with ui.row().classes("composer w-full"):
                    question = ui.input(placeholder="Вопрос агенту").props("outlined dense")
                    send = ui.button("Спросить").classes("btn-ask")
                result = ui.column().classes("answer-card w-full gap-2")
                result.props("aria-live=polite")
                result.set_visibility(False)
                clarify = ui.column().classes("clarify-card w-full gap-2")
                clarify.set_visibility(False)
            with ui.column().classes("rail-right run-inspector"):
                ui.label("Отображение").classes("panel-head")
                full_mode = ui.switch(
                    "Полный режим",
                    value=all(enabled(key) for key, _ in INSPECTOR_SECTIONS),
                ).classes("switch-master")
                ui.element("hr").classes("switch-sep")
                inspector_switches: dict[str, Any] = {}
                for key, title in INSPECTOR_SECTIONS:
                    inspector_switches[key] = ui.switch(title, value=enabled(key))
                panel_bodies: dict[str, Any] = {}
                panels: dict[str, Any] = {}
                for key, title in INSPECTOR_SECTIONS:
                    if key == "tree":
                        continue
                    panel = ui.column().classes("inspector-panel")
                    with panel:
                        ui.label(title).classes("inspector-title")
                        body = ui.column().classes("inspector-body w-full")
                        with body:
                            ui.label("—").classes("inspector-empty")
                    panels[key] = panel
                    panel_bodies[key] = body

    def persist(key: str, value: bool) -> None:
        if session_id:
            runtime.sessions.set_setting(session_id, key, value)

    def apply_section(key: str, visible: bool) -> None:
        target = tree_col if key == "tree" else panels[key]
        target.set_visibility(visible)
        if key == "cost":
            cost_label.set_visibility(visible)

    # Защита от обратной связи: full_mode — индикатор «все включены», его
    # программное обновление не должно каскадом гасить/включать все разделы.
    syncing = {"busy": False}

    def toggle(key: str, value: bool) -> None:
        apply_section(key, value)
        persist(key, value)
        if not syncing["busy"]:
            syncing["busy"] = True
            try:
                full_mode.set_value(all(sw.value for sw in inspector_switches.values()))
            finally:
                syncing["busy"] = False

    def apply_all(value: bool) -> None:
        # set_value меняет значение каждого switch → его обработчик сам скроет
        # панель и запишет настройку; повторное значение события не порождает.
        if syncing["busy"]:
            return
        for switch in inspector_switches.values():
            switch.set_value(value)

    for key, switch in inspector_switches.items():
        switch.on_value_change(lambda event, k=key: toggle(k, bool(event.value)))
    full_mode.on_value_change(lambda event: apply_all(bool(event.value)))
    for key, _ in INSPECTOR_SECTIONS:
        apply_section(key, enabled(key))

    tree = _StageTree(
        rows=rows,
        container=tree_rows,
        counter=tree_counter,
        route_counts={
            "escalation": route_escalation,
            "cycle": route_cycle,
            "stop": route_stop,
        },
    )
    panels_ui = _Panels(bodies=panel_bodies)
    page = _PageUi(
        status=status,
        result=result,
        clarify=clarify,
        send=send,
        tree=tree,
        panels=panels_ui,
        cost_label=cost_label,
    )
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
        bubble.set_text(text)
        bubble.set_visibility(True)
        page.start_run()
        ui.run_javascript(f"askAgent({json.dumps(text, ensure_ascii=True)})")

    send.on_click(submit)


@dataclass(slots=True)
class _StageRowUi:
    """Строка дерева: элемент строки, тайминг, деталь и бейдж повтора."""

    row: Any
    timing: Any
    detail: Any
    badge: Any


def _create_stage_row(node: str) -> _StageRowUi:
    with ui.element("div").props(f"id=stage-{node}").classes("stage-row state-idle") as row:
        ui.element("span").classes("stage-dot")
        with ui.element("div").classes("stage-name-row"):
            ui.label(stage_text(node)).classes("stage-name")
            badge = ui.label("").classes("stage-badge")
            badge.set_visibility(False)
        timing = ui.label(duration_text(None)).classes("stage-meta")
        detail = ui.label("").classes("stage-detail")
    return _StageRowUi(row=row, timing=timing, detail=detail, badge=badge)


def _create_route_row(label: str) -> Any:
    """Строка блока «Маршруты»: подпись и счётчик; возвращает элемент счётчика."""
    with ui.row().classes("route w-full"):
        ui.label(label).classes("route-label")
        count = ui.label("0").classes("route-count")
    return count


def _step_line(step: dict[str, Any]) -> str:
    """Строка журнала прогона: бизнес-этап и коды кадра, без сырых данных."""
    node = step.get("node")
    if not isinstance(node, str) or not node:
        cost = step.get("cost_rub")
        if isinstance(cost, (int, float)) and not isinstance(cost, bool):
            return f"стоимость +{float(cost):.4f} ₽"
        return ""
    parts = [stage_text(node)]
    phase = step.get("phase")
    if phase == "enter":
        parts.append("вход")
    elif phase == "exit":
        parts.append("выход")
    verdict = step.get("verdict")
    if isinstance(verdict, str) and verdict:
        parts.append(verdict)
    duration = step.get("duration_ms")
    if isinstance(duration, int):
        parts.append(duration_text(duration / 1000))
    return " · ".join(parts)


@dataclass(slots=True)
class _StageTree:
    """Дерево этапов клиента: визиты, тайминги, состояния строк.

    Данных контракта не хранит — только имена узлов из кадров `step` и время.
    Неизвестный узел получает строку «как есть»: карта не теряет визит.
    """

    rows: dict[str, _StageRowUi]
    container: Any
    clock: Callable[[], float] = time.monotonic
    visits: list[str] = field(default_factory=list)
    entered: dict[str, float] = field(default_factory=dict)
    active: str | None = None
    failed: str | None = None
    escalated: str | None = None
    # Факты панелей инспектора (Task 3): только белый список кадра `step`.
    tables: dict[str, Any] = field(default_factory=dict)
    join_edges: list[dict[str, str]] = field(default_factory=list)
    decisions: list[tuple[str, str]] = field(default_factory=list)
    log_lines: list[str] = field(default_factory=list)
    cost_rub: float = 0.0
    # Шапка дерева и блок «Маршруты» (S59): счётчик выполненных узлов и
    # счётчики маршрутов — те же факты визитов, не данные контракта.
    counter: Any | None = None
    route_counts: dict[str, Any] = field(default_factory=dict)
    escalations: int = 0
    stops: int = 0

    def apply_step(self, step: dict[str, Any]) -> None:
        """Кадр `step` → строки дерева, тайминги, детали и факты панелей."""
        node = step.get("node")
        phase = step.get("phase")
        if isinstance(node, str) and node and phase == "enter":
            self.enter(node)
        elif isinstance(node, str) and node and phase == "exit":
            self._exit(node, step)
        elif isinstance(node, str) and node:
            # Кадр-факт вердикта: узел уже в дереве, обновляем деталь/решения.
            self._row(node)
            verdict = step.get("verdict")
            if isinstance(verdict, str) and verdict:
                self.rows[node].detail.set_text(verdict)
                self.decisions.append((node, verdict))
            self._render()
        self._remember(step)

    def enter(self, node: str) -> None:
        """Содержательный узел вошёл: закрыть предыдущий, отметить новый."""
        now = self.clock()
        if self.active is not None:
            self._stop(self.active, now)
        self.failed = None
        if node == self.escalated:
            self.escalated = None  # пауза снята резюмом — узел снова в работе
        self.visits.append(node)
        self.entered[node] = now
        self.active = node
        self._row(node)
        self._render()

    def finish(self, *, failed: bool = False) -> None:
        """Терминальный кадр: закрыть визит; провал — отметка `fail`.

        К терминалу последний узел обычно уже закрыт кадром `exit`: строку
        провала помечаем по последнему визиту (иначе `fail`/`rejected`/
        `budget_stop`/`clarification` не оставляли бы следа в дереве).
        """
        now = self.clock()
        node: str | None = None
        if self.active is not None:
            node = self.active
            self._stop(node, now)
        elif self.visits:
            node = self.visits[-1]
        if failed and node is not None:
            self.failed = node
            self.stops = 1
        self.active = None
        self._render()

    def reset(self) -> None:
        """Новый прогон: карта снова пустая (неизвестные строки удаляются)."""
        for node in list(self.rows):
            if node not in STAGE_ORDER:
                self.rows.pop(node).row.delete()
        self.visits.clear()
        self.entered.clear()
        self.active = None
        self.failed = None
        self.escalated = None
        self.tables.clear()
        self.join_edges.clear()
        self.decisions.clear()
        self.log_lines.clear()
        self.cost_rub = 0.0
        self.escalations = 0
        self.stops = 0
        for row in self.rows.values():
            row.row.classes(replace="stage-row state-idle")
            row.timing.set_text(duration_text(None))
            row.detail.set_text("")
            row.badge.set_text("")
            row.badge.set_visibility(False)
        self._render()

    def _exit(self, node: str, step: dict[str, Any]) -> None:
        """Выход узла: тайминг из duration_ms, исход; paused — не «done»."""
        row = self._row(node)
        if self.active == node:
            self._stop(node, self.clock())
            self.active = None
        duration = step.get("duration_ms")
        if isinstance(duration, int) and duration >= 0:
            row.timing.set_text(duration_text(duration / 1000))
        verdict = step.get("verdict")
        attempt = step.get("attempt")
        extras: list[str] = []
        if isinstance(verdict, str) and verdict and verdict != "ok":
            extras.append(verdict)
        if isinstance(attempt, int) and attempt > 0:
            # attempt — retry_count гейта (trap 5): не прибавляем единицу.
            row.badge.set_text(f"повтор {attempt}")
            row.badge.set_visibility(True)
        if extras:
            current = row.detail.text
            row.detail.set_text(" · ".join([current, *extras]) if current else " · ".join(extras))
        if verdict == "paused":
            self.escalated = node  # пауза clarify — единственная эскалация канона
            self.escalations += 1
        elif verdict == "error":
            self.failed = node
            self.stops = 1
        self._render()

    def _remember(self, step: dict[str, Any]) -> None:
        """Накопить факты панелей: таблицы, связи, стоимость, журнал.

        Хранятся только значения белого списка; незаполненный `rows` у таблицы
        (план/скелет) не перезаписывает счётчик пробы, если он уже есть.
        """
        for table in step.get("tables") or []:
            if isinstance(table, dict) and isinstance(table.get("name"), str):
                name = table["name"]
                rows = table.get("rows")
                if rows is not None or name not in self.tables:
                    self.tables[name] = rows
        for edge in step.get("join_edges") or []:
            if (
                isinstance(edge, dict)
                and isinstance(edge.get("from"), str)
                and isinstance(edge.get("to"), str)
            ):
                self.join_edges.append({"from": edge["from"], "to": edge["to"]})
        cost = step.get("cost_rub")
        if isinstance(cost, (int, float)) and not isinstance(cost, bool):
            self.cost_rub += float(cost)
        line = _step_line(step)
        if line:
            self.log_lines.append(line)

    def _row(self, node: str) -> _StageRowUi:
        row = self.rows.get(node)
        if row is None:
            with self.container:
                row = _create_stage_row(node)
            self.rows[node] = row
        return row

    def _stop(self, node: str, now: float) -> None:
        started = self.entered.pop(node, now)
        self.rows[node].timing.set_text(duration_text(now - started))

    def _render(self) -> None:
        stages = stage_rows(
            self.visits,
            active=self.active,
            failed=self.failed,
            escalated=self.escalated,
        )
        for stage in stages:
            row = self.rows.get(stage.node)
            if row is not None:
                row.row.classes(replace=f"stage-row state-{stage.state}")
        done = sum(1 for stage in stages if stage.state == STAGE_DONE)
        if self.counter is not None:
            self.counter.set_text(f"{done} / {len(stages)}")
        self._set_route("escalation", self.escalations)
        self._set_route("cycle", self._cycle_count())
        self._set_route("stop", self.stops)
        self._redraw_arc()

    def _cycle_count(self) -> int:
        """Повторные визиты узлов — цикл ретрая (эскалация clarify не в счёт)."""
        counts = Counter(self.visits)
        return sum(count - 1 for node, count in counts.items() if node != ESCALATION_NODE)

    def _set_route(self, key: str, value: int) -> None:
        label = self.route_counts.get(key)
        if label is not None:
            label.set_text(str(value))

    def _redraw_arc(self) -> None:
        # Геометрия строк могла сдвинуться (появился узел) — дуга перерисовывается
        # статическим скриптом страницы; данные контракта в вызов не попадают.
        ui.run_javascript("window.__drawRetryArc && window.__drawRetryArc()")


def _table_lines(tables: dict[str, Any]) -> list[str]:
    """Чипы таблиц: имя и, если известен, счётчик строк из COUNT-пробы."""
    lines: list[str] = []
    for name, rows in sorted(tables.items()):
        lines.append(f"{name}: {rows} строк" if isinstance(rows, int) else name)
    return lines


def _join_lines(edges: list[dict[str, str]]) -> list[str]:
    """Связи плана: `from → to`, кратность — ×N (скелет несёт повторы)."""
    counts = Counter((edge["from"], edge["to"]) for edge in edges)
    return [
        f"{source} → {target}" + (f" ×{count}" if count > 1 else "")
        for (source, target), count in sorted(counts.items())
    ]


def _decision_lines(decisions: list[tuple[str, str]], outcome: str | None) -> list[str]:
    """Решения узлов (коды вердиктов) и итоговый исход прогона."""
    lines = [f"{stage_text(node)}: {verdict}" for node, verdict in decisions]
    if outcome:
        lines.append(f"Исход: {outcome}")
    return lines


def _cost_lines(cost: float) -> list[str]:
    return [f"Накоплено: {cost:.4f} ₽"] if cost else []


@dataclass(slots=True)
class _Panels:
    """Панели правого инспектора: только факты кадра `step` и контракта ответа.

    Пустая панель показывает «—» и остаётся в раскладке: место панели
    предсказуемо, скрывает её только переключатель раздела.
    """

    bodies: dict[str, Any]
    # 12 строк — обозримый хвост журнала: панель читается без прокрутки.
    max_log_lines: int = 12

    def refresh(self, tree: _StageTree, *, outcome: str | None = None) -> None:
        self._fill("log", tree.log_lines[-self.max_log_lines :], mono=True)
        self._fill("tables", _table_lines(tree.tables), mono=True)
        self._fill("joins", _join_lines(tree.join_edges))
        self._fill("decisions", _decision_lines(tree.decisions, outcome))
        self._fill("cost", _cost_lines(tree.cost_rub))

    def reset(self, tree: _StageTree) -> None:
        """Новый прогон: все панели (включая «Поля») — снова пустые."""
        self.refresh(tree)
        self._fill("fields", [])

    def show_result(
        self,
        tree: _StageTree,
        answer: dict[str, Any] | None,
        *,
        outcome: str | None = None,
    ) -> None:
        """Итог: обновить факты и «Поля» — смысл связей из контракта ответа.

        `answer.usage_notes` — строки «таблица.поле → таблица» от
        interpret_result (смысл рёбер плана); отдельного потока полей в `step`
        нет (`StepEvent.fields` зарезервирован).
        """
        self.refresh(tree, outcome=outcome)
        notes = [
            line.strip()
            for line in (answer or {}).get("usage_notes") or []
            if isinstance(line, str) and line.strip()
        ]
        self._fill("fields", notes)

    def _fill(self, key: str, lines: list[str], *, mono: bool = False) -> None:
        body = self.bodies.get(key)
        if body is None:
            return
        body.clear()
        with body:
            if not lines:
                ui.label("—").classes("inspector-empty")
                return
            for line in lines:
                ui.label(line).classes("inspector-line font-mono" if mono else "inspector-line")


@dataclass(slots=True)
class _PageUi:
    """Элементы страницы одного клиента: события приходят с его client id."""

    status: Any
    result: Any
    clarify: Any
    send: Any
    tree: _StageTree
    panels: _Panels
    cost_label: Any

    def start_run(self) -> None:
        self.result.clear()
        self.result.set_visibility(False)
        self.clarify.clear()
        self.clarify.set_visibility(False)
        self.tree.reset()
        self.panels.reset(self.tree)
        self.cost_label.set_text("")
        self.send.set_enabled(False)
        self.status.set_text("Запрос отправлен — ждём этапы прогона…")

    def _show_cost(self) -> None:
        cost = self.tree.cost_rub
        self.cost_label.set_text(f"Стоимость: {cost:.4f} ₽" if cost else "")

    def handle(self, event: dict[str, Any]) -> None:
        event_type = str(event.get("type") or "")
        payload = event.get("payload")
        payload = payload if isinstance(payload, dict) else {}
        if event_type == "status":
            node = str(payload.get("node") or "")
            if node:
                self.status.set_text(stage_text(node))
        elif event_type == "step":
            # Дерево питается только `step` (ruling Q5): `status` остался
            # строкой прогресса и контрактом прежних клиентов.
            self.tree.apply_step(payload)
            self.panels.refresh(self.tree)
            self._show_cost()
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
        self.clarify.set_visibility(True)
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
        outcome = payload.get("outcome")
        self.tree.finish(failed=isinstance(outcome, str) and outcome in FAILED_OUTCOMES)
        self.send.set_enabled(True)
        self.status.set_text("Готово")
        self.clarify.clear()
        self.clarify.set_visibility(False)
        self.result.clear()
        self.result.set_visibility(True)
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
        # Панели и стоимость: итог из контракта ответа, иначе — накопленное.
        self.panels.show_result(
            self.tree,
            answer,
            outcome=str(outcome) if isinstance(outcome, str) else None,
        )
        cost = cost_text(answer)
        if cost:
            self.cost_label.set_text(cost)
        else:
            self._show_cost()

    def show_error(self, payload: dict[str, Any]) -> None:
        """Отказ границы (401/422/429/503/502): текст API — уже бизнес-формулировка."""
        self.tree.finish(failed=True)
        self.panels.refresh(self.tree)
        self._show_cost()
        self.send.set_enabled(True)
        self.status.set_text("Запрос не выполнен")
        self.clarify.clear()
        self.clarify.set_visibility(False)
        self.result.clear()
        self.result.set_visibility(True)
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
