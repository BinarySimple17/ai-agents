"""Интеграционные тесты страницы агента (S52/feat-029; BL-047 этап 2).

Без инфры: upstream `agent-api` — фейк за швом `composition.FrontendRuntime`
(canon-check R1: тестовый шов — `from_parts`). Проверяются: вход и cookie
серверной сессии, серверный прокси SSE байт-в-байт, проброс кодов/заголовков,
resume того же прогона, бизнес-тексты исходов и статический XSS-запрет на
рендер данных контракта разметкой.

DOM NiceGUI через TestClient не проверяется (canon-check S52, note): рендер
контракта живёт в чистых функциях `apps/frontend_view.py` и тестируется здесь;
JS — только транспорт SSE. Исключение — регрессия C1 ревью: диспетчеризация
`agent_event` проверяется через настоящего NiceGUI-клиента (`Client.handle_event`),
иначе «фантомный script-клиент» снова прошёл бы незамеченным.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import anyio
import pytest
from fastapi.testclient import TestClient
from nicegui import Client
from pydantic import SecretStr

from apps import frontend
from apps.frontend_view import (
    OUTCOME_FALLBACKS,
    answer_blocks,
    cost_text,
    flags_text,
    outcome_text,
    stage_text,
)
from text_to_sql_agent.composition.answer_contract import API_FAIL_CLASS
from text_to_sql_agent.composition.frontend_runtime import (
    AgentApiUnavailable,
    FrontendRuntime,
    SessionStore,
    is_loopback_host,
)
from text_to_sql_agent.config.settings import Settings

_DEMO_TOKENS = "u_analyst:dev-analyst-token,u_logist:dev-logist-token"
_ANALYST_TOKEN = "dev-analyst-token"
_QUESTION = "Сколько сотрудников в отделе продаж?"
_THREAD_ID = "4f2c9a0b8e7d4c1f9a6b3d2e1f0a9b8c"

# Имена таблиц демо-схемы: тексты фолбэков исходов не должны их упоминать (S9).
_DEMO_TABLES = (
    "employees",
    "bonus",
    "customers",
    "order",
    "products",
    "campaign",
)

_SSE_CHUNKS = [
    b'event: status\ndata: {"type":"status","node":"plan_joins"}\n\n',
    b": keep-alive\n\n",
    b'event: result\ndata: {"type":"result","outcome":"done"}',
    b"\n\n",
]


def _settings(tmp_path: Path, **overrides: object) -> Settings:
    values: dict[str, object] = {
        "_env_file": None,
        "llm_api_key": SecretStr("sk-test"),
        "model_cheap": "cheap",
        "model_mid": "mid",
        "model_strong": "strong",
        "budget_per_request_rub": 2.0,
        "model_cheap_price_in": 0.0,
        "model_cheap_price_out": 0.0,
        "model_mid_price_in": 0.0,
        "model_mid_price_out": 0.0,
        "model_strong_price_in": 0.0,
        "model_strong_price_out": 0.0,
        "embedding_model": "embed-1",
        "postgres_dsn": SecretStr("postgresql://u:p@127.0.0.1:5432/db"),
        "agent_ro_dsn": SecretStr("postgresql://u:p@127.0.0.1:5432/db"),
        "agent_trace_dsn": SecretStr("postgresql://u:p@127.0.0.1:5432/db"),
        "valkey_url": "redis://127.0.0.1:6379/0",
        "neo4j_uri": "bolt://127.0.0.1:7687",
        "neo4j_user": "neo4j",
        "neo4j_password": SecretStr("neo4j-dev-password"),
        "agent_ro_password": SecretStr("agent_ro"),
        "agent_planner_password": SecretStr("agent_planner"),
        "agent_trace_password": SecretStr("agent_trace"),
        "registry_writer_password": SecretStr("registry_writer"),
        "agent_dev_tokens": SecretStr(_DEMO_TOKENS),
        "trace_jsonl_path": tmp_path / "trace-frontend.jsonl",
        "frontend_session_ttl_s": 600,
    }
    values.update(overrides)
    return Settings(**values)  # type: ignore[arg-type]


class StubStream:
    """Ответ upstream: код/заголовки до тела, тело чанками (R4)."""

    def __init__(
        self,
        *,
        status_code: int = 200,
        headers: dict[str, str] | None = None,
        chunks: list[bytes] | None = None,
    ) -> None:
        self.status_code = status_code
        self.headers = headers or {
            "content-type": "text/event-stream",
            "cache-control": "no-cache",
            "x-accel-buffering": "no",
            "content-length": "999",
        }
        self.chunks = list(chunks or [])
        self.closed = False

    async def aiter_raw(self):
        for chunk in self.chunks:
            yield chunk

    async def aclose(self) -> None:
        # Реальное закрытие httpx — await с checkpoint; sleep(0) воспроизводит
        # отмену anyio на входе (без shield I3-регрессия краснеет).
        await anyio.sleep(0)
        self.closed = True


class StubAgentApiClient:
    """Фейк стыка: запоминает вызовы, отдаёт заранее заданный поток."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, ...]] = []
        self.next = StubStream(chunks=list(_SSE_CHUNKS))
        self.unavailable = False

    async def open_ask(self, question: str, *, token: str):
        self.calls.append(("ask", question, token))
        if self.unavailable:
            raise AgentApiUnavailable("connect failed")
        return self.next

    async def open_resume(self, thread_id: str, answer: str, *, token: str):
        self.calls.append(("resume", thread_id, answer, token))
        if self.unavailable:
            raise AgentApiUnavailable("connect failed")
        return self.next

    async def aclose(self) -> None:
        return None


@pytest.fixture(scope="module")
def frontend_app(tmp_path_factory):
    """Одно приложение на процесс: NiceGUI монтируется глобально (R5); см. create_app."""
    settings = _settings(tmp_path_factory.mktemp("frontend"))
    stub = StubAgentApiClient()
    runtime = FrontendRuntime.from_parts(settings, stub)
    app = frontend.create_app(runtime=runtime)
    with TestClient(app) as client:
        yield client, app, runtime, stub


@pytest.fixture()
def api(frontend_app):
    """Свежая сессия/фейк на тест; cookie-банку чистим."""
    client, app, runtime, stub = frontend_app
    runtime.sessions = SessionStore(ttl_s=runtime.settings.frontend_session_ttl_s)
    stub.calls.clear()
    stub.next = StubStream(chunks=list(_SSE_CHUNKS))
    stub.unavailable = False
    client.cookies.clear()
    yield client, app, runtime, stub
    client.cookies.clear()


def _login(client: TestClient, user: str = "u_analyst") -> None:
    response = client.get(f"/auth/dev?user={user}", follow_redirects=False)
    assert response.status_code == 303


# --- вход (Task 2) ---


def test_login_required_redirect(api) -> None:
    client, *_ = api
    response = client.get("/", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/login"


def test_login_page_lists_dev_users(api) -> None:
    client, *_ = api
    response = client.get("/login")
    assert response.status_code == 200
    assert "u_analyst" in response.text
    assert "u_logist" in response.text


def test_login_sets_server_side_httponly_cookie(api) -> None:
    client, _, runtime, _ = api
    response = client.get("/auth/dev?user=u_analyst", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/"
    cookie = response.headers["set-cookie"]
    assert frontend.COOKIE_SESSION in cookie
    assert "HttpOnly" in cookie
    assert "SameSite=lax" in cookie
    # Токен остался на сервере: в cookie только непрозрачный id.
    assert _ANALYST_TOKEN not in cookie
    sid = client.cookies.get(frontend.COOKIE_SESSION)
    assert runtime.session_user(sid) == "u_analyst"
    assert runtime.identity_token(session_id=sid, auth_cookie=None) == _ANALYST_TOKEN


def test_login_unknown_user_is_refused(api) -> None:
    client, _, runtime, _ = api
    response = client.get("/auth/dev?user=ghost", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/login?error=user"
    assert frontend.COOKIE_SESSION not in client.cookies


def test_empty_dev_tokens_forbid_login(tmp_path) -> None:
    settings = _settings(tmp_path, agent_dev_tokens=SecretStr(""))
    runtime = FrontendRuntime.from_parts(settings, StubAgentApiClient())
    assert runtime.dev_users == []
    assert runtime.create_dev_session("u_analyst") is None


def test_dev_login_refused_outside_loopback(tmp_path) -> None:
    settings = _settings(tmp_path, frontend_host="0.0.0.0", frontend_login_mode="dev")
    with pytest.raises(ValueError, match="loopback"):
        FrontendRuntime.build(settings)
    assert is_loopback_host("127.0.0.1")
    assert not is_loopback_host("0.0.0.0")


def test_auth_mode_is_not_fallback_to_dev(tmp_path) -> None:
    settings = _settings(tmp_path, frontend_login_mode="auth")
    stub = StubAgentApiClient()
    runtime = FrontendRuntime.from_parts(settings, stub)
    assert runtime.login_mode == "auth"
    # Режим auth: identity — cookie auth_token пасс-тру; dev-сессий нет.
    assert runtime.identity_token(session_id=None, auth_cookie="jwt") == "jwt"
    assert runtime.create_dev_session("u_analyst") is None


def test_auth_mode_requires_jwt_provider(tmp_path) -> None:
    """I-5 ревью S53: auth-режим с dev-провайдером — отказ сборки (иначе 401 всем)."""
    settings = _settings(tmp_path, frontend_login_mode="auth")  # auth_provider по умолчанию dev
    with pytest.raises(ValueError, match="auth_provider=jwt"):
        FrontendRuntime.build(settings)


def test_auth_cookie_name_comes_from_settings(tmp_path) -> None:
    """I-6 ревью S53: имя cookie — одна настройка для auth и frontend."""
    from types import SimpleNamespace

    from starlette.requests import Request

    settings = _settings(
        tmp_path,
        frontend_login_mode="auth",
        auth_provider="jwt",
        auth_cookie_name="custom_jwt",
    )
    runtime = FrontendRuntime.from_parts(settings, StubAgentApiClient())
    scope = {
        "type": "http",
        "method": "GET",
        "path": "/",
        "headers": [(b"cookie", b"custom_jwt=abc")],
        "app": SimpleNamespace(state=SimpleNamespace(runtime=runtime)),
    }
    assert frontend._auth_cookie(Request(scope)) == "abc"


# --- прокси /api/* (Task 3) ---


def test_api_ask_requires_session(api) -> None:
    client, _, _, stub = api
    response = client.post("/api/ask", json={"question": _QUESTION})
    assert response.status_code == 401
    assert response.json()["code"] == "unauthorized"
    assert stub.calls == []


def test_api_ask_proxies_sse_bytes(api) -> None:
    client, _, _, stub = api
    _login(client)
    response = client.post("/api/ask", json={"question": _QUESTION})
    assert response.status_code == 200
    assert response.headers["content-type"] == "text/event-stream"
    assert response.headers["cache-control"] == "no-cache"
    assert response.headers["x-accel-buffering"] == "no"
    assert "content-length" not in response.headers  # hop-by-hop не пробрасываем
    assert response.content == b"".join(_SSE_CHUNKS)
    assert stub.calls == [("ask", _QUESTION, _ANALYST_TOKEN)]
    assert stub.next.closed


def test_api_ask_passes_error_status_with_retry_after(api) -> None:
    client, _, _, stub = api
    _login(client)
    stub.next = StubStream(
        status_code=429,
        headers={"content-type": "application/json", "retry-after": "7"},
        chunks=[b'{"code":"rate_limited","message":"\xe2\x80\x94"}'],
    )
    response = client.post("/api/ask", json={"question": _QUESTION})
    assert response.status_code == 429
    assert response.headers["retry-after"] == "7"
    assert response.json() == {"code": "rate_limited", "message": "—"}


def test_resume_continues_same_thread(api) -> None:
    client, _, _, stub = api
    _login(client, "u_logist")
    response = client.post(
        f"/api/ask/{_THREAD_ID}/resume",
        json={"answer": "за последний квартал"},
    )
    assert response.status_code == 200
    assert stub.calls == [("resume", _THREAD_ID, "за последний квартал", "dev-logist-token")]


def test_resume_rejects_bad_thread_id(api) -> None:
    client, _, _, stub = api
    _login(client)
    response = client.post("/api/ask/bad!id/resume", json={"answer": "x"})
    assert response.status_code == 422
    assert response.json()["message"] == frontend.VALIDATION_MESSAGE
    assert stub.calls == []


def test_invalid_body_encoding_does_not_leak_framework_text(api) -> None:
    client, _, _, stub = api
    _login(client)
    response = client.post(
        "/api/ask",
        content=b'{"question": "\xff\xfe"}',
        headers={"Content-Type": "application/json"},
    )
    assert response.status_code == 400
    assert response.json()["message"] == frontend.VALIDATION_MESSAGE
    assert "error parsing the body" not in response.text
    assert stub.calls == []


def test_upstream_unavailable_is_502_without_details(api) -> None:
    client, _, _, stub = api
    _login(client)
    stub.unavailable = True
    response = client.post("/api/ask", json={"question": _QUESTION})
    assert response.status_code == 502
    body = response.json()
    assert body["code"] == "upstream_unavailable"
    assert body["message"] == frontend.UPSTREAM_UNAVAILABLE_MESSAGE
    assert "connect failed" not in response.text


def test_logout_revokes_session(api) -> None:
    client, _, runtime, _ = api
    _login(client)
    sid = client.cookies.get(frontend.COOKIE_SESSION)
    response = client.get("/auth/logout", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/login"
    assert runtime.session_user(sid) is None
    assert client.get("/", follow_redirects=False).status_code == 303


# --- рендер исходов (Task 3/4: бизнес-язык, без имён таблиц) ---


def test_stage_text_known_and_unknown() -> None:
    assert stage_text("plan_joins") == "Планирование связей"
    assert stage_text("custom_node") == "custom_node"


@pytest.mark.parametrize("outcome", sorted(OUTCOME_FALLBACKS))
def test_outcome_fallbacks_are_business_language(outcome: str) -> None:
    text = outcome_text(outcome, None)
    assert text == OUTCOME_FALLBACKS[outcome]
    lowered = text.lower()
    assert not any(table in lowered for table in _DEMO_TABLES)
    assert "таблиц" not in lowered


def test_outcome_uses_contract_text_verbatim() -> None:
    refuse = "доступ к данным о премиях недоступен — доступен отчёт по отделам"
    answer = {"text": refuse, "sql": None}
    assert outcome_text("degrade", answer) == refuse


def test_answer_blocks_flags_and_cost() -> None:
    answer = {
        "text": "24 сотрудника",
        "sql": "SELECT count(*) FROM employees",
        "assumptions": ["период: последний квартал"],
        "usage_notes": ["employees.department_id → departments"],
        "row_count": 1,
        "truncated": True,
        "approximate": False,
        "incomplete": True,
        "cost_rub": 0.0123,
    }
    blocks = answer_blocks(answer)
    assert [block.kind for block in blocks] == ["sql", "assumptions", "usage_notes"]
    assert blocks[0].text == answer["sql"]
    assert flags_text(answer) == "результат усечён, результат неполный"
    assert cost_text(answer) == "Стоимость: 0.0123 ₽"
    assert outcome_text("done", answer) == "24 сотрудника"
    assert answer_blocks(None) == []
    assert flags_text({"truncated": False}) is None
    assert cost_text({"cost_rub": None}) is None


def test_contract_text_is_never_rendered_as_markup() -> None:
    """XSS-граница: JS только транспорт, данные контракта — только текст NiceGUI."""
    source = (Path(frontend.__file__)).read_text(encoding="utf-8")
    for banned in ("ui.html(", "ui.markdown(", ".innerHTML", "v-html"):
        assert banned not in source
    # Транспорт обязан быть: события уходят в Python, а не строят DOM.
    script = frontend._stream_script()
    assert f"emitEvent({json.dumps(frontend.EVENT_AGENT)}" in script
    assert "__EVENT__" not in script and "__UNAVAILABLE__" not in script
    assert "fetch(url" in script


def test_stream_transport_substitutions_are_js_literals() -> None:
    """C-new ревью: подстановки — JS-литералы (имя/пути/сообщение в кавычках)."""
    script = frontend._stream_script()
    assert f"emitEvent({json.dumps(frontend.EVENT_AGENT)}, {{type: 'error'" in script
    assert f"agentStream({json.dumps(frontend.API_ASK_PATH)}, {{question" in script
    assert f"agentStream({json.dumps(frontend.API_RESUME_PREFIX)} + encodeURIComponent" in script
    # Сообщение — JSON-строка: проверка работает и там, где node недоступен (M4).
    unavailable = json.dumps(frontend.UPSTREAM_UNAVAILABLE_MESSAGE, ensure_ascii=False)
    assert f"payload: {{message: {unavailable}}}" in script
    # Шаблонные плейсхолдеры не должны просочиться ни в одном месте.
    for placeholder in ("__EVENT__", "__UNAVAILABLE__", "__ASK_PATH__", "__RESUME_PREFIX__"):
        assert placeholder not in script


def test_stream_transport_is_valid_javascript(tmp_path) -> None:
    """Скрипт транспорта — синтаксически валидный JS (node --check, если есть node)."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("node не установлен — проверяются только литералы подстановок")
    script_path = tmp_path / "stream.js"
    script_path.write_text(frontend._stream_script(), encoding="utf-8")
    completed = subprocess.run(  # noqa: S603 — фиксированный argv, путь из tmp_path
        [node, "--check", str(script_path)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr


def test_terminal_guard_in_stream_transport() -> None:
    """I2 ревью: обрыв потока без терминального кадра — событие error, не вечное ожидание."""
    script = frontend._stream_script()
    assert "let terminal = false" in script
    assert "if (!terminal)" in script
    # Сброс terminal в catch цикла чтения вернул бы затирание уже показанного result.
    read_loop = script.split("for (;;) {", 1)[1]
    catch_block = read_loop.split("} catch (error) {", 1)[1].split("} finally {", 1)[0]
    assert "terminal = false" not in catch_block
    # M8 ревью: парсер кадров терпит CRLF, а не только LF.
    assert r"/\r?\n\r?\n/" in script
    assert r"split(/\r?\n/)" in script


def test_fail_outcome_uses_contract_error_message() -> None:
    """M9 ревью: безопасное `error.message` контракта (`API_FAIL_CLASS`) не выбрасывается."""
    error = {"class": API_FAIL_CLASS, "message": "прогон прерван на границе API"}
    assert outcome_text("fail", None, error) == error["message"]
    assert outcome_text("fail", {"text": ""}, error) == error["message"]
    assert outcome_text("fail", None, None) == OUTCOME_FALLBACKS["fail"]


def test_technical_error_message_is_not_shown_to_user() -> None:
    """I-new ревью: техническая диагностика другого класса в браузер не идёт."""
    technical = {
        "class": "LLMRequestError",
        "message": "шлюз LLM недоступен: SDK-ошибка шлюза: http://127.0.0.1:1234/v1",
    }
    assert outcome_text("degrade", None, technical) == OUTCOME_FALLBACKS["degrade"]
    assert outcome_text("fail", None, technical) == OUTCOME_FALLBACKS["fail"]


class _FakeClock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def test_session_ttl_expiry() -> None:
    clock = _FakeClock()
    store = SessionStore(ttl_s=10, clock=clock)
    sid = store.create(user_id="u_analyst", token=_ANALYST_TOKEN)
    assert store.get(sid) is not None
    clock.now = 11.0
    assert store.get(sid) is None
    assert store.get("unknown") is None


def test_expired_session_is_401_over_http(api) -> None:
    client, _, runtime, stub = api
    clock = _FakeClock()
    runtime.sessions = SessionStore(ttl_s=10, clock=clock)
    _login(client)
    clock.now = 11.0
    response = client.post("/api/ask", json={"question": _QUESTION})
    assert response.status_code == 401
    assert stub.calls == []


def test_secure_cookie_outside_loopback(api, tmp_path) -> None:
    """R3: вне loopback cookie обязана быть Secure (ветка достижима через from_parts)."""
    client, app, runtime, _ = api
    public_runtime = FrontendRuntime.from_parts(
        _settings(tmp_path, frontend_host="0.0.0.0"), StubAgentApiClient()
    )
    app.state.runtime = public_runtime
    try:
        response = client.get("/auth/dev?user=u_analyst", follow_redirects=False)
        assert response.status_code == 303
        assert "Secure" in response.headers["set-cookie"]
    finally:
        app.state.runtime = runtime


def test_logout_removes_both_cookies(api) -> None:
    client, _, runtime, _ = api
    _login(client)
    response = client.get("/auth/logout", follow_redirects=False)
    cookies = response.headers.get_list("set-cookie")
    assert any("frontend_session=" in value for value in cookies)
    # Имя cookie токена — из Settings (S53, I-6 ревью), не литерал.
    assert any(f"{runtime.settings.auth_cookie_name}=" in value for value in cookies)


def test_relay_closes_upstream_on_cancel() -> None:
    """I3 ревью: отмена streaming-задачи не прерывает закрытие upstream (shield)."""
    stream = StubStream(chunks=[b"a", b"b"])

    async def scenario() -> None:
        with anyio.CancelScope() as scope:
            scope.cancel()
            async for _ in frontend._relay(stream):
                pass  # pragma: no cover — отмена до чанков

    anyio.run(scenario)
    assert stream.closed


def test_agent_event_reaches_page_client(api) -> None:
    """C1 ревью: слушатель — на реальном клиенте страницы, событие доходит до рендера."""
    client, _, _, _ = api
    _login(client)
    before = set(Client.instances)
    response = client.get("/")
    assert response.status_code == 200
    created = [c for cid, c in Client.instances.items() if cid not in before]
    assert len(created) == 1, [c.request.path for c in Client.instances.values()]
    page_client = created[0]
    layout = page_client.layout
    listeners = [
        listener
        for listener in layout._event_listeners.values()  # noqa: SLF001 — внутренний шов NiceGUI: тест диспетчеризации
        if listener.type == frontend.EVENT_AGENT
    ]
    assert listeners, "agent_event должен быть зарегистрирован на клиенте страницы"
    event = {"type": "result", "outcome": "done", "answer": {"text": "ответ"}}
    page_client.handle_event(
        {
            "id": layout.id,
            "listener_id": listeners[0].id,
            "args": [json.dumps(event, ensure_ascii=False)],
        }
    )
    page = frontend._PAGE_UI[page_client.id]
    assert page.status.text == "Готово"
    assert page.result.default_slot.children, "результат должен отрендериться"


def test_page_state_survives_reconnect_and_clears_on_delete(api) -> None:
    """I1 ревью: реконнект (disconnect) не теряет состояние; удаление клиента — чистит."""
    client, _, _, _ = api
    _login(client)
    before = set(Client.instances)
    client.get("/")
    page_client = next(c for cid, c in Client.instances.items() if cid not in before)
    assert page_client.id in frontend._PAGE_UI

    for handler in list(page_client.disconnect_handlers):
        page_client.safe_invoke(handler)
    assert page_client.id in frontend._PAGE_UI, "реконнект не должен терять состояние страницы"

    for handler in list(page_client.delete_handlers):
        page_client.safe_invoke(handler)
    assert page_client.id not in frontend._PAGE_UI
