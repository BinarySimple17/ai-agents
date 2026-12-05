"""Integration-тесты живого стека наблюдаемости (S18/feat-018).

Скипаются без плоскости телеметрии (как infra-скипы conftest): `make infra-obs-up`
поднимает jaeger/prometheus/grafana; тест не трогает LLM (события синтетические).

Проверяется контракт acceptance:
- спан прогона находится в Jaeger по `trace_id` (= OTel trace id, R1);
- `/metrics` того же рантайма отдаёт `agent_runs_total` после терминала;
- Prometheus скрейбит (таргеты up), Grafana жива и datasource Prometheus здоров.
"""

from __future__ import annotations

import json
import os
import socket
import time
from typing import Any
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from apps.agent_api import create_app
from text_to_sql_agent.application.ports.tracer import (
    EVENT_AGENT_START,
    EVENT_GRAPH_NODE,
    EVENT_LLM_COMPLETE,
)
from text_to_sql_agent.composition.observability import watch_breaker
from text_to_sql_agent.composition.runtime import AppRuntime
from text_to_sql_agent.config.settings import load_settings
from text_to_sql_agent.domain.entities import Trace
from text_to_sql_agent.infrastructure.observability.otel import OtelTelemetry

_HTTP_OK = 200
_SCRAPE_TIMEOUT_S = 45.0
_POLL_INTERVAL_S = 2.0
_TELEMETRY_PORTS = {"jaeger": 16686, "prometheus": 9090, "grafana": 3000}
_ALERTMANAGER_PORT = 9093
# Явный opt-in: профиль alerts не входит в базовый infra-obs-up, поэтому без
# флага отсутствие Alertmanager — skip (осознанно выключен), с флагом — fail
# (профиль обещан, но контейнер не поднялся/упал). Финальное ревью S18 I2.
_ALERTS_ENFORCED = os.getenv("OBSERVABILITY_ALERTS") == "1"
# Fallback пароля Grafana = дефолт docker-compose.yml (R4: .env переопределяет).
_DEFAULT_GRAFANA_PASSWORD = "local-dev-only-change-me"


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
    missing = [name for name, port in _TELEMETRY_PORTS.items() if not _reachable(port)]
    if missing:
        message = f"плоскость телеметрии не поднята ({', '.join(missing)}) — make infra-obs-up"
        # BL-073.5: enforced-флаг обещает полный контур — отсутствие базы = fail,
        # иначе гейт «молча зеленеет» (skip маскирует красный)
        if _ALERTS_ENFORCED:
            pytest.fail(f"OBSERVABILITY_ALERTS=1, но {message}")
        pytest.skip(message)


@pytest.fixture(scope="module")
def settings() -> Any:
    return load_settings()


@pytest.fixture(scope="module")
def urls(settings: Any) -> dict[str, str]:
    return {
        "jaeger": settings.jaeger_url.rstrip("/"),
        "prometheus": settings.prometheus_url.rstrip("/"),
        "grafana": settings.grafana_url.rstrip("/"),
    }


class _StubContainer:
    """Минимум для lifespan `/metrics`: реальные зависимости тесту не нужны."""

    def close(self) -> None:
        return None


class _OpenBreaker:
    """Реальный адаптер отдаёт состояние property (регресс C3 живого гейта)."""

    @property
    def breaker_open(self) -> bool:
        return True


def _poll_until(check: Any, *, timeout: float = _SCRAPE_TIMEOUT_S) -> Any:
    deadline = time.monotonic() + timeout
    last: Any = None
    while time.monotonic() < deadline:
        last = check()
        if last:
            return last
        time.sleep(_POLL_INTERVAL_S)
    return last


def _emit_run(telemetry: OtelTelemetry, trace_id: str) -> None:
    telemetry.record(
        Trace(
            event=EVENT_AGENT_START,
            payload={
                "trace_id": trace_id,
                "user_id": "u_analyst",
                "mode": "fsm",
                "question": "не попадает в телеметрию",
            },
        )
    )
    telemetry.record(Trace(event=EVENT_GRAPH_NODE, payload={"node": "generate_sql"}))
    telemetry.record(
        Trace(
            event=EVENT_LLM_COMPLETE,
            payload={
                "role": "mid",
                "model": "qwen3.8-9b",
                "tokens_in": 10,
                "tokens_out": 5,
                "cost_rub": 0.0,
                "latency_ms": 500,
                "ttft_ms": 100,
            },
        )
    )
    telemetry.write_run({"trace_id": trace_id, "outcome": "done"}, latency_ms=700)


def _jaeger_trace(urls: dict[str, str], trace_id: str) -> dict[str, Any] | None:
    response = httpx.get(f"{urls['jaeger']}/api/traces/{trace_id}", timeout=5)
    if response.status_code != _HTTP_OK:
        return None
    traces = response.json().get("data") or []
    return traces[0] if traces else None


def test_trace_lands_in_jaeger_and_metrics_exposed(settings: Any, urls: dict[str, str]) -> None:
    # Уникальный id на прогон: Jaeger сливает спаны по trace_id, а исторические
    # прогоны (в т.ч. до фикса C1) иначе попадут в выборку и дадут ложный фикс.
    trace_id = uuid4().hex
    telemetry = OtelTelemetry(
        traces_endpoint=settings.otel_traces_endpoint,
        service_name="agent-api-test",
        service_version="test",
        enabled=True,
    )
    watch_breaker(telemetry, _OpenBreaker())
    runtime = AppRuntime.from_parts(settings, _StubContainer(), telemetry=telemetry)
    with TestClient(create_app(runtime=runtime)) as client:
        _emit_run(telemetry, trace_id)
        telemetry.flush()
        metrics = client.get("/metrics")
        assert metrics.status_code == _HTTP_OK
        assert "agent_runs_total" in metrics.text
        assert 'agent_runs_total{status="ok"} 1.0' in metrics.text
        # Регресс C3: gauge читает property адаптера (без подключения — 0.0).
        assert "agent_breaker_open 1.0" in metrics.text

        trace = _poll_until(lambda: _jaeger_trace(urls, trace_id))
        assert trace is not None, "спан прогона не дошёл до Jaeger"
        assert trace["traceID"] == trace_id
        spans = {span["operationName"]: span for span in trace["spans"]}
        assert {"agent.run", "node.generate_sql", "llm.complete"} <= set(spans)
        # Регресс C1: Jaeger duration — микросекунды; 500 мс, а не 500 с.
        assert spans["llm.complete"]["duration"] == pytest.approx(500_000, rel=0.2)
        # Регресс C2: текст вопроса не уходит в атрибуты/трейс Jaeger.
        assert "не попадает в телеметрию" not in json.dumps(trace, ensure_ascii=False)


def test_prometheus_scrapes_targets(urls: dict[str, str]) -> None:
    def targets_up() -> bool:
        response = httpx.get(f"{urls['prometheus']}/api/v1/targets", timeout=5)
        if response.status_code != _HTTP_OK:
            return False
        active = response.json()["data"]["activeTargets"]
        health = {target["labels"]["job"]: target["health"] for target in active}
        # app-процесс в тесте не запущен (agent-api target down) — проверяем
        # сам контур скрейпа: Prometheus и бэкенды плоскости телеметрии.
        return all(health.get(job) == "up" for job in ("prometheus", "jaeger", "grafana"))

    assert _poll_until(targets_up), "Prometheus не скрейбит плоскость телеметрии"


def test_grafana_datasource_healthy(settings: Any, urls: dict[str, str]) -> None:
    # Пароль — из Settings (`.env`), fallback — дефолт compose для loopback-стенда.
    password = settings.grafana_admin_password.get_secret_value() or _DEFAULT_GRAFANA_PASSWORD
    response = httpx.get(
        f"{urls['grafana']}/api/datasources/uid/prometheus/health",
        auth=("admin", password),
        timeout=5,
    )
    assert response.status_code == _HTTP_OK, response.text
    assert response.json().get("status") == "OK"


def test_prometheus_forwards_alerts_to_alertmanager(urls: dict[str, str]) -> None:
    """Регресс I2 ре-ревью: правила alerts.yml доходят до Alertmanager.

    Профиль `observability-alerts` опционален — без него проверка скипается;
    с ним Prometheus обязан видеть target `alertmanager:9093` активным.
    """
    if not _reachable(_ALERTMANAGER_PORT):
        if _ALERTS_ENFORCED:
            pytest.fail(
                "OBSERVABILITY_ALERTS=1, но Alertmanager недоступен — make infra-obs-alerts-up"
            )
        pytest.skip("Alertmanager не поднят (профиль observability-alerts)")

    def active_alertmanagers() -> list[str]:
        response = httpx.get(f"{urls['prometheus']}/api/v1/alertmanagers", timeout=5)
        if response.status_code != _HTTP_OK:
            return []
        data = response.json().get("data") or {}
        return [
            item.get("url", "")
            for item in data.get("activeAlertmanagers") or []
            if "alertmanager" in item.get("url", "")
        ]

    assert _poll_until(active_alertmanagers), "Prometheus не доставляет алерты в Alertmanager"
