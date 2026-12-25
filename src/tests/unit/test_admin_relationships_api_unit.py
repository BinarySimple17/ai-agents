"""Юнит-тесты HTTP-маршрутов реестра связей (S11029, без инфры).

`GET/POST/PUT /admin/relationships`, `POST .../activate`, `POST .../deprecate`:
401/403/CSRF/404/409/422/503, проброс фильтров/полей, `admin.mutation` actions
`relationship.*`, `new_edge_id` для замены и запуск фонового refresh-job.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient

from apps import agent_api
from apps.agent_api import create_app
from text_to_sql_agent.application.ports.admin import (
    AdminConflictError,
    AdminNotFoundError,
    AdminUnavailableError,
    AdminValidationError,
    Relationship,
    RelationshipFields,
    RelationshipMutationResult,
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
    def __init__(self) -> None:
        self._tokens = {_ADMIN_TOKEN: _ADMIN, _USER_TOKEN: _USER}

    def verify(self, token: str) -> str:
        if token not in self._tokens:
            raise AuthenticationError("токен не распознан — запрос отклонён (fail-closed)")
        return self._tokens[token]


def _fields(**overrides: Any) -> RelationshipFields:
    base: dict[str, Any] = {
        "left_table": "orders",
        "left_columns": ("customer_id",),
        "right_table": "customers",
        "right_columns": ("customer_id",),
        "join_operator": "=",
        "join_type": "inner",
        "cardinality": "n:1",
        "fanout_guard": False,
        "mandatory_predicates": {"orders.status": "paid"},
        "temporal": {"mode": "as_of"},
        "meaning": "заказ принадлежит клиенту",
        "intent_tags": ("buyer",),
        "usage_notes": None,
        "weight": 1.5,
        "domain": "sales",
        "owner": "curator",
    }
    base.update(overrides)
    return RelationshipFields(**base)


def _relationship(
    edge_id: str = "e_new",
    *,
    status: str = "draft",
    version: int = 1,
    replaced_by: str | None = None,
    fields: RelationshipFields | None = None,
) -> Relationship:
    return Relationship(
        edge_id=edge_id,
        version=version,
        status=status,
        replaced_by=replaced_by,
        fields=fields or _fields(),
        reviewed_at=_NOW if status == "active" else None,
        ci_report={"deferred": "BL-026"} if status == "active" else None,
        created_at=_NOW,
    )


def _payload(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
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
        "intent_tags": ["buyer"],
        "usage_notes": None,
        "weight": 1.5,
        "domain": "sales",
        "owner": "curator",
    }
    base.update(overrides)
    return base


def _result(
    relationship: Relationship,
    *,
    replaced_edge_id: str | None = None,
    refresh_job_id: int | None = None,
    rerun_requested: bool = False,
) -> RelationshipMutationResult:
    return RelationshipMutationResult(
        relationship=relationship,
        replaced_edge_id=replaced_edge_id,
        refresh_job_id=refresh_job_id,
        rerun_requested=rerun_requested,
    )


@dataclass
class _FakeRuntime:
    settings: Any = field(
        default_factory=lambda: type("S", (), {"auth_cookie_name": "auth_token"})()
    )
    version: str = "test"
    events: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    calls: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    relationships: list[Relationship] = field(default_factory=list)
    down: bool = False
    list_error: Exception | None = None
    create_result: RelationshipMutationResult | None = None
    update_result: RelationshipMutationResult | None = None
    activate_result: RelationshipMutationResult | None = None
    deprecate_result: RelationshipMutationResult | None = None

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

    def admin_list_relationships(
        self,
        *,
        status: str | None = None,
        table: str | None = None,
        domain: str | None = None,
    ) -> list[Relationship]:
        self.calls.append(("list", {"status": status, "table": table, "domain": domain}))
        self._check()
        if self.list_error is not None:
            raise self.list_error
        return list(self.relationships)

    def admin_create_relationship(
        self, *, actor_user_id: str, edge_id: str, fields: RelationshipFields
    ) -> RelationshipMutationResult:
        self.calls.append(
            ("create", {"actor_user_id": actor_user_id, "edge_id": edge_id, "fields": fields})
        )
        self._check()
        return self.create_result or _result(_relationship(edge_id))

    def admin_update_relationship(
        self,
        *,
        actor_user_id: str,
        edge_id: str,
        fields: RelationshipFields,
        new_edge_id: str | None = None,
    ) -> RelationshipMutationResult:
        self.calls.append(
            (
                "update",
                {
                    "actor_user_id": actor_user_id,
                    "edge_id": edge_id,
                    "fields": fields,
                    "new_edge_id": new_edge_id,
                },
            )
        )
        self._check()
        return self.update_result or _result(_relationship(edge_id, fields=fields))

    def admin_activate_relationship(
        self, *, actor_user_id: str, edge_id: str
    ) -> RelationshipMutationResult:
        self.calls.append(("activate", {"actor_user_id": actor_user_id, "edge_id": edge_id}))
        self._check()
        return self.activate_result or _result(_relationship(edge_id, status="active"))

    def admin_deprecate_relationship(
        self, *, actor_user_id: str, edge_id: str, replaced_by: str | None = None
    ) -> RelationshipMutationResult:
        self.calls.append(
            (
                "deprecate",
                {
                    "actor_user_id": actor_user_id,
                    "edge_id": edge_id,
                    "replaced_by": replaced_by,
                },
            )
        )
        self._check()
        return self.deprecate_result or _result(
            _relationship(edge_id, status="deprecated", replaced_by=replaced_by)
        )


@pytest.fixture()
def launches(monkeypatch: pytest.MonkeyPatch) -> list[tuple[object, int]]:
    recorded: list[tuple[object, int]] = []

    def _record(runtime, job_id):
        recorded.append((runtime, job_id))
        return True

    monkeypatch.setattr(agent_api, "_start_refresh_thread", _record)
    return recorded


def _auth(token: str = _ADMIN_TOKEN) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _mutation_events(runtime: _FakeRuntime) -> list[dict[str, Any]]:
    return [payload for event, payload in runtime.events if event == "admin.mutation"]


def test_auth_csrf_and_not_found_errors(launches) -> None:
    runtime = _FakeRuntime()
    with TestClient(create_app(runtime=runtime)) as client:
        assert client.get("/admin/relationships").status_code == 401
        assert client.get("/admin/relationships", headers=_auth(_USER_TOKEN)).status_code == 403
        assert (
            client.post(
                "/admin/relationships", headers=_auth(), json={"edge_id": "e_x", **_payload()}
            ).status_code
            == 403
        )
        assert (
            client.put("/admin/relationships/e_x", headers=_auth(), json=_payload()).status_code
            == 403
        )
        assert client.post("/admin/relationships/e_x/activate", headers=_auth()).status_code == 403
        assert client.post("/admin/relationships/e_x/deprecate", headers=_auth()).status_code == 403
        bad_csrf = client.post(
            "/admin/relationships/e_x/activate",
            headers={**_auth(), "X-Admin-CSRF": "0", "Origin": _ORIGIN},
        )
        assert bad_csrf.status_code == 403
        foreign_origin = client.put(
            "/admin/relationships/e_x",
            headers={**_auth(), "X-Admin-CSRF": "1", "Origin": "http://evil.example"},
            json=_payload(),
        )
        assert foreign_origin.status_code == 403
    assert runtime.calls == []
    assert launches == []


def test_list_filters_response_and_validation_error() -> None:
    runtime = _FakeRuntime(
        relationships=[
            _relationship("e_a", status="active"),
            _relationship("e_b", status="draft", version=2),
        ]
    )
    with TestClient(create_app(runtime=runtime)) as client:
        response = client.get(
            "/admin/relationships?status=active&table=orders&domain=sales",
            headers=_auth(),
        )
        assert response.status_code == 200
        assert runtime.calls[-1] == (
            "list",
            {"status": "active", "table": "orders", "domain": "sales"},
        )
        body = response.json()
        assert [row["edge_id"] for row in body["relationships"]] == ["e_a", "e_b"]
        first = body["relationships"][0]
        assert first["status"] == "active"
        assert first["left_columns"] == ["customer_id"]
        assert first["mandatory_predicates"] == {"orders.status": "paid"}
        assert first["intent_tags"] == ["buyer"]
        assert first["reviewed_at"] == _NOW.isoformat()
        assert first["ci_report"] == {"deferred": "BL-026"}
        assert first["created_at"] == _NOW.isoformat()
        assert "fields" not in first

        runtime.list_error = AdminValidationError("некорректный фильтр статуса")
        bad = client.get("/admin/relationships?status=archived", headers=_auth())
        assert bad.status_code == 422
        assert bad.json() == {"code": "validation_error", "message": "некорректный фильтр статуса"}


def test_create_draft_payload_event_and_no_launch(launches) -> None:
    runtime = _FakeRuntime()
    with TestClient(create_app(runtime=runtime)) as client:
        response = client.post(
            "/admin/relationships",
            headers={**_auth(), **_CSRF},
            json={"edge_id": "e_orders_customers", **_payload()},
        )
        assert response.status_code == 200, response.text
        kind, call = runtime.calls[-1]
        assert kind == "create"
        assert call["actor_user_id"] == _ADMIN
        assert call["edge_id"] == "e_orders_customers"
        assert call["fields"] == _fields()
        body = response.json()
        assert body["relationship"]["edge_id"] == "e_orders_customers"
        assert body["relationship"]["status"] == "draft"
        assert body["replaced_edge_id"] is None
        assert body["refresh_job_id"] is None
        assert body["rerun_requested"] is False
    assert launches == []
    assert _mutation_events(runtime) == [
        {
            "actor_user_id": _ADMIN,
            "action": "relationship.create",
            "object_type": "relationship",
            "object_id": "e_orders_customers",
        }
    ]


def test_put_draft_update_event_and_response(launches) -> None:
    runtime = _FakeRuntime()
    with TestClient(create_app(runtime=runtime)) as client:
        response = client.put(
            "/admin/relationships/e_draft",
            headers={**_auth(), **_CSRF},
            json=_payload(meaning="новый смысл"),
        )
        assert response.status_code == 200
        kind, call = runtime.calls[-1]
        assert kind == "update"
        assert call["edge_id"] == "e_draft"
        assert call["new_edge_id"] is None
        assert response.json()["relationship"]["meaning"] == "новый смысл"
        assert response.json()["replaced_edge_id"] is None
    assert launches == []
    assert _mutation_events(runtime)[-1] == {
        "actor_user_id": _ADMIN,
        "action": "relationship.update",
        "object_type": "relationship",
        "object_id": "e_draft",
    }


def test_put_active_replace_new_edge_id_event_and_launch(launches) -> None:
    runtime = _FakeRuntime(
        update_result=_result(
            _relationship("e_draft", version=2, fields=_fields(meaning="v2")),
            replaced_edge_id="e_active",
            refresh_job_id=14,
            rerun_requested=False,
        )
    )
    with TestClient(create_app(runtime=runtime)) as client:
        response = client.put(
            "/admin/relationships/e_active",
            headers={**_auth(), **_CSRF},
            json={"new_edge_id": "e_draft", **_payload(meaning="v2")},
        )
        assert response.status_code == 200
        kind, call = runtime.calls[-1]
        assert kind == "update"
        assert call["edge_id"] == "e_active"
        assert call["new_edge_id"] == "e_draft"
        body = response.json()
        assert body["relationship"]["edge_id"] == "e_draft"
        assert body["relationship"]["version"] == 2
        assert body["replaced_edge_id"] == "e_active"
        assert body["refresh_job_id"] == 14
        assert body["rerun_requested"] is False
    assert launches == [(runtime, 14)]
    assert _mutation_events(runtime) == [
        {
            "actor_user_id": _ADMIN,
            "action": "relationship.replace",
            "object_type": "relationship",
            "object_id": "e_active",
            "new_edge_id": "e_draft",
        }
    ]


def test_activate_event_and_launch(launches) -> None:
    runtime = _FakeRuntime(
        activate_result=_result(
            _relationship("e_orders_customers", status="active"),
            refresh_job_id=9,
        )
    )
    with TestClient(create_app(runtime=runtime)) as client:
        response = client.post(
            "/admin/relationships/e_orders_customers/activate", headers={**_auth(), **_CSRF}
        )
        assert response.status_code == 200
        kind, call = runtime.calls[-1]
        assert kind == "activate"
        assert call == {"actor_user_id": _ADMIN, "edge_id": "e_orders_customers"}
        body = response.json()
        assert body["relationship"]["status"] == "active"
        assert body["refresh_job_id"] == 9
    assert launches == [(runtime, 9)]
    assert _mutation_events(runtime) == [
        {
            "actor_user_id": _ADMIN,
            "action": "relationship.activate",
            "object_type": "relationship",
            "object_id": "e_orders_customers",
        }
    ]


def test_deprecate_optional_body_event_and_launch(launches) -> None:
    runtime = _FakeRuntime()
    with TestClient(create_app(runtime=runtime)) as client:
        response = client.post(
            "/admin/relationships/e_old/deprecate",
            headers={**_auth(), **_CSRF},
            json={"replaced_by": "e_new_active"},
        )
        assert response.status_code == 200
        kind, call = runtime.calls[-1]
        assert kind == "deprecate"
        assert call == {
            "actor_user_id": _ADMIN,
            "edge_id": "e_old",
            "replaced_by": "e_new_active",
        }
        body = response.json()
        assert body["relationship"]["status"] == "deprecated"
        assert body["relationship"]["replaced_by"] == "e_new_active"
        assert body["refresh_job_id"] is None

        no_body = client.post("/admin/relationships/e_old/deprecate", headers={**_auth(), **_CSRF})
        assert no_body.status_code == 200
        assert runtime.calls[-1][1]["replaced_by"] is None
    assert launches == []
    assert [event["action"] for event in _mutation_events(runtime)] == [
        "relationship.deprecate",
        "relationship.deprecate",
    ]


def test_deprecate_active_launches_refresh(launches) -> None:
    runtime = _FakeRuntime(
        deprecate_result=_result(
            _relationship("e_active", status="deprecated"),
            refresh_job_id=11,
            rerun_requested=True,
        )
    )
    with TestClient(create_app(runtime=runtime)) as client:
        response = client.post(
            "/admin/relationships/e_active/deprecate", headers={**_auth(), **_CSRF}
        )
        assert response.status_code == 200
        assert response.json()["refresh_job_id"] == 11
        assert response.json()["rerun_requested"] is True
    assert launches == [(runtime, 11)]


@pytest.mark.parametrize(
    ("exc", "status", "code"),
    [
        (AdminValidationError("невалидно"), 422, "validation_error"),
        (AdminConflictError("конфликт"), 409, "conflict"),
        (AdminNotFoundError("нет"), 404, "not_found"),
    ],
)
def test_business_error_mapping(exc: Exception, status: int, code: str, launches) -> None:
    runtime = _FakeRuntime()
    with TestClient(create_app(runtime=runtime)) as client:

        def _raise(*args: Any, **kwargs: Any) -> Any:
            raise exc

        runtime.admin_deprecate_relationship = _raise  # type: ignore[method-assign]
        response = client.post("/admin/relationships/e_x/deprecate", headers={**_auth(), **_CSRF})
        assert response.status_code == status
        assert response.json() == {"code": code, "message": str(exc)}
    assert _mutation_events(runtime) == []
    assert launches == []


def test_unavailable_maps_to_503_with_event_and_sanitized_message() -> None:
    runtime = _FakeRuntime(down=True)
    with TestClient(create_app(runtime=runtime)) as client:
        listed = client.get("/admin/relationships", headers=_auth())
        assert listed.status_code == 503
        assert listed.json()["code"] == "admin_unavailable"
        assert "secret" not in listed.json()["message"]
        created = client.post(
            "/admin/relationships",
            headers={**_auth(), **_CSRF},
            json={"edge_id": "e_x", **_payload()},
        )
        assert created.status_code == 503
        activated = client.post("/admin/relationships/e_x/activate", headers={**_auth(), **_CSRF})
        assert activated.status_code == 503
    unavailable = [payload for event, payload in runtime.events if event == "admin.unavailable"]
    assert len(unavailable) == 3
    assert all(payload["user_id"] == _ADMIN for payload in unavailable)


def test_extra_fields_in_request_are_rejected() -> None:
    runtime = _FakeRuntime()
    with TestClient(create_app(runtime=runtime)) as client:
        forged = client.post(
            "/admin/relationships",
            headers={**_auth(), **_CSRF},
            json={"edge_id": "e_x", "status": "active", **_payload()},
        )
        assert forged.status_code == 422
        forged_update = client.put(
            "/admin/relationships/e_x",
            headers={**_auth(), **_CSRF},
            json={"version": 99, **_payload()},
        )
        assert forged_update.status_code == 422
    assert runtime.calls == []
