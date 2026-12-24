"""Юнит-тесты админ-роутера `agent-api` (S11025/ADR-015) — без инфры.

`GET /admin/whoami` и `GET /admin/audit`: 401 без identity, 403 не-админу
(событие `identity_rejected`, `reason=admin_required`), 200 админу, 503 при
недоступности control-БД (событие `admin.unavailable`, без сырых деталей),
валидация `limit` (1…200). Сборка — `AppRuntime.from_parts` с фейками
(прецедент `test_agent_api_unit.py`).
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from apps.agent_api import (
    ADMIN_ACCESS_DENIED_EVENT,
    ADMIN_FORBIDDEN_CODE,
    ADMIN_FORBIDDEN_MESSAGE,
    ADMIN_UNAVAILABLE_CODE,
    ADMIN_UNAVAILABLE_EVENT,
    ADMIN_UNAVAILABLE_MESSAGE,
    create_app,
)
from tests.unit.fakes import RecordingTracer
from text_to_sql_agent.application.ports.admin import AuditEntry
from text_to_sql_agent.application.ports.auth_provider import AuthenticationError
from text_to_sql_agent.composition.runtime import AdminUnavailableError, AppRuntime
from text_to_sql_agent.config.settings import Settings
from text_to_sql_agent.infrastructure.observability.sse_sink_tracer import SseSinkTracer

_ADMIN_TOKEN = "admin-token"
_USER_TOKEN = "user-token"
_ADMIN = "u_admin"
_USER = "u_analyst"


def _settings(tmp_path: Path) -> Settings:
    return Settings(
        _env_file=None,
        llm_api_key=SecretStr("sk-test"),
        model_cheap="cheap",
        model_mid="mid",
        model_strong="strong",
        budget_per_request_rub=2.0,
        model_cheap_price_in=0,
        model_cheap_price_out=0,
        model_mid_price_in=0,
        model_mid_price_out=0,
        model_strong_price_in=0,
        model_strong_price_out=0,
        embedding_model="embed-1",
        postgres_dsn="postgresql://postgres:pw@127.0.0.1:5432/agent",
        business_postgres_dsn="postgresql://postgres:pw@127.0.0.1:5433/business",
        agent_ro_dsn="postgresql://agent_ro:pw@127.0.0.1:5433/business",
        agent_trace_dsn="postgresql://agent_trace:pw@127.0.0.1:5432/agent",
        valkey_url="redis://127.0.0.1:6379/0",
        neo4j_uri="bolt://127.0.0.1:7687",
        neo4j_user="neo4j",
        neo4j_password=SecretStr("pw"),
        agent_ro_password=SecretStr("agent_ro"),
        agent_planner_password=SecretStr("agent_planner"),
        agent_trace_password=SecretStr("agent_trace"),
        registry_writer_password=SecretStr("registry_writer"),
        agent_dev_tokens=SecretStr(f"{_USER}:{_USER_TOKEN},{_ADMIN}:{_ADMIN_TOKEN}"),
        trace_jsonl_path=tmp_path / "trace.jsonl",
        trace_db_enabled=False,
    )


class _FakeAuth:
    def __init__(self, tokens: dict[str, str]) -> None:
        self._tokens = tokens

    def verify(self, token: str) -> str:
        if token not in self._tokens:
            raise AuthenticationError("токен не распознан — запрос отклонён (fail-closed)")
        return self._tokens[token]


class _MinimalContainer:
    def __init__(self) -> None:
        self.auth_provider = _FakeAuth({_ADMIN_TOKEN: _ADMIN, _USER_TOKEN: _USER})
        self.tracer = RecordingTracer()
        self.closed = False

    def close(self) -> None:
        self.closed = True


class _FakeAdmin:
    def __init__(
        self,
        *,
        admins: set[str],
        entries: list[AuditEntry] | None = None,
        directory_down: bool = False,
        audit_down: bool = False,
    ) -> None:
        self.admins = admins
        self.entries = list(entries or [])
        self.directory_down = directory_down
        self.audit_down = audit_down
        self.limits: list[int] = []

    def is_admin(self, user_id: str) -> bool:
        if self.directory_down:
            raise AdminUnavailableError('db says: password authentication failed for "x"')
        return user_id in self.admins

    def audit_recent(self, limit: int = 50) -> list[AuditEntry]:
        self.limits.append(limit)
        if self.audit_down:
            raise AdminUnavailableError("db down: secret-dsn")
        return self.entries[:limit]


def _entry(log_id: int = 1) -> AuditEntry:
    return AuditEntry(
        log_id=log_id,
        actor_user_id=_ADMIN,
        action="user.deactivate",
        object_type="user",
        object_id="u_x",
        before={"is_active": True},
        after={"is_active": False},
        created_at=datetime(2026, 12, 24, 10, 30, tzinfo=UTC),
    )


def _runtime(
    tmp_path: Path,
    admin: _FakeAdmin | None = None,
    *,
    admin_present: bool = True,
) -> tuple[AppRuntime, _MinimalContainer]:
    container = _MinimalContainer()
    sink = SseSinkTracer()
    runtime = AppRuntime.from_parts(
        _settings(tmp_path),
        container,
        event_sink=sink,
        admin=admin
        if admin is not None
        else (_FakeAdmin(admins={_ADMIN}) if admin_present else None),
    )
    return runtime, container


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _client(runtime: AppRuntime) -> TestClient:
    return TestClient(create_app(runtime=runtime))


def test_whoami_requires_identity_401(tmp_path: Path) -> None:
    runtime, _ = _runtime(tmp_path)
    with _client(runtime) as client:
        response = client.get("/admin/whoami")
    assert response.status_code == 401
    assert response.json()["code"] == "unauthorized"


def test_whoami_rejects_invalid_token_401(tmp_path: Path) -> None:
    runtime, _ = _runtime(tmp_path)
    with _client(runtime) as client:
        response = client.get("/admin/whoami", headers=_auth("bad-token"))
    assert response.status_code == 401


def test_whoami_non_admin_403_and_event(tmp_path: Path) -> None:
    runtime, container = _runtime(tmp_path)
    with _client(runtime) as client:
        response = client.get("/admin/whoami", headers=_auth(_USER_TOKEN))
    assert response.status_code == 403
    assert response.json() == {"code": ADMIN_FORBIDDEN_CODE, "message": ADMIN_FORBIDDEN_MESSAGE}
    events = [
        trace for trace in container.tracer.events if trace.event == ADMIN_ACCESS_DENIED_EVENT
    ]
    assert len(events) == 1
    assert events[0].payload == {
        "reason": "admin_required",
        "user_id": _USER,
        "path": "/admin/whoami",
    }


def test_whoami_admin_200(tmp_path: Path) -> None:
    runtime, _ = _runtime(tmp_path)
    with _client(runtime) as client:
        response = client.get("/admin/whoami", headers=_auth(_ADMIN_TOKEN))
    assert response.status_code == 200
    assert response.json() == {"user_id": _ADMIN, "is_admin": True}


def test_whoami_directory_unavailable_503_safe(tmp_path: Path) -> None:
    runtime, container = _runtime(tmp_path, _FakeAdmin(admins=set(), directory_down=True))
    with _client(runtime) as client:
        response = client.get("/admin/whoami", headers=_auth(_ADMIN_TOKEN))
    assert response.status_code == 503
    assert response.json() == {
        "code": ADMIN_UNAVAILABLE_CODE,
        "message": ADMIN_UNAVAILABLE_MESSAGE,
    }
    body = response.text
    assert "password" not in body and "db says" not in body
    events = [trace for trace in container.tracer.events if trace.event == ADMIN_UNAVAILABLE_EVENT]
    assert len(events) == 1
    assert events[0].payload == {
        "user_id": _ADMIN,
        "path": "/admin/whoami",
        "error_class": "AdminUnavailableError",
    }


def test_whoami_without_admin_runtime_fails_closed(tmp_path: Path) -> None:
    runtime, _ = _runtime(tmp_path, admin_present=False)
    with _client(runtime) as client:
        response = client.get("/admin/whoami", headers=_auth(_ADMIN_TOKEN))
    assert response.status_code == 503
    assert response.json()["code"] == ADMIN_UNAVAILABLE_CODE


def test_audit_admin_200_payload_and_limit(tmp_path: Path) -> None:
    admin = _FakeAdmin(admins={_ADMIN}, entries=[_entry(2), _entry(1)])
    runtime, _ = _runtime(tmp_path, admin)
    with _client(runtime) as client:
        response = client.get("/admin/audit?limit=2", headers=_auth(_ADMIN_TOKEN))
    assert response.status_code == 200
    body = response.json()
    assert [row["log_id"] for row in body["entries"]] == [2, 1]
    first = body["entries"][0]
    assert first == {
        "log_id": 2,
        "actor_user_id": _ADMIN,
        "action": "user.deactivate",
        "object_type": "user",
        "object_id": "u_x",
        "before": {"is_active": True},
        "after": {"is_active": False},
        "created_at": "2026-12-24T10:30:00+00:00",
    }
    assert admin.limits == [2]


def test_audit_default_limit_is_50(tmp_path: Path) -> None:
    admin = _FakeAdmin(admins={_ADMIN})
    runtime, _ = _runtime(tmp_path, admin)
    with _client(runtime) as client:
        response = client.get("/admin/audit", headers=_auth(_ADMIN_TOKEN))
    assert response.status_code == 200
    assert response.json() == {"entries": []}
    assert admin.limits == [50]


@pytest.mark.parametrize("limit", [0, 201, -1])
def test_audit_limit_out_of_range_422(tmp_path: Path, limit: int) -> None:
    admin = _FakeAdmin(admins={_ADMIN})
    runtime, _ = _runtime(tmp_path, admin)
    with _client(runtime) as client:
        response = client.get(f"/admin/audit?limit={limit}", headers=_auth(_ADMIN_TOKEN))
    assert response.status_code == 422
    assert admin.limits == []


def test_audit_non_admin_403(tmp_path: Path) -> None:
    runtime, _ = _runtime(tmp_path)
    with _client(runtime) as client:
        response = client.get("/admin/audit", headers=_auth(_USER_TOKEN))
    assert response.status_code == 403
    assert runtime.admin is not None  # санity: админ-контур собран
    assert isinstance(response.json(), dict)


def test_audit_unavailable_503_without_raw_details(tmp_path: Path) -> None:
    admin = _FakeAdmin(admins={_ADMIN}, audit_down=True)
    runtime, container = _runtime(tmp_path, admin)
    with _client(runtime) as client:
        response = client.get("/admin/audit", headers=_auth(_ADMIN_TOKEN))
    assert response.status_code == 503
    assert response.json() == {
        "code": ADMIN_UNAVAILABLE_CODE,
        "message": ADMIN_UNAVAILABLE_MESSAGE,
    }
    assert "secret-dsn" not in response.text
    names = [trace.event for trace in container.tracer.events]
    assert names.count(ADMIN_UNAVAILABLE_EVENT) == 1


def test_audit_entry_payload_handles_null_fields(tmp_path: Path) -> None:
    entry = AuditEntry(
        log_id=7,
        actor_user_id=_ADMIN,
        action="catalog.update",
        object_type="catalog",
        object_id=None,
        before=None,
        after=None,
        created_at=None,
    )
    admin = _FakeAdmin(admins={_ADMIN}, entries=[entry])
    runtime, _ = _runtime(tmp_path, admin)
    with _client(runtime) as client:
        response = client.get("/admin/audit", headers=_auth(_ADMIN_TOKEN))
    assert response.status_code == 200
    row = response.json()["entries"][0]
    assert row["object_id"] is None and row["before"] is None and row["created_at"] is None


def test_admin_routes_absent_without_identity_for_unknown_path(tmp_path: Path) -> None:
    runtime, _ = _runtime(tmp_path)
    with _client(runtime) as client:
        response = client.get("/admin/unknown", headers=_auth(_ADMIN_TOKEN))
    assert response.status_code == 404
    assert isinstance(response.json(), dict)
