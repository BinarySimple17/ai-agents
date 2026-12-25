"""Юнит-тесты HTTP-маршрутов очереди заявок (S11030, без инфры).

`GET /admin/proposals` и `POST /admin/proposals/{proposal_id}/dismiss`:
401/403/CSRF/404/409/422/503, `limit` 1..200 default 50, сортировка/форма
ответа, событие `admin.mutation` action `proposal.dismiss`, отсутствие
аудита/события при отказе.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient

from apps.agent_api import create_app
from text_to_sql_agent.application.ports.admin import (
    ADMIN_ACTION_PROPOSAL_DISMISS,
    ADMIN_OBJECT_TYPE_PROPOSAL,
    ADMIN_PROPOSAL_STATUS_REJECTED,
    ADMIN_PROPOSALS_LIMIT_DEFAULT,
    AdminConflictError,
    AdminNotFoundError,
    AdminProposal,
    AdminUnavailableError,
    AdminValidationError,
)
from text_to_sql_agent.application.ports.auth_provider import AuthenticationError

_ADMIN_TOKEN = "admin-token"
_USER_TOKEN = "user-token"
_ADMIN = "u_admin"
_USER = "u_analyst"
_ORIGIN = "http://testserver"
_CSRF = {"X-Admin-CSRF": "1", "Origin": _ORIGIN}
_NOW = datetime(2026, 12, 25, 12, 0, tzinfo=UTC)


class _FakeAuth:
    def verify(self, token: str) -> str:
        mapping = {_ADMIN_TOKEN: _ADMIN, _USER_TOKEN: _USER}
        if token not in mapping:
            raise AuthenticationError("токен не распознан — запрос отклонён (fail-closed)")
        return mapping[token]


def _proposal(proposal_id: int = 1, **overrides: Any) -> AdminProposal:
    base: dict[str, Any] = {
        "proposal_id": proposal_id,
        "left_table": "orders",
        "right_table": "shipments",
        "question_sample": "какие отправления у заказа?",
        "hits": 3,
        "status": "open",
        "created_at": _NOW,
    }
    base.update(overrides)
    return AdminProposal(**base)


@dataclass
class _FakeRuntime:
    settings: Any = field(
        default_factory=lambda: type("S", (), {"auth_cookie_name": "auth_token"})()
    )
    version: str = "test"
    events: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    calls: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    proposals: list[AdminProposal] = field(
        default_factory=lambda: [_proposal(2, hits=3), _proposal(1, hits=1)]
    )
    down: bool = False
    list_error: Exception | None = None
    dismiss_error: Exception | None = None

    def verify(self, token: str) -> str:
        return _FakeAuth().verify(token)

    def admin_is_admin(self, user_id: str) -> bool:
        return user_id == _ADMIN

    def record_event(self, event: str, payload: dict[str, Any]) -> None:
        self.events.append((event, payload))

    def close(self) -> None:
        return None

    def _check(self) -> None:
        if self.down:
            raise AdminUnavailableError("db down postgresql://user:secret@host/db")

    def admin_list_proposals(
        self, limit: int = ADMIN_PROPOSALS_LIMIT_DEFAULT
    ) -> list[AdminProposal]:
        self.calls.append(("list", {"limit": limit}))
        self._check()
        if self.list_error is not None:
            raise self.list_error
        return list(self.proposals)[:limit]

    def admin_dismiss_proposal(self, *, actor_user_id: str, proposal_id: int) -> None:
        self.calls.append(("dismiss", {"actor_user_id": actor_user_id, "proposal_id": proposal_id}))
        self._check()
        if self.dismiss_error is not None:
            raise self.dismiss_error


def _auth(token: str = _ADMIN_TOKEN) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _mutation_events(runtime: _FakeRuntime) -> list[dict[str, Any]]:
    return [payload for event, payload in runtime.events if event == "admin.mutation"]


def test_guard_auth_and_csrf_before_object() -> None:
    runtime = _FakeRuntime()
    with TestClient(create_app(runtime=runtime)) as client:
        assert client.get("/admin/proposals").status_code == 401
        assert client.get("/admin/proposals", headers=_auth(_USER_TOKEN)).status_code == 403
        assert (
            client.post("/admin/proposals/1/dismiss", headers=_auth(_ADMIN_TOKEN)).status_code
            == 403
        )
        assert (
            client.post(
                "/admin/proposals/1/dismiss",
                headers=_auth(_USER_TOKEN),
                json={},
            ).status_code
            == 403
        )
    assert runtime.calls == []
    assert _mutation_events(runtime) == []


def test_list_filters_limit_and_response() -> None:
    runtime = _FakeRuntime()
    with TestClient(create_app(runtime=runtime)) as client:
        response = client.get("/admin/proposals", headers=_auth())
        assert response.status_code == 200
        assert response.json() == {
            "proposals": [
                {
                    "proposal_id": 2,
                    "left_table": "orders",
                    "right_table": "shipments",
                    "question_sample": "какие отправления у заказа?",
                    "hits": 3,
                    "status": "open",
                    "created_at": "2026-12-25T12:00:00+00:00",
                },
                {
                    "proposal_id": 1,
                    "left_table": "orders",
                    "right_table": "shipments",
                    "question_sample": "какие отправления у заказа?",
                    "hits": 1,
                    "status": "open",
                    "created_at": "2026-12-25T12:00:00+00:00",
                },
            ]
        }
        assert runtime.calls[-1] == ("list", {"limit": ADMIN_PROPOSALS_LIMIT_DEFAULT})
        assert (
            client.get("/admin/proposals?limit=2", headers=_auth()).json()["proposals"][0][
                "proposal_id"
            ]
            == 2
        )
        assert runtime.calls[-1] == ("list", {"limit": 2})
        for bad in ("0", "201", "abc"):
            assert client.get(f"/admin/proposals?limit={bad}", headers=_auth()).status_code == 422


def test_dismiss_success_event_and_status() -> None:
    runtime = _FakeRuntime()
    with TestClient(create_app(runtime=runtime)) as client:
        response = client.post(
            "/admin/proposals/7/dismiss",
            headers={**_auth(), **_CSRF},
            json={},
        )
    assert response.status_code == 200
    assert response.json() == {"proposal_id": 7, "status": ADMIN_PROPOSAL_STATUS_REJECTED}
    assert runtime.calls[-1] == (
        "dismiss",
        {"actor_user_id": _ADMIN, "proposal_id": 7},
    )
    assert _mutation_events(runtime) == [
        {
            "actor_user_id": _ADMIN,
            "action": ADMIN_ACTION_PROPOSAL_DISMISS,
            "object_type": ADMIN_OBJECT_TYPE_PROPOSAL,
            "object_id": "7",
        }
    ]


def test_dismiss_without_body_and_non_integer_id() -> None:
    runtime = _FakeRuntime()
    with TestClient(create_app(runtime=runtime)) as client:
        assert (
            client.post("/admin/proposals/7/dismiss", headers={**_auth(), **_CSRF}).status_code
            == 200
        )
        for bad in ("abc", "0", "-1"):
            assert (
                client.post(
                    f"/admin/proposals/{bad}/dismiss",
                    headers={**_auth(), **_CSRF},
                    json={},
                ).status_code
                == 422
            )
    assert _mutation_events(runtime) == [
        {
            "actor_user_id": _ADMIN,
            "action": ADMIN_ACTION_PROPOSAL_DISMISS,
            "object_type": ADMIN_OBJECT_TYPE_PROPOSAL,
            "object_id": "7",
        }
    ]


@pytest.mark.parametrize(
    ("exc", "status", "code"),
    [
        (AdminNotFoundError("заявка не найдена"), 404, "not_found"),
        (AdminConflictError("заявка уже обработана"), 409, "conflict"),
    ],
)
def test_dismiss_business_errors_without_audit_or_event(
    exc: Exception, status: int, code: str
) -> None:
    runtime = _FakeRuntime(dismiss_error=exc)
    with TestClient(create_app(runtime=runtime)) as client:
        response = client.post(
            "/admin/proposals/5/dismiss",
            headers={**_auth(), **_CSRF},
            json={},
        )
    assert response.status_code == status
    assert response.json() == {"code": code, "message": str(exc)}
    assert _mutation_events(runtime) == []


def test_unavailable_maps_to_503_with_event_and_sanitized_message() -> None:
    runtime = _FakeRuntime(down=True)
    with TestClient(create_app(runtime=runtime)) as client:
        listed = client.get("/admin/proposals", headers=_auth())
        dismissed = client.post(
            "/admin/proposals/1/dismiss",
            headers={**_auth(), **_CSRF},
            json={},
        )
    for response in (listed, dismissed):
        assert response.status_code == 503
        assert response.json()["code"] == "admin_unavailable"
        assert "secret" not in response.text
    events = [payload for event, payload in runtime.events if event == "admin.unavailable"]
    assert len(events) == 2
    assert _mutation_events(runtime) == []


def test_list_maps_admin_action_error() -> None:
    """BL-123: бизнес-отказ списка маппится в 4xx, а не в 500."""
    runtime = _FakeRuntime(list_error=AdminValidationError("некорректный запрос"))
    with TestClient(create_app(runtime=runtime)) as client:
        response = client.get("/admin/proposals", headers=_auth())
    assert response.status_code == 422
    assert response.json() == {"code": "validation_error", "message": "некорректный запрос"}


def test_unexpected_list_error_is_not_masked() -> None:
    runtime = _FakeRuntime(list_error=RuntimeError("boom"))
    with TestClient(create_app(runtime=runtime), raise_server_exceptions=False) as client:
        response = client.get("/admin/proposals", headers=_auth())
    assert response.status_code == 500
