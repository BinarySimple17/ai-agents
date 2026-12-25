"""Юнит-тесты админ-маршрутов матрицы прав `agent-api` (S11027).

`GET/PUT /admin/permissions`, `DELETE /admin/permissions/{role}/{table_name}`:
401/403/CSRF/422/404/503, события `admin.mutation` (`permission.upsert/delete`,
`object_type=permission`, `object_id=<role>:<table_name>`, `role`/`table_name`) и
`admin.unavailable`. Фейковый рантайм без инфры.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from fastapi.testclient import TestClient

from apps.agent_api import create_app
from text_to_sql_agent.application.ports.admin import (
    AdminNotFoundError,
    AdminUnavailableError,
    AdminValidationError,
    PermissionEntry,
)
from text_to_sql_agent.application.ports.auth_provider import AuthenticationError

_ADMIN_TOKEN = "admin-token"
_USER_TOKEN = "user-token"
_ADMIN = "u_admin"
_USER = "u_analyst"
_ORIGIN = "http://testserver"
_CSRF = {"X-Admin-CSRF": "1", "Origin": _ORIGIN}
_NOW = datetime(2026, 12, 24, 12, 0, tzinfo=UTC)


class _FakeAuth:
    def verify(self, token: str) -> str:
        mapping = {_ADMIN_TOKEN: _ADMIN, _USER_TOKEN: _USER}
        if token not in mapping:
            raise AuthenticationError("токен не распознан — запрос отклонён (fail-closed)")
        return mapping[token]


@dataclass
class _FakePermissions:
    entries: list[PermissionEntry] = field(
        default_factory=lambda: [
            PermissionEntry("analyst", "orders", "*", "curator", _NOW),
            PermissionEntry("hr_viewer", "employees", "employee_id", "curator", _NOW),
        ]
    )
    calls: list[tuple[str, Any]] = field(default_factory=list)
    down: bool = False

    def _check_down(self) -> None:
        if self.down:
            raise AdminUnavailableError("db down: secret-dsn")

    def list_permissions(self, role: str | None = None) -> list[PermissionEntry]:
        self._check_down()
        if role is not None and " " in role:
            raise AdminValidationError("некорректная роль")
        self.calls.append(("list", role))
        return [entry for entry in self.entries if role is None or entry.role == role]

    def upsert_permission(
        self, *, actor_user_id: str, role: str, table_name: str, columns: str
    ) -> PermissionEntry:
        self._check_down()
        if table_name == "nope":
            raise AdminValidationError("таблица отсутствует в каталоге agent_data_sources")
        entry = PermissionEntry(role, table_name.lower(), columns, actor_user_id, _NOW)
        self.calls.append(("upsert", (actor_user_id, role, table_name, columns)))
        return entry

    def delete_permission(
        self, *, actor_user_id: str, role: str, table_name: str
    ) -> PermissionEntry:
        self._check_down()
        if table_name == "missing":
            raise AdminNotFoundError("право не найдено")
        entry = PermissionEntry(role, table_name.lower(), "*", "curator", _NOW)
        self.calls.append(("delete", (actor_user_id, role, table_name)))
        return entry


class _Settings:
    auth_cookie_name = "auth_token"


@dataclass
class _Runtime:
    permissions: _FakePermissions
    settings: _Settings = field(default_factory=_Settings)
    events: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    admins: set[str] = field(default_factory=lambda: {_ADMIN})
    version: str = "test"

    def verify(self, token: str) -> str:
        return _FakeAuth().verify(token)

    def admin_is_admin(self, user_id: str) -> bool:
        return user_id in self.admins

    def record_event(self, event: str, fields: dict[str, Any]) -> None:
        self.events.append((event, fields))

    def admin_list_permissions(self, role: str | None = None) -> list[PermissionEntry]:
        return self.permissions.list_permissions(role)

    def admin_upsert_permission(
        self, *, actor_user_id: str, role: str, table_name: str, columns: str
    ) -> PermissionEntry:
        return self.permissions.upsert_permission(
            actor_user_id=actor_user_id, role=role, table_name=table_name, columns=columns
        )

    def admin_delete_permission(
        self, *, actor_user_id: str, role: str, table_name: str
    ) -> PermissionEntry:
        return self.permissions.delete_permission(
            actor_user_id=actor_user_id, role=role, table_name=table_name
        )

    def close(self) -> None:
        return None


def _runtime(**kwargs: Any) -> _Runtime:
    return _Runtime(permissions=_FakePermissions(**kwargs))


def _client(runtime: _Runtime) -> TestClient:
    return TestClient(create_app(runtime=runtime))  # type: ignore[arg-type]


def _auth(token: str = _ADMIN_TOKEN) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_permissions_require_identity_and_admin() -> None:
    runtime = _runtime()
    with _client(runtime) as client:
        assert client.get("/admin/permissions").status_code == 401
        assert client.get("/admin/permissions", headers=_auth(_USER_TOKEN)).status_code == 403
        assert client.get("/admin/permissions", headers=_auth()).status_code == 200
    assert any(event == "identity_rejected" for event, _ in runtime.events)


def test_list_permissions_filters_by_role_and_returns_iso() -> None:
    runtime = _runtime()
    with _client(runtime) as client:
        response = client.get("/admin/permissions", headers=_auth())
        filtered = client.get("/admin/permissions?role=analyst", headers=_auth())
        invalid = client.get("/admin/permissions?role=bad%20role", headers=_auth())
    assert response.status_code == 200
    assert response.json() == {
        "permissions": [
            {
                "role": "analyst",
                "table_name": "orders",
                "columns": "*",
                "updated_by": "curator",
                "updated_at": _NOW.isoformat(),
            },
            {
                "role": "hr_viewer",
                "table_name": "employees",
                "columns": "employee_id",
                "updated_by": "curator",
                "updated_at": _NOW.isoformat(),
            },
        ]
    }
    assert filtered.json()["permissions"] == [response.json()["permissions"][0]]
    assert invalid.status_code == 422
    assert invalid.json()["code"] == "validation_error"


def test_put_and_delete_require_csrf() -> None:
    runtime = _runtime()
    with _client(runtime) as client:
        for headers in (
            _auth(),
            {**_auth(), "X-Admin-CSRF": "1", "Origin": "http://evil.example"},
            {**_auth(), "X-Admin-CSRF": "1", "Origin": "null"},
            {**_auth(), "Origin": _ORIGIN},
        ):
            put = client.put(
                "/admin/permissions",
                headers=headers,
                json={"role": "analyst", "table_name": "orders", "columns": "*"},
            )
            delete = client.delete("/admin/permissions/analyst/orders", headers=headers)
            assert put.status_code == 403, headers
            assert delete.status_code == 403, headers
    assert len([e for e, _ in runtime.events if e == "admin.access_denied"]) == 8
    assert runtime.permissions.calls == []


def test_put_permission_upserts_and_emits_mutation() -> None:
    runtime = _runtime()
    with _client(runtime) as client:
        response = client.put(
            "/admin/permissions",
            headers={**_auth(), **_CSRF},
            json={"role": "analyst", "table_name": "Orders", "columns": "id, name"},
        )
    assert response.status_code == 200
    assert response.json() == {
        "role": "analyst",
        "table_name": "orders",
        "columns": "id, name",
        "updated_by": _ADMIN,
        "updated_at": _NOW.isoformat(),
    }
    mutations = [fields for event, fields in runtime.events if event == "admin.mutation"]
    assert mutations == [
        {
            "actor_user_id": _ADMIN,
            "action": "permission.upsert",
            "object_type": "permission",
            "object_id": "analyst:orders",
            "role": "analyst",
            "table_name": "orders",
        }
    ]
    assert "columns" not in mutations[0]
    assert runtime.permissions.calls == [("upsert", (_ADMIN, "analyst", "Orders", "id, name"))]


def test_put_validation_422_and_unavailable_503() -> None:
    runtime = _runtime()
    with _client(runtime) as client:
        pydantic_bad = client.put(
            "/admin/permissions",
            headers={**_auth(), **_CSRF},
            json={"role": "analyst", "table_name": "orders", "columns": ""},
        )
        business_bad = client.put(
            "/admin/permissions",
            headers={**_auth(), **_CSRF},
            json={"role": "analyst", "table_name": "nope", "columns": "*"},
        )
    assert pydantic_bad.status_code == 422
    assert business_bad.status_code == 422
    assert business_bad.json() == {
        "code": "validation_error",
        "message": "таблица отсутствует в каталоге agent_data_sources",
    }
    assert not [e for e, _ in runtime.events if e == "admin.mutation"]

    runtime.permissions.down = True
    with _client(runtime) as client:
        down = client.put(
            "/admin/permissions",
            headers={**_auth(), **_CSRF},
            json={"role": "analyst", "table_name": "orders", "columns": "*"},
        )
        down_get = client.get("/admin/permissions", headers=_auth())
    assert down.status_code == 503
    assert down_get.status_code == 503
    assert down_get.json() == {
        "code": "admin_unavailable",
        "message": "админ-контур временно недоступен",
    }
    assert down.json() == {
        "code": "admin_unavailable",
        "message": "админ-контур временно недоступен",
    }
    assert "secret-dsn" not in down.text
    assert len([e for e, _ in runtime.events if e == "admin.unavailable"]) >= 2


def test_delete_permission_ok_not_found_and_event() -> None:
    runtime = _runtime()
    with _client(runtime) as client:
        deleted = client.delete("/admin/permissions/analyst/Orders", headers={**_auth(), **_CSRF})
        missing = client.delete("/admin/permissions/analyst/missing", headers={**_auth(), **_CSRF})
    assert deleted.status_code == 200
    assert deleted.json() == {"role": "analyst", "table_name": "orders", "deleted": True}
    assert missing.status_code == 404
    assert missing.json()["code"] == "not_found"
    mutations = [fields for event, fields in runtime.events if event == "admin.mutation"]
    assert mutations == [
        {
            "actor_user_id": _ADMIN,
            "action": "permission.delete",
            "object_type": "permission",
            "object_id": "analyst:orders",
            "role": "analyst",
            "table_name": "orders",
        }
    ]
