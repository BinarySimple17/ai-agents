"""Integration-тесты админ-контура на реальной control-БД (S11025, ADR-015).

Свежая scratch-БД control-кластера (control-история Alembic на head): адаптеры
`PgAdminDirectory`/`PgAdminAuditLog` под `registry_writer` и HTTP-контракт
`/admin/whoami`, `/admin/audit` (401/403/200/422) через `AppRuntime.from_parts`
с фейковым контейнером identity. Скипаются без инфры (conftest).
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
from text_to_sql_agent.application.ports.admin import AdminUnavailableError
from text_to_sql_agent.application.ports.auth_provider import AuthenticationError
from text_to_sql_agent.composition.admin_runtime import AdminRuntime
from text_to_sql_agent.composition.runtime import AppRuntime
from text_to_sql_agent.config.settings import Settings, load_settings
from text_to_sql_agent.infrastructure.observability.sse_sink_tracer import SseSinkTracer
from text_to_sql_agent.infrastructure.persistence.pg_admin_audit_log import PgAdminAuditLog
from text_to_sql_agent.infrastructure.persistence.pg_admin_directory import PgAdminDirectory

REPO_ROOT = Path(__file__).resolve().parents[3]
_SCRATCH_PREFIX = "agent_s11025_api_"
_ADMIN_TOKEN = "admin-token-s11025"
_USER_TOKEN = "user-token-s11025"


def _with_database(dsn: str, dbname: str) -> str:
    parts = urlsplit(dsn)
    return urlunsplit((parts.scheme, parts.netloc, f"/{dbname}", parts.query, parts.fragment))


@contextmanager
def _scratch_control() -> Iterator[tuple[str, str]]:
    """Scratch control-БД на head; yield (dbname, admin_dsn)."""
    admin_dsn = load_settings().postgres_dsn.get_secret_value()
    name = f"{_SCRATCH_PREFIX}{uuid.uuid4().hex[:10]}"
    with psycopg.connect(admin_dsn, autocommit=True) as conn:
        conn.execute(f'CREATE DATABASE "{name}"')
    try:
        scratch_dsn = _with_database(admin_dsn, name)
        config = Config(str(REPO_ROOT / "alembic.ini"))
        config.set_main_option("sqlalchemy.url", scratch_dsn.replace("%", "%%"))
        command.upgrade(config, "head")
        yield name, scratch_dsn
    finally:
        with psycopg.connect(admin_dsn, autocommit=True) as conn:
            conn.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


def _writer_dsn(dbname: str) -> str:
    settings = load_settings()
    return _with_database(settings.registry_writer_dsn, dbname)


@pytest.fixture()
def scratch_control(postgres_available) -> Iterator[tuple[str, str]]:
    with _scratch_control() as value:
        yield value


class _FakeAuth:
    def __init__(self, tokens: dict[str, str]) -> None:
        self._tokens = tokens

    def verify(self, token: str) -> str:
        if token not in self._tokens:
            raise AuthenticationError("токен не распознан — запрос отклонён (fail-closed)")
        return self._tokens[token]


class _MinimalContainer:
    def __init__(self) -> None:
        self.auth_provider = _FakeAuth({_ADMIN_TOKEN: "u_admin", _USER_TOKEN: "u_analyst"})
        self.tracer = RecordingTracer()
        self.closed = False

    def close(self) -> None:
        self.closed = True


def _runtime(dbname: str) -> tuple[AppRuntime, _MinimalContainer]:
    settings = load_settings()
    # Pydantic Settings не читает env post-facto: токены — через model_copy,
    # адаптеры — на scratch-БД (writer DSN с именем scratch-базы).
    settings: Settings = settings.model_copy(
        update={
            "agent_dev_tokens": SecretStr(f"u_admin:{_ADMIN_TOKEN},u_analyst:{_USER_TOKEN}"),
        }
    )
    dsn = _writer_dsn(dbname)
    admin = AdminRuntime(
        settings=settings,
        directory=PgAdminDirectory(dsn),
        audit=PgAdminAuditLog(dsn),
    )
    container = _MinimalContainer()
    runtime = AppRuntime.from_parts(settings, container, event_sink=SseSinkTracer(), admin=admin)
    return runtime, container


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_adapters_against_real_control_db(scratch_control: tuple[str, str]) -> None:
    dbname, _admin_dsn = scratch_control
    dsn = _writer_dsn(dbname)
    directory = PgAdminDirectory(dsn)
    assert directory.is_admin("u_admin") is True
    assert directory.is_admin("u_analyst") is False
    assert directory.is_admin("") is False
    assert directory.is_admin("no_such_user") is False

    audit = PgAdminAuditLog(dsn)
    audit.record(
        actor_user_id="u_admin",
        action="test.s11025",
        object_type="user",
        object_id="u_x",
        before={"is_active": True},
        after={"is_active": False},
    )
    entries = audit.list_recent(5)
    assert len(entries) == 1
    entry = entries[0]
    assert entry.actor_user_id == "u_admin"
    assert entry.action == "test.s11025"
    assert entry.object_type == "user"
    assert entry.object_id == "u_x"
    assert entry.before == {"is_active": True}
    assert entry.after == {"is_active": False}
    assert entry.created_at is not None

    with pytest.raises(ValueError):
        audit.list_recent(0)
    with pytest.raises(ValueError):
        audit.list_recent(201)
    with pytest.raises(ValueError):
        audit.record(actor_user_id="", action="x", object_type="y")


def test_adapters_unavailable_error_is_safe(scratch_control: tuple[str, str]) -> None:
    dbname, _admin_dsn = scratch_control
    parts = urlsplit(_writer_dsn(dbname))
    bad_netloc = f"registry_writer:wrong-secret-pw@{parts.netloc.rpartition('@')[2]}"
    bad_dsn = urlunsplit((parts.scheme, bad_netloc, parts.path, parts.query, parts.fragment))
    with pytest.raises(AdminUnavailableError) as directory_exc:
        PgAdminDirectory(bad_dsn).is_admin("u_admin")
    assert "wrong-secret-pw" not in str(directory_exc.value)
    with pytest.raises(AdminUnavailableError) as audit_exc:
        PgAdminAuditLog(bad_dsn).list_recent(5)
    assert "wrong-secret-pw" not in str(audit_exc.value)


def test_admin_api_401_403_200_against_real_control_db(
    scratch_control: tuple[str, str],
) -> None:
    dbname, _admin_dsn = scratch_control
    runtime, _container = _runtime(dbname)
    with TestClient(create_app(runtime=runtime)) as client:
        # 401 — без identity / невалидный токен.
        assert client.get("/admin/whoami").status_code == 401
        assert client.get("/admin/whoami", headers=_auth("bad")).status_code == 401
        assert client.get("/admin/audit").status_code == 401

        # 403 — не администратор (u_analyst).
        assert client.get("/admin/whoami", headers=_auth(_USER_TOKEN)).status_code == 403
        assert client.get("/admin/audit", headers=_auth(_USER_TOKEN)).status_code == 403

        # 200 — u_admin из seed миграции.
        whoami = client.get("/admin/whoami", headers=_auth(_ADMIN_TOKEN))
        assert whoami.status_code == 200
        assert whoami.json() == {"user_id": "u_admin", "is_admin": True}

        # 422 — лимит вне диапазона.
        assert client.get("/admin/audit?limit=201", headers=_auth(_ADMIN_TOKEN)).status_code == 422

        # Аудит: запись видна админу (новые первыми), не-админу — 403.
        runtime.admin.record_audit(  # type: ignore[union-attr]
            actor_user_id="u_admin",
            action="test.s11025.api",
            object_type="user",
            object_id="u_y",
            before=None,
            after={"is_active": False},
        )
        audit = client.get("/admin/audit?limit=10", headers=_auth(_ADMIN_TOKEN))
        assert audit.status_code == 200
        rows = audit.json()["entries"]
        assert rows and rows[0]["action"] == "test.s11025.api"
        assert rows[0]["after"] == {"is_active": False}
        assert rows[0]["created_at"] is not None
