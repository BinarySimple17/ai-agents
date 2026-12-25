"""Юнит-тесты админ-маршрутов ролей пользователей `agent-api` (S11026).

`GET /admin/roles`, `GET/POST/DELETE /admin/users/{id}/roles` и collection
`DELETE`: 401/403/CSRF/409/422/404/503, события `admin.mutation` /
`admin.access_denied` / `admin.unavailable`. Фейковый рантайм без инфры.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from fastapi.testclient import TestClient

from apps.agent_api import create_app
from text_to_sql_agent.application.ports.admin import (
    AdminConflictError,
    AdminNotFoundError,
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


class _FakeAuth:
    def verify(self, token: str) -> str:
        mapping = {_ADMIN_TOKEN: _ADMIN, _USER_TOKEN: _USER}
        if token not in mapping:
            raise AuthenticationError("токен не распознан — запрос отклонён (fail-closed)")
        return mapping[token]


@dataclass
class _FakeRoles:
    roles_by_user: dict[str, list[str]] = field(default_factory=lambda: {"u_analyst": ["analyst"]})
    catalog_roles: list[str] = field(default_factory=lambda: ["analyst", "logistics_viewer"])
    calls: list[tuple[str, str, str | None]] = field(default_factory=list)
    down: bool = False

    def _check_down(self) -> None:
        if self.down:
            raise AdminUnavailableError("db down: secret-dsn")

    def list_roles(self) -> list[str]:
        self._check_down()
        used = {role for roles in self.roles_by_user.values() for role in roles}
        return sorted(set(self.catalog_roles) | used)

    def list_user_roles(self, user_id: str) -> list[str]:
        self._check_down()
        return sorted(self.roles_by_user.get(user_id, []))

    def assign_role(self, *, actor_user_id: str, user_id: str, role: str) -> list[str]:
        self._check_down()
        if role not in self.catalog_roles:
            raise AdminValidationError("роль отсутствует в agent_permissions")
        current = self.roles_by_user.setdefault(user_id, [])
        if role in current:
            raise AdminConflictError("роль уже назначена пользователю")
        current.append(role)
        self.calls.append(("assign", user_id, role))
        return sorted(current)

    def unassign_role(self, *, actor_user_id: str, user_id: str, role: str) -> list[str]:
        self._check_down()
        current = self.roles_by_user.get(user_id, [])
        if role not in current:
            raise AdminNotFoundError("роль не назначена пользователю")
        current.remove(role)
        self.calls.append(("unassign", user_id, role))
        return sorted(current)

    def unassign_all_roles(self, *, actor_user_id: str, user_id: str) -> list[str]:
        self._check_down()
        current = self.roles_by_user.get(user_id, [])
        if current:
            self.calls.append(("unassign_all", user_id, None))
        self.roles_by_user[user_id] = []
        return []


class _Settings:
    auth_cookie_name = "auth_token"


@dataclass
class _Runtime:
    roles: _FakeRoles
    events: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    settings: _Settings = field(default_factory=_Settings)
    admins: set[str] = field(default_factory=lambda: {_ADMIN})
    version: str = "test"

    def verify(self, token: str) -> str:
        return _FakeAuth().verify(token)

    def admin_is_admin(self, user_id: str) -> bool:
        return user_id in self.admins

    def record_event(self, event: str, fields: dict[str, Any]) -> None:
        self.events.append((event, fields))

    def admin_list_roles(self) -> list[str]:
        return self.roles.list_roles()

    def admin_list_user_roles(self, user_id: str) -> list[str]:
        return self.roles.list_user_roles(user_id)

    def admin_assign_role(self, *, actor_user_id: str, user_id: str, role: str) -> list[str]:
        return self.roles.assign_role(actor_user_id=actor_user_id, user_id=user_id, role=role)

    def admin_unassign_role(self, *, actor_user_id: str, user_id: str, role: str) -> list[str]:
        return self.roles.unassign_role(actor_user_id=actor_user_id, user_id=user_id, role=role)

    def admin_unassign_all_roles(self, *, actor_user_id: str, user_id: str) -> list[str]:
        return self.roles.unassign_all_roles(actor_user_id=actor_user_id, user_id=user_id)

    def close(self) -> None:
        return None


def _runtime(**role_overrides: Any) -> _Runtime:
    return _Runtime(roles=_FakeRoles(**role_overrides))


def _client(runtime: _Runtime) -> TestClient:
    return TestClient(create_app(runtime=runtime))  # type: ignore[arg-type]


def _auth(token: str = _ADMIN_TOKEN) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_roles_requires_identity_and_admin() -> None:
    runtime = _runtime()
    with _client(runtime) as client:
        assert client.get("/admin/roles").status_code == 401
        assert client.get("/admin/roles", headers=_auth(_USER_TOKEN)).status_code == 403
        assert client.get("/admin/roles", headers=_auth()).status_code == 200
    assert any(event == "identity_rejected" for event, _ in runtime.events)


def test_list_roles_and_user_roles() -> None:
    runtime = _runtime()
    with _client(runtime) as client:
        roles = client.get("/admin/roles", headers=_auth())
        user_roles = client.get("/admin/users/u_analyst/roles", headers=_auth())
        empty = client.get("/admin/users/u_nobody/roles", headers=_auth())
    assert roles.status_code == 200
    assert roles.json()["roles"] == ["analyst", "logistics_viewer"]
    assert user_roles.status_code == 200
    assert user_roles.json() == {"user_id": "u_analyst", "roles": ["analyst"]}
    assert empty.json() == {"user_id": "u_nobody", "roles": []}


def test_role_mutations_require_csrf() -> None:
    runtime = _runtime()
    with _client(runtime) as client:
        for headers in (
            _auth(),
            {**_auth(), "X-Admin-CSRF": "1", "Origin": "http://evil.example"},
            {**_auth(), "X-Admin-CSRF": "1", "Origin": "null"},
            {**_auth(), "Origin": _ORIGIN},
        ):
            response = client.post(
                "/admin/users/u_analyst/roles", headers=headers, json={"role": "analyst"}
            )
            assert response.status_code == 403, headers
            assert response.json() == {"code": "forbidden", "message": "доступ запрещён"}
    assert len([e for e, _ in runtime.events if e == "admin.access_denied"]) == 4
    assert runtime.roles.calls == []


def test_assign_unassign_single_and_all() -> None:
    runtime = _runtime()
    with _client(runtime) as client:
        assigned = client.post(
            "/admin/users/u_analyst/roles",
            headers={**_auth(), **_CSRF},
            json={"role": "logistics_viewer"},
        )
        duplicate = client.post(
            "/admin/users/u_analyst/roles",
            headers={**_auth(), **_CSRF},
            json={"role": "logistics_viewer"},
        )
        unknown = client.post(
            "/admin/users/u_analyst/roles",
            headers={**_auth(), **_CSRF},
            json={"role": "no_such_role"},
        )
        unassigned = client.delete(
            "/admin/users/u_analyst/roles/logistics_viewer",
            headers={**_auth(), **_CSRF},
        )
        missing = client.delete(
            "/admin/users/u_analyst/roles/logistics_viewer",
            headers={**_auth(), **_CSRF},
        )
        all_removed = client.delete(
            "/admin/users/u_analyst/roles",
            headers={**_auth(), **_CSRF},
        )
    assert assigned.status_code == 200
    assert assigned.json() == {"user_id": "u_analyst", "roles": ["analyst", "logistics_viewer"]}
    assert duplicate.status_code == 409
    assert unknown.status_code == 422
    assert unassigned.status_code == 200
    assert unassigned.json() == {"user_id": "u_analyst", "roles": ["analyst"]}
    assert missing.status_code == 404
    assert missing.json()["code"] == "not_found"
    assert all_removed.status_code == 200
    assert all_removed.json() == {"user_id": "u_analyst", "roles": []}
    mutations = [payload for event, payload in runtime.events if event == "admin.mutation"]
    assert len(mutations) == 3
    assert {item["action"] for item in mutations} == {"user_role.assign", "user_role.unassign"}
    assert any(item.get("role") == "logistics_viewer" for item in mutations)


def test_roles_unavailable_503_safe_event() -> None:
    runtime = _runtime()
    runtime.roles.down = True
    with _client(runtime) as client:
        response = client.get("/admin/roles", headers=_auth())
    assert response.status_code == 503
    assert response.json() == {
        "code": "admin_unavailable",
        "message": "админ-контур временно недоступен",
    }
    assert "secret-dsn" not in response.text
    assert any(event == "admin.unavailable" for event, _ in runtime.events)


def test_roles_path_validation_422() -> None:
    runtime = _runtime()
    with _client(runtime) as client:
        response = client.post(
            "/admin/users/u_analyst/roles",
            headers={**_auth(), **_CSRF},
            json={"role": ""},
        )
    assert response.status_code == 422
    assert runtime.roles.calls == []
