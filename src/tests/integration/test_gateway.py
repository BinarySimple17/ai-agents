"""Живые тесты двери (S54/feat-031, R8): Envoy-профиль compose.

Требуют поднятого стека: `make infra-up && make infra-gateway-up`. Без профиля —
skip с причиной (CI `/init.sh` гоняется без gateway). Реальный LLM-шлюз тестами
не вызывается: identity сквозь дверь проверяется отказом guardrails 422 (до графа),
полный SSE-прогон и WebSocket-сессия страницы — Layer 3 вручную (отчёт сессии).
"""

from __future__ import annotations

import os
import socket
import subprocess
import time
from pathlib import Path

import httpx
import pytest

_REPO_ROOT = Path(__file__).resolve().parents[3]
_ASK = "/api/ask"
_LOGIN = "/auth/login"
_COOKIE_NAME = os.getenv("AUTH_COOKIE_NAME", "auth_token")
# > GUARD_MAX_INPUT_CHARS (по умолчанию 8000) — отказ guardrails до запуска графа
# (без LLM). Порог берём из окружения, чтобы тест не запускал реальный прогон,
# если стенд поднят с другим лимитом.
_TOO_LONG_QUESTION = "в" * (int(os.getenv("GUARD_MAX_INPUT_CHARS", "8000")) + 1)


def _reachable(host: str, port: int) -> bool:
    with socket.socket() as sock:
        sock.settimeout(0.5)
        try:
            sock.connect((host, port))
        except OSError:
            return False
    return True


def _gateway_address() -> tuple[str, int]:
    return os.getenv("GATEWAY_HOST", "127.0.0.1"), int(os.getenv("GATEWAY_PORT", "8088"))


@pytest.fixture(scope="session")
def gateway_url() -> str:
    host, port = _gateway_address()
    if not _reachable(host, port):
        pytest.skip(f"дверь недоступна на {host}:{port} — make infra-gateway-up")
    return f"http://{host}:{port}"


@pytest.fixture()
def gateway(gateway_url: str) -> httpx.Client:
    with httpx.Client(
        base_url=gateway_url,
        timeout=httpx.Timeout(30.0, connect=5.0),
        follow_redirects=False,
    ) as client:
        yield client


@pytest.fixture(scope="session")
def auth_token(gateway_url: str) -> str:
    """Один вход на сессию тестов: cookie-лимит auth не тратится каждым тестом."""
    with httpx.Client(base_url=gateway_url, follow_redirects=False, timeout=30.0) as client:
        _login(client)
        token = client.cookies.get(_COOKIE_NAME)
    assert token
    return token


def _demo_credentials() -> tuple[str, str]:
    raw = os.getenv("AUTH_DEMO_USERS", "")
    for pair in raw.split(","):
        user, _, password = pair.partition(":")
        if user.strip() and password.strip():
            return user.strip(), password.strip()
    pytest.skip("AUTH_DEMO_USERS пуст — демо-вход недоступен (скопируйте .env.example)")


def _login(client: httpx.Client) -> str:
    user, password = _demo_credentials()
    response = client.post(_LOGIN, data={"username": user, "password": password})
    assert response.status_code == 303, response.text
    assert f"{_COOKIE_NAME}=" in response.headers.get("set-cookie", "")
    return user


def _compose(*args: str, timeout: int = 60) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["docker", "compose", *args],
        cwd=_REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def test_envoy_config_validates(gateway_url: str) -> None:
    result = _compose("exec", "-T", "envoy", "envoy", "--mode", "validate", "-c", "/tmp/envoy.yaml")
    assert result.returncode == 0, (result.stderr or result.stdout)[-1500:]
    assert "OK" in (result.stdout + result.stderr)


def test_api_without_cookie_is_rejected_by_gateway(gateway: httpx.Client) -> None:
    response = gateway.post(_ASK, json={"question": "Сколько заказов?"})
    assert response.status_code == 401
    assert response.headers.get("server") == "text-to-sql-gateway"


def test_api_with_foreign_cookie_is_rejected(gateway: httpx.Client) -> None:
    gateway.cookies.set(_COOKIE_NAME, "not-a-valid-jwt")
    response = gateway.post(_ASK, json={"question": "Сколько заказов?"})
    assert response.status_code == 401
    assert response.headers.get("server") == "text-to-sql-gateway"


def test_bearer_only_does_not_bypass_cookie_requirement(
    gateway: httpx.Client, auth_token: str
) -> None:
    """R2: дефолтные источники JWT выключены — валидный Bearer мимо cookie не проходит."""
    # Тот же валидный токен, что дверь приняла бы из cookie, но без cookie.
    response = gateway.post(
        _ASK,
        json={"question": "Сколько заказов?"},
        headers={"Authorization": f"Bearer {auth_token}"},
    )
    assert response.status_code == 401
    assert response.headers.get("server") == "text-to-sql-gateway"
    response = gateway.post(
        _ASK,
        json={"question": "Сколько заказов?"},
        params={"access_token": auth_token},
    )
    assert response.status_code == 401
    assert response.headers.get("server") == "text-to-sql-gateway"


def test_internal_endpoints_are_not_exposed(gateway: httpx.Client) -> None:
    for path in ("/metrics", "/livez", "/readyz", "/auth/jwks.json", "/auth/livez"):
        response = gateway.get(path)
        assert response.status_code == 404, path
        assert response.headers.get("server") == "text-to-sql-gateway"


def test_api_prefix_does_not_proxy_internal_endpoints(
    gateway: httpx.Client, auth_token: str
) -> None:
    """R6/C2: /api/* — не общий прокси; /api/metrics и др. — 404 даже с cookie."""
    gateway.cookies.set(_COOKIE_NAME, auth_token)
    for path in ("/api/metrics", "/api/livez", "/api/readyz"):
        response = gateway.get(path)
        assert response.status_code == 404, path
        assert response.headers.get("server") == "text-to-sql-gateway"


def test_login_page_is_served(gateway: httpx.Client) -> None:
    response = gateway.get("/login")
    assert response.status_code == 200
    assert "_nicegui_ws" in response.text or "/_nicegui/" in response.text


def test_page_requires_login_and_is_served_with_cookie(gateway: httpx.Client) -> None:
    unauthenticated = gateway.get("/")
    assert unauthenticated.status_code == 303
    assert unauthenticated.headers["location"] == "/login"

    _login(gateway)
    page = gateway.get("/")
    assert page.status_code == 200


def test_identity_passes_gate_with_valid_cookie(gateway: httpx.Client, auth_token: str) -> None:
    """Cookie, проверенная дверью, доходит до agent-api: отказ guardrails 422 (без LLM)."""
    gateway.cookies.set(_COOKIE_NAME, auth_token)
    response = gateway.post(_ASK, json={"question": _TOO_LONG_QUESTION})
    assert response.status_code == 422, response.text
    assert response.json()["code"] == "input_too_long"


def test_spoofed_input_does_not_affect_identity(gateway: httpx.Client, auth_token: str) -> None:
    """R10: подставленные identity-заголовки не меняют исход проверки cookie."""
    gateway.cookies.set(_COOKIE_NAME, auth_token)
    response = gateway.post(
        _ASK,
        json={"question": _TOO_LONG_QUESTION},
        headers={"x-user-id": "u_hr", "x-authenticated-user": "u_hr"},
    )
    assert response.status_code == 422
    assert response.json()["code"] == "input_too_long"


def test_websocket_upgrade_survives_default_route_timeout(
    gateway_url: str, auth_token: str
) -> None:
    """WS через дверь жив дольше дефолтного route timeout (15 s): timeout=0s (R5).

    Socket.IO шлёт engine.io-ping каждые ~4 s — без pong сервер закроет сокет сам,
    раньше проверки таймаута. Отвечаем pong 16 s, затем свой ping — соединение живо.
    """
    ws_client = pytest.importorskip("websockets.sync.client")
    url = f"{gateway_url.replace('http://', 'ws://')}/_nicegui_ws/socket.io/?EIO=4&transport=websocket"
    headers = {"Cookie": f"{_COOKIE_NAME}={auth_token}"}
    with ws_client.connect(url, open_timeout=10, additional_headers=headers) as ws:
        assert ws.recv(timeout=5).startswith("0"), "нет engine.io open-пакета"
        ws.send("40")
        assert ws.recv(timeout=5).startswith("40"), "нет Socket.IO connect-пакета"
        deadline = time.monotonic() + 16
        while time.monotonic() < deadline:
            try:
                message = ws.recv(timeout=max(0.5, deadline - time.monotonic()))
            except TimeoutError:
                continue
            if message == "2":
                ws.send("3")
        # Ping'и сервера идут каждые ~4 s: следующий после 16 s — соединение живо
        # (route timeout 15 s отдал бы 504, а не ping-пакет).
        assert ws.recv(timeout=8) == "2"


def test_spoofed_xff_does_not_split_auth_ip_bucket(gateway_url: str) -> None:
    """R10(c): подмена X-Forwarded-For не создаёт новый бакет — 429 на общем IP.

    21 неудачный вход с разными поддельными XFF: если бы auth доверял левому XFF,
    каждый запрос шёл бы в свой бакет и 429 не было. Бакет в памяти — после теста
    сервис auth перезапускается.
    """
    try:
        with httpx.Client(base_url=gateway_url, follow_redirects=False, timeout=30.0) as client:
            statuses = []
            limit = int(os.getenv("AUTH_LOGIN_RATE_PER_MIN_IP", "20"))
            for index in range(limit + 1):
                response = client.post(
                    _LOGIN,
                    data={"username": f"ghost_{index}", "password": "wrong"},
                    headers={"X-Forwarded-For": f"203.0.113.{index % 250}"},
                )
                statuses.append(response.status_code)
            assert statuses[-1] == 429, statuses
            assert all(code in {303, 429} for code in statuses), statuses
    finally:
        _compose("--profile", "gateway", "restart", "auth", timeout=120)
        _wait_auth_ready()


def _wait_auth_ready(timeout_s: float = 30.0) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        result = _compose(
            "exec",
            "-T",
            "auth",
            "python",
            "-c",
            "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8001/auth/livez')",
            timeout=15,
        )
        if result.returncode == 0:
            return
        time.sleep(1)
    pytest.fail("auth не поднялся после рестарта")
