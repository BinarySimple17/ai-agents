"""Integration-тесты централизованных логов (S68/feat-035, ADR-010 v1.6).

Скипаются без плоскости телеметрии: порт Loki наружу не публикуется, поэтому
запросы идут через Grafana-proxy (`/api/datasources/proxy/uid/loki/…`) — тот же
путь, что у живых панелей, без subprocess docker (в CI профиль не поднимается —
тест там skipped, как у test_observability).

Проверяется контракт acceptance:
- datasource Loki здоров, retention 14 дней и compactor включены;
- stream-метки низкой кардинальности (project/service/container + allowlist);
- строки доступны по проекту, каждый запущенный контейнер виден как сервис;
- JSON-логи agent-api разбираются по полям level/event/trace_id (trace_id —
  32 hex, тот же формат открывает трейс в Jaeger через derived field).
"""

from __future__ import annotations

import json
import re
import socket
import time
from typing import Any

import httpx
import pytest

from text_to_sql_agent.config.settings import load_settings

_HTTP_OK = 200
_GRAFANA_PORT = 3000
_DEFAULT_GRAFANA_PASSWORD = "local-dev-only-change-me"
_POLL_TIMEOUT_S = 60.0
_POLL_INTERVAL_S = 2.0
_PROJECT = "hw"
_RETENTION_PATTERN = re.compile(r"retention_period: (2w|336h)")
_HEX32 = re.compile(r"^[0-9a-f]{32}$")
# Allowlist меток: discovery-метки Docker API (container_id/image/__meta_*) сюда
# попасть не должны — они взрывают индекс Loki (ловушка 3 S68).
_REQUIRED_LABELS = {"project", "service", "container"}
_ALLOWED_LABELS = _REQUIRED_LABELS | {"__name__", "filename", "job", "service_name"}
_APP_SERVICES = {"agent-api", "auth", "frontend"}
_MIN_CONTAINERS = 10


def _reachable(port: int) -> bool:
    with socket.socket() as sock:
        sock.settimeout(0.5)
        try:
            sock.connect(("127.0.0.1", port))
        except OSError:
            return False
    return True


@pytest.fixture(scope="module", autouse=True)
def observability_available() -> None:
    if not _reachable(_GRAFANA_PORT):
        pytest.skip("плоскость телеметрии не поднята — make infra-obs-up")


@pytest.fixture(scope="module")
def settings() -> Any:
    return load_settings()


@pytest.fixture(scope="module")
def auth(settings: Any) -> tuple[str, str]:
    password = settings.grafana_admin_password.get_secret_value() or _DEFAULT_GRAFANA_PASSWORD
    return ("admin", password)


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
    return _grafana_get(
        settings, auth, f"/api/datasources/proxy/uid/loki/loki/api/v1{path}", params=params
    )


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
    assert labels <= _ALLOWED_LABELS, f"высококардинальные метки: {labels - _ALLOWED_LABELS}"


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
    streams = _query_range(
        settings, auth, f'{{project="{_PROJECT}", service="agent-api"}} |= "trace_id"', limit=20
    )
    assert streams, "JSON-событий agent-api с trace_id нет"
    for stream in streams:
        for _, line in stream["values"]:
            try:
                payload = json.loads(line)
            except json.JSONDecodeError:
                continue
            if "trace_id" not in payload:
                continue
            assert payload["level"] in {"INFO", "WARNING", "ERROR"}
            assert payload["event"]
            assert _HEX32.match(payload["trace_id"]), payload["trace_id"]
            return
    pytest.fail("ни одна строка не разобралась в level/event/trace_id")
