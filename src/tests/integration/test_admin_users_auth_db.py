"""Integration-тесты админ-API пользователей `auth` (S11026, ADR-015 v1.1).

Свежая scratch control-БД: реальные `AuthAdminService`/`PgAdminDirectory` под
`auth_owner`, HTTP-маршруты `/auth/admin/users*`, аудит в той же транзакции,
снятие `agent_admins` при деактивации админа, защита последнего админа,
старый JWT деактивированного админа → 403, событие CSRF/мутации. Скипаются
без инфры (conftest).
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from argon2 import PasswordHasher
from fastapi.testclient import TestClient

from apps.auth_service import create_app
from text_to_sql_agent.application.ports.auth_provider import AuthenticationError
from text_to_sql_agent.composition.auth_runtime import AuthRuntime
from text_to_sql_agent.config.settings import load_settings
from text_to_sql_agent.infrastructure.auth.admin_service import AuthAdminService
from text_to_sql_agent.infrastructure.guardrails.rate_limiter import UserRateLimiter
from text_to_sql_agent.infrastructure.persistence.pg_admin_directory import PgAdminDirectory

REPO_ROOT = Path(__file__).resolve().parents[3]
_SCRATCH_PREFIX = "agent_s11026_auth_"
_ADMIN_TOKEN = "admin-token-s11026"
_USER_TOKEN = "user-token-s11026"
_ADMIN2_TOKEN = "admin2-token-s11026"
_ADMIN = "u_admin"
_ADMIN2 = "u_admin2"
_ORIGIN = "http://testserver"
_CSRF = {"X-Admin-CSRF": "1", "Origin": _ORIGIN}


class _FakeProvider:
    def __init__(self) -> None:
        self._tokens = {
            _ADMIN_TOKEN: _ADMIN,
            _USER_TOKEN: "u_analyst",
            _ADMIN2_TOKEN: _ADMIN2,
        }

    def verify(self, token: str) -> str:
        if token not in self._tokens:
            raise AuthenticationError("токен не распознан — запрос отклонён (fail-closed)")
        return self._tokens[token]


class _StubService:
    def jwks(self) -> dict[str, object]:
        return {"keys": []}

    def authenticate(self, user_id: str, password: str) -> str | None:
        return None


def _with_database(dsn: str, dbname: str) -> str:
    parts = urlsplit(dsn)
    return urlunsplit((parts.scheme, parts.netloc, f"/{dbname}", parts.query, parts.fragment))


@contextmanager
def _scratch_control() -> Iterator[str]:
    """Scratch control-БД на head; yield admin DSN (postgres)."""
    admin_dsn = load_settings().postgres_dsn.get_secret_value()
    name = f"{_SCRATCH_PREFIX}{uuid.uuid4().hex[:10]}"
    with psycopg.connect(admin_dsn, autocommit=True) as conn:
        conn.execute(f'CREATE DATABASE "{name}"')
    try:
        scratch_admin_dsn = _with_database(admin_dsn, name)
        config = Config(str(REPO_ROOT / "alembic.ini"))
        config.set_main_option("sqlalchemy.url", scratch_admin_dsn.replace("%", "%%"))
        command.upgrade(config, "head")
        yield scratch_admin_dsn
    finally:
        with psycopg.connect(admin_dsn, autocommit=True) as conn:
            conn.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


@pytest.fixture()
def scratch_control(postgres_available) -> Iterator[str]:
    with _scratch_control() as dsn:
        with psycopg.connect(dsn) as conn:
            conn.execute(
                "INSERT INTO auth.auth_users (user_id, password_hash) VALUES "
                "('u_admin', 'seed-hash'), ('u_analyst', 'seed-hash')"
            )
            conn.commit()
        yield dsn


def _auth_owner_dsn(scratch_admin_dsn: str) -> str:
    settings = load_settings()
    parts = urlsplit(settings.auth_owner_dsn)
    scratch = urlsplit(scratch_admin_dsn)
    return urlunsplit((parts.scheme, parts.netloc, scratch.path, parts.query, parts.fragment))


def _runtime(scratch_admin_dsn: str) -> AuthRuntime:
    settings = load_settings()
    owner_dsn = _auth_owner_dsn(scratch_admin_dsn)
    return AuthRuntime(
        settings=settings,
        service=_StubService(),  # type: ignore[arg-type]
        ip_limiter=UserRateLimiter(per_minute=20),
        login_limiter=UserRateLimiter(per_minute=5),
        provider=_FakeProvider(),
        directory=PgAdminDirectory(owner_dsn),
        admin_service=AuthAdminService(dsn=owner_dsn),
    )


def _auth(token: str = _ADMIN_TOKEN) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _audit_rows(scratch_admin_dsn: str) -> list[tuple[object, ...]]:
    with psycopg.connect(scratch_admin_dsn) as conn:
        return conn.execute(
            "SELECT actor_user_id, action, object_type, object_id, before, after "
            "FROM agent_admin_audit_log ORDER BY log_id"
        ).fetchall()


@contextmanager
def _capture_events() -> Iterator[list[str]]:
    """Собрать события `agent.events` через собственный handler (без caplog)."""
    captured: list[str] = []

    class _Handler(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            event = getattr(record, "event", None)
            if event:
                captured.append(str(event))

    handler = _Handler()
    logger = logging.getLogger("agent.events")
    previous_level = logger.level
    previous_disabled = logger.disabled
    # Alembic (fileConfig при миграции scratch-БД) отключает существующие логгеры.
    logger.setLevel(logging.INFO)
    logger.disabled = False
    logger.addHandler(handler)
    try:
        yield captured
    finally:
        logger.removeHandler(handler)
        logger.setLevel(previous_level)
        logger.disabled = previous_disabled


def test_auth_admin_users_crud_and_audit(scratch_control: str) -> None:
    runtime = _runtime(scratch_control)
    secret = "S3cret-s11026-password"
    with TestClient(create_app(runtime=runtime)) as client:
        # 401/403 и CSRF-отказ с событием admin.access_denied.
        assert client.get("/auth/admin/users").status_code == 401
        assert client.get("/auth/admin/users", headers=_auth(_USER_TOKEN)).status_code == 403
        with _capture_events() as events:
            denied = client.post(
                "/auth/admin/users",
                headers={**_auth(), "Origin": "http://evil.example"},
                json={"user_id": "u_new", "password": secret},
            )
        assert denied.status_code == 403
        assert "admin.access_denied" in events, (denied.text, events)

        with _capture_events() as events:
            created = client.post(
                "/auth/admin/users",
                headers={**_auth(), **_CSRF},
                json={"user_id": "u_new", "password": secret},
            )
        assert created.status_code == 201
        assert created.json() == {"user_id": "u_new", "is_active": True, "is_admin": False}
        assert secret not in created.text and "hash" not in created.text
        assert "admin.mutation" in events

        duplicate = client.post(
            "/auth/admin/users",
            headers={**_auth(), **_CSRF},
            json={"user_id": "u_new", "password": secret},
        )
        assert duplicate.status_code == 409
        assert duplicate.json() == {"code": "conflict", "message": "пользователь уже существует"}

        # Сброс пароля реально меняет argon2-хэш; аудит без пароля/хэша.
        new_secret = "Another-s11026-password"
        reset = client.post(
            "/auth/admin/users/u_new/password",
            headers={**_auth(), **_CSRF},
            json={"password": new_secret},
        )
        assert reset.status_code == 200
        assert reset.json() == {"user_id": "u_new", "password_reset": True}
        assert new_secret not in reset.text and "hash" not in reset.text
        with psycopg.connect(scratch_control) as conn:
            (password_hash,) = conn.execute(
                "SELECT password_hash FROM auth.auth_users WHERE user_id = 'u_new'"
            ).fetchone()
        assert PasswordHasher().verify(password_hash, new_secret)
        assert secret not in password_hash

        listed = client.get("/auth/admin/users", headers=_auth())
        assert listed.status_code == 200
        listed_rows = {row["user_id"]: row for row in listed.json()["users"]}
        assert listed_rows["u_new"]["is_active"] is True
        assert listed_rows["u_admin"]["is_active"] is True
        assert listed_rows["u_admin"]["is_admin"] is True
        assert listed_rows["u_new"]["is_admin"] is False
        assert "hash" not in listed.text and "password" not in listed.text

        deactivated = client.post(
            "/auth/admin/users/u_new/active",
            headers={**_auth(), **_CSRF},
            json={"active": False},
        )
        assert deactivated.status_code == 200
        assert deactivated.json() == {
            "user_id": "u_new",
            "is_active": False,
            "is_admin": False,
        }
        activated = client.post(
            "/auth/admin/users/u_new/active",
            headers={**_auth(), **_CSRF},
            json={"active": True},
        )
        assert activated.status_code == 200
        assert activated.json() == {"user_id": "u_new", "is_active": True, "is_admin": False}

        # Отсутствующие/невалидные: 404/422.
        assert (
            client.post(
                "/auth/admin/users/u_missing/active",
                headers={**_auth(), **_CSRF},
                json={"active": False},
            ).status_code
            == 404
        )
        bad = client.post(
            "/auth/admin/users",
            headers={**_auth(), **_CSRF},
            json={"user_id": "u_bad", "password": "x" * 2000},
        )
        assert bad.status_code == 422
        assert "x" * 2000 not in bad.text

        rows = _audit_rows(scratch_control)
        actions = [row[1] for row in rows]
        assert actions == [
            "user.create",
            "user.password_reset",
            "user.deactivate",
            "user.activate",
        ]
        assert all(row[0] == _ADMIN for row in rows)
        for row in rows:
            serialized = repr(row)
            assert secret not in serialized and new_secret not in serialized
            assert "seed-hash" not in serialized and "$argon2" not in serialized


def test_auth_admin_last_admin_and_deactivation_removes_agent_admins(
    scratch_control: str,
) -> None:
    runtime = _runtime(scratch_control)
    with TestClient(create_app(runtime=runtime)) as client:
        # Последний администратор: 409 last_admin, строка и is_active не изменены.
        last = client.post(
            "/auth/admin/users/u_admin/active",
            headers={**_auth(), **_CSRF},
            json={"active": False},
        )
        assert last.status_code == 409
        assert last.json() == {
            "code": "last_admin",
            "message": "нельзя деактивировать последнего администратора",
        }
        with psycopg.connect(scratch_control) as conn:
            assert (
                conn.execute(
                    "SELECT is_active FROM auth.auth_users WHERE user_id = 'u_admin'"
                ).fetchone()[0]
                is True
            )
            assert (
                conn.execute(
                    "SELECT count(*) FROM agent_admins WHERE user_id = 'u_admin'"
                ).fetchone()[0]
                == 1
            )
        assert _audit_rows(scratch_control) == []

        # Второй админ: деактивация удаляет agent_admins, старый JWT → 403.
        with psycopg.connect(scratch_control) as conn:
            conn.execute(
                "INSERT INTO auth.auth_users (user_id, password_hash) VALUES ('u_admin2', 'x')"
            )
            conn.execute(
                "INSERT INTO agent_admins (user_id, role, created_by) "
                "VALUES ('u_admin2', 'platform_admin', 'test')"
            )
            conn.commit()
        assert client.get("/auth/admin/users", headers=_auth(_ADMIN2_TOKEN)).status_code == 200
        off = client.post(
            "/auth/admin/users/u_admin2/active",
            headers={**_auth(), **_CSRF},
            json={"active": False},
        )
        assert off.status_code == 200
        with psycopg.connect(scratch_control) as conn:
            assert (
                conn.execute(
                    "SELECT count(*) FROM agent_admins WHERE user_id = 'u_admin2'"
                ).fetchone()[0]
                == 0
            )
            assert (
                conn.execute(
                    "SELECT is_active FROM auth.auth_users WHERE user_id = 'u_admin2'"
                ).fetchone()[0]
                is False
            )
        # Старый JWT деактивированного админа больше не админ.
        stale = client.get("/auth/admin/users", headers=_auth(_ADMIN2_TOKEN))
        assert stale.status_code == 403
        assert stale.json() == {"code": "forbidden", "message": "доступ запрещён"}
        rows = _audit_rows(scratch_control)
        assert [(row[1], row[3]) for row in rows] == [("user.deactivate", "u_admin2")]

        # Самодеактивация допустима, пока остаётся другой активный админ.
        with psycopg.connect(scratch_control) as conn:
            conn.execute(
                "INSERT INTO auth.auth_users (user_id, password_hash) VALUES ('u_admin2', 'x') "
                "ON CONFLICT (user_id) DO UPDATE SET is_active = true"
            )
            conn.execute(
                "INSERT INTO agent_admins (user_id, role, created_by) "
                "VALUES ('u_admin2', 'platform_admin', 'test') ON CONFLICT DO NOTHING"
            )
            conn.commit()
        self_off = client.post(
            "/auth/admin/users/u_admin/active",
            headers={**_auth(), **_CSRF},
            json={"active": False},
        )
        assert self_off.status_code == 200
        with psycopg.connect(scratch_control) as conn:
            assert (
                conn.execute(
                    "SELECT count(*) FROM agent_admins WHERE user_id = 'u_admin'"
                ).fetchone()[0]
                == 0
            )
            assert conn.execute("SELECT user_id FROM agent_admins").fetchall() == [("u_admin2",)]


def test_auth_admin_csrf_origin_behind_envoy_x_forwarded_proto(scratch_control: str) -> None:
    runtime = _runtime(scratch_control)
    with TestClient(create_app(runtime=runtime)) as client:
        # Envoy: x-forwarded-proto=https, Host остаётся testserver.
        headers = {
            **_auth(),
            "X-Admin-CSRF": "1",
            "Origin": "https://testserver",
            "X-Forwarded-Proto": "https",
        }
        created = client.post(
            "/auth/admin/users",
            headers=headers,
            json={"user_id": "u_proto", "password": "pw-s11026"},
        )
        assert created.status_code == 201
        # Чужой Origin даже с заголовком — 403; Origin: null — 403.
        for bad_origin in ("http://evil.example", "null"):
            response = client.post(
                "/auth/admin/users/u_proto/active",
                headers={**_auth(), "X-Admin-CSRF": "1", "Origin": bad_origin},
                json={"active": False},
            )
            assert response.status_code == 403
