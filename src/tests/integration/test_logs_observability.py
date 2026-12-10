"""Integration-тесты централизованных логов (S68/feat-035, ADR-010 v1.6).

Скипаются без полного стенда: порт Loki наружу не публикуется, поэтому запросы
идут через Grafana-proxy (`/api/datasources/proxy/uid/loki/…`) — тот же путь,
что у живых панелей, без subprocess docker. Гейт — не только «Grafana жива», но
и «в сторе есть все app-сервисы»: `make infra-obs-up` без профиля `gateway`
даёт skip, а не красный `make check` (I1 ревью S68).

Проверяется контракт acceptance:
- datasource Loki здоров, retention 14 дней и compactor включены;
- stream-метки низкой кардинальности (project/service/container + allowlist;
  внутренние ярлыки Loki — вне проверки);
- строки доступны по проекту, каждый запущенный контейнер виден как сервис;
- JSON-логи разбираются по полям level/event/trace_id (trace_id — 32 hex, тот же
  формат открывает трейс в Jaeger через derived field). Строка для проверки
  синтезируется push'ем — тест не зависит от прошлых прогонов агента.
"""

from __future__ import annotations

import json
import os
import re
import socket
import time
from typing import Any
from uuid import uuid4

import httpx
import pytest

from text_to_sql_agent.config.settings import load_settings

_HTTP_OK = 200
_HTTP_NO_CONTENT = 204
_GRAFANA_PORT = 3000
_DEFAULT_GRAFANA_PASSWORD = "local-dev-only-change-me"
_POLL_TIMEOUT_S = 60.0
# Холодный старт Alloy/контейнеров — секунды; 15 с не тормозит `make check`.
_STAND_WAIT_S = 15.0
_TRACE_WAIT_S = 30.0
_POLL_INTERVAL_S = 2.0
# Явный opt-in (по образцу OBSERVABILITY_ALERTS): обещанный полный стенд без логов
# app-сервисов — fail, а не «молча зелёный» skip (ре-ревью S68).
_LOGS_ENFORCED = os.getenv("OBSERVABILITY_LOGS") == "1"
_PROJECT = "hw"
_RETENTION_PATTERN = re.compile(r"retention_period: (2w|336h)")
_HEX32 = re.compile(r"^[0-9a-f]{32}$")
# Allowlist меток: discovery-метки Docker API (container_id/image/__meta_*) сюда
# попасть не должны — они взрывают индекс Loki (ловушка 3 S68). `service_name` —
# ключ обратной корреляции Jaeger → логи (tracesToLogsV2).
_REQUIRED_LABELS = {"project", "service", "container", "service_name"}
_ALLOWED_LABELS = _REQUIRED_LABELS | {"__name__", "filename", "job"}
# Внутренние ярлыки Loki — не метки клиента: automatic stream sharding
# (limits.shard_streams, включён в 3.3) добавляет `__stream_shard__` потоку,
# превысившему desired_rate; стартовая вспышка логов Postgres пробивает порог
# на секунды, а ярлык виден в /labels ещё ~6 ч (окно по умолчанию) — закрытый
# allowlist без этого исключения даёт ложный красный `make check` после старта
# стенда. grafana.com/docs/loki/latest/operations/automatic-stream-sharding
_LOKI_INTERNAL_LABELS = {"__stream_shard__"}
_APP_SERVICES = {"agent-api", "auth", "frontend"}
_TRACE_SERVICE = "agent-api"
_MIN_CONTAINERS = 10
_LOKI_PROXY = "/api/datasources/proxy/uid/loki/loki/api/v1"


def _reachable(port: int) -> bool:
    with socket.socket() as sock:
        sock.settimeout(0.5)
        try:
            sock.connect(("127.0.0.1", port))
        except OSError:
            return False
    return True


def _poll_until(check: Any, *, timeout: float) -> Any:
    deadline = time.monotonic() + timeout
    value: Any = None
    while time.monotonic() < deadline:
        value = check()
        if value:
            return value
        time.sleep(_POLL_INTERVAL_S)
    return value


@pytest.fixture(scope="module")
def settings() -> Any:
    return load_settings()


@pytest.fixture(scope="module")
def auth(settings: Any) -> tuple[str, str]:
    password = settings.grafana_admin_password.get_secret_value() or _DEFAULT_GRAFANA_PASSWORD
    return ("admin", password)


@pytest.fixture(scope="module", autouse=True)
def observability_available(settings: Any, auth: tuple[str, str]) -> None:
    """Полный стенд (Grafana + логи app-сервисов); частичный профиль — skip."""
    if not _reachable(_GRAFANA_PORT):
        pytest.skip("плоскость телеметрии не поднята — make infra-obs-up")

    def services_ready() -> bool:
        try:
            response = _loki_get(settings, auth, "/label/service/values")
        except httpx.HTTPError:
            return False
        return response.status_code == _HTTP_OK and _APP_SERVICES <= set(response.json()["data"])

    if not _poll_until(services_ready, timeout=_STAND_WAIT_S):
        message = (
            "в Loki нет всех app-сервисов — нужен полный стенд: "
            "make infra-up && make infra-gateway-up && make infra-obs-up"
        )
        if _LOGS_ENFORCED:
            pytest.fail(f"OBSERVABILITY_LOGS=1, но {message}")
        pytest.skip(message)


def _grafana_get(
    settings: Any,
    auth: tuple[str, str],
    path: str,
    *,
    params: dict[str, Any] | None = None,
) -> httpx.Response:
    return httpx.get(
        f"{settings.grafana_url.rstrip('/')}{path}", auth=auth, params=params, timeout=10
    )


def _loki_get(
    settings: Any,
    auth: tuple[str, str],
    path: str,
    *,
    params: dict[str, Any] | None = None,
) -> httpx.Response:
    return _grafana_get(settings, auth, f"{_LOKI_PROXY}{path}", params=params)


def _loki_push(
    settings: Any,
    auth: tuple[str, str],
    *,
    line: str,
    service: str,
) -> None:
    """Синтетическая строка в стор: тест не зависит от прошлых прогонов агента."""
    body = {
        "streams": [
            {
                "stream": {
                    "project": _PROJECT,
                    "service": service,
                    "container": f"hw-text2sql-{service}",
                    "job": "s68-test",
                },
                "values": [[str(time.time_ns()), line]],
            }
        ]
    }
    response = httpx.post(
        f"{settings.grafana_url.rstrip('/')}{_LOKI_PROXY}/push",
        auth=auth,
        json=body,
        timeout=10,
    )
    assert response.status_code in {_HTTP_OK, _HTTP_NO_CONTENT}, response.text


def _query_range(
    settings: Any, auth: tuple[str, str], query: str, *, limit: int = 50
) -> list[dict[str, Any]]:
    now_ns = int(time.time() * 1e9)
    response = _loki_get(
        settings,
        auth,
        "/query_range",
        params={
            "query": query,
            "start": now_ns - 24 * 3600 * 10**9,
            "end": now_ns,
            "limit": limit,
        },
    )
    assert response.status_code == _HTTP_OK, response.text
    return response.json()["data"]["result"]


def test_loki_datasource_healthy(settings: Any, auth: tuple[str, str]) -> None:
    response = _grafana_get(settings, auth, "/api/datasources/uid/loki/health")
    assert response.status_code == _HTTP_OK, response.text
    assert response.json().get("status") == "OK"


def test_loki_retention_and_compactor_enabled(settings: Any, auth: tuple[str, str]) -> None:
    response = _grafana_get(settings, auth, "/api/datasources/proxy/uid/loki/config")
    assert response.status_code == _HTTP_OK, response.text
    assert _RETENTION_PATTERN.search(response.text), "retention 14 дней не включён"
    assert "retention_enabled: true" in response.text


def test_stream_labels_are_low_cardinality(settings: Any, auth: tuple[str, str]) -> None:
    response = _loki_get(settings, auth, "/labels")
    assert response.status_code == _HTTP_OK, response.text
    labels = set(response.json()["data"])
    assert _REQUIRED_LABELS <= labels, labels
    client_labels = labels - _LOKI_INTERNAL_LABELS
    assert client_labels <= _ALLOWED_LABELS, (
        f"высококардинальные метки: {client_labels - _ALLOWED_LABELS}"
    )


def test_every_running_container_is_a_service(settings: Any, auth: tuple[str, str]) -> None:
    def services() -> set[str]:
        response = _loki_get(settings, auth, "/label/service/values")
        assert response.status_code == _HTTP_OK, response.text
        return set(response.json()["data"])

    values: set[str] = set()
    deadline = time.monotonic() + _POLL_TIMEOUT_S
    while time.monotonic() < deadline:
        values = services()
        if len(values) >= _MIN_CONTAINERS:
            break
        time.sleep(_POLL_INTERVAL_S)
    assert len(values) >= _MIN_CONTAINERS, f"видно только {sorted(values)}"
    assert _APP_SERVICES <= values, "приложения не попали в стор"


def test_log_lines_are_available_for_project(settings: Any, auth: tuple[str, str]) -> None:
    streams = _query_range(settings, auth, f'{{project="{_PROJECT}"}}', limit=10)
    assert streams, "Loki не отдаёт строк ни по одному контейнеру проекта"


def test_agent_json_log_parses_level_event_trace_id(settings: Any, auth: tuple[str, str]) -> None:
    trace_id = uuid4().hex
    line = json.dumps(
        {
            "ts": "2026-12-06T00:00:00.000Z",
            "level": "WARNING",
            "event": "s68.test_event",
            "trace_id": trace_id,
            "user_id": "u_s68_test",
        },
        ensure_ascii=False,
    )
    _loki_push(settings, auth, line=line, service=_TRACE_SERVICE)
    streams = _poll_until(
        lambda: _query_range(
            settings,
            auth,
            f'{{project="{_PROJECT}", service="{_TRACE_SERVICE}"}} |= "{trace_id}"',
            limit=10,
        ),
        timeout=_TRACE_WAIT_S,
    )
    assert streams, "синтетическая строка не дошла до Loki"
    for stream in streams:
        for _, raw in stream["values"]:
            payload = json.loads(raw)
            if payload.get("trace_id") != trace_id:
                continue
            assert payload["level"] in {"INFO", "WARNING", "ERROR"}
            assert payload["event"] == "s68.test_event"
            assert _HEX32.match(payload["trace_id"]), payload["trace_id"]
            return
    pytest.fail("ни одна строка не разобралась в level/event/trace_id")
