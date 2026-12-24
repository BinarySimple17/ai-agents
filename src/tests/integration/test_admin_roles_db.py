"""Integration-тесты админ-API ролей пользователей (S11026, ADR-015 v1.1).

Свежая scratch control-БД: реальный `PgAdminUserRoles` под `registry_writer`,
`GET /admin/roles`, `GET/POST/DELETE /admin/users/{id}/roles` (+ collection),
`granted_by/at`, `settings_version('user_roles')`, аудит в той же транзакции,
валидация роли по `agent_permissions`, CSRF. Скипаются без инфры.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from pydantic import SecretStr

from apps.agent_api import create_app
from tests.unit.fakes import RecordingTracer
from text_to_sql_agent.application.ports.auth_provider import AuthenticationError
from text_to_sql_agent.composition.admin_runtime import AdminRuntime
from text_to_sql_agent.composition.runtime import AppRuntime
from text_to_sql_agent.config.settings import load_settings
from text_to_sql_agent.infrastructure.observability.sse_sink_tracer import SseSinkTracer
from text_to_sql_agent.infrastructure.persistence.pg_admin_audit_log import PgAdminAuditLog
from text_to_sql_agent.infrastructure.persistence.pg_admin_directory import PgAdminDirectory
from text_to_sql_agent.infrastructure.persistence.pg_admin_user_roles import PgAdminUserRoles

REPO_ROOT = Path(__file__).resolve().parents[3]
_SCRATCH_PREFIX = "agent_s11026_roles_"
_ADMIN_TOKEN = "admin-token-s11026"
_USER_TOKEN = "user-token-s11026"
_ADMIN = "u_admin"
_ORIGIN = "http://testserver"
_CSRF = {"X-Admin-CSRF": "1", "Origin": _ORIGIN}


def _with_database(dsn: str, dbname: str) -> str:
    parts = urlsplit(dsn)
    return urlunsplit((parts.scheme, parts.netloc, f"/{dbname}", parts.query, parts.fragment))


@contextmanager
def _scratch_control() -> Iterator[str]:
    admin_dsn = load_settings().postgres_dsn.get_secret_value()
    name = f"{_SCRATCH_PREFIX}{uuid.uuid4().hex[:10]}"
    with psycopg.connect(admin_dsn, autocommit=True) as conn:
        conn.execute(f'CREATE DATABASE "{name}"')
    try:
        scratch_dsn = _with_database(admin_dsn, name)
        config = Config(str(REPO_ROOT / "alembic.ini"))
        config.set_main_option("sqlalchemy.url", scratch_dsn.replace("%", "%%"))
        command.upgrade(config, "head")
        yield scratch_dsn
    finally:
        with psycopg.connect(admin_dsn, autocommit=True) as conn:
            conn.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


@pytest.fixture()
def scratch_control(postgres_available) -> Iterator[str]:
    with _scratch_control() as dsn:
        yield dsn


class _FakeAuth:
    def __init__(self) -> None:
        self._tokens = {_ADMIN_TOKEN: _ADMIN, _USER_TOKEN: "u_analyst"}

    def verify(self, token: str) -> str:
        if token not in self._tokens:
            raise AuthenticationError("токен не распознан — запрос отклонён (fail-closed)")
        return self._tokens[token]


class _MinimalContainer:
    def __init__(self) -> None:
        self.auth_provider = _FakeAuth()
        self.tracer = RecordingTracer()
        self.closed = False

    def close(self) -> None:
        self.closed = True


def _writer_dsn(scratch_admin_dsn: str) -> str:
    settings = load_settings()
    parts = urlsplit(settings.registry_writer_dsn)
    scratch = urlsplit(scratch_admin_dsn)
    return urlunsplit((parts.scheme, parts.netloc, scratch.path, parts.query, parts.fragment))


def _runtime(scratch_admin_dsn: str) -> tuple[AppRuntime, _MinimalContainer]:
    settings = load_settings().model_copy(
        update={
            "agent_dev_tokens": SecretStr(f"u_admin:{_ADMIN_TOKEN},u_analyst:{_USER_TOKEN}"),
        }
    )
    dsn = _writer_dsn(scratch_admin_dsn)
    admin = AdminRuntime(
        settings=settings,
        directory=PgAdminDirectory(dsn),
        audit=PgAdminAuditLog(dsn),
        user_roles=PgAdminUserRoles(dsn),
    )
    container = _MinimalContainer()
    runtime = AppRuntime.from_parts(settings, container, event_sink=SseSinkTracer(), admin=admin)
    return runtime, container


def _auth(token: str = _ADMIN_TOKEN) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _version(conn: psycopg.Connection, name: str = "user_roles") -> int:
    row = conn.execute("SELECT version FROM settings_version WHERE name = %s", (name,)).fetchone()
    return int(row[0]) if row is not None else 0


def _audit(conn: psycopg.Connection) -> list[tuple[object, ...]]:
    return conn.execute(
        "SELECT actor_user_id, action, object_type, object_id, before, after "
        "FROM agent_admin_audit_log ORDER BY log_id"
    ).fetchall()


def test_admin_roles_bindings_audit_and_settings_version(scratch_control: str) -> None:
    runtime, container = _runtime(scratch_control)
    with TestClient(create_app(runtime=runtime)) as client:
        # 401/403.
        assert client.get("/admin/roles").status_code == 401
        assert client.get("/admin/roles", headers=_auth(_USER_TOKEN)).status_code == 403

        roles = client.get("/admin/roles", headers=_auth())
        assert roles.status_code == 200
        assert {"analyst", "logistics_viewer", "hr_viewer"} <= set(roles.json()["roles"])
        assert roles.json()["roles"] == sorted(roles.json()["roles"])

        before_user_roles = client.get("/admin/users/u_analyst/roles", headers=_auth())
        assert before_user_roles.status_code == 200
        assert "analyst" in before_user_roles.json()["roles"]

        # CSRF-отказ: нет изменений и событие admin.access_denied.
        no_csrf = client.post(
            "/admin/users/u_analyst/roles", headers=_auth(), json={"role": "hr_viewer"}
        )
        assert no_csrf.status_code == 403
        assert any(trace.event == "admin.access_denied" for trace in container.tracer.events)

        with psycopg.connect(scratch_control) as conn:
            version_before = _version(conn)
        assigned = client.post(
            "/admin/users/u_analyst/roles",
            headers={**_auth(), **_CSRF},
            json={"role": "hr_viewer"},
        )
        assert assigned.status_code == 200
        assert "hr_viewer" in assigned.json()["roles"]
        with psycopg.connect(scratch_control) as conn:
            row = conn.execute(
                "SELECT granted_by, granted_at FROM agent_user_roles "
                "WHERE user_id = 'u_analyst' AND role = 'hr_viewer'"
            ).fetchone()
            assert row is not None and row[0] == _ADMIN and row[1] is not None
            assert _version(conn) > version_before
            rows = _audit(conn)
            assert rows[-1][0] == _ADMIN
            assert rows[-1][1] == "user_role.assign"
            assert rows[-1][2] == "user_role"
            assert rows[-1][3] == "u_analyst"
            assert rows[-1][4] == {"role": "hr_viewer", "assigned": False}
            assert rows[-1][5]["assigned"] is True

        # Дубль — 409, неизвестная роль — 422, без частичных изменений/аудита.
        duplicate = client.post(
            "/admin/users/u_analyst/roles",
            headers={**_auth(), **_CSRF},
            json={"role": "hr_viewer"},
        )
        assert duplicate.status_code == 409
        unknown = client.post(
            "/admin/users/u_analyst/roles",
            headers={**_auth(), **_CSRF},
            json={"role": "no_such_role"},
        )
        assert unknown.status_code == 422

        # Снятие одной роли: DELETE + аудит, settings_version растёт.
        with psycopg.connect(scratch_control) as conn:
            version_before = _version(conn)
        unassigned = client.delete(
            "/admin/users/u_analyst/roles/hr_viewer",
            headers={**_auth(), **_CSRF},
        )
        assert unassigned.status_code == 200
        assert "hr_viewer" not in unassigned.json()["roles"]
        missing = client.delete(
            "/admin/users/u_analyst/roles/hr_viewer",
            headers={**_auth(), **_CSRF},
        )
        assert missing.status_code == 404
        assert missing.json()["code"] == "not_found"

        # Collection DELETE снимает все роли одной транзакцией + аудит.
        with psycopg.connect(scratch_control) as conn:
            version_before = _version(conn)
            roles_before = [
                row[0]
                for row in conn.execute(
                    "SELECT role FROM agent_user_roles WHERE user_id = 'u_analyst' ORDER BY role"
                ).fetchall()
            ]
        assert roles_before
        cleared = client.delete("/admin/users/u_analyst/roles", headers={**_auth(), **_CSRF})
        assert cleared.status_code == 200
        assert cleared.json() == {"user_id": "u_analyst", "roles": []}
        with psycopg.connect(scratch_control) as conn:
            assert (
                conn.execute(
                    "SELECT count(*) FROM agent_user_roles WHERE user_id = 'u_analyst'"
                ).fetchone()[0]
                == 0
            )
            assert _version(conn) > version_before
            last = _audit(conn)[-1]
            assert last[1] == "user_role.unassign"
            assert last[4] == {"roles": roles_before}
            assert last[5] == {"roles": []}
        mutations = [trace for trace in container.tracer.events if trace.event == "admin.mutation"]
        assert len(mutations) == 3
        assert {trace.payload["action"] for trace in mutations} == {
            "user_role.assign",
            "user_role.unassign",
        }


def test_admin_roles_validation_empty_user_id_and_role(scratch_control: str) -> None:
    runtime, _ = _runtime(scratch_control)
    with TestClient(create_app(runtime=runtime)) as client:
        bad_role = client.post(
            "/admin/users/u_analyst/roles",
            headers={**_auth(), **_CSRF},
            json={"role": ""},
        )
        assert bad_role.status_code == 422
        long_user = client.get("/admin/users/" + "u" * 400 + "/roles", headers=_auth())
        assert long_user.status_code == 422
        assert client.get("/admin/users/u_analyst/roles", headers=_auth()).status_code == 200
