"""Общие части страниц frontend: base-стили, cookie/сессия, транспорт агента.

Граница модуля: только stdlib, FastAPI Request и composition.frontend_runtime;
другие `frontend_*`-модули сюда не импортируются (DAG: common <- login/agent/admin).
"""

from __future__ import annotations

import json

from fastapi import Request

from text_to_sql_agent.composition.frontend_runtime import FrontendRuntime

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

# Акцент прототипа = primary Quasar: кнопка, тумблеры и фокус полей берут тот же
# коричневый, что и токен --accent в CSS (иначе Quasar рисует их синим).
ACCENT_COLOR = "#b45309"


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


# Общий визуальный язык страниц (`/` и `/admin`): токены light-dark, оболочка
# NiceGUI, топбар, типографика, чипы статусов, ссылки. Без консольных селекторов.
_BASE_STYLE = """
  #ac {
    --bg: light-dark(#f2f0eb, #0f1215);
    --panel: light-dark(#fbfaf7, #161a1f);
    --panel2: light-dark(#f0eee8, #1b2027);
    --ink: light-dark(#1c1e21, #e9e7e2);
    --ink2: light-dark(#5c6066, #979ea7);
    --line: light-dark(#dedad1, #262c33);
    --line2: light-dark(#c9c4b8, #39414a);
    --accent: light-dark(#b45309, #f2a44c);
    --accent-ink: light-dark(#fff7ed, #1b1206);
    --ok: light-dark(#15803d, #4ade80);
    --bad: light-dark(#b91c1c, #f87171);
    --warn: light-dark(#b45309, #fbbf24);
    --soft: light-dark(rgba(180, 83, 9, 0.09), rgba(242, 164, 76, 0.12));
    --mono: ui-monospace, SFMono-Regular, Menlo, Consolas, "Liberation Mono", monospace;
    color-scheme: light dark;
    font-family: -apple-system, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif;
    font-size: 14px;
    line-height: 1.45;
    color: var(--ink);
    background: var(--bg);
    border: 1px solid var(--line2);
    border-radius: 16px;
    overflow: hidden;
    min-width: 0;
  }
  #ac *, #ac *::before, #ac *::after { box-sizing: border-box; }
  #ac [hidden] { display: none !important; }

  /* ---------- top bar ---------- */
  .topbar {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 14px;
    flex-wrap: wrap;
    padding: 10px 16px;
    background: var(--panel);
    border-bottom: 1px solid var(--line);
  }
  .brand { display: flex; align-items: center; gap: 10px; min-width: 0; }
  .brand-mark {
    display: grid;
    place-items: center;
    width: 34px;
    height: 34px;
    flex: none;
    border-radius: 10px;
    border: 1px solid var(--line2);
    background: var(--soft);
    color: var(--accent);
  }
  .brand-title { font-size: 15px; font-weight: 500; letter-spacing: -0.01em; }
  .brand-sub { font-size: 11px; color: var(--ink2); }
  .topbar-meta { display: flex; align-items: center; gap: 14px; flex-wrap: wrap; }
  .logout { font-size: 12px; color: var(--ink2);
    text-decoration: underline dotted; white-space: nowrap; }

  /* NiceGUI-адаптеры страницы: shell на всю ширину/высоту, без отступов контента. */
  html, body { color-scheme: light dark; }
  body { margin: 0; background: light-dark(#f2f0eb, #0f1215); }
  .nicegui-content { width: 100%; align-items: stretch !important;
    padding: 0 !important; gap: 0 !important; }
  #ac { border: 0; border-radius: 0; min-height: 100vh; width: 100%;
    display: flex; flex-direction: column; }
"""


def _runtime(request: Request) -> FrontendRuntime:
    return request.app.state.runtime


def _session_id(request: Request) -> str | None:
    return request.cookies.get(COOKIE_SESSION)


def _auth_cookie(request: Request) -> str | None:
    # Имя — из Settings (AUTH_COOKIE_NAME): та же настройка, что у сервиса auth.
    return request.cookies.get(_runtime(request).settings.auth_cookie_name)
