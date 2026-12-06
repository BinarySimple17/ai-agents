"""Capability-check источника (S76/BL-067 1.5) — живая проба, обе топологии.

Проверяем на реальном стенде (single co-located и split — subset
`make check-topologies`): проба под data-каналом даёт PASS по обязательным
проверкам (RLS на демо-стенде включена — PASS, не ложный UNKNOWN), дрейф
role-default честно FAIL, сервисный DSN (`postgres_dsn`) индуцированно FAIL и
гейтит `/ask`/`/readyz` (R3), а неудачная проба не утекает DSN/паролем в событие
(R8). Скипаются без инфры (conftest).
"""

import os

import pytest
from fastapi.testclient import TestClient
from psycopg.conninfo import make_conninfo

from apps.agent_api import create_app
from tests.unit.fakes import RecordingTracer
from text_to_sql_agent.application.ports.tracer import (
    EVENT_CAPABILITY_CHECK,
    EVENT_CAPABILITY_FAIL,
    EVENT_CAPABILITY_UNAVAILABLE,
)
from text_to_sql_agent.composition.capability import CapabilityMonitor
from text_to_sql_agent.composition.runtime import AppRuntime
from text_to_sql_agent.config.settings import load_settings
from text_to_sql_agent.infrastructure.persistence.dev_token_auth import DevTokenAuth
from text_to_sql_agent.infrastructure.persistence.pg_capability_probe import (
    ALL_CHECKS,
    CHECK_READ_ONLY,
    REASON_ROLE_DEFAULT_OFF,
    CapabilityStatus,
    PgCapabilityProbe,
)
from text_to_sql_agent.infrastructure.persistence.pg_permission_store import PgPermissionStore

_PASS = CapabilityStatus.PASS
_FAIL = CapabilityStatus.FAIL
_UNKNOWN = CapabilityStatus.UNKNOWN
_TOKEN = "dev-analyst-token"
_USER = "u_analyst"


def _env(name: str) -> str:
    value = os.getenv(name)
    if not value:
        pytest.skip(f"{name} не задан — скопируйте .env.example в .env")
    return value


def _world_schema() -> str:
    return os.getenv("WORLD_SCHEMA", "public").strip().lower() or "public"


def _probe(*, ro_dsn: str | None = None, service_dsn: bool = False) -> PgCapabilityProbe:
    """Проба: data-канал (agent_ro) и allowlist реестра (planner/control).

    `service_dsn=True` — индуцированный FAIL: сервисный владелец схемы не
    read-only и имеет лишние права; `ro_dsn` — имитация дрейфа/плохого DSN.
    """
    ro = _env("POSTGRES_DSN") if service_dsn else (ro_dsn or _env("AGENT_RO_DSN"))
    store = PgPermissionStore(_env("AGENT_PLANNER_DSN"), world_schema=_world_schema())
    return PgCapabilityProbe(
        ro,
        allowlist_provider=store.data_catalog,
        world_schema=_world_schema(),
    )


def _statuses(report) -> dict[str, CapabilityStatus]:
    return {check.name: check.status for check in report.checks}


def test_probe_passes_on_stand(postgres_available) -> None:
    """R4–R7/R11: стенд (обе топологии) обязан быть PASS по всем проверкам."""
    report = _probe().probe()
    statuses = _statuses(report)
    assert statuses == {name: _PASS for name in ALL_CHECKS}, report.payload()
    assert report.overall is _PASS


def test_read_only_drift_is_reported_honestly(postgres_available) -> None:
    """R4: дрейф role-default (сессионные options, S45-прецедент) — FAIL, не PASS."""
    drifted = make_conninfo(_env("AGENT_RO_DSN"), options="-c default_transaction_read_only=off")
    report = _probe(ro_dsn=drifted).probe()
    checks = {check.name: check for check in report.checks}
    assert checks[CHECK_READ_ONLY].status is _FAIL
    assert checks[CHECK_READ_ONLY].reason == REASON_ROLE_DEFAULT_OFF
    assert report.overall is _FAIL


def test_service_dsn_is_fail_and_gates_api(postgres_available) -> None:
    """R3/R11: сервисный DSN (не read-only, лишние права) — FAIL и 503 на входе."""
    tracer = RecordingTracer()
    monitor = CapabilityMonitor(_probe(service_dsn=True), tracer, interval_s=60)
    report = monitor.refresh()
    assert report.overall is _FAIL
    assert monitor.blocks_run() is True
    assert EVENT_CAPABILITY_CHECK in tracer.names()
    assert EVENT_CAPABILITY_FAIL in tracer.names()

    settings = load_settings()
    container = _StubContainer(capability_monitor=monitor)
    runtime = AppRuntime.from_parts(settings, container)
    client = TestClient(create_app(runtime=runtime))

    ready = client.get("/readyz")
    assert ready.status_code == 503
    assert ready.json()["capability"]["status"] == "fail"

    ask = client.post(
        "/ask", json={"question": "вопрос"}, headers={"Authorization": f"Bearer {_TOKEN}"}
    )
    assert ask.status_code == 503
    assert ask.json()["code"] == "capability_failed"
    assert container.answer_question.calls == 0  # граф не запускался


def test_failed_probe_does_not_leak_dsn_sentinel(postgres_available) -> None:
    """R8: сбой пробы (неверный пароль) → UNKNOWN, сентинел не в событиях/report."""
    sentinel = "S76-CAPABILITY-SENTINEL"
    bad_dsn = make_conninfo(_env("AGENT_RO_DSN"), password=sentinel)
    tracer = RecordingTracer()
    monitor = CapabilityMonitor(_probe(ro_dsn=bad_dsn), tracer, interval_s=60)
    report = monitor.refresh()
    assert report.overall is _UNKNOWN
    assert monitor.blocks_run() is False
    assert EVENT_CAPABILITY_UNAVAILABLE in tracer.names()
    serialized = repr([(trace.event, trace.payload) for trace in tracer.events])
    assert sentinel not in serialized
    assert sentinel not in repr(report.payload())
    settings = load_settings()
    runtime = AppRuntime.from_parts(settings, _StubContainer(capability_monitor=monitor))
    ready = TestClient(create_app(runtime=runtime)).get("/readyz")
    assert sentinel not in ready.text


class _Ping:
    def ping(self) -> None:
        return None


class _NeverRun:
    calls = 0

    def run(self, *args: object, **kwargs: object) -> object:
        type(self).calls += 1
        raise AssertionError("границa API не должна запускать граф при FAIL")


class _StubContainer:
    """Минимальный контейнер для гейта API: identity + health + монитор."""

    def __init__(self, *, capability_monitor: CapabilityMonitor) -> None:
        self.auth_provider = DevTokenAuth({_USER: _TOKEN})
        self.answer_question = _NeverRun()
        self.executor = _Ping()
        self.checkpointer = _Ping()
        self.capability_monitor = capability_monitor
