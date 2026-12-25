"""Integration-тесты матрицы прав `agent_permissions` (S11027, ADR-015 v1.1).

Свежая scratch control-БД: реальные `PgAdminPermissions`, `PgSchemaSnapshotStore`,
`AdminPermissionsService`; `GET/PUT/DELETE /admin/permissions`, валидация по
каталогу/снимку, lowercase/канонический CSV, `updated_by/updated_at`, аудит в
транзакции, `settings_version('permissions')`, NFR-5 (изменение видно следующему
запросу агента), 503 при отсутствии/порче снимка, DELETE без проверки снимка.
Скипаются без инфры.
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
from text_to_sql_agent.application.ports.admin import ADMIN_OBJECT_TYPE_PERMISSION
from text_to_sql_agent.application.ports.auth_provider import AuthenticationError
from text_to_sql_agent.application.ports.schema_snapshot import (
    BUSINESS_SOURCE_KEY,
    DEFAULT_SCHEMA_NAME,
    SchemaSnapshot,
)
from text_to_sql_agent.application.services.admin_permissions_service import (
    AdminPermissionsService,
)
from text_to_sql_agent.application.services.resolve_access_service import ResolveAccessService
from text_to_sql_agent.composition.admin_runtime import AdminRuntime
from text_to_sql_agent.composition.runtime import AppRuntime
from text_to_sql_agent.config.settings import load_settings
from text_to_sql_agent.infrastructure.observability.sse_sink_tracer import SseSinkTracer
from text_to_sql_agent.infrastructure.persistence.permission_columns import (
    _normalize_columns,
    serialize_columns,
)
from text_to_sql_agent.infrastructure.persistence.pg_admin_audit_log import PgAdminAuditLog
from text_to_sql_agent.infrastructure.persistence.pg_admin_directory import PgAdminDirectory
from text_to_sql_agent.infrastructure.persistence.pg_admin_permissions import PgAdminPermissions
from text_to_sql_agent.infrastructure.persistence.pg_permission_store import PgPermissionStore
from text_to_sql_agent.infrastructure.persistence.pg_schema_snapshot_store import (
    PgSchemaSnapshotStore,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
_SCRATCH_PREFIX = "agent_s11027_perms_"
_ADMIN_TOKEN = "admin-token-s11027"
_USER_TOKEN = "user-token-s11027"
_ADMIN = "u_admin"
_ORIGIN = "http://testserver"
_CSRF = {"X-Admin-CSRF": "1", "Origin": _ORIGIN}


def _with_database(dsn: str, dbname: str) -> str:
    parts = urlsplit(dsn)
    return urlunsplit((parts.scheme, parts.netloc, f"/{dbname}", parts.query, parts.fragment))


def _role_dsn(scratch_admin_dsn: str, template_dsn: str) -> str:
    parts = urlsplit(template_dsn)
    scratch = urlsplit(scratch_admin_dsn)
    return urlunsplit((parts.scheme, parts.netloc, scratch.path, parts.query, parts.fragment))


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


def _planner_dsn(scratch_admin_dsn: str) -> str:
    return _role_dsn(scratch_admin_dsn, load_settings().agent_planner_dsn)


def _seed_snapshot(scratch_admin_dsn: str) -> None:
    store = PgSchemaSnapshotStore(
        read_dsn=_planner_dsn(scratch_admin_dsn),
        write_dsn=scratch_admin_dsn,
    )
    snapshot = SchemaSnapshot(
        source_key=BUSINESS_SOURCE_KEY,
        schema_name=DEFAULT_SCHEMA_NAME,
        revision_hash="s11027-test-rev",
        columns={
            "tables": [
                {
                    "table": "orders",
                    "columns": [
                        {"name": "order_id"},
                        {"name": "customer_id"},
                        {"name": "status"},
                    ],
                },
                {
                    "table": "employees",
                    "columns": [{"name": "employee_id"}, {"name": "name"}],
                },
                {
                    "table": "customers",
                    "columns": [{"name": "customer_id"}, {"name": "name"}],
                },
            ]
        },
        ddl="",
    )
    assert store.upsert(snapshot) is True


@pytest.fixture()
def scratch_control(postgres_available) -> Iterator[str]:
    with _scratch_control() as dsn:
        _seed_snapshot(dsn)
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


def _runtime(scratch_admin_dsn: str) -> tuple[AppRuntime, _MinimalContainer]:
    settings = load_settings().model_copy(
        update={
            "agent_dev_tokens": SecretStr(f"u_admin:{_ADMIN_TOKEN},u_analyst:{_USER_TOKEN}"),
        }
    )
    writer_dsn = _role_dsn(scratch_admin_dsn, settings.registry_writer_dsn)
    planner_dsn = _role_dsn(scratch_admin_dsn, settings.agent_planner_dsn)
    service = AdminPermissionsService(
        permissions=PgAdminPermissions(writer_dsn),
        snapshots=PgSchemaSnapshotStore(read_dsn=planner_dsn),
        normalize_columns=_normalize_columns,
        serialize_columns=serialize_columns,
    )
    admin = AdminRuntime(
        settings=settings,
        directory=PgAdminDirectory(writer_dsn),
        audit=PgAdminAuditLog(writer_dsn),
        permissions=service,
    )
    container = _MinimalContainer()
    runtime = AppRuntime.from_parts(settings, container, event_sink=SseSinkTracer(), admin=admin)
    return runtime, container


def _auth(token: str = _ADMIN_TOKEN) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _version(conn: psycopg.Connection, name: str = "permissions") -> int:
    row = conn.execute("SELECT version FROM settings_version WHERE name = %s", (name,)).fetchone()
    return int(row[0]) if row is not None else 0


def _audit(conn: psycopg.Connection) -> list[tuple[object, ...]]:
    return conn.execute(
        "SELECT actor_user_id, action, object_type, object_id, before, after "
        "FROM agent_admin_audit_log ORDER BY log_id"
    ).fetchall()


def test_permissions_upsert_audit_settings_version_and_nfr5(scratch_control: str) -> None:
    runtime, container = _runtime(scratch_control)
    planner = _planner_dsn(scratch_control)
    resolve = ResolveAccessService(PgPermissionStore(planner))
    with TestClient(create_app(runtime=runtime)) as client:
        assert client.get("/admin/permissions").status_code == 401
        assert client.get("/admin/permissions", headers=_auth(_USER_TOKEN)).status_code == 403

        listed = client.get("/admin/permissions", headers=_auth())
        assert listed.status_code == 200
        assert len(listed.json()["permissions"]) == 10
        filtered = client.get("/admin/permissions?role=analyst", headers=_auth())
        assert filtered.status_code == 200
        assert {row["table_name"] for row in filtered.json()["permissions"]} == {
            "orders",
            "order_items",
            "products",
        }

        # NFR-5: до изменения у logistics_viewer нет employees.
        assert "employees" not in resolve.resolve("u_logist").tables
        with psycopg.connect(scratch_control) as conn:
            version_before = _version(conn)

        created = client.put(
            "/admin/permissions",
            headers={**_auth(), **_CSRF},
            json={
                "role": "logistics_viewer",
                "table_name": "Employees",
                "columns": "Employee_ID, Name,employee_id",
            },
        )
        assert created.status_code == 200
        body = created.json()
        assert body["role"] == "logistics_viewer"
        assert body["table_name"] == "employees"
        assert body["columns"] == "employee_id,name"
        assert body["updated_by"] == _ADMIN
        assert body["updated_at"] is not None

        with psycopg.connect(scratch_control) as conn:
            row = conn.execute(
                "SELECT schema_name, columns, updated_by, updated_at FROM agent_permissions "
                "WHERE role = 'logistics_viewer' AND table_name = 'employees'"
            ).fetchone()
            assert row is not None and row[0] == "public"
            assert row[1] == "employee_id,name" and row[2] == _ADMIN and row[3] is not None
            assert _version(conn) > version_before
            rows = _audit(conn)
            assert rows[-1][0] == _ADMIN
            assert rows[-1][1] == "permission.upsert"
            assert rows[-1][2] == ADMIN_OBJECT_TYPE_PERMISSION
            assert rows[-1][3] == "logistics_viewer:employees"
            assert rows[-1][4] is None
            assert rows[-1][5] == {"columns": "employee_id,name", "updated_by": _ADMIN}
        events = [trace for trace in container.tracer.events if trace.event == "admin.mutation"]
        assert events[-1].payload == {
            "actor_user_id": _ADMIN,
            "action": "permission.upsert",
            "object_type": "permission",
            "object_id": "logistics_viewer:employees",
            "role": "logistics_viewer",
            "table_name": "employees",
        }

        granted = resolve.resolve("u_logist")
        assert granted.tables["employees"] == ("employee_id", "name")

        # Перезапись существующей строки на '*' — before/after в аудите.
        with psycopg.connect(scratch_control) as conn:
            version_mid = _version(conn)
        updated = client.put(
            "/admin/permissions",
            headers={**_auth(), **_CSRF},
            json={
                "role": "logistics_viewer",
                "table_name": "employees",
                "columns": "*",
            },
        )
        assert updated.status_code == 200
        assert updated.json()["columns"] == "*"
        with psycopg.connect(scratch_control) as conn:
            assert _version(conn) > version_mid
            rows = _audit(conn)
            assert rows[-1][1] == "permission.upsert"
            assert rows[-1][4] == {"columns": "employee_id,name", "updated_by": _ADMIN}
            assert rows[-1][5] == {"columns": "*", "updated_by": _ADMIN}
        assert resolve.resolve("u_logist").tables["employees"] == ("*",)

        # Ошибки валидации не пишут ни строк, ни аудита.
        with psycopg.connect(scratch_control) as conn:
            count_before = conn.execute("SELECT count(*) FROM agent_permissions").fetchone()[0]
            audit_before = len(_audit(conn))
        for payload in (
            {"role": "logistics_viewer", "table_name": "orders", "columns": "no_column"},
            {"role": "logistics_viewer", "table_name": "products", "columns": "*"},
            {"role": "logistics_viewer", "table_name": "ghost", "columns": "*"},
            {"role": "logistics_viewer", "table_name": "orders", "columns": "id,,name"},
        ):
            response = client.put("/admin/permissions", headers={**_auth(), **_CSRF}, json=payload)
            assert response.status_code == 422, payload
            assert response.json()["code"] == "validation_error"
        with psycopg.connect(scratch_control) as conn:
            assert (
                conn.execute("SELECT count(*) FROM agent_permissions").fetchone()[0] == count_before
            )
            assert len(_audit(conn)) == audit_before

        # DELETE: строка, аудит, счётчик, следующий запрос агента.
        with psycopg.connect(scratch_control) as conn:
            version_before_delete = _version(conn)
        deleted = client.delete(
            "/admin/permissions/logistics_viewer/Employees", headers={**_auth(), **_CSRF}
        )
        assert deleted.status_code == 200
        assert deleted.json() == {
            "role": "logistics_viewer",
            "table_name": "employees",
            "deleted": True,
        }
        with psycopg.connect(scratch_control) as conn:
            assert (
                conn.execute(
                    "SELECT count(*) FROM agent_permissions "
                    "WHERE role = 'logistics_viewer' AND table_name = 'employees'"
                ).fetchone()[0]
                == 0
            )
            assert _version(conn) > version_before_delete
            rows = _audit(conn)
            assert rows[-1][1] == "permission.delete"
            assert rows[-1][3] == "logistics_viewer:employees"
            assert rows[-1][4] == {"columns": "*", "updated_by": _ADMIN}
            assert rows[-1][5] is None
        assert "employees" not in resolve.resolve("u_logist").tables
        events = [trace for trace in container.tracer.events if trace.event == "admin.mutation"]
        assert events[-1].payload["action"] == "permission.delete"
        assert events[-1].payload["table_name"] == "employees"

        missing = client.delete(
            "/admin/permissions/logistics_viewer/employees", headers={**_auth(), **_CSRF}
        )
        assert missing.status_code == 404
        assert missing.json()["code"] == "not_found"


def test_permissions_snapshot_missing_or_corrupt_is_503_and_delete_works(
    scratch_control: str,
) -> None:
    runtime, container = _runtime(scratch_control)
    with TestClient(create_app(runtime=runtime)) as client:
        with psycopg.connect(scratch_control) as conn:
            conn.execute("DELETE FROM agent_schema_snapshot")
        missing = client.put(
            "/admin/permissions",
            headers={**_auth(), **_CSRF},
            json={"role": "analyst", "table_name": "orders", "columns": "*"},
        )
        assert missing.status_code == 503
        assert missing.json() == {
            "code": "admin_unavailable",
            "message": "админ-контур временно недоступен",
        }
        assert any(trace.event == "admin.unavailable" for trace in container.tracer.events)

        with psycopg.connect(scratch_control) as conn:
            conn.execute(
                "INSERT INTO agent_schema_snapshot "
                "(source_key, schema_name, revision_hash, columns, ddl) "
                "VALUES ('pg', 'public', 'bad', to_jsonb('oops'::text), '')"
            )
        corrupt = client.put(
            "/admin/permissions",
            headers={**_auth(), **_CSRF},
            json={"role": "analyst", "table_name": "orders", "columns": "*"},
        )
        assert corrupt.status_code == 503
        with psycopg.connect(scratch_control) as conn:
            assert (
                conn.execute(
                    "SELECT count(*) FROM agent_permissions "
                    "WHERE role = 'analyst' AND table_name = 'orders' AND columns = '*'"
                ).fetchone()[0]
                == 1  # seed; PUT не изменил
            )
            assert _audit(conn) == []

        # DELETE не валидируется по снимку: удаление seed-права работает и без снимка.
        deleted = client.delete("/admin/permissions/analyst/orders", headers={**_auth(), **_CSRF})
        assert deleted.status_code == 200
        assert deleted.json()["deleted"] is True


def test_permissions_validation_format_and_public_schema_only(scratch_control: str) -> None:
    runtime, _ = _runtime(scratch_control)
    with TestClient(create_app(runtime=runtime)) as client:
        for method, path, body in (
            ("get", "/admin/permissions?role=bad%20role", None),
            (
                "put",
                "/admin/permissions",
                {"role": "bad role", "table_name": "orders", "columns": "*"},
            ),
            (
                "put",
                "/admin/permissions",
                {"role": "analyst", "table_name": "bad/table", "columns": "*"},
            ),
            (
                "put",
                "/admin/permissions",
                {"role": "analyst", "table_name": "orders", "columns": "   "},
            ),
            ("delete", "/admin/permissions/analyst/bad%3Atable", None),
        ):
            headers = _auth() if method == "get" else {**_auth(), **_CSRF}
            call = getattr(client, method)
            response = (
                call(path, headers=headers, json=body)
                if body is not None
                else call(path, headers=headers)
            )
            assert response.status_code == 422, (method, path, response.text)

        # Строка непубличной схемы не видна и не удаляется через public-маршрут.
        with psycopg.connect(scratch_control) as conn:
            conn.execute(
                "INSERT INTO agent_permissions "
                "(role, schema_name, table_name, columns, updated_by) "
                "VALUES ('analyst', 'reporting', 'orders', 'id', 'test')"
            )
        listed = client.get("/admin/permissions?role=analyst", headers=_auth())
        assert listed.status_code == 200
        assert all(row["columns"] != "id" for row in listed.json()["permissions"])
        deleted = client.delete("/admin/permissions/analyst/orders", headers={**_auth(), **_CSRF})
        assert deleted.status_code == 200
        with psycopg.connect(scratch_control) as conn:
            assert (
                conn.execute(
                    "SELECT count(*) FROM agent_permissions "
                    "WHERE role = 'analyst' AND schema_name = 'reporting' AND table_name = 'orders'"
                ).fetchone()[0]
                == 1
            )
            assert (
                conn.execute(
                    "SELECT count(*) FROM agent_permissions "
                    "WHERE role = 'analyst' AND schema_name = 'public' AND table_name = 'orders'"
                ).fetchone()[0]
                == 0
            )
