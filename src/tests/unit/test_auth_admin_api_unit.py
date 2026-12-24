"""Юнит-тесты админ-маршрутов `auth` (S11026) с фейковым рантаймом.

Проверяются: 401/403/CSRF/422/409/404, отсутствие хэшей/паролей в ответах,
события `admin.mutation`/`admin.access_denied`, guard последнего админа (409
`last_admin`), список пользователей и сброс пароля.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import pytest
from fastapi.testclient import TestClient

from apps.auth_service import create_app
from text_to_sql_agent.application.ports.admin import (
    AdminConflictError,
    AdminLastAdminError,
    AdminNotFoundError,
    AdminUnavailableError,
    AdminUser,
    AdminValidationError,
)
from text_to_sql_agent.application.ports.auth_provider import AuthenticationError

_ADMIN_TOKEN = "admin-token"
_USER_TOKEN = "user-token"
_ADMIN = "u_admin"
_USER = "u_analyst"
_ORIGIN = "http://testserver"
_CSRF = {"X-Admin-CSRF": "1", "Origin": _ORIGIN}


class _FakeProvider:
    def __init__(self, tokens: dict[str, str]) -> None:
        self._tokens = tokens

    def verify(self, token: str) -> str:
        if token not in self._tokens:
            raise AuthenticationError("токен не распознан — запрос отклонён (fail-closed)")
        return self._tokens[token]


class _FakeDirectory:
    def __init__(self, admins: set[str]) -> None:
        self._admins = admins

    def is_admin(self, user_id: str) -> bool:
        return user_id in self._admins


@dataclass
class _FakeAdminService:
    users: dict[str, bool] = field(default_factory=lambda: {"u_admin": True, "u_analyst": True})
    admins: set[str] = field(default_factory=lambda: {"u_admin"})
    calls: list[tuple[str, Any]] = field(default_factory=list)
    unavailable: bool = False
    last_admin_error: bool = False

    def _check_down(self) -> None:
        if self.unavailable:
            raise AdminUnavailableError("db down: secret-dsn")

    def list_users(self) -> list[AdminUser]:
        self._check_down()
        return [
            AdminUser(user_id, active, user_id in self.admins)
            for user_id, active in sorted(self.users.items())
        ]

    def create_user(self, *, actor_user_id: str, user_id: str, password: str) -> AdminUser:
        self._check_down()
        if user_id in self.users:
            raise AdminConflictError("пользователь уже существует")
        self.users[user_id] = True
        self.calls.append(("create", user_id, password))
        return AdminUser(user_id, True, False)

    def set_password(self, *, actor_user_id: str, user_id: str, password: str) -> None:
        self._check_down()
        if user_id not in self.users:
            raise AdminNotFoundError("пользователь не найден")
        self.calls.append(("password", user_id, password))

    def set_active(self, *, actor_user_id: str, user_id: str, active: bool) -> AdminUser:
        self._check_down()
        if user_id not in self.users:
            raise AdminNotFoundError("пользователь не найден")
        if not active and user_id in self.admins:
            if self.last_admin_error or len(self.admins) == 1:
                raise AdminLastAdminError("нельзя деактивировать последнего администратора")
            self.admins.discard(user_id)
        self.users[user_id] = active
        self.calls.append(("active", user_id, active))
        return AdminUser(user_id, active, user_id in self.admins)


@dataclass
class _StubRuntime:
    settings: Any
    provider: _FakeProvider
    directory: _FakeDirectory
    admin_service: _FakeAdminService
    events: list[tuple[str, dict[str, Any]]] = field(default_factory=list)

    def verify(self, token: str) -> str:
        return self.provider.verify(token)

    def admin_is_admin(self, user_id: str) -> bool:
        return self.directory.is_admin(user_id)

    def record_event(self, event: str, fields: dict[str, Any]) -> None:
        self.events.append((event, fields))

    def admin_list_users(self) -> list[AdminUser]:
        return self.admin_service.list_users()

    def admin_create_user(self, *, actor_user_id: str, user_id: str, password: str) -> AdminUser:
        return self.admin_service.create_user(
            actor_user_id=actor_user_id, user_id=user_id, password=password
        )

    def admin_set_password(self, *, actor_user_id: str, user_id: str, password: str) -> None:
        self.admin_service.set_password(
            actor_user_id=actor_user_id, user_id=user_id, password=password
        )

    def admin_set_active(self, *, actor_user_id: str, user_id: str, active: bool) -> AdminUser:
        return self.admin_service.set_active(
            actor_user_id=actor_user_id, user_id=user_id, active=active
        )

    def jwks(self) -> dict[str, Any]:
        return {"keys": []}

    def login(self, **_: Any) -> Any:
        raise AssertionError("login not used")


class _Settings:
    auth_cookie_name = "auth_token"
    auth_token_ttl_s = 3600
    auth_cookie_secure = False


def _runtime(**overrides: Any) -> _StubRuntime:
    service = _FakeAdminService(**overrides)
    return _StubRuntime(
        settings=_Settings(),
        provider=_FakeProvider({_ADMIN_TOKEN: _ADMIN, _USER_TOKEN: _USER}),
        directory=_FakeDirectory(service.admins),
        admin_service=service,
    )


def _client(runtime: _StubRuntime) -> TestClient:
    return TestClient(create_app(runtime=runtime))  # type: ignore[arg-type]


def _auth(token: str = _ADMIN_TOKEN) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_auth_admin_requires_identity_and_admin() -> None:
    runtime = _runtime()
    with _client(runtime) as client:
        assert client.get("/auth/admin/users").status_code == 401
        assert client.get("/auth/admin/users", headers=_auth(_USER_TOKEN)).status_code == 403
        assert client.get("/auth/admin/users", headers=_auth()).status_code == 200
    assert any(event == "identity_rejected" for event, _ in runtime.events)


def test_auth_admin_list_has_no_hashes() -> None:
    runtime = _runtime()
    with _client(runtime) as client:
        response = client.get("/auth/admin/users", headers=_auth())
    assert response.status_code == 200
    assert response.json() == {
        "users": [
            {"user_id": "u_admin", "is_active": True, "is_admin": True},
            {"user_id": "u_analyst", "is_active": True, "is_admin": False},
        ]
    }
    assert "password" not in response.text and "hash" not in response.text


def test_auth_admin_mutations_require_csrf() -> None:
    runtime = _runtime()
    with _client(runtime) as client:
        for headers in (
            _auth(),
            {**_auth(), "X-Admin-CSRF": "1", "Origin": "http://evil.example"},
            {**_auth(), "X-Admin-CSRF": "1", "Origin": "null"},
            {**_auth(), "Origin": _ORIGIN},
        ):
            response = client.post(
                "/auth/admin/users",
                headers=headers,
                json={"user_id": "u_new", "password": "pw"},
            )
            assert response.status_code == 403, headers
            assert response.json() == {"code": "forbidden", "message": "доступ запрещён"}
    denied = [event for event, _ in runtime.events if event == "admin.access_denied"]
    assert len(denied) == 4
    assert "u_new" not in runtime.admin_service.users


def test_auth_admin_create_list_password_and_duplicate() -> None:
    runtime = _runtime()
    secret = "S3cret-password"
    with _client(runtime) as client:
        created = client.post(
            "/auth/admin/users",
            headers={**_auth(), **_CSRF},
            json={"user_id": "u_new", "password": secret},
        )
        duplicate = client.post(
            "/auth/admin/users",
            headers={**_auth(), **_CSRF},
            json={"user_id": "u_new", "password": secret},
        )
        reset = client.post(
            "/auth/admin/users/u_new/password",
            headers={**_auth(), **_CSRF},
            json={"password": "another-secret"},
        )
        missing = client.post(
            "/auth/admin/users/u_missing/password",
            headers={**_auth(), **_CSRF},
            json={"password": "another-secret"},
        )
    assert created.status_code == 201
    assert created.json() == {"user_id": "u_new", "is_active": True, "is_admin": False}
    assert secret not in created.text
    assert duplicate.status_code == 409
    assert reset.status_code == 200
    assert reset.json() == {"user_id": "u_new", "password_reset": True}
    assert "another-secret" not in reset.text
    assert missing.status_code == 404
    mutations = [event for event, _ in runtime.events if event == "admin.mutation"]
    assert len(mutations) == 2
    assert runtime.admin_service.calls[0][0] == "create"


def test_auth_admin_validation_error_does_not_echo_password() -> None:
    runtime = _runtime()
    secret = "x" * 2000
    with _client(runtime) as client:
        response = client.post(
            "/auth/admin/users",
            headers={**_auth(), **_CSRF},
            json={"user_id": "u_new", "password": secret},
        )
    assert response.status_code == 422
    assert secret not in response.text
    assert "input" not in response.json()


def test_auth_admin_deactivate_last_admin_409_last_admin() -> None:
    runtime = _runtime()
    with _client(runtime) as client:
        response = client.post(
            "/auth/admin/users/u_admin/active",
            headers={**_auth(), **_CSRF},
            json={"active": False},
        )
    assert response.status_code == 409
    assert response.json()["code"] == "last_admin"
    assert runtime.admin_service.users["u_admin"] is True
    assert "u_admin" in runtime.admin_service.admins


def test_auth_admin_deactivate_removes_admin_when_another_remains() -> None:
    runtime = _runtime(admins={"u_admin", "u_analyst"})
    with _client(runtime) as client:
        response = client.post(
            "/auth/admin/users/u_analyst/active",
            headers={**_auth(), **_CSRF},
            json={"active": False},
        )
    assert response.status_code == 200
    assert response.json() == {"user_id": "u_analyst", "is_active": False, "is_admin": False}
    assert "u_analyst" not in runtime.admin_service.admins


def test_auth_admin_unavailable_503_safe_event() -> None:
    runtime = _runtime()
    runtime.admin_service.unavailable = True
    with _client(runtime) as client:
        response = client.get("/auth/admin/users", headers=_auth())
    assert response.status_code == 503
    assert response.json() == {
        "code": "admin_unavailable",
        "message": "админ-контур временно недоступен",
    }
    assert "secret-dsn" not in response.text
    assert any(event == "admin.unavailable" for event, _ in runtime.events)


def test_auth_admin_validation_business_error_422() -> None:
    runtime = _runtime()
    runtime.admin_service.create_user = lambda **_: (_ for _ in ()).throw(  # type: ignore[method-assign]
        AdminValidationError("некорректный идентификатор пользователя")
    )
    with _client(runtime) as client:
        response = client.post(
            "/auth/admin/users",
            headers={**_auth(), **_CSRF},
            json={"user_id": "u_new", "password": "pw"},
        )
    assert response.status_code == 422
    assert response.json() == {
        "code": "validation_error",
        "message": "некорректный идентификатор пользователя",
    }


@pytest.mark.parametrize("path", ["/auth/admin/users/u_x/active", "/auth/admin/users/u_x/password"])
def test_auth_admin_unknown_user_404(path: str) -> None:
    runtime = _runtime()
    body = {"active": False} if path.endswith("/active") else {"password": "pw"}
    with _client(runtime) as client:
        response = client.post(path, headers={**_auth(), **_CSRF}, json=body)
    assert response.status_code == 404
    assert response.json()["code"] == "not_found"
