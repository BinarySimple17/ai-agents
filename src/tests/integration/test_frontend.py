"""Интеграционные тесты страницы агента (S52/feat-029; BL-047 этап 2; S54).

Без инфры: серверного прокси к agent-api больше нет (S54, ADR-012 v1.3 §3.6) —
`/api/ask` маршрутизирует Envoy (проверка — `test_gateway.py` live). Здесь:
вход и cookie серверной сессии dev-режима, форма входа auth-режима, бизнес-тексты
исходов и статический XSS-запрет на рендер данных контракта разметкой.

DOM NiceGUI через TestClient не проверяется (canon-check S52, note): рендер
контракта живёт в чистых функциях `apps/frontend_view.py` и тестируется здесь;
JS — только транспорт SSE. Исключение — регрессия C1 ревью: диспетчеризация
`agent_event` проверяется через настоящего NiceGUI-клиента (`Client.handle_event`),
иначе «фантомный script-клиент» снова прошёл бы незамеченным.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import MemorySaver
from nicegui import Client, ui
from nicegui import app as nicegui_app
from pydantic import SecretStr

from apps import frontend, frontend_admin, frontend_agent, frontend_common
from apps.admin_common import ADMIN_CSRF_HEADER, ADMIN_CSRF_VALUE
from apps.frontend_view import (
    ESCALATION_LABEL,
    FAILED_OUTCOMES,
    OUTCOME_FALLBACKS,
    RETRY_ARC_LABEL,
    STAGE_ACTIVE,
    STAGE_DONE,
    STAGE_ESCALATED,
    STAGE_FAIL,
    STAGE_IDLE,
    STAGE_LABELS,
    STAGE_ORDER,
    STAGE_RETRY,
    answer_blocks,
    cost_text,
    duration_text,
    flags_text,
    outcome_text,
    stage_rows,
    stage_text,
)
from tests.unit.fakes import FakeExecutor, FakePermissionStore, RecordingTracer
from tests.unit.react_fakes import (
    FakeGraphStore,
    FakeSnapshotStore,
    FakeVectorStore,
    ScriptedLLM,
    make_schema_snapshot,
    text_response,
    tool_response,
)
from text_to_sql_agent.application.ports.tracer import (
    EVENT_GRAPH_NODE,
    EVENT_GRAPH_NODE_EXIT,
    EVENT_LLM_COMPLETE,
    EVENT_SOLVE_STEP,
    ROUTE_ACT,
    ROUTE_RETRY,
)
from text_to_sql_agent.application.services.initial_state import initial_state
from text_to_sql_agent.composition.frontend_runtime import (
    FrontendRuntime,
    SessionStore,
    is_loopback_host,
)
from text_to_sql_agent.composition.react_runtime import build_target_fsm
from text_to_sql_agent.composition.run_events import build_step_event
from text_to_sql_agent.config.settings import Settings
from text_to_sql_agent.domain.entities import Trace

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
        "business_postgres_dsn": SecretStr("postgresql://u:p@127.0.0.1:5433/business"),
        "agent_ro_dsn": SecretStr("postgresql://u:p@127.0.0.1:5433/business"),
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


@pytest.fixture(scope="module")
def frontend_app(tmp_path_factory):
    """Одно приложение на процесс: NiceGUI монтируется глобально (R5); см. create_app."""
    settings = _settings(tmp_path_factory.mktemp("frontend"))
    runtime = FrontendRuntime.from_parts(settings)
    app = frontend.create_app(runtime=runtime)
    with TestClient(app) as client:
        yield client, app, runtime


@pytest.fixture()
def api(frontend_app):
    """Свежая серверная сессия на тест; cookie-банку чистим."""
    client, app, runtime = frontend_app
    runtime.sessions = SessionStore(ttl_s=runtime.settings.frontend_session_ttl_s)
    client.cookies.clear()
    yield client, app, runtime
    client.cookies.clear()


def _login(client: TestClient, user: str = "u_analyst") -> None:
    response = client.get(f"/auth/dev?user={user}", follow_redirects=False)
    assert response.status_code == 303


def _layout_elements(client: Client) -> list[object]:
    """Плоский обход дерева элементов страницы (DOM по websocket не проверить)."""
    elements: list[object] = []

    def walk(element: object) -> None:
        elements.append(element)
        for child in element.default_slot.children:  # type: ignore[attr-defined]
            walk(child)

    walk(client.layout)
    return elements


def _panel_texts(body: object) -> list[str]:
    """Тексты панели инспектора рекурсивно (лог/чипы/граф — вложенные элементы)."""
    texts: list[str] = []

    def walk(element: object) -> None:
        for child in element.default_slot.children:  # type: ignore[attr-defined]
            text = getattr(child, "text", None)
            if text:
                texts.append(text)
            walk(child)

    walk(body)
    return texts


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


def test_login_page_auth_mode_has_password_form(api, tmp_path) -> None:
    """S54: в auth-режиме страница входа — нативная form-encoded POST на /auth/login.

    NiceGUI отдаёт DOM по websocket, поэтому SSR-HTML форму не содержит: проверяем
    дерево элементов страницы (тот же приём, что C1-регрессия диспетчеризации).
    """
    client, app, runtime = api
    auth_runtime = FrontendRuntime.from_parts(
        _settings(tmp_path, frontend_login_mode="auth", auth_provider="jwt")
    )
    app.state.runtime = auth_runtime
    nicegui_runtime = nicegui_app.state.runtime
    # Страницы NiceGUI читают рантайм из core.app, а не из FastAPI-приложения
    # (create_app связывает их одной ссылкой) — подменяем обе.
    nicegui_app.state.runtime = auth_runtime
    try:
        before = set(Client.instances)
        response = client.get("/login")
        assert response.status_code == 200
        page_client = next(c for cid, c in Client.instances.items() if cid not in before)
        elements = _layout_elements(page_client)
        forms = [el for el in elements if getattr(el, "tag", "") == "form"]
        assert forms, "форма входа должна быть на странице"
        assert forms[0].props.get("action") == "/auth/login"  # type: ignore[attr-defined]
        assert forms[0].props.get("method") == "post"  # type: ignore[attr-defined]
        names = {
            el.props.get("name")  # type: ignore[attr-defined]
            for el in elements
            if getattr(el, "tag", "") == "input"
        }
        assert {"username", "password"} <= names
    finally:
        app.state.runtime = runtime
        nicegui_app.state.runtime = nicegui_runtime


def test_login_sets_server_side_httponly_cookie(api) -> None:
    client, _, runtime = api
    response = client.get("/auth/dev?user=u_analyst", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/"
    cookie = response.headers["set-cookie"]
    assert frontend_common.COOKIE_SESSION in cookie
    assert "HttpOnly" in cookie
    assert "SameSite=lax" in cookie
    # Токен остался на сервере: в cookie только непрозрачный id.
    assert _ANALYST_TOKEN not in cookie
    sid = client.cookies.get(frontend_common.COOKIE_SESSION)
    assert runtime.session_user(sid) == "u_analyst"
    assert runtime.identity_token(session_id=sid, auth_cookie=None) == _ANALYST_TOKEN


def test_login_unknown_user_is_refused(api) -> None:
    client, _, runtime = api
    response = client.get("/auth/dev?user=ghost", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/login?error=user"
    assert frontend_common.COOKIE_SESSION not in client.cookies


def test_empty_dev_tokens_forbid_login(tmp_path) -> None:
    settings = _settings(tmp_path, agent_dev_tokens=SecretStr(""))
    runtime = FrontendRuntime.from_parts(settings)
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
    runtime = FrontendRuntime.from_parts(settings)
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
    runtime = FrontendRuntime.from_parts(settings)
    scope = {
        "type": "http",
        "method": "GET",
        "path": "/",
        "headers": [(b"cookie", b"custom_jwt=abc")],
        "app": SimpleNamespace(state=SimpleNamespace(runtime=runtime)),
    }
    assert frontend_common._auth_cookie(Request(scope)) == "abc"


def test_logout_revokes_session(api) -> None:
    client, _, runtime = api
    _login(client)
    sid = client.cookies.get(frontend_common.COOKIE_SESSION)
    response = client.get("/auth/logout", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/login"
    assert runtime.session_user(sid) is None
    assert client.get("/", follow_redirects=False).status_code == 303


# --- рендер исходов (Task 3/4: бизнес-язык, без имён таблиц) ---


def test_stage_text_known_and_unknown() -> None:
    assert stage_text("reason") == "Планирование действия"
    assert stage_text("custom_node") == "custom_node"


# --- дерево этапов (S58/feat-033, Task 1: чистые данные карты FSM) ---


def test_stage_order_covers_all_labeled_nodes() -> None:
    """Ось дерева — 15 содержательных узлов канона, без дублей и без пропусков."""
    assert len(STAGE_ORDER) == len(set(STAGE_ORDER))
    assert set(STAGE_ORDER) == set(STAGE_LABELS)
    assert STAGE_ORDER[0] == "resolve_access"
    assert STAGE_ORDER[-1] == "interpret"


def test_stage_rows_follow_fsm_order_and_states() -> None:
    rows = stage_rows(["resolve_access", "reason"], active="reason")
    assert [row.node for row in rows] == list(STAGE_ORDER)
    by_node = {row.node: row for row in rows}
    assert by_node["resolve_access"].state == STAGE_DONE
    assert by_node["reason"].state == STAGE_ACTIVE
    assert by_node["clarify"].state == STAGE_IDLE
    assert by_node["interpret"].state == STAGE_IDLE
    # Подписи — бизнес-этапы, а не имена узлов.
    assert by_node["reason"].label == "Планирование действия"


def test_stage_rows_unknown_node_is_kept_verbatim() -> None:
    rows = stage_rows(["custom_node"], active="custom_node")
    assert rows[-1].node == "custom_node"
    assert rows[-1].label == "custom_node"
    assert rows[-1].state == STAGE_ACTIVE


def test_stage_rows_marks_retry_escalation_and_fail() -> None:
    retry = stage_rows(
        ["act", "reason", "act", "reason"],
        active="reason",
    )
    retry_by_node = {row.node: row for row in retry}
    assert retry_by_node["reason"].state == STAGE_RETRY
    assert retry_by_node["act"].state == STAGE_RETRY

    escalated = {row.node: row for row in stage_rows(["clarify"], active="clarify")}
    # clarify исполняется классификатором в каждом прогоне: визит — не пауза.
    assert escalated["clarify"].state == STAGE_ACTIVE
    paused = {row.node: row for row in stage_rows(["clarify"], escalated="clarify")}
    assert paused["clarify"].state == STAGE_ESCALATED

    failed = {row.node: row for row in stage_rows(["reason"], failed="reason")}
    assert failed["reason"].state == STAGE_FAIL

    # Провал — только терминальные отказы; бизнес-исходы degrade/short_circuit — нет.
    assert {"fail", "rejected", "budget_stop", "clarification"} <= FAILED_OUTCOMES
    assert not {"done", "degrade", "short_circuit"} & FAILED_OUTCOMES


def test_escalation_and_retry_labels_are_fixed_business_texts() -> None:
    assert RETRY_ARC_LABEL and "SQL" not in RETRY_ARC_LABEL
    assert ESCALATION_LABEL and "пользовател" in ESCALATION_LABEL


def test_duration_text() -> None:
    assert duration_text(None) == "—"
    assert duration_text(1.234) == "1.2 с"
    assert duration_text(0.0) == "0.0 с"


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


def test_answer_blocks_render_dict_assumptions_as_text() -> None:
    """BL-109: допущение-объект показывается текстом, без dict-repr."""
    answer = {
        "assumptions": [{"source": "user_answer", "text": "период — ноябрь 2025"}],
        "usage_notes": ["строка-пояснение"],
    }
    blocks = answer_blocks(answer)
    assert [block.kind for block in blocks] == ["assumptions", "usage_notes"]
    assert blocks[0].text == "период — ноябрь 2025"
    assert blocks[1].text == "строка-пояснение"
    assert "source" not in blocks[0].text


def test_contract_text_is_never_rendered_as_markup() -> None:
    """XSS-граница: JS только транспорт, данные контракта — только текст NiceGUI."""
    package = Path(frontend.__file__).parent
    modules = sorted(package.glob("frontend*.py"))
    assert len(modules) >= 4
    for module_path in modules:
        source = module_path.read_text(encoding="utf-8")
        for banned in ("ui.html(", "ui.markdown(", ".innerHTML", "v-html"):
            assert banned not in source, f"{banned} в {module_path.name}"
    # Транспорт обязан быть: события уходят в Python, а не строят DOM.
    script = frontend_common._stream_script()
    assert f"emitEvent({json.dumps(frontend_common.EVENT_AGENT)}" in script
    assert "__EVENT__" not in script and "__UNAVAILABLE__" not in script
    assert "fetch(url" in script


def test_stream_transport_substitutions_are_js_literals() -> None:
    """C-new ревью: подстановки — JS-литералы (имя/пути/сообщение в кавычках)."""
    script = frontend_common._stream_script()
    assert f"emitEvent({json.dumps(frontend_common.EVENT_AGENT)}, {{type: 'error'" in script
    assert f"agentStream({json.dumps(frontend_common.API_ASK_PATH)}, {{question" in script
    assert (
        f"agentStream({json.dumps(frontend_common.API_RESUME_PREFIX)} + encodeURIComponent"
        in script
    )
    # Сообщение — JSON-строка: проверка работает и там, где node недоступен (M4).
    unavailable = json.dumps(frontend_common.UPSTREAM_UNAVAILABLE_MESSAGE, ensure_ascii=False)
    assert f"payload: {{message: {unavailable}}}" in script
    # Шаблонные плейсхолдеры не должны просочиться ни в одном месте.
    for placeholder in ("__EVENT__", "__UNAVAILABLE__", "__ASK_PATH__", "__RESUME_PREFIX__"):
        assert placeholder not in script


def test_stream_transport_redirects_on_gateway_401() -> None:
    """401 двери (plain-text) — редирект на /login до разбора тела/общей ошибки."""
    script = frontend_common._stream_script()
    assert "window.location.assign('/login')" in script
    assert script.index("response.status === 401") < script.index("!response.ok")


def test_stream_transport_is_valid_javascript(tmp_path) -> None:
    """Скрипт транспорта — синтаксически валидный JS (node --check, если есть node)."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("node не установлен — проверяются только литералы подстановок")
    script_path = tmp_path / "stream.js"
    script_path.write_text(frontend_common._stream_script(), encoding="utf-8")
    completed = subprocess.run(  # noqa: S603 — фиксированный argv, путь из tmp_path
        [node, "--check", str(script_path)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr


def test_terminal_guard_in_stream_transport() -> None:
    """I2 ревью: обрыв потока без терминального кадра — событие error, не вечное ожидание."""
    script = frontend_common._stream_script()
    assert "let terminal = false" in script
    assert "if (!terminal)" in script
    # Сброс terminal в catch цикла чтения вернул бы затирание уже показанного result.
    read_loop = script.split("for (;;) {", 1)[1]
    catch_block = read_loop.split("} catch (error) {", 1)[1].split("} finally {", 1)[0]
    assert "terminal = false" not in catch_block
    # M8 ревью: парсер кадров терпит CRLF, а не только LF.
    assert r"/\r?\n\r?\n/" in script
    assert r"split(/\r?\n/)" in script


def test_fail_outcome_never_shows_error_message() -> None:
    """BL-075: `error.message` не показывается и для `fail` — только фолбэк.

    Продюсеры передают технический текст (`agent_api` — имя исключения),
    поэтому безопасного класса в allowlist не существует; проверяем реальный
    путь, а не синтетический `api_boundary_error`.
    """
    technical = {
        "class": "RuntimeError",
        "message": "шлюз LLM недоступен: SDK-ошибка шлюза: http://127.0.0.1:1234/v1",
    }
    assert outcome_text("fail", None, technical) == OUTCOME_FALLBACKS["fail"]
    assert outcome_text("fail", {"text": ""}, technical) == OUTCOME_FALLBACKS["fail"]
    assert outcome_text("fail", None, None) == OUTCOME_FALLBACKS["fail"]
    # bite: на до-фиксовом коде allowlist показывал message именно для этого
    # класса — регрессия ловит возврат удалённой ветки.
    boundary = {"class": "api_boundary_error", "message": "технический текст границы"}
    assert outcome_text("fail", None, boundary) == OUTCOME_FALLBACKS["fail"]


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


def test_expired_session_redirects_to_login(api) -> None:
    """Просроченная серверная сессия dev-режима — снова страница входа (S54: прокси нет)."""
    client, _, runtime = api
    clock = _FakeClock()
    runtime.sessions = SessionStore(ttl_s=10, clock=clock)
    _login(client)
    clock.now = 11.0
    response = client.get("/", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/login"


def test_secure_cookie_flag_comes_from_settings(api, tmp_path) -> None:
    """S58 Minor ревью: один механизм Secure-флага — FRONTEND_COOKIE_SECURE."""
    client, app, runtime = api
    secure_runtime = FrontendRuntime.from_parts(_settings(tmp_path, frontend_cookie_secure=True))
    app.state.runtime = secure_runtime
    try:
        response = client.get("/auth/dev?user=u_analyst", follow_redirects=False)
        assert response.status_code == 303
        assert "Secure" in response.headers["set-cookie"]
    finally:
        app.state.runtime = runtime


def test_logout_removes_both_cookies(api) -> None:
    client, _, runtime = api
    _login(client)
    response = client.get("/auth/logout", follow_redirects=False)
    cookies = response.headers.get_list("set-cookie")
    assert any("frontend_session=" in value for value in cookies)
    # Имя cookie токена — из Settings (S53, I-6 ревью), не литерал.
    assert any(f"{runtime.settings.auth_cookie_name}=" in value for value in cookies)


def test_agent_event_reaches_page_client(api) -> None:
    """C1 ревью: слушатель — на реальном клиенте страницы, событие доходит до рендера."""
    client, _, _ = api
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
        if listener.type == frontend_common.EVENT_AGENT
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
    page = frontend_agent._PAGE_UI[page_client.id]
    assert page.status.text == "Готово"
    assert page.result.default_slot.children, "результат должен отрендериться"


def test_agent_page_has_three_columns_tree_and_inspector(api) -> None:
    """S58 Task 1: дерево этапов слева, лента ответа в центре, инспектор справа."""
    client, _, _ = api
    _login(client)
    before = set(Client.instances)
    response = client.get("/")
    assert response.status_code == 200
    page_client = next(c for cid, c in Client.instances.items() if cid not in before)
    elements = _layout_elements(page_client)

    classes = [getattr(element, "classes", []) for element in elements]
    for column in ("run-tree", "run-main", "run-inspector"):
        assert sum(1 for item in classes if column in item) == 1, column
    stage_row_elements = [element for element in elements if "stage-row" in element.classes]
    assert len(stage_row_elements) == len(STAGE_ORDER), "строка на каждый узел карты FSM"
    ids = {element.props.get("id") for element in elements if getattr(element, "props", None)}
    assert "run-tree" in ids

    switch_texts = {element.text for element in elements if isinstance(element, ui.switch)}
    assert "Полный режим" in switch_texts
    assert {title for _, title in frontend_agent.INSPECTOR_SECTIONS} <= switch_texts

    # S59: каркас прототипа — точки на спайне, чип статуса, маршруты, счётчик дерева.
    assert sum(1 for item in classes if "stage-dot" in item) == len(STAGE_ORDER)
    assert sum(1 for item in classes if "chip-status" in item) == 1
    assert any("routes" in item for item in classes)
    route_texts = {element.text for element in elements if getattr(element, "text", None)}
    assert {"эскалация → пользователь", "цикл ReAct", "аварийный стоп"} <= route_texts
    assert f"0 / {len(STAGE_ORDER)}" in route_texts


def test_agent_page_consumes_step_frames(api) -> None:
    """S11013: дерево и панели питаются кадрами `build_step_event` (whitelist)."""
    _, _, page, dispatch = _open_page(api)

    def send(trace: Trace) -> None:
        frame = build_step_event(trace)
        assert frame is not None
        dispatch({"type": "step", "payload": frame})

    send(Trace(event=EVENT_GRAPH_NODE, payload={"node": "reason"}))
    send(
        Trace(
            event=EVENT_GRAPH_NODE_EXIT,
            payload={"node": "reason", "latency_ms": 812, "retry_count": 0, "exit_kind": "ok"},
        )
    )
    send(
        Trace(
            event=EVENT_SOLVE_STEP,
            payload={
                "node": "reason",
                "step": 2,
                "route": ROUTE_RETRY,
                "latency_ms": 100,
                "m1_failures": 2,
                "remaining_llm_calls": 7,
                "remaining_rub": 1.0,
            },
        )
    )
    send(
        Trace(
            event=EVENT_SOLVE_STEP,
            payload={
                "node": "act",
                "step": 2,
                "route": ROUTE_ACT,
                "tool": "inspect_schema",
                "latency_ms": 50,
                "remaining_llm_calls": 6,
                "remaining_rub": 0.9,
            },
        )
    )
    send(Trace(event=EVENT_LLM_COMPLETE, payload={"cost_rub": 0.5}))
    dispatch(
        {
            "type": "result",
            "payload": {
                "outcome": "done",
                "answer": {
                    "text": "ответ",
                    "cost_rub": 0.0123,
                    "usage_notes": ["employees.department_id → departments"],
                },
            },
        }
    )

    assert page.tree.rows["reason"].timing.text == "0.8 с"
    # S11013: attempt из solve.step (M1/SQL-повтор) — бейдж и цикл ReAct.
    assert page.tree.rows["reason"].badge.text == "повтор 2"
    assert page.tree.rows["reason"].badge.visible is True
    assert page.tree.rows["act"].detail.text == ROUTE_ACT
    assert ("act", ROUTE_ACT) in page.tree.decisions
    assert page.tree.cost_rub == 0.5
    assert any("Планирование действия" in line for line in page.tree.log_lines)
    decision_texts = _panel_texts(page.panels.bodies["decisions"])
    assert any("Исход: done" in line for line in decision_texts), decision_texts
    assert _panel_texts(page.panels.bodies["fields"]) == ["employees.department_id → departments"]
    assert page.cost_label.text == "0,0123 ₽"
    log_texts = _panel_texts(page.panels.bodies["log"])
    assert any("Планирование действия" in text for text in log_texts)
    assert any(re.fullmatch(r"\s*\d+,\d", text) for text in log_texts)  # секунды лога
    assert page.panels.counts["log"].text == str(len(page.tree.log_lines))
    assert page.status.text == "Готово"
    assert page.runline.text == "Прогон завершён"
    assert page.tree.route_counts[frontend_agent.ROUTE_CYCLE].count.text == "2"
    assert page.tree.route_counts[frontend_agent.ROUTE_ESCALATION].count.text == "0"
    assert page.tree.counter.text == f"1 / {len(STAGE_ORDER)}"


def test_demo_event_formats_all_contract_events() -> None:
    """S11033: демо-лента показывает действия по белому списку кадра `step`."""
    assert frontend_agent._demo_event("status", {"node": "reason"}) is None
    kind, text = frontend_agent._demo_event("step", {"node": "reason", "phase": "enter"})
    assert kind == frontend_agent.DEMO_ENTER
    assert text == "Планирование действия — вход в этап"
    kind, text = frontend_agent._demo_event(
        "step", {"node": "reason", "phase": "exit", "duration_ms": 812, "verdict": "ok"}
    )
    assert kind == frontend_agent.DEMO_EXIT
    assert text == "Планирование действия — выход · 0.8 с · вердикт ok"
    kind, text = frontend_agent._demo_event(
        "step",
        {
            "node": "act",
            "step": 2,
            "tool": "inspect_schema",
            "verdict": "act",
            "duration_ms": 50,
            "remaining_llm_calls": 6,
            "remaining_rub": 1.0,
        },
    )
    assert kind == frontend_agent.DEMO_TOOL
    assert text == (
        "шаг 2 · Выполнение инструмента · инструмент inspect_schema · "
        "маршрут act · 0.1 с · LLM осталось 6 · бюджет 1,0000 ₽"
    )
    kind, text = frontend_agent._demo_event(
        "step",
        {
            "node": "reason",
            "step": 2,
            "verdict": "retry",
            "attempt": 2,
            "error_class": "ValueError",
        },
    )
    assert kind == frontend_agent.DEMO_RETRY
    assert text == "шаг 2 · Планирование действия · маршрут retry · ошибка ValueError · повтор 2"
    kind, text = frontend_agent._demo_event("step", {"cost_rub": 0.5})
    assert kind == frontend_agent.DEMO_LLM
    assert text == "LLM-вызов · +0,5000 ₽"
    kind, text = frontend_agent._demo_event("clarify", {"question": "Уточнить?"})
    assert kind == frontend_agent.DEMO_CLARIFY
    assert "пауза" in text
    kind, text = frontend_agent._demo_event(
        "result",
        {
            "outcome": "done",
            "answer": {"cost_rub": 0.0123, "sql": "SELECT 1", "usage_notes": ["смысл"]},
        },
    )
    assert kind == frontend_agent.DEMO_DONE
    assert text == "исход: done · стоимость 0,0123 ₽ · ответ: SQL, смысл связей"
    kind, text = frontend_agent._demo_event("result", {"outcome": "fail"})
    assert kind == frontend_agent.DEMO_FAIL
    assert text == "исход: fail"
    kind, text = frontend_agent._demo_event("result", {"outcome": "degrade"})
    assert kind == frontend_agent.DEMO_RESULT
    assert text == "исход: degrade"
    kind, text = frontend_agent._demo_event("error", {"message": "сервис недоступен"})
    assert kind == frontend_agent.DEMO_ERROR
    assert text == "сервис недоступен"
    assert frontend_agent._demo_event("error", {}) == (
        frontend_agent.DEMO_ERROR,
        frontend_common.UPSTREAM_UNAVAILABLE_MESSAGE,
    )


def test_agent_demo_feed_tracks_all_run_events_and_resets(api) -> None:
    """S11033: лента собирает старт, шаги, инструмент, стоимость, паузу и итог."""
    _, page_client, page, dispatch = _open_page(api)
    with page_client.layout:
        page.start_run()
    dispatch({"type": "status", "payload": {"node": "reason"}})
    dispatch({"type": "step", "payload": {"node": "reason", "phase": "enter"}})
    dispatch(
        {
            "type": "step",
            "payload": {"node": "act", "step": 2, "tool": "inspect_schema", "verdict": "act"},
        }
    )
    dispatch(
        {
            "type": "step",
            "payload": {"node": "reason", "phase": "exit", "duration_ms": 812, "verdict": "ok"},
        }
    )
    dispatch({"type": "step", "payload": {"cost_rub": 0.5}})
    assert [kind for kind, _, _ in page.panels.demo_entries] == [
        frontend_agent.DEMO_START,
        frontend_agent.DEMO_ENTER,
        frontend_agent.DEMO_TOOL,
        frontend_agent.DEMO_EXIT,
        frontend_agent.DEMO_LLM,
    ]
    demo_texts = _panel_texts(page.panels.bodies[frontend_agent.DEMO_SECTION])
    assert "Планирование действия — вход в этап" in demo_texts
    assert "LLM-вызов · +0,5000 ₽" in demo_texts
    assert any("инструмент inspect_schema" in text for text in demo_texts)
    assert page.panels.counts[frontend_agent.DEMO_SECTION].text == "5"
    assert "status" not in [kind for kind, _, _ in page.panels.demo_entries]

    dispatch({"type": "clarify", "payload": {"thread_id": "t-1", "question": "Уточните?"}})
    with page_client.layout:
        page.resume_run("t-1", "ответ")
    dispatch({"type": "step", "payload": {"node": "reason", "phase": "enter"}})
    dispatch(
        {
            "type": "result",
            "payload": {
                "outcome": "done",
                "answer": {"text": "Готово", "cost_rub": 0.0123, "sql": "SELECT 1"},
            },
        }
    )
    kinds = [kind for kind, _, _ in page.panels.demo_entries]
    assert kinds[-4:] == [
        frontend_agent.DEMO_CLARIFY,
        frontend_agent.DEMO_RESUME,
        frontend_agent.DEMO_ENTER,
        frontend_agent.DEMO_DONE,
    ]
    result_entry = page.panels.demo_entries[-1][2]
    assert "исход: done" in result_entry and "0,0123 ₽" in result_entry and "SQL" in result_entry

    with page_client.layout:
        page.start_run()
    assert len(page.panels.demo_entries) == 1
    assert page.panels.demo_entries[0][0] == frontend_agent.DEMO_START
    assert page.panels.counts[frontend_agent.DEMO_SECTION].text == "1"
    assert "инструмент inspect_schema" not in _panel_texts(
        page.panels.bodies[frontend_agent.DEMO_SECTION]
    )


def test_agent_demo_toggle_default_off_and_persisted(api) -> None:
    """S11033: «Демо» выключен по умолчанию, включается чекбоксом и живёт в сессии."""
    client, _, runtime = api
    _, page_client, _, _ = _open_page(api)
    elements = _layout_elements(page_client)
    demo_panel = next(element for element in elements if "demo-panel" in element.classes)
    demo_switch = next(
        element for element in elements if isinstance(element, ui.switch) and element.text == "Демо"
    )
    full_switch = next(
        element
        for element in elements
        if isinstance(element, ui.switch) and element.text == "Полный режим"
    )
    assert demo_switch.value is False
    assert demo_panel.visible is False
    assert full_switch.value is False  # не все разделы включены, пока демо выкл.
    with page_client.layout:
        demo_switch.set_value(True)
    assert demo_panel.visible is True
    assert full_switch.value is True
    sid = client.cookies.get(frontend_common.COOKIE_SESSION)
    assert runtime.sessions.settings_for(sid) == {frontend_agent.DEMO_SECTION: True}
    with page_client.layout:
        demo_switch.set_value(False)
    assert demo_panel.visible is False
    assert full_switch.value is False
    assert runtime.sessions.settings_for(sid) == {frontend_agent.DEMO_SECTION: False}


def test_page_restores_demo_toggle_from_server_session(api) -> None:
    """S11033: F5 возвращает включённую демо-ленту из серверной сессии."""
    client, _, runtime = api
    sid = runtime.sessions.create(user_id="u_analyst", token=_ANALYST_TOKEN)
    runtime.sessions.set_setting(sid, frontend_agent.DEMO_SECTION, True)
    client.cookies.set(frontend_common.COOKIE_SESSION, sid)
    before = set(Client.instances)
    client.get("/")
    page_client = next(c for cid, c in Client.instances.items() if cid not in before)
    elements = _layout_elements(page_client)
    demo_switch = next(
        element for element in elements if isinstance(element, ui.switch) and element.text == "Демо"
    )
    demo_panel = next(element for element in elements if "demo-panel" in element.classes)
    assert demo_switch.value is True
    assert demo_panel.visible is True


def test_session_stores_view_settings() -> None:
    """S58 Task 3: переключатели живут в серверной сессии (TTL 8 ч)."""
    store = SessionStore(ttl_s=10)
    sid = store.create(user_id="u_analyst", token=_ANALYST_TOKEN)
    assert store.settings_for(sid) == {}
    store.set_setting(sid, "tree", False)
    store.set_setting(sid, "cost", True)
    assert store.settings_for(sid) == {"tree": False, "cost": True}
    assert store.settings_for("unknown") == {}
    store.set_setting("unknown", "tree", True)  # чужая сессия — без эффекта


def test_page_restores_settings_from_server_session(api) -> None:
    """S58 Task 3: F5 восстанавливает переключатели из сессии сервера."""
    client, _, runtime = api
    sid = runtime.sessions.create(user_id="u_analyst", token=_ANALYST_TOKEN)
    runtime.sessions.set_setting(sid, "tree", False)
    runtime.sessions.set_setting(sid, "cost", False)
    client.cookies.set(frontend_common.COOKIE_SESSION, sid)
    before = set(Client.instances)
    client.get("/")
    page_client = next(c for cid, c in Client.instances.items() if cid not in before)
    elements = _layout_elements(page_client)
    switch_values = {
        element.text: element.value for element in elements if isinstance(element, ui.switch)
    }
    assert switch_values["Дерево этапов"] is False
    assert switch_values["Стоимость"] is False
    assert switch_values["Лог"] is True
    assert switch_values["Полный режим"] is False
    page = frontend_agent._PAGE_UI[page_client.id]
    assert page.cost_label.visible is False


def test_auth_mode_lazily_creates_settings_session(api, tmp_path) -> None:
    """S58 ruling Q3: в auth-режиме сессия настроек создаётся на `/` по identity."""
    client, app, runtime = api
    auth_runtime = FrontendRuntime.from_parts(
        _settings(tmp_path, frontend_login_mode="auth", auth_provider="jwt")
    )
    app.state.runtime = auth_runtime
    nicegui_runtime = nicegui_app.state.runtime
    nicegui_app.state.runtime = auth_runtime
    try:
        client.cookies.set("auth_token", "jwt-cookie")
        response = client.get("/")
        assert response.status_code == 200
        assert frontend_common.COOKIE_SESSION in response.headers.get("set-cookie", "")
        sid = client.cookies.get(frontend_common.COOKIE_SESSION)
        session = auth_runtime.sessions.get(sid)
        assert session is not None
        assert session.token == ""  # токен не сохраняется (Q3)
        assert auth_runtime.sessions.settings_for(sid) == {}
        # Повторный запрос переиспользует ту же сессию, настройки переживают F5.
        auth_runtime.sessions.set_setting(sid, "tree", False)
        response = client.get("/")
        assert f"{frontend_common.COOKIE_SESSION}={sid}" not in response.headers.get(
            "set-cookie", ""
        )
        assert auth_runtime.sessions.settings_for(sid) == {"tree": False}
    finally:
        client.cookies.pop("auth_token", None)
        app.state.runtime = runtime
        nicegui_app.state.runtime = nicegui_runtime


def _open_page(api):
    """Открыть `/` залогиненным клиентом и вернуть (client, page, dispatch)."""
    client, _, _ = api
    _login(client)
    before = set(Client.instances)
    client.get("/")
    page_client = next(c for cid, c in Client.instances.items() if cid not in before)
    layout = page_client.layout
    listener = next(
        listener
        for listener in layout._event_listeners.values()  # noqa: SLF001 — шов диспетчеризации
        if listener.type == frontend_common.EVENT_AGENT
    )

    def dispatch(event: dict[str, object]) -> None:
        page_client.handle_event(
            {
                "id": layout.id,
                "listener_id": listener.id,
                "args": [json.dumps(event, ensure_ascii=False)],
            }
        )

    return client, page_client, frontend_agent._PAGE_UI[page_client.id], dispatch


def test_tree_marks_escalation_only_on_pause_and_resume_clears_it(api) -> None:
    """Important ревью: clarify исполняется всегда — escalated только по paused."""
    _, _, page, dispatch = _open_page(api)
    dispatch({"type": "step", "payload": {"node": "clarify", "phase": "enter"}})
    assert "state-active" in page.tree.rows["clarify"].row.classes
    dispatch({"type": "step", "payload": {"node": "clarify", "phase": "exit", "verdict": "paused"}})
    assert "state-escalated" in page.tree.rows["clarify"].row.classes
    assert page.tree.route_counts[frontend_agent.ROUTE_ESCALATION].count.text == "1"
    assert page.tree.route_counts[frontend_agent.ROUTE_STOP].count.text == "0"
    # Резюм: узел снова в работе, после ответа — done (не красная эскалация).
    dispatch({"type": "step", "payload": {"node": "clarify", "phase": "enter"}})
    assert "state-active" in page.tree.rows["clarify"].row.classes
    dispatch({"type": "step", "payload": {"node": "clarify", "phase": "exit", "verdict": "ok"}})
    assert "state-done" in page.tree.rows["clarify"].row.classes


def test_terminal_fail_marks_last_visited_node(api) -> None:
    """Important ревью: fail/rejected/budget_stop видны, хотя exit уже закрыл узел."""
    _, page_client, page, dispatch = _open_page(api)
    dispatch({"type": "step", "payload": {"node": "reason", "phase": "enter"}})
    dispatch({"type": "step", "payload": {"node": "reason", "phase": "exit", "verdict": "ok"}})
    dispatch(
        {
            "type": "result",
            "payload": {"outcome": "fail", "error": {"class": "LLMRequestError"}},
        }
    )
    assert "state-fail" in page.tree.rows["reason"].row.classes
    assert page.tree.route_counts[frontend_agent.ROUTE_STOP].count.text == "1"
    with page_client.layout:
        page.start_run()
    assert page.tree.route_counts[frontend_agent.ROUTE_STOP].count.text == "0"
    assert page.tree.route_counts[frontend_agent.ROUTE_ESCALATION].count.text == "0"
    assert page.tree.counter.text == f"0 / {len(STAGE_ORDER)}"


def test_start_run_clears_usage_notes_panel(api) -> None:
    """BL-083.3: result с usage_notes заполняет «Поля»; start_run снова пустой."""
    _, page_client, page, dispatch = _open_page(api)
    dispatch(
        {
            "type": "result",
            "payload": {
                "outcome": "done",
                "answer": {"text": "ответ", "usage_notes": ["orders → customers"]},
            },
        }
    )
    assert _panel_texts(page.panels.bodies["fields"]) == ["orders → customers"]
    with page_client.layout:
        page.start_run()
    assert _panel_texts(page.panels.bodies["fields"]) == ["—"]


def _collect(element: object) -> list[object]:
    found: list[object] = []

    def walk(node: object) -> None:
        for child in node.default_slot.children:  # type: ignore[attr-defined]
            found.append(child)
            walk(child)

    walk(element)
    return found


def test_log_counter_counts_all_lines_rendered_tail(api) -> None:
    """Minor ревью-3: счётчик лога — все строки, в панели — хвост max_log_lines."""
    _, _, page, dispatch = _open_page(api)
    for _ in range(15):
        dispatch({"type": "step", "payload": {"cost_rub": 0.01}})
    assert page.panels.counts["log"].text == "15"
    rendered = [text for text in _panel_texts(page.panels.bodies["log"]) if "₽" in text]
    assert len(rendered) == page.panels.max_log_lines


def test_cycle_counter_from_real_runner_events(api, tmp_path: Path) -> None:
    """S11013 Important: цикл ReAct/«повтор N» из реальных событий раннера."""
    llm = ScriptedLLM(
        [
            text_response("нет действия"),
            tool_response("validate_sql", {"sql": "SELECT id FROM orders"}),
            tool_response("execute_query", {"sql": "SELECT id FROM orders"}),
            tool_response("finish", {"summary": "Заказы найдены."}),
        ]
    )
    tracer = RecordingTracer()
    runtime = build_target_fsm(
        settings=_settings(tmp_path),
        permission_store=FakePermissionStore(),
        snapshot_store=FakeSnapshotStore(make_schema_snapshot()),
        vector_store=FakeVectorStore(),
        graph_store=FakeGraphStore(),
        executor=FakeExecutor(),
        llm=llm,
        tracer=tracer,
        checkpointer=MemorySaver(),
    )
    result = runtime.app.invoke(
        initial_state("Сколько заказов?", "analyst", trace_id="trace-ui"),
        config={"configurable": {"thread_id": "thread-ui"}, "recursion_limit": 60},
    )
    assert result["outcome"] == "done"
    frames = [frame for event in tracer.events if (frame := build_step_event(event)) is not None]
    assert any(frame.get("attempt") for frame in frames)

    _, _, page, dispatch = _open_page(api)
    for frame in frames:
        dispatch({"type": "step", "payload": frame})

    assert page.tree.route_counts[frontend_agent.ROUTE_CYCLE].count.text == "1"
    assert page.tree.rows["reason"].badge.text == "повтор 1"
    assert page.tree.rows["reason"].badge.visible is True
    assert any(node == "reason" for node, _verdict in page.tree.decisions)


def test_answer_blocks_keep_line_breaks(api) -> None:
    """Important ревью: допущения/смысл связей не схлопываются в одну строку."""
    _, _, page, dispatch = _open_page(api)
    dispatch(
        {
            "type": "result",
            "payload": {
                "outcome": "done",
                "answer": {
                    "text": "ответ",
                    "assumptions": ["первое", "второе"],
                    "usage_notes": ["orders → order_items"],
                },
            },
        }
    )
    labels = [
        node for node in _collect(page.result) if getattr(node, "text", None) and "\n" in node.text
    ]
    assert labels, "многострочные блоки должны рендериться"
    assert all("whitespace-pre-wrap" in label.classes for label in labels)


@pytest.mark.parametrize("outcome", sorted(FAILED_OUTCOMES))
def test_failed_outcome_uses_error_chip(api, outcome: str) -> None:
    """Important ревью-2: любой терминальный отказ — чип «Ошибка», не «Готово»."""
    _, _, page, dispatch = _open_page(api)
    dispatch({"type": "result", "payload": {"outcome": outcome, "error": {"class": "X"}}})
    assert page.status.text == "Ошибка"
    assert page.chip.props.get("data-status") == "fail"


def test_resume_uses_short_chip_and_runline(api) -> None:
    """Important ревью-2: путь resume не кладёт длинную фразу в чип."""
    _, page_client, page, _ = _open_page(api)
    with page_client.layout:
        page.resume_run("thread-1", "ответ")
    assert page.status.text == "Выполняется"
    assert page.chip.props.get("data-status") == "run"
    assert "Ответ отправлен" in page.runline.text


def test_cost_section_wraps_answer_foot_and_hides_shell(api) -> None:
    """Important ревью-2: hide-cost прячет и топбар, и стоимость карточки."""
    _, page_client, page, dispatch = _open_page(api)
    dispatch(
        {
            "type": "result",
            "payload": {"outcome": "done", "answer": {"text": "ответ", "cost_rub": 0.5}},
        }
    )
    foot = [node for node in _collect(page.result) if "cost-inline" in node.classes]
    assert foot, "стоимость карточки должна быть внутри .cost-inline"
    cost_switch = next(
        switch
        for switch in _collect(page_client.layout)
        if isinstance(switch, ui.switch) and switch.text == "Стоимость"
    )
    with page_client.layout:
        cost_switch.set_value(False)
    shell = next(node for node in _collect(page_client.layout) if node.props.get("id") == "ac")
    assert "hide-cost" in shell.classes


def test_switch_persists_setting_in_server_session(api) -> None:
    """Minor ревью: путь switch → SessionStore.set_setting + индикатор режима."""
    client, page_client, _, _ = _open_page(api)
    _, _, runtime = api
    sid = client.cookies.get(frontend_common.COOKIE_SESSION)
    elements = _layout_elements(page_client)
    tree_switch = next(
        element
        for element in elements
        if isinstance(element, ui.switch) and element.text == "Дерево этапов"
    )
    full_switch = next(
        element
        for element in elements
        if isinstance(element, ui.switch) and element.text == "Полный режим"
    )
    with page_client.layout:
        tree_switch.set_value(False)
    assert runtime.sessions.settings_for(sid) == {"tree": False}
    tree_col = next(element for element in elements if "run-tree" in element.classes)
    assert tree_col.visible is False
    shell = next(element for element in elements if element.props.get("id") == "ac")
    assert "hide-tree" in shell.classes
    assert full_switch.value is False  # индикатор синхронизирован с индивидуальными
    with page_client.layout:
        tree_switch.set_value(True)
    assert "hide-tree" not in shell.classes


def test_page_state_survives_reconnect_and_clears_on_delete(api) -> None:
    """I1 ревью: реконнект (disconnect) не теряет состояние; удаление клиента — чистит."""
    client, _, _ = api
    _login(client)
    before = set(Client.instances)
    client.get("/")
    page_client = next(c for cid, c in Client.instances.items() if cid not in before)
    assert page_client.id in frontend_agent._PAGE_UI

    for handler in list(page_client.disconnect_handlers):
        page_client.safe_invoke(handler)
    assert page_client.id in frontend_agent._PAGE_UI, (
        "реконнект не должен терять состояние страницы"
    )

    for handler in list(page_client.delete_handlers):
        page_client.safe_invoke(handler)
    assert page_client.id not in frontend_agent._PAGE_UI


# --- /admin: каркас админ-контура (S11025) ---


def test_admin_requires_login_redirect(api) -> None:
    client, *_ = api
    response = client.get("/admin", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/login"


def test_admin_page_renders_skeleton_for_identified_user(api) -> None:
    """Идентифицированный пользователь получает каркас; доступ решает API-whoami."""
    client, _, _ = api
    _login(client)
    before = set(Client.instances)
    response = client.get("/admin")
    assert response.status_code == 200
    page_client = next(c for cid, c in Client.instances.items() if cid not in before)
    elements = _layout_elements(page_client)
    texts = [text for el in elements if (text := getattr(el, "text", None))]
    assert frontend_admin.ADMIN_TITLE in texts
    assert frontend_admin.ADMIN_CHECKING_MESSAGE in texts
    for section in frontend_admin.ADMIN_SECTIONS:
        assert section in texts, f"раздел-заглушка «{section}» не отрисован"
    assert page_client.id in frontend_admin._ADMIN_UI


def test_admin_field_css_leaves_room_for_floating_label() -> None:
    """Регрессия: сжатие control/обнуление padding-top native кладёт label на значение."""
    style = frontend_admin._ADMIN_STYLE
    field_rules = style[
        style.index("#ac .admin-field .q-field__control") : style.index("#ac .admin-table-wrap")
    ]
    assert "height:" not in field_rules
    assert "padding-top:" not in field_rules
    assert "padding-bottom:" not in field_rules


def test_admin_sections_navigation_shows_one_panel_at_a_time(api) -> None:
    """S11033: разделы админки переключаются навигацией; видимый — ровно один."""
    client, _, _ = api
    _login(client)
    before = set(Client.instances)
    response = client.get("/admin")
    assert response.status_code == 200
    page_client = next(c for cid, c in Client.instances.items() if cid not in before)
    page = frontend_admin._ADMIN_UI[page_client.id]
    assert set(page.panels) == set(frontend_admin.ADMIN_SECTIONS)
    assert len(page.section_buttons) == len(frontend_admin.ADMIN_SECTIONS)
    assert {name for name, panel in page.panels.items() if panel.visible} == {
        frontend_admin.ADMIN_SECTIONS[0]
    }
    button = dict(page.section_buttons)[frontend_admin.ADMIN_RELATIONSHIPS_SECTION]
    click = next(
        listener
        for listener in button._event_listeners.values()  # noqa: SLF001 — шов диспетчеризации NiceGUI
        if listener.type == "click"
    )
    page_client.handle_event({"id": button.id, "listener_id": click.id, "args": []})
    assert {name for name, panel in page.panels.items() if panel.visible} == {
        frontend_admin.ADMIN_RELATIONSHIPS_SECTION
    }
    active = [name for name, btn in page.section_buttons if "active" in btn.classes]
    assert active == [frontend_admin.ADMIN_RELATIONSHIPS_SECTION]
    assert button.props.get("aria-current") == "page"
    assert all(
        btn.props.get("aria-current") is None
        for name, btn in page.section_buttons
        if name != frontend_admin.ADMIN_RELATIONSHIPS_SECTION
    )


class _FakeElement:
    def __init__(self) -> None:
        self.text: str | None = None
        self.visible: bool | None = None
        self.value: str | None = None

    def set_text(self, value: str) -> None:
        self.text = value

    def set_visibility(self, value: bool) -> None:
        self.visible = value

    def set_value(self, value: str) -> None:
        self.value = value


def test_admin_ui_switches_forbidden_and_admin_views() -> None:
    status = _FakeElement()
    sections = _FakeElement()
    page = frontend_admin._AdminUi(status=status, sections=sections)

    page.show_forbidden()
    assert status.text == frontend_admin.ADMIN_FORBIDDEN_MESSAGE
    assert status.visible is True
    assert sections.visible is False

    page.show_unavailable()
    assert status.text == frontend_admin.ADMIN_UNAVAILABLE_MESSAGE
    assert status.visible is True
    assert sections.visible is False

    page.show_admin()
    assert status.visible is False
    assert sections.visible is True


def test_admin_script_transport_literals() -> None:
    """JS-транспорт админки: пути/события — JS-литералы, CSRF-заголовок, без DOM."""
    script = frontend_admin._admin_script()
    assert f"fetch({json.dumps(frontend_admin.API_ADMIN_WHOAMI_PATH)}" in script
    assert f"emitEvent({json.dumps(frontend_admin.EVENT_ADMIN_WHOAMI)}" in script
    assert json.dumps(frontend_admin.API_ADMIN_USERS_PATH) in script
    assert json.dumps(frontend_admin.API_ADMIN_ROLES_PATH) in script
    assert json.dumps(frontend_admin.API_ADMIN_PERMISSIONS_PATH) in script
    assert json.dumps(frontend_admin.EVENT_ADMIN_RESULT) in script
    assert json.dumps(ADMIN_CSRF_HEADER) in script
    assert json.dumps(ADMIN_CSRF_VALUE) in script
    assert "adminDeactivateUser" in script and "adminLoadData" in script
    assert "adminLoadPermissions" in script
    assert "adminSavePermission" in script and "adminDeletePermission" in script
    assert "window.location.assign('/login')" in script
    assert f"response.status === {frontend_admin.HTTP_UNAUTHORIZED}" in script
    set_active_fn = script[script.index("async function adminSetActive") :]
    set_active_fn = set_active_fn[: set_active_fn.index("\n}") + 2]
    assert "adminDeactivateUser(userId)" in set_active_fn
    assert "set_active" not in set_active_fn
    assert "adminEmitResult('activate'" in set_active_fn
    deactivate_fn = script[script.index("async function adminDeactivateUser") :]
    deactivate_fn = deactivate_fn[: deactivate_fn.index("\n}") + 2]
    fail_pos = deactivate_fn.index("cleared.status < 200")
    active_pos = deactivate_fn.index("activePath")
    assert deactivate_fn.index("DELETE") < fail_pos < active_pos
    assert "return;" in deactivate_fn[fail_pos:active_pos]
    for placeholder in (
        "__EVENT__",
        "__RESULT_EVENT__",
        "__WHOAMI_PATH__",
        "__USERS_PATH__",
        "__ROLES_PATH__",
        "__PERMISSIONS_PATH__",
        "__API_USERS_PREFIX__",
        "__AUTH_USERS_PREFIX__",
        "__CSRF_HEADER__",
        "__CSRF_VALUE__",
        "__UNAUTHORIZED__",
        "__NETWORK_ERROR_STATUS__",
        "__HTTP_OK__",
    ):
        assert placeholder not in script


def test_admin_load_data_chain_script() -> None:
    """BL-118: adminLoadData опирается на return adminLoadUsers и грузит роли каждого."""
    script = frontend_admin._admin_script()
    users_fn = script[script.index("async function adminLoadUsers") :]
    users_fn = users_fn[: users_fn.index("\n}") + 2]
    assert "return result;" in users_fn
    data_fn = script[script.index("async function adminLoadData") :]
    data_fn = data_fn[: data_fn.index("\n}") + 2]
    assert "await adminLoadUsers()" in data_fn
    assert "adminLoadUserRoles(user.user_id)" in data_fn


def test_admin_roles_update_preserves_user_role_selection(monkeypatch) -> None:
    """BL-120: загрузка ролей обновляет опции селектов без пересборки карточек."""

    class _Select:
        def __init__(self) -> None:
            self.options: list[str] = []
            self.value = "analyst"

        def set_options(self, options: list[str]) -> None:
            self.options = list(options)

    page = frontend_admin._AdminUi(status=_FakeElement(), sections=_FakeElement())
    page.users = [{"user_id": "u_1", "is_active": True, "is_admin": False}]
    select = _Select()
    page.user_role_selects = [select]
    rebuilds: list[bool] = []
    monkeypatch.setattr(
        frontend_admin._AdminUi, "_rebuild_users", lambda self: rebuilds.append(True)
    )
    page.handle_result(
        {
            "kind": "roles",
            "status": frontend_admin.ADMIN_HTTP_OK,
            "data": {"roles": ["hr_viewer", "analyst"]},
        }
    )
    assert select.options == ["analyst", "hr_viewer"]
    assert select.value == "analyst"
    assert rebuilds == []


def test_admin_whoami_event_switches_page_via_real_client(api) -> None:
    """Ревью I3: событие admin_whoami доходит до `_on_admin_whoami` через NiceGUI."""
    client, _, _ = api
    _login(client)
    before = set(Client.instances)
    response = client.get("/admin")
    assert response.status_code == 200
    page_client = next(c for cid, c in Client.instances.items() if cid not in before)
    layout = page_client.layout
    listeners = [
        listener
        for listener in layout._event_listeners.values()  # noqa: SLF001 — шов диспетчеризации NiceGUI
        if listener.type == frontend_admin.EVENT_ADMIN_WHOAMI
    ]
    assert listeners, "admin_whoami должен быть зарегистрирован на клиенте страницы"
    page = frontend_admin._ADMIN_UI[page_client.id]

    def send(status: int) -> None:
        page_client.handle_event(
            {
                "id": layout.id,
                "listener_id": listeners[0].id,
                "args": [json.dumps({"status": status})],
            }
        )

    send(frontend_admin.ADMIN_HTTP_FORBIDDEN)
    assert page.status.text == frontend_admin.ADMIN_FORBIDDEN_MESSAGE
    assert page.status.visible is True
    assert page.sections.visible is False

    send(frontend_admin.ADMIN_HTTP_OK)
    assert page.status.visible is False
    assert page.sections.visible is True

    for status in (503, frontend_admin.ADMIN_NETWORK_ERROR_STATUS):
        send(status)
        assert page.status.text == frontend_admin.ADMIN_UNAVAILABLE_MESSAGE
        assert page.status.visible is True
        assert page.sections.visible is False


def test_admin_result_event_renders_users_as_text_only(api) -> None:
    """S11026: список пользователей и ошибки рендерятся текстом (XSS-граница)."""
    client, _, _ = api
    _login(client)
    before = set(Client.instances)
    response = client.get("/admin")
    assert response.status_code == 200
    page_client = next(c for cid, c in Client.instances.items() if cid not in before)
    layout = page_client.layout
    listeners = [
        listener
        for listener in layout._event_listeners.values()  # noqa: SLF001 — шов диспетчеризации NiceGUI
        if listener.type == frontend_admin.EVENT_ADMIN_RESULT
    ]
    assert listeners, "admin_result должен быть зарегистрирован на клиенте страницы"
    page = frontend_admin._ADMIN_UI[page_client.id]
    malicious = "<img src=x onerror=alert(1)>"

    def send(payload: dict[str, object]) -> None:
        page_client.handle_event(
            {
                "id": layout.id,
                "listener_id": listeners[0].id,
                "args": [json.dumps(payload, ensure_ascii=False)],
            }
        )

    send(
        {
            "kind": "users",
            "status": frontend_admin.ADMIN_HTTP_OK,
            "data": {"users": [{"user_id": malicious, "is_active": True}]},
        }
    )
    elements = _layout_elements(page_client)
    texts = [text for el in elements if isinstance(text := getattr(el, "text", None), str)]
    assert malicious in texts
    assert page.users == [{"user_id": malicious, "is_active": True, "is_admin": False}]
    assert not any(getattr(el, "tag", None) == "img" for el in elements)
    tags = {getattr(el, "tag", None) for el in elements}
    assert {"table", "thead", "tbody", "tr", "td"} <= tags

    send(
        {
            "kind": "deactivate",
            "status": 409,
            "data": {
                "code": "last_admin",
                "message": "нельзя деактивировать последнего администратора",
            },
        }
    )
    assert page.message.text == "нельзя деактивировать последнего администратора"
    assert page.message.visible is True

    send({"kind": "deactivate", "status": frontend_admin.ADMIN_NETWORK_ERROR_STATUS, "data": None})
    assert page.message.text == frontend_admin.ADMIN_UNAVAILABLE_MESSAGE


def test_admin_ui_blocks_last_admin_before_clearing_roles(monkeypatch) -> None:
    """S11026 review: последнего админа нельзя деактивировать до снятия ролей."""
    calls: list[tuple[str, tuple[object, ...]]] = []
    monkeypatch.setattr(frontend_admin, "_admin_run_js", lambda fn, *args: calls.append((fn, args)))
    page = frontend_admin._AdminUi(
        status=_FakeElement(),
        sections=_FakeElement(),
        message=_FakeElement(),
    )
    page.handle_result(
        {
            "kind": "users",
            "status": frontend_admin.ADMIN_HTTP_OK,
            "data": {
                "users": [
                    {"user_id": "u_admin", "is_active": True, "is_admin": True},
                    {"user_id": "u_analyst", "is_active": True, "is_admin": False},
                ]
            },
        }
    )
    page._deactivate_user("u_admin")
    assert calls == []
    assert page.message.text == frontend_admin.ADMIN_LAST_ADMIN_BLOCKED_MESSAGE

    page._deactivate_user("u_analyst")
    assert calls == [("adminDeactivateUser", ("u_analyst",))]
    calls.clear()

    page.handle_result(
        {
            "kind": "users",
            "status": frontend_admin.ADMIN_HTTP_OK,
            "data": {
                "users": [
                    {"user_id": "u_admin", "is_active": True, "is_admin": True},
                    {"user_id": "u_admin2", "is_active": True, "is_admin": True},
                    {"user_id": "u_analyst", "is_active": True, "is_admin": False},
                ]
            },
        }
    )
    page._deactivate_user("u_admin")
    assert calls == [("adminDeactivateUser", ("u_admin",))]


def test_admin_permissions_ui_renders_text_and_handlers(api, monkeypatch) -> None:
    """S11027: матрица прав рендерится текстом; форма/кнопки валидируют ввод."""
    client, _, _ = api
    _login(client)
    before = set(Client.instances)
    response = client.get("/admin")
    assert response.status_code == 200
    page_client = next(c for cid, c in Client.instances.items() if cid not in before)
    layout = page_client.layout
    listeners = [
        listener
        for listener in layout._event_listeners.values()  # noqa: SLF001 — шов диспетчеризации NiceGUI
        if listener.type == frontend_admin.EVENT_ADMIN_RESULT
    ]
    assert listeners, "admin_result должен быть зарегистрирован на клиенте страницы"
    page = frontend_admin._ADMIN_UI[page_client.id]
    malicious = "<img src=x onerror=alert(1)>"

    def send(payload: dict[str, object]) -> None:
        page_client.handle_event(
            {
                "id": layout.id,
                "listener_id": listeners[0].id,
                "args": [json.dumps(payload, ensure_ascii=False)],
            }
        )

    send(
        {
            "kind": "roles",
            "status": frontend_admin.ADMIN_HTTP_OK,
            "data": {"roles": ["analyst", "hr_viewer"]},
        }
    )
    assert page.permission_role.options == ["analyst", "hr_viewer"]
    send(
        {
            "kind": "permissions",
            "status": frontend_admin.ADMIN_HTTP_OK,
            "data": {
                "permissions": [
                    {
                        "role": "analyst",
                        "table_name": malicious,
                        "columns": "id,name",
                        "updated_by": "u_admin",
                        "updated_at": "2026-12-24T12:00:00+00:00",
                    }
                ]
            },
        }
    )
    elements = _layout_elements(page_client)
    texts = [text for el in elements if isinstance(text := getattr(el, "text", None), str)]
    assert any(malicious in text for text in texts)
    assert page.permissions == [
        {
            "role": "analyst",
            "table_name": malicious,
            "columns": "id,name",
            "updated_by": "u_admin",
            "updated_at": "2026-12-24T12:00:00+00:00",
        }
    ]
    assert not any(getattr(el, "tag", None) == "img" for el in elements)

    calls: list[tuple[str, tuple[object, ...]]] = []
    monkeypatch.setattr(frontend_admin, "_admin_run_js", lambda fn, *args: calls.append((fn, args)))
    page._save_permission()
    assert calls == []
    assert page.permissions_message.text == frontend_admin.ADMIN_PERMISSION_FIELDS_REQUIRED_MESSAGE
    page.permission_role.value = "analyst"
    page.permission_table.value = "orders"
    page.permission_columns.value = "id,name"
    page._save_permission()
    assert calls == [("adminSavePermission", ("analyst", "orders", "id,name"))]
    calls.clear()
    page._delete_permission("analyst", "orders")
    assert calls == [("adminDeletePermission", ("analyst", "orders"))]
    page._edit_permission("hr_viewer", "employees", "*")
    assert (
        page.permission_role.value,
        page.permission_table.value,
        page.permission_columns.value,
    ) == ("hr_viewer", "employees", "*")

    message = _FakeElement()
    page.permissions_message = message
    assert (
        page.handle_result(
            {"kind": "permission_save", "status": frontend_admin.ADMIN_HTTP_OK, "data": {}}
        )
        == "adminLoadRoles(); adminLoadPermissions()"
    )
    assert message.text == frontend_admin.ADMIN_PERMISSION_SAVED_MESSAGE
    assert (
        page.handle_result(
            {
                "kind": "permission_delete",
                "status": 422,
                "data": {"code": "validation_error", "message": "ошибка права"},
            }
        )
        == "adminLoadRoles(); adminLoadPermissions()"
    )
    assert message.text == "ошибка права"


def test_admin_ui_handle_result_roles_and_mutations() -> None:
    """S11026 review: успешные мутации/роли, сохранение None и перезагрузка."""
    message = _FakeElement()
    password = _FakeElement()
    password.value = "secret"
    page = frontend_admin._AdminUi(
        status=_FakeElement(),
        sections=_FakeElement(),
        message=message,
        create_password=password,
    )
    assert (
        page.handle_result(
            {"kind": "roles", "status": frontend_admin.ADMIN_HTTP_OK, "data": {"roles": ["b", "a"]}}
        )
        is None
    )
    assert page.roles == ["a", "b"]
    page.handle_result(
        {
            "kind": "users",
            "status": frontend_admin.ADMIN_HTTP_OK,
            "data": {
                "users": [
                    {"user_id": "u_1", "is_active": True, "is_admin": True},
                    {"user_id": "u_2", "is_active": True, "is_admin": False},
                ]
            },
        }
    )
    assert page.user_roles == {"u_1": None, "u_2": None}
    page.handle_result(
        {
            "kind": "user_roles",
            "status": frontend_admin.ADMIN_HTTP_OK,
            "user_id": "u_1",
            "data": {"roles": ["analyst"]},
        }
    )
    assert page.user_roles == {"u_1": ["analyst"], "u_2": None}

    for kind, expected in (
        ("create_user", frontend_admin.ADMIN_USER_CREATED_MESSAGE),
        ("reset_password", frontend_admin.ADMIN_PASSWORD_RESET_MESSAGE),
        ("deactivate", frontend_admin.ADMIN_DEACTIVATED_MESSAGE),
        ("activate", frontend_admin.ADMIN_ACTIVATED_MESSAGE),
        ("assign_role", frontend_admin.ADMIN_OPERATION_OK_MESSAGE),
        ("unassign_role", frontend_admin.ADMIN_OPERATION_OK_MESSAGE),
    ):
        assert page.handle_result(
            {"kind": kind, "status": frontend_admin.ADMIN_HTTP_OK, "data": {"user_id": "u_1"}}
        ) == ("adminLoadData()"), kind
        assert page.message.text == expected, kind
        assert page.handle_result({"kind": kind, "status": 500, "data": None}) == (
            "adminLoadData()"
        )

    page.handle_result(
        {"kind": "create_user", "status": frontend_admin.ADMIN_HTTP_OK, "data": {"user_id": "u_1"}}
    )
    assert password.value == ""
    assert page.handle_result(
        {
            "kind": "deactivate",
            "status": 409,
            "data": {"code": "last_admin", "message": "нельзя деактивировать админа"},
        }
    ) == ("adminLoadData()")
    assert message.text == "нельзя деактивировать админа"


# --- /admin: каталог, схема и refresh-job (S11028) ---


def test_admin_catalog_script_transport_literals() -> None:
    script = frontend_admin._admin_script()
    for literal in (
        frontend_admin.API_ADMIN_CATALOG_PATH,
        frontend_admin.API_ADMIN_SCHEMA_STATUS_PATH,
        frontend_admin.API_ADMIN_REFRESH_PATH,
        frontend_admin.API_ADMIN_REFRESH_JOBS_PATH,
    ):
        assert json.dumps(literal) in script
    for function in (
        "adminLoadCatalog",
        "adminLoadSchemaStatus",
        "adminLoadRefreshJobs",
        "adminSaveCatalog",
        "adminAddCatalog",
        "adminDeleteCatalog",
        "adminStartRefresh",
        "adminPollRefresh",
    ):
        assert f"function {function}" in script
    assert "setTimeout(function()" in script
    assert str(frontend_admin.ADMIN_REFRESH_POLL_MS) in script
    for placeholder in (
        "__CATALOG_PATH__",
        "__SCHEMA_STATUS_PATH__",
        "__REFRESH_PATH__",
        "__REFRESH_JOBS_PATH__",
        "__POLL_MS__",
    ):
        assert placeholder not in script


def test_admin_catalog_ui_renders_text_and_handlers(api, monkeypatch) -> None:
    """S11028: каталог/схема рендерятся текстом (XSS-граница); формы/кнопки."""
    client, _, _ = api
    _login(client)
    before = set(Client.instances)
    response = client.get("/admin")
    assert response.status_code == 200
    page_client = next(c for cid, c in Client.instances.items() if cid not in before)
    layout = page_client.layout
    listeners = [
        listener
        for listener in layout._event_listeners.values()  # noqa: SLF001 — шов диспетчеризации NiceGUI
        if listener.type == frontend_admin.EVENT_ADMIN_RESULT
    ]
    assert listeners, "admin_result должен быть зарегистрирован на клиенте страницы"
    page = frontend_admin._ADMIN_UI[page_client.id]
    malicious = "<img src=x onerror=alert(1)>"

    def send(payload: dict[str, object]) -> None:
        page_client.handle_event(
            {
                "id": layout.id,
                "listener_id": listeners[0].id,
                "args": [json.dumps(payload, ensure_ascii=False)],
            }
        )

    send(
        {
            "kind": "catalog",
            "status": frontend_admin.ADMIN_HTTP_OK,
            "data": {
                "tables": [
                    {
                        "table_name": malicious,
                        "in_snapshot": True,
                        "in_catalog": True,
                        "snapshot_description": malicious,
                        "columns": [
                            {
                                "name": malicious,
                                "data_type": "integer",
                                "nullable": False,
                                "description": malicious,
                            }
                        ],
                        "metadata": {
                            "table_name": malicious,
                            "ds_id": "pg",
                            "protocol": "sql",
                            "display_name": malicious,
                            "description": malicious,
                            "aliases": [malicious],
                        },
                    },
                    {
                        "table_name": "invoices",
                        "in_snapshot": True,
                        "in_catalog": False,
                        "snapshot_description": None,
                        "columns": [],
                        "metadata": None,
                    },
                ],
                "snapshot_present": True,
                "revision_hash": "rev-1",
                "taken_at": "2026-12-24T12:00:00+00:00",
            },
        }
    )
    send(
        {
            "kind": "schema_status",
            "status": frontend_admin.ADMIN_HTTP_OK,
            "data": {
                "status": "stale",
                "fresh": False,
                "snapshot_revision_hash": "rev-1",
                "live_revision_hash": "rev-2",
                "tables_count": 2,
                "columns_count": 3,
                "taken_at": "2026-12-24T12:00:00+00:00",
                "live_error": None,
                "last_job": {
                    "job_id": 7,
                    "status": "running",
                    "steps": [
                        {"name": "ingest_schema_snapshot", "status": "done", "detail": "таблиц: 7"},
                        {"name": "index_knowledge", "status": "running", "detail": None},
                    ],
                    "error": None,
                    "started_by": "u_admin",
                    "started_at": "2026-12-24T12:00:00+00:00",
                    "finished_at": None,
                    "rerun_requested": True,
                },
            },
        }
    )
    elements = _layout_elements(page_client)
    texts = [text for el in elements if isinstance(text := getattr(el, "text", None), str)]
    assert any(malicious in text for text in texts)
    assert not any(getattr(el, "tag", None) == "img" for el in elements)
    assert {"table", "thead", "tbody", "tr", "td"} <= {getattr(el, "tag", None) for el in elements}
    assert len(page.catalog_tables) == 2
    assert page.catalog_tables[1] == {
        "table_name": "invoices",
        "in_snapshot": True,
        "in_catalog": False,
        "snapshot_description": None,
        "columns": [],
        "metadata": None,
    }
    assert page.catalog_badge.text == (
        f"{frontend_admin.ADMIN_SCHEMA_STATUS_PREFIX}{frontend_admin.ADMIN_SCHEMA_STALE_TEXT}"
    )
    assert page.catalog_badge.visible is True
    assert "таблиц: 2" in page.schema_details.text

    calls: list[tuple[str, tuple[object, ...]]] = []
    monkeypatch.setattr(frontend_admin, "_admin_run_js", lambda fn, *args: calls.append((fn, args)))
    page.catalog_table.value = ""
    page._save_catalog()
    assert calls == []
    assert page.catalog_message.text == frontend_admin.ADMIN_CATALOG_FIELDS_REQUIRED_MESSAGE

    page.catalog_table.value = "orders"
    page.catalog_display_name.value = " Заказы "
    page.catalog_description.value = " Описание "
    page.catalog_aliases.value = "заказ, покупка, ,"
    page._save_catalog()
    assert calls[-1] == (
        "adminSaveCatalog",
        ("orders", "Заказы", "Описание", ["заказ", "покупка"]),
    )
    page._add_catalog()
    assert calls[-1] == (
        "adminAddCatalog",
        ("orders", "Заказы", "Описание", ["заказ", "покупка"]),
    )
    page._delete_catalog("orders")
    assert calls[-1] == ("adminDeleteCatalog", ("orders",))
    page._start_refresh()
    assert calls[-1] == ("adminStartRefresh", ())

    page._fill_catalog_form(page.catalog_tables[0])
    assert page.catalog_table.value == malicious
    assert page.catalog_display_name.value == malicious
    assert page.catalog_aliases.value == malicious

    page._pick_catalog_add("invoices")
    assert page.catalog_table.value == "invoices"
    assert page.catalog_message.text == frontend_admin.ADMIN_CATALOG_ADD_HINT


def test_admin_catalog_ui_commands_and_polling() -> None:
    page = frontend_admin._AdminUi(
        status=_FakeElement(),
        sections=_FakeElement(),
        message=_FakeElement(),
        permissions_message=_FakeElement(),
        catalog_message=_FakeElement(),
        catalog_badge=_FakeElement(),
        schema_details=_FakeElement(),
        refresh_message=_FakeElement(),
    )

    running_job = {
        "job_id": 2,
        "status": "running",
        "steps": [{"name": "ingest_schema_snapshot", "status": "pending"}],
        "error": None,
        "started_by": "u_admin",
        "started_at": None,
        "finished_at": None,
        "rerun_requested": False,
    }
    command = page.handle_result(
        {"kind": "refresh_jobs", "status": 200, "data": {"jobs": [running_job]}}
    )
    assert command == "adminPollRefresh()"
    assert page.refresh_jobs == [
        {
            "job_id": 2,
            "status": "running",
            "steps": [{"name": "ingest_schema_snapshot", "status": "pending", "detail": None}],
            "error": None,
            "started_by": "u_admin",
            "started_at": None,
            "finished_at": None,
            "rerun_requested": False,
        }
    ]

    done_job = {**running_job, "job_id": 3, "status": "done"}
    assert (
        page.handle_result({"kind": "refresh_jobs", "status": 200, "data": {"jobs": [done_job]}})
        is None
    )

    for kind in ("catalog_save", "catalog_add", "catalog_delete"):
        command = page.handle_result({"kind": kind, "status": 200, "data": {"refresh_job_id": 4}})
        assert "adminLoadCatalog()" in command
        assert "adminLoadSchemaStatus()" in command
        assert "adminLoadRefreshJobs()" in command
    assert page.catalog_message.text == frontend_admin.ADMIN_CATALOG_DELETED_MESSAGE

    command = page.handle_result({"kind": "refresh_start", "status": 202, "data": {"job_id": 5}})
    assert "adminPollRefresh()" in command
    assert page.refresh_message.text == frontend_admin.ADMIN_CATALOG_REFRESH_STARTED_MESSAGE

    command = page.handle_result(
        {
            "kind": "refresh_start",
            "status": 409,
            "data": {"code": "conflict", "message": "обновление уже выполняется", "job_id": 5},
        }
    )
    assert "adminLoadRefreshJobs()" in command
    assert "adminPollRefresh()" in command
    assert page.refresh_message.text == "обновление уже выполняется"

    command = page.handle_result({"kind": "refresh_start", "status": 500, "data": None})
    assert command == "adminLoadRefreshJobs()"
    assert page.refresh_message.text == frontend_admin.ADMIN_OPERATION_ERROR_MESSAGE

    page.handle_result({"kind": "catalog", "status": 503, "data": None})
    assert page.catalog_message.text == frontend_admin.ADMIN_CATALOG_LOAD_ERROR_MESSAGE
    page.handle_result({"kind": "schema_status", "status": 503, "data": None})
    assert page.catalog_message.text == frontend_admin.ADMIN_SCHEMA_LOAD_ERROR_MESSAGE
    page.handle_result({"kind": "refresh_jobs", "status": 503, "data": None})
    assert page.refresh_message.text == frontend_admin.ADMIN_REFRESH_LOAD_ERROR_MESSAGE


def test_admin_catalog_ui_schema_status_badges_and_normalization() -> None:
    page = frontend_admin._AdminUi(
        status=_FakeElement(),
        sections=_FakeElement(),
        catalog_badge=_FakeElement(),
        schema_details=_FakeElement(),
    )
    for raw_status, text in (
        ("fresh", frontend_admin.ADMIN_SCHEMA_FRESH_TEXT),
        ("stale", frontend_admin.ADMIN_SCHEMA_STALE_TEXT),
        ("missing", frontend_admin.ADMIN_SCHEMA_MISSING_TEXT),
        ("unavailable", frontend_admin.ADMIN_SCHEMA_UNAVAILABLE_TEXT),
        ("unknown", frontend_admin.ADMIN_SCHEMA_UNAVAILABLE_TEXT),
    ):
        page.handle_result(
            {
                "kind": "schema_status",
                "status": 200,
                "data": {
                    "status": raw_status,
                    "fresh": None,
                    "tables_count": "bad",
                    "columns_count": -1,
                    "live_error": 123,
                },
            }
        )
        assert page.catalog_badge.text == f"{frontend_admin.ADMIN_SCHEMA_STATUS_PREFIX}{text}"
        assert page.schema_status["tables_count"] == 0
        assert page.schema_status["columns_count"] == 0
        assert page.schema_status["live_error"] is None

    page.handle_result(
        {
            "kind": "catalog",
            "status": 200,
            "data": {
                "tables": [
                    "not-a-dict",
                    {"table_name": 123},
                    {
                        "table_name": "orders",
                        "in_snapshot": True,
                        "columns": [
                            "bad-column",
                            {"name": 1},
                            {"name": "id", "data_type": 5, "nullable": "yes", "description": 7},
                        ],
                        "metadata": {"table_name": "orders", "ds_id": "", "protocol": "sql"},
                    },
                ]
            },
        }
    )
    assert page.catalog_tables == [
        {
            "table_name": "orders",
            "in_snapshot": True,
            "in_catalog": False,
            "snapshot_description": None,
            "columns": [
                {
                    "name": "id",
                    "data_type": "",
                    "nullable": None,
                    "description": None,
                }
            ],
            "metadata": None,
        }
    ]


# --- /admin: бизнес-связи и очередь заявок (S11030) ---


def _relationship_payload(
    edge_id: str = "e_orders_customers",
    *,
    status: str = "draft",
    version: int = 1,
    **overrides: object,
) -> dict[str, object]:
    base: dict[str, object] = {
        "edge_id": edge_id,
        "version": version,
        "status": status,
        "replaced_by": None,
        "left_table": "orders",
        "left_columns": ["customer_id"],
        "right_table": "customers",
        "right_columns": ["customer_id"],
        "join_operator": "=",
        "join_type": "inner",
        "cardinality": "n:1",
        "fanout_guard": False,
        "mandatory_predicates": {"orders.status": "paid"},
        "temporal": {"mode": "as_of"},
        "meaning": "заказ принадлежит клиенту",
        "intent_tags": ["buyer", "sales"],
        "usage_notes": "заметка",
        "weight": 1.5,
        "domain": "sales",
        "owner": "curator",
        "reviewed_at": None,
        "ci_report": None,
        "created_at": "2026-12-25T12:00:00+00:00",
    }
    base.update(overrides)
    return base


def _proposal_payload(proposal_id: int = 1, **overrides: object) -> dict[str, object]:
    base: dict[str, object] = {
        "proposal_id": proposal_id,
        "left_table": "orders",
        "right_table": "shipments",
        "question_sample": "Какие отправления у заказа?",
        "hits": 2,
        "status": "open",
        "created_at": "2026-12-25T11:00:00+00:00",
    }
    base.update(overrides)
    return base


def test_admin_relationships_and_proposals_script_transport_literals() -> None:
    script = frontend_admin._admin_script()
    for literal in (
        frontend_admin.API_ADMIN_RELATIONSHIPS_PATH,
        frontend_admin.API_ADMIN_PROPOSALS_PATH,
    ):
        assert json.dumps(literal) in script
    for function in (
        "adminLoadRelationships",
        "adminCreateRelationship",
        "adminUpdateRelationship",
        "adminActivateRelationship",
        "adminDeprecateRelationship",
        "adminLoadProposals",
        "adminDismissProposal",
    ):
        assert f"function {function}" in script
    assert "adminLoadRelationships();" in script
    assert "adminLoadProposals();" in script
    for placeholder in ("__RELATIONSHIPS_PATH__", "__PROPOSALS_PATH__"):
        assert placeholder not in script


def test_admin_relationships_and_proposals_ui_renders_text_and_handlers(api, monkeypatch) -> None:
    """S11030: связи и заявки рендерятся текстом (XSS-граница); формы/кнопки."""
    client, _, _ = api
    _login(client)
    before = set(Client.instances)
    response = client.get("/admin")
    assert response.status_code == 200
    page_client = next(c for cid, c in Client.instances.items() if cid not in before)
    layout = page_client.layout
    listeners = [
        listener
        for listener in layout._event_listeners.values()  # noqa: SLF001 — шов диспетчеризации NiceGUI
        if listener.type == frontend_admin.EVENT_ADMIN_RESULT
    ]
    assert listeners, "admin_result должен быть зарегистрирован на клиенте страницы"
    page = frontend_admin._ADMIN_UI[page_client.id]
    malicious = "<img src=x onerror=alert(1)>"

    def send(payload: dict[str, object]) -> None:
        page_client.handle_event(
            {
                "id": layout.id,
                "listener_id": listeners[0].id,
                "args": [json.dumps(payload, ensure_ascii=False)],
            }
        )

    send(
        {
            "kind": "relationships",
            "status": frontend_admin.ADMIN_HTTP_OK,
            "data": {
                "relationships": [
                    _relationship_payload(
                        "e_orders_customers",
                        meaning=malicious,
                        usage_notes=malicious,
                        intent_tags=[malicious],
                        domain=malicious,
                    ),
                    _relationship_payload(
                        "e_active",
                        status="active",
                        version=2,
                        reviewed_at="2026-12-25T12:30:00+00:00",
                        ci_report={"deferred": "BL-026"},
                    ),
                    "not-a-dict",
                    {"edge_id": 123},
                ]
            },
        }
    )
    send(
        {
            "kind": "proposals",
            "status": frontend_admin.ADMIN_HTTP_OK,
            "data": {
                "proposals": [
                    _proposal_payload(question_sample=malicious),
                    "not-a-dict",
                    {"proposal_id": "1"},
                ]
            },
        }
    )
    elements = _layout_elements(page_client)
    texts = [text for el in elements if isinstance(text := getattr(el, "text", None), str)]
    assert any(malicious in text for text in texts)
    assert not any(getattr(el, "tag", None) == "img" for el in elements)
    assert {"table", "thead", "tbody", "tr", "td", "details", "summary"} <= {
        getattr(el, "tag", None) for el in elements
    }
    assert [entry["edge_id"] for entry in page.relationships] == [
        "e_orders_customers",
        "e_active",
    ]
    assert page.relationships[1]["ci_report"] == {"deferred": "BL-026"}
    assert page.proposals[0]["question_sample"] == malicious
    assert frontend_admin.ADMIN_RELATIONSHIPS_REFRESH_HINT in texts
    for button in (
        frontend_admin.ADMIN_RELATIONSHIPS_EDIT_BUTTON,
        frontend_admin.ADMIN_RELATIONSHIPS_ACTIVATE_BUTTON,
        frontend_admin.ADMIN_RELATIONSHIPS_REPLACE_PREPARE_BUTTON,
        frontend_admin.ADMIN_RELATIONSHIPS_DEPRECATE_BUTTON,
        frontend_admin.ADMIN_PROPOSALS_DISMISS_BUTTON,
        frontend_admin.ADMIN_PROPOSALS_CREATE_RELATION_BUTTON,
    ):
        assert button in texts, button
    assert any("reviewed_at" in text for text in texts)
    assert any("ci_report" in text and "BL-026" in text for text in texts)
    assert any(frontend_admin.ADMIN_PROPOSALS_HITS_PREFIX in text for text in texts)

    calls: list[tuple[str, tuple[object, ...]]] = []
    monkeypatch.setattr(frontend_admin, "_admin_run_js", lambda fn, *args: calls.append((fn, args)))

    page.relationship_filter_status.value = "active"
    page.relationship_filter_table.value = "orders"
    page.relationship_filter_domain.value = "sales"
    page._apply_relationship_filters()
    assert calls[-1] == ("adminLoadRelationships", ("active", "orders", "sales"))
    page._clear_relationship_filters()
    assert calls[-1] == ("adminLoadRelationships", (None, None, None))

    page._reset_relationship_form()
    page.relationship_edge_id.value = "e_new"
    page.relationship_left_table.value = "orders"
    page.relationship_left_columns.value = "customer_id"
    page.relationship_right_table.value = "customers"
    page.relationship_right_columns.value = "customer_id"
    page.relationship_join_operator.value = "="
    page.relationship_join_type.value = "inner"
    page.relationship_cardinality.value = "n:1"
    page.relationship_fanout_guard.value = False
    page.relationship_mandatory_predicates.value = '{"orders.status": "paid"}'
    page.relationship_temporal.value = '{"mode": "as_of"}'
    page.relationship_meaning.value = "заказ принадлежит клиенту"
    page.relationship_intent_tags.value = "buyer, sales"
    page.relationship_usage_notes.value = " заметка "
    page.relationship_weight.value = "1.5"
    page.relationship_domain.value = "sales"
    page.relationship_owner.value = "curator"
    page._save_relationship()
    expected_fields = {
        "left_table": "orders",
        "left_columns": ["customer_id"],
        "right_table": "customers",
        "right_columns": ["customer_id"],
        "join_operator": "=",
        "join_type": "inner",
        "cardinality": "n:1",
        "fanout_guard": False,
        "mandatory_predicates": {"orders.status": "paid"},
        "temporal": {"mode": "as_of"},
        "meaning": "заказ принадлежит клиенту",
        "intent_tags": ["buyer", "sales"],
        "usage_notes": "заметка",
        "weight": 1.5,
        "domain": "sales",
        "owner": "curator",
    }
    assert calls[-1] == ("adminCreateRelationship", ("e_new", expected_fields))

    page._reset_relationship_form()
    page._save_relationship()
    assert (
        page.relationship_message.text == frontend_admin.ADMIN_RELATIONSHIPS_EDGE_REQUIRED_MESSAGE
    )
    page.relationship_weight.value = "abc"
    page.relationship_edge_id.value = "e_x"
    page._save_relationship()
    assert (
        page.relationship_message.text == frontend_admin.ADMIN_RELATIONSHIPS_WEIGHT_INVALID_MESSAGE
    )
    page.relationship_weight.value = "1.0"
    page.relationship_mandatory_predicates.value = "{bad"
    page._save_relationship()
    assert (
        page.relationship_message.text == frontend_admin.ADMIN_RELATIONSHIPS_PREDICATES_JSON_MESSAGE
    )
    page.relationship_mandatory_predicates.value = "{}"
    page.relationship_temporal.value = "[1, 2]"
    page._save_relationship()
    assert (
        page.relationship_message.text == frontend_admin.ADMIN_RELATIONSHIPS_TEMPORAL_JSON_MESSAGE
    )

    clean = frontend_admin._normalize_relationship(_relationship_payload("e_clean"))
    assert clean is not None
    page._fill_relationship_form(clean)
    assert page.relationship_editing_edge_id == "e_clean"
    assert page.relationship_editing_status == "draft"
    assert page.relationship_save_button.text == frontend_admin.ADMIN_RELATIONSHIPS_SAVE_BUTTON
    page._save_relationship()
    assert calls[-1] == (
        "adminUpdateRelationship",
        ("e_clean", None, expected_fields),
    )

    page._fill_relationship_form(page.relationships[1])
    assert page.relationship_message.text == frontend_admin.ADMIN_RELATIONSHIPS_REPLACE_WARNING
    assert (
        page.relationship_save_button.text == frontend_admin.ADMIN_RELATIONSHIPS_REPLACE_SAVE_BUTTON
    )
    call_count = len(calls)
    page._save_relationship()
    assert len(calls) == call_count
    assert (
        page.relationship_message.text
        == frontend_admin.ADMIN_RELATIONSHIPS_NEW_EDGE_REQUIRED_MESSAGE
    )
    page.relationship_new_edge_id.value = "e_active_v3"
    page._save_relationship()
    assert calls[-1] == (
        "adminUpdateRelationship",
        ("e_active", "e_active_v3", expected_fields),
    )

    page._activate_relationship("e_orders_customers")
    assert calls[-1] == ("adminActivateRelationship", ("e_orders_customers",))
    page.relationship_replaced_by.value = "e_active_v3"
    page._deprecate_relationship("e_active")
    assert calls[-1] == ("adminDeprecateRelationship", ("e_active", "e_active_v3"))
    page.relationship_replaced_by.value = ""
    page._deprecate_relationship("e_active")
    assert calls[-1] == ("adminDeprecateRelationship", ("e_active", None))

    proposal = page.proposals[0]
    page._fill_relationship_from_proposal(proposal)
    assert page.relationship_left_table.value == "orders"
    assert page.relationship_right_table.value == "shipments"
    assert page.relationship_edge_id.value == ""
    assert page.relationship_editing_edge_id is None
    assert page.relationship_editing_status is None
    assert malicious not in (page.relationship_message.text or "")
    assert "1" in (page.relationship_message.text or "")
    page._dismiss_proposal(proposal["proposal_id"])
    assert calls[-1] == ("adminDismissProposal", (proposal["proposal_id"],))


def test_admin_relationships_and_proposals_handle_result() -> None:
    page = frontend_admin._AdminUi(
        status=_FakeElement(),
        sections=_FakeElement(),
        relationship_message=_FakeElement(),
        proposals_message=_FakeElement(),
        relationship_refresh_status=_FakeElement(),
    )

    assert (
        page.handle_result(
            {
                "kind": "relationships",
                "status": 200,
                "data": {
                    "relationships": [
                        "bad",
                        {"edge_id": 1},
                        {"edge_id": "e_x", "left_table": "a", "right_table": "b", "status": []},
                        _relationship_payload("e_1"),
                        _relationship_payload("e_2", status="weird"),
                    ]
                },
            }
        )
        is None
    )
    assert [entry["edge_id"] for entry in page.relationships] == ["e_1"]
    page.handle_result({"kind": "relationships", "status": 503, "data": None})
    assert page.relationship_message.text == frontend_admin.ADMIN_RELATIONSHIPS_LOAD_ERROR_MESSAGE

    assert (
        page.handle_result(
            {
                "kind": "proposals",
                "status": 200,
                "data": {
                    "proposals": [
                        "bad",
                        {"proposal_id": "1"},
                        _proposal_payload(7),
                    ]
                },
            }
        )
        is None
    )
    assert [entry["proposal_id"] for entry in page.proposals] == [7]
    page.handle_result({"kind": "proposals", "status": 503, "data": None})
    assert page.proposals_message.text == frontend_admin.ADMIN_PROPOSALS_LOAD_ERROR_MESSAGE

    command = page.handle_result(
        {
            "kind": "relationship_create",
            "status": 200,
            "data": {"refresh_job_id": 5, "rerun_requested": True},
        }
    )
    assert command == (
        "adminLoadRelationships(); adminLoadSchemaStatus(); adminLoadRefreshJobs(); "
        "adminPollRefresh()"
    )
    assert page.relationship_message.text == (
        f"{frontend_admin.ADMIN_RELATIONSHIPS_CREATED_MESSAGE} "
        "(обновление: задача 5; запрошен повторный запуск)"
    )
    command = page.handle_result(
        {"kind": "relationship_update", "status": 200, "data": {"refresh_job_id": None}}
    )
    assert command == "adminLoadRelationships(); adminLoadSchemaStatus(); adminLoadRefreshJobs()"
    assert page.relationship_message.text == frontend_admin.ADMIN_RELATIONSHIPS_SAVED_MESSAGE
    command = page.handle_result(
        {"kind": "relationship_activate", "status": 409, "data": {"message": "нельзя"}}
    )
    assert command == "adminLoadRelationships()"
    assert page.relationship_message.text == "нельзя"
    command = page.handle_result(
        {"kind": "relationship_deprecate", "status": 200, "data": {"refresh_job_id": 9}}
    )
    assert command.endswith("adminPollRefresh()")
    assert "задача 9" in (page.relationship_message.text or "")

    # BL-123: reload после мутаций/ошибок сохраняет текущие фильтры.
    page.relationship_filter_status = _FakeElement()
    page.relationship_filter_status.value = "active"
    page.relationship_filter_table = _FakeElement()
    page.relationship_filter_table.value = "orders"
    page.relationship_filter_domain = _FakeElement()
    page.relationship_filter_domain.value = "sales"
    command = page.handle_result(
        {"kind": "relationship_update", "status": 200, "data": {"refresh_job_id": None}}
    )
    assert command == (
        'adminLoadRelationships("active", "orders", "sales"); '
        "adminLoadSchemaStatus(); adminLoadRefreshJobs()"
    )
    command = page.handle_result(
        {"kind": "relationship_activate", "status": 409, "data": {"message": "нельзя"}}
    )
    assert command == 'adminLoadRelationships("active", "orders", "sales")'

    assert page.handle_result({"kind": "proposal_dismiss", "status": 200, "data": {}}) == (
        "adminLoadProposals()"
    )
    assert page.proposals_message.text == frontend_admin.ADMIN_PROPOSALS_DISMISSED_MESSAGE
    assert (
        page.handle_result(
            {"kind": "proposal_dismiss", "status": 409, "data": {"message": "уже обработана"}}
        )
        == "adminLoadProposals()"
    )
    assert page.proposals_message.text == "уже обработана"

    jobs = [
        {
            "job_id": 7,
            "status": "running",
            "steps": [],
            "error": None,
            "started_by": "u_admin",
            "started_at": None,
            "finished_at": None,
            "rerun_requested": False,
        }
    ]
    page.handle_result({"kind": "refresh_jobs", "status": 200, "data": {"jobs": jobs}})
    assert page.relationship_refresh_status.text == (
        f"{frontend_admin.ADMIN_RELATIONSHIPS_REFRESH_STATUS_PREFIX}задача 7 — выполняется"
        f"{frontend_admin.ADMIN_RELATIONSHIPS_REFRESH_STATUS_SUFFIX}"
    )
