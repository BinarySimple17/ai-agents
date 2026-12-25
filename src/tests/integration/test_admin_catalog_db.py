"""Integration-тесты каталога, статуса свежести и refresh-job (S11028, ADR-015).

Свежая scratch control-БД на head control-миграций: реальные `PgAdminCatalog`,
`PgRefreshJobs`, `PgSchemaSnapshotStore`, `AdminCatalogService`,
`RefreshJobService` (фейковые шаги), HTTP-контракт `/admin/catalog*`,
`/admin/schema/status`, `/admin/refresh*`. Проверяются: union снимка/каталога,
мутации с аудитом и постановкой refresh в той же транзакции, `rerun_requested`
во время running-job и второй прогон, ссылки при удалении (права и связи),
статусы свежести fresh/stale/missing/unavailable, рестарт → `interrupted`,
один running-job, реальный ingest-шаг в scratch-БД. Скипаются без инфры.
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

from apps import agent_api
from apps.agent_api import create_app
from tests.unit.fakes import RecordingTracer
from text_to_sql_agent.application.ports.admin import (
    REFRESH_STEP_INDEX,
    REFRESH_STEP_INGEST,
    REFRESH_STEP_SYNC,
    RefreshActiveError,
)
from text_to_sql_agent.application.ports.auth_provider import AuthenticationError
from text_to_sql_agent.application.ports.permission_store import RightsUnavailableError
from text_to_sql_agent.application.ports.schema_snapshot import (
    BUSINESS_SOURCE_KEY,
    DEFAULT_SCHEMA_NAME,
    SchemaSnapshot,
)
from text_to_sql_agent.application.services.admin_catalog_service import AdminCatalogService
from text_to_sql_agent.application.services.refresh_job_service import (
    RefreshJobService,
    RefreshStepSpec,
)
from text_to_sql_agent.composition.admin_runtime import AdminRuntime
from text_to_sql_agent.composition.refresh_steps import run_ingest
from text_to_sql_agent.composition.runtime import AppRuntime
from text_to_sql_agent.config.settings import load_settings
from text_to_sql_agent.domain.entities import Trace
from text_to_sql_agent.infrastructure.observability.sse_sink_tracer import SseSinkTracer
from text_to_sql_agent.infrastructure.persistence.pg_admin_audit_log import PgAdminAuditLog
from text_to_sql_agent.infrastructure.persistence.pg_admin_catalog import PgAdminCatalog
from text_to_sql_agent.infrastructure.persistence.pg_admin_directory import PgAdminDirectory
from text_to_sql_agent.infrastructure.persistence.pg_catalog_revision import PgCatalogRevision
from text_to_sql_agent.infrastructure.persistence.pg_refresh_jobs import PgRefreshJobs
from text_to_sql_agent.infrastructure.persistence.pg_schema_snapshot_store import (
    PgSchemaSnapshotStore,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
_SCRATCH_PREFIX = "agent_s11028_catalog_"
_ADMIN_TOKEN = "admin-token-s11028"
_USER_TOKEN = "user-token-s11028"
_ADMIN = "u_admin"
_ORIGIN = "http://testserver"
_CSRF = {"X-Admin-CSRF": "1", "Origin": _ORIGIN}

_SNAPSHOT_TABLES = [
    {
        "table": "orders",
        "description": "Заказы клиентов",
        "columns": [
            {
                "name": "order_id",
                "type": "integer",
                "nullable": False,
                "position": 1,
                "description": "ID заказа",
            },
            {
                "name": "customer_id",
                "type": "integer",
                "nullable": False,
                "position": 2,
                "description": None,
            },
        ],
    },
    {
        "table": "employees",
        "description": None,
        "columns": [{"name": "employee_id", "type": "integer", "nullable": False, "position": 1}],
    },
    {
        "table": "invoices",
        "description": "Счета клиентов",
        "columns": [
            {"name": "invoice_id", "type": "integer", "nullable": False, "position": 1},
            {"name": "amount", "type": "numeric(12,2)", "nullable": True, "position": 2},
        ],
    },
]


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


def _seed_snapshot(scratch_admin_dsn: str, revision_hash: str = "rev-1") -> None:
    store = PgSchemaSnapshotStore(
        read_dsn=_role_dsn(scratch_admin_dsn, load_settings().agent_planner_dsn),
        write_dsn=scratch_admin_dsn,
    )
    snapshot = SchemaSnapshot(
        source_key=BUSINESS_SOURCE_KEY,
        schema_name=DEFAULT_SCHEMA_NAME,
        revision_hash=revision_hash,
        columns={"tables": _SNAPSHOT_TABLES},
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


class _FakeRevision:
    def __init__(self, value: str | Exception) -> None:
        self._value = value

    def revision(self) -> str:
        if isinstance(self._value, Exception):
            raise self._value
        return self._value


def _scratch_settings(scratch_admin_dsn: str):
    return load_settings().model_copy(
        update={
            "postgres_dsn": SecretStr(scratch_admin_dsn),
            "agent_dev_tokens": SecretStr(f"u_admin:{_ADMIN_TOKEN},u_analyst:{_USER_TOKEN}"),
        }
    )


def _steps(calls: list[str], *, fail_index: list[bool] | None = None) -> list[RefreshStepSpec]:
    def _ingest() -> str:
        calls.append("ingest")
        return "таблиц: 3, колонок: 5, изменено: True"

    def _index() -> str:
        calls.append("index")
        if fail_index is not None and fail_index[0]:
            raise RuntimeError("эмбеддер недоступен postgresql://user:secret@host/db")
        return "документов: 320"

    def _sync() -> str:
        calls.append("sync")
        return "вершин: 3, рёбер: 5, graph_version: 9"

    return [
        RefreshStepSpec(REFRESH_STEP_INGEST, _ingest),
        RefreshStepSpec(REFRESH_STEP_INDEX, _index),
        RefreshStepSpec(REFRESH_STEP_SYNC, _sync),
    ]


def _runtime(
    scratch_admin_dsn: str,
    *,
    revision: str | Exception = "rev-1",
    calls: list[str] | None = None,
    fail_index: list[bool] | None = None,
) -> tuple[AppRuntime, _MinimalContainer, list[str]]:
    settings = _scratch_settings(scratch_admin_dsn)
    container = _MinimalContainer()
    writer_dsn = settings.registry_writer_dsn
    planner_dsn = settings.agent_planner_dsn
    refresh_jobs = PgRefreshJobs(writer_dsn)
    catalog = AdminCatalogService(
        catalog=PgAdminCatalog(writer_dsn),
        snapshots=PgSchemaSnapshotStore(read_dsn=planner_dsn),
        revision=_FakeRevision(revision),
        refresh_jobs=refresh_jobs,
    )
    step_calls = calls if calls is not None else []
    refresh = RefreshJobService(
        store=refresh_jobs,
        steps=_steps(step_calls, fail_index=fail_index),
        record_event=lambda event, payload: container.tracer.record(
            Trace(event=event, payload=payload)
        ),
    )
    admin = AdminRuntime(
        settings=settings,
        directory=PgAdminDirectory(writer_dsn),
        audit=PgAdminAuditLog(writer_dsn),
        catalog=catalog,
        refresh=refresh,
        refresh_jobs=refresh_jobs,
    )
    runtime = AppRuntime.from_parts(settings, container, event_sink=SseSinkTracer(), admin=admin)
    return runtime, container, step_calls


def _auth(token: str = _ADMIN_TOKEN) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _audit(conn: psycopg.Connection) -> list[tuple[object, ...]]:
    return conn.execute(
        "SELECT actor_user_id, action, object_type, object_id, before, after "
        "FROM agent_admin_audit_log ORDER BY log_id"
    ).fetchall()


def _jobs(conn: psycopg.Connection) -> list[tuple[object, ...]]:
    return conn.execute(
        "SELECT job_id, status, steps, error, started_by, finished_at, rerun_requested "
        "FROM agent_refresh_jobs ORDER BY job_id"
    ).fetchall()


@pytest.fixture()
def launches(monkeypatch: pytest.MonkeyPatch) -> list[tuple[object, int]]:
    recorded: list[tuple[object, int]] = []

    def _record(runtime, job_id):
        recorded.append((runtime, job_id))
        return True

    monkeypatch.setattr(agent_api, "_start_refresh_thread", _record)
    return recorded


# --- HTTP: каталог, аудит, постановка refresh, ссылки ---


def test_catalog_http_flow_audit_auto_refresh_and_running_rerun(
    scratch_control: str, launches
) -> None:
    runtime, container, _ = _runtime(scratch_control)
    with TestClient(create_app(runtime=runtime)) as client:
        listed = client.get("/admin/catalog", headers=_auth())
        assert listed.status_code == 200
        body = listed.json()
        assert body["snapshot_present"] is True
        by_name = {row["table_name"]: row for row in body["tables"]}
        assert by_name["orders"]["in_snapshot"] is True
        assert by_name["orders"]["in_catalog"] is True
        assert by_name["orders"]["metadata"]["display_name"] == "Заказы"
        assert by_name["orders"]["columns"][0]["data_type"] == "integer"
        assert by_name["invoices"]["in_snapshot"] is True
        assert by_name["invoices"]["in_catalog"] is False
        assert by_name["invoices"]["metadata"] is None
        assert by_name["bonuses"]["in_snapshot"] is False
        assert by_name["bonuses"]["in_catalog"] is True

        updated = client.put(
            "/admin/catalog/Orders",
            headers={**_auth(), **_CSRF},
            json={
                "display_name": "  Заказы 2  ",
                "description": "Новое описание",
                "aliases": ["заказ", " покупка ", "заказ"],
            },
        )
        assert updated.status_code == 200, updated.text
        payload = updated.json()
        first_job_id = payload["refresh_job_id"]
        assert first_job_id is not None
        assert payload["rerun_requested"] is False
        assert payload["table_name"] == "orders"
        assert payload["display_name"] == "Заказы 2"
        assert payload["description"] == "Новое описание"
        assert payload["aliases"] == ["заказ", "покупка"]
        assert [job_id for _runtime_, job_id in launches] == [first_job_id]
        assert launches[0][0] is runtime

        with psycopg.connect(scratch_control) as conn:
            row = conn.execute(
                "SELECT display_name, description, aliases FROM agent_data_sources "
                "WHERE table_name = 'orders'"
            ).fetchone()
            assert row == ("Заказы 2", "Новое описание", ["заказ", "покупка"])
            rows = _audit(conn)
            assert rows[-1][0] == _ADMIN
            assert rows[-1][1] == "catalog.update"
            assert rows[-1][2] == "catalog"
            assert rows[-1][3] == "orders"
            assert rows[-1][4]["display_name"] == "Заказы"
            assert rows[-1][5]["display_name"] == "Заказы 2"
            jobs = _jobs(conn)
            assert len(jobs) == 1
            assert jobs[0][1] == "running"
            assert jobs[0][4] == _ADMIN
            assert [step["name"] for step in jobs[0][2]] == [
                REFRESH_STEP_INGEST,
                REFRESH_STEP_INDEX,
                REFRESH_STEP_SYNC,
            ]

        # Вторая мутация во время running-job → rerun_requested, без нового job/потока.
        second = client.put(
            "/admin/catalog/employees",
            headers={**_auth(), **_CSRF},
            json={"display_name": "Сотрудники"},
        )
        assert second.status_code == 200
        assert second.json()["refresh_job_id"] is None
        assert second.json()["rerun_requested"] is True
        assert len(launches) == 1
        with psycopg.connect(scratch_control) as conn:
            jobs = _jobs(conn)
            assert len(jobs) == 1
            assert jobs[0][6] is True

        # POST из снимка: invoices нет в каталоге → добавить можно; дубль — 409.
        added = client.post(
            "/admin/catalog",
            headers={**_auth(), **_CSRF},
            json={
                "table_name": "Invoices",
                "display_name": "Счета",
                "description": "Счета клиентов",
                "aliases": ["счёт"],
            },
        )
        assert added.status_code == 200, added.text
        assert added.json()["table_name"] == "invoices"
        assert added.json()["ds_id"] == "pg"
        assert added.json()["protocol"] == "sql"
        assert added.json()["rerun_requested"] is True
        duplicate = client.post(
            "/admin/catalog",
            headers={**_auth(), **_CSRF},
            json={"table_name": "invoices"},
        )
        assert duplicate.status_code == 409
        missing_snapshot_table = client.post(
            "/admin/catalog",
            headers={**_auth(), **_CSRF},
            json={"table_name": "ghost"},
        )
        assert missing_snapshot_table.status_code == 422
        with psycopg.connect(scratch_control) as conn:
            rows = _audit(conn)
            assert rows[-1][1] == "catalog.add"
            assert rows[-1][3] == "invoices"
            assert rows[-1][4] is None
            assert rows[-1][5]["display_name"] == "Счета"

        # Удаление при ссылке в agent_permissions → 409 (любой статус).
        conflict_permissions = client.delete("/admin/catalog/orders", headers={**_auth(), **_CSRF})
        assert conflict_permissions.status_code == 409
        assert conflict_permissions.json()["code"] == "conflict"
        with psycopg.connect(scratch_control) as conn:
            assert (
                conn.execute(
                    "SELECT count(*) FROM agent_data_sources WHERE table_name = 'orders'"
                ).fetchone()[0]
                == 1
            )

        # Удаление при ссылке только в agent_relationships → 409.
        with psycopg.connect(scratch_control) as conn:
            conn.execute(
                "INSERT INTO agent_relationships "
                "(edge_id, status, left_table, left_columns, right_table, right_columns, "
                " join_type, cardinality, meaning, domain, owner) "
                "VALUES ('e_invoices_orders', 'draft', 'invoices', '{invoice_id}', "
                " 'orders', '{order_id}', 'inner', 'n:1', 'тест', 'sales', 'curator')"
            )
        conflict_relationships = client.delete(
            "/admin/catalog/invoices", headers={**_auth(), **_CSRF}
        )
        assert conflict_relationships.status_code == 409
        assert "связях" in conflict_relationships.json()["message"]

        # После снятия ссылки (draft без прав) удаление проходит с аудитом.
        with psycopg.connect(scratch_control) as conn:
            conn.execute("DELETE FROM agent_relationships WHERE edge_id = 'e_invoices_orders'")
        deleted = client.delete("/admin/catalog/invoices", headers={**_auth(), **_CSRF})
        assert deleted.status_code == 200, deleted.text
        assert deleted.json()["deleted"] is True
        with psycopg.connect(scratch_control) as conn:
            assert (
                conn.execute(
                    "SELECT count(*) FROM agent_data_sources WHERE table_name = 'invoices'"
                ).fetchone()[0]
                == 0
            )
            rows = _audit(conn)
            assert rows[-1][1] == "catalog.delete"
            assert rows[-1][3] == "invoices"
            assert rows[-1][5] is None

        events = [
            (trace.event, trace.payload)
            for trace in container.tracer.events
            if trace.event == "admin.mutation"
        ]
        assert [payload["action"] for _, payload in events] == [
            "catalog.update",
            "catalog.update",
            "catalog.add",
            "catalog.delete",
        ]
        assert events[0][1]["table_name"] == "orders"


def test_catalog_http_errors_auth_validation_and_missing_no_snapshot(
    scratch_control: str, launches
) -> None:
    runtime, _, _ = _runtime(scratch_control)
    with TestClient(create_app(runtime=runtime)) as client:
        assert client.get("/admin/catalog").status_code == 401
        assert client.get("/admin/catalog", headers=_auth(_USER_TOKEN)).status_code == 403
        assert client.put("/admin/catalog/orders", headers=_auth(), json={}).status_code == 403
        not_found = client.put(
            "/admin/catalog/ghost",
            headers={**_auth(), **_CSRF},
            json={"display_name": "X"},
        )
        assert not_found.status_code == 404
        assert (
            client.delete("/admin/catalog/ghost", headers={**_auth(), **_CSRF}).status_code == 404
        )
        bad_alias = client.put(
            "/admin/catalog/orders",
            headers={**_auth(), **_CSRF},
            json={"aliases": [""]},
        )
        assert bad_alias.status_code == 422

        with psycopg.connect(scratch_control) as conn:
            conn.execute("DELETE FROM agent_schema_snapshot")
        no_snapshot = client.get("/admin/catalog", headers=_auth())
        assert no_snapshot.status_code == 200
        assert no_snapshot.json()["snapshot_present"] is False
        assert all(row["in_snapshot"] is False for row in no_snapshot.json()["tables"])
        add_without_snapshot = client.post(
            "/admin/catalog",
            headers={**_auth(), **_CSRF},
            json={"table_name": "orders"},
        )
        assert add_without_snapshot.status_code == 503
        assert add_without_snapshot.json()["code"] == "admin_unavailable"
    assert launches == []


# --- HTTP: статус свежести ---


def test_schema_status_fresh_stale_missing_unavailable(scratch_control: str) -> None:
    runtime, _, _ = _runtime(scratch_control, revision="rev-1")
    with TestClient(create_app(runtime=runtime)) as client:
        fresh = client.get("/admin/schema/status", headers=_auth())
        assert fresh.status_code == 200
        body = fresh.json()
        assert body["status"] == "fresh"
        assert body["fresh"] is True
        assert body["snapshot_revision_hash"] == "rev-1"
        assert body["live_revision_hash"] == "rev-1"
        assert body["tables_count"] == 3
        assert body["columns_count"] == 5
        assert body["last_job"] is None

    stale_runtime, _, _ = _runtime(scratch_control, revision="rev-2")
    with TestClient(create_app(runtime=stale_runtime)) as client:
        stale = client.get("/admin/schema/status", headers=_auth()).json()
        assert stale["status"] == "stale"
        assert stale["fresh"] is False
        assert stale["live_revision_hash"] == "rev-2"

    unavailable_runtime, _, _ = _runtime(
        scratch_control,
        revision=RightsUnavailableError("business down postgresql://u:p@host/db"),
    )
    with TestClient(create_app(runtime=unavailable_runtime)) as client:
        unavailable = client.get("/admin/schema/status", headers=_auth()).json()
        assert unavailable["status"] == "unavailable"
        assert unavailable["fresh"] is None
        assert unavailable["live_error"] == "business down postgresql://***@host/db"

    with psycopg.connect(scratch_control) as conn:
        conn.execute("DELETE FROM agent_schema_snapshot")
    missing_runtime, _, _ = _runtime(scratch_control, revision="rev-1")
    with TestClient(create_app(runtime=missing_runtime)) as client:
        missing = client.get("/admin/schema/status", headers=_auth()).json()
        assert missing["status"] == "missing"
        assert missing["fresh"] is None
        assert missing["snapshot_revision_hash"] is None
        assert missing["tables_count"] == 0


# --- refresh-job: API, worker, рестарт, rerun ---


def test_refresh_job_api_worker_failure_and_done(scratch_control: str, launches) -> None:
    fail_index = [True]
    runtime, container, calls = _runtime(scratch_control, fail_index=fail_index)
    with TestClient(create_app(runtime=runtime)) as client:
        assert client.post("/admin/refresh", headers=_auth()).status_code == 403
        started = client.post("/admin/refresh", headers={**_auth(), **_CSRF})
        assert started.status_code == 202, started.text
        job_id = started.json()["job_id"]
        assert started.json()["status"] == "running"
        assert [job for _runtime_, job in launches] == [job_id]
        # Ручной запуск — мутация админки: аудит в той же транзакции (ADR-015 §4 п.5).
        with psycopg.connect(scratch_control) as conn:
            assert _audit(conn) == [
                (
                    _ADMIN,
                    "refresh.start",
                    "refresh_job",
                    str(job_id),
                    None,
                    {"status": "running"},
                )
            ]

        conflict = client.post("/admin/refresh", headers={**_auth(), **_CSRF})
        assert conflict.status_code == 409
        assert conflict.json()["code"] == "conflict"
        assert conflict.json()["job_id"] == job_id
        with psycopg.connect(scratch_control) as conn:
            assert len(_audit(conn)) == 1

        # Сбой шага index-knowledge: job failed, ingest остаётся done, error безопасен.
        runtime.admin_process_refresh_job(job_id)
        failed = client.get(f"/admin/refresh/jobs/{job_id}", headers=_auth())
        assert failed.status_code == 200
        body = failed.json()
        assert body["status"] == "failed"
        assert "secret" not in (body["error"] or "")
        assert "host/db" in (body["error"] or "")
        assert [step["status"] for step in body["steps"]] == ["done", "failed", "pending"]
        assert body["steps"][0]["detail"] == "таблиц: 3, колонок: 5, изменено: True"
        assert body["finished_at"] is not None
        assert calls == ["ingest", "index"]

        # Повторный запуск идемпотентен: новый job проходит до done.
        fail_index[0] = False
        retry = client.post("/admin/refresh", headers={**_auth(), **_CSRF})
        assert retry.status_code == 202
        retry_id = retry.json()["job_id"]
        runtime.admin_process_refresh_job(retry_id)
        done = client.get(f"/admin/refresh/jobs/{retry_id}", headers=_auth()).json()
        assert done["status"] == "done"
        assert done["error"] is None
        assert [step["status"] for step in done["steps"]] == ["done", "done", "done"]
        assert done["steps"][1]["detail"] == "документов: 320"
        listed = client.get("/admin/refresh/jobs?limit=10", headers=_auth())
        assert listed.status_code == 200
        assert [job["job_id"] for job in listed.json()["jobs"]] == [retry_id, job_id]
        assert client.get("/admin/refresh/jobs/9999", headers=_auth()).status_code == 404
        with psycopg.connect(scratch_control) as conn:
            rows = _audit(conn)
        assert [row[1] for row in rows] == ["refresh.start", "refresh.start"]
        assert [row[3] for row in rows] == [str(job_id), str(retry_id)]

    events = [trace.event for trace in container.tracer.events]
    assert events.count("refresh.job.started") == 2
    assert events.count("refresh.job.failed") == 1
    assert events.count("refresh.job.finished") == 1
    admin_mutations = [
        trace.payload["action"]
        for trace in container.tracer.events
        if trace.event == "admin.mutation"
    ]
    assert admin_mutations == ["refresh.start", "refresh.start"]


def test_auto_refresh_rerun_chain_runs_second_job(scratch_control: str, launches) -> None:
    runtime, container, calls = _runtime(scratch_control)
    with TestClient(create_app(runtime=runtime)) as client:
        first = client.put(
            "/admin/catalog/orders",
            headers={**_auth(), **_CSRF},
            json={"display_name": "Заказы A"},
        )
        assert first.status_code == 200
        first_job = first.json()["refresh_job_id"]
        second = client.put(
            "/admin/catalog/orders",
            headers={**_auth(), **_CSRF},
            json={"display_name": "Заказы B"},
        )
        assert second.status_code == 200
        assert second.json()["refresh_job_id"] is None
        assert second.json()["rerun_requested"] is True
        assert [job for _runtime_, job in launches] == [first_job]

        runtime.admin_process_refresh_job(first_job)

        with psycopg.connect(scratch_control) as conn:
            jobs = _jobs(conn)
        assert [job[1] for job in jobs] == ["done", "done"]
        assert jobs[0][6] is False
        assert jobs[1][4] == _ADMIN
        assert calls == ["ingest", "index", "sync", "ingest", "index", "sync"]
        done_events = [
            trace for trace in container.tracer.events if trace.event == "refresh.job.finished"
        ]
        assert len(done_events) == 2


def test_restart_marks_running_interrupted_and_unblocks_refresh(
    scratch_control: str, launches
) -> None:
    runtime, container, calls = _runtime(scratch_control)
    with TestClient(create_app(runtime=runtime)) as client:
        started = client.post("/admin/refresh", headers={**_auth(), **_CSRF})
        assert started.status_code == 202
        job_id = started.json()["job_id"]
        assert client.post("/admin/refresh", headers={**_auth(), **_CSRF}).status_code == 409

        assert runtime.admin_on_startup() == 1
        interrupted = client.get(f"/admin/refresh/jobs/{job_id}", headers=_auth()).json()
        assert interrupted["status"] == "failed"
        assert interrupted["error"] == "interrupted"
        assert runtime.admin_on_startup() == 0

        # После рестарта-пометки новый запуск возможен (нет зомби-running).
        again = client.post("/admin/refresh", headers={**_auth(), **_CSRF})
        assert again.status_code == 202
    assert calls == []


def test_single_running_conflict_at_store_level(scratch_control: str) -> None:
    settings = _scratch_settings(scratch_control)
    store = PgRefreshJobs(settings.registry_writer_dsn)
    first = store.create_running(started_by=_ADMIN)
    with pytest.raises(RefreshActiveError) as excinfo:
        store.create_running(started_by="u_other")
    assert excinfo.value.job_id == first.job_id


def test_complete_job_atomic_rerun_with_real_store(scratch_control: str) -> None:
    """Атомарный complete_job: finish + rerun_requested → следующий running одной tx."""
    settings = _scratch_settings(scratch_control)
    store = PgRefreshJobs(settings.registry_writer_dsn)
    first = store.create_running(started_by=_ADMIN)
    with psycopg.connect(scratch_control) as conn:
        conn.execute(
            "UPDATE agent_refresh_jobs SET rerun_requested = true WHERE job_id = %s",
            (first.job_id,),
        )

    next_job_id = store.complete_job(first.job_id, status="done")

    assert next_job_id is not None and next_job_id != first.job_id
    old = store.get_job(first.job_id)
    assert old.status == "done"
    assert old.rerun_requested is False
    new = store.get_job(next_job_id)
    assert new.status == "running"
    assert new.started_by == _ADMIN
    with psycopg.connect(scratch_control) as conn:
        running = conn.execute(
            "SELECT count(*) FROM agent_refresh_jobs WHERE status = 'running'"
        ).fetchone()[0]
        assert running == 1

    # Без rerun_requested следующий job не создаётся, running-строк нет.
    assert store.complete_job(next_job_id, status="failed", error="boom") is None
    with psycopg.connect(scratch_control) as conn:
        running = conn.execute(
            "SELECT count(*) FROM agent_refresh_jobs WHERE status = 'running'"
        ).fetchone()[0]
        assert running == 0


# --- реальный ingest-шаг на scratch-БД ---


def test_real_ingest_step_writes_snapshot_and_status_becomes_fresh(
    scratch_control: str, business_available
) -> None:
    settings = _scratch_settings(scratch_control)
    writer_dsn = settings.registry_writer_dsn
    planner_dsn = settings.agent_planner_dsn

    first = run_ingest(settings)
    assert first.tables_count == 7
    assert first.changed is True
    second = run_ingest(settings)
    assert second.changed is False
    assert second.revision_hash == first.revision_hash

    snapshots = PgSchemaSnapshotStore(read_dsn=planner_dsn)
    current = snapshots.current()
    assert current is not None
    assert current.revision_hash == first.revision_hash

    service = AdminCatalogService(
        catalog=PgAdminCatalog(writer_dsn),
        snapshots=snapshots,
        revision=PgCatalogRevision(load_settings().agent_ro_dsn.get_secret_value()),
        refresh_jobs=PgRefreshJobs(writer_dsn),
    )
    status = service.schema_status()
    assert status.status == "fresh"
    assert status.fresh is True
    assert status.tables_count == 7
    assert status.snapshot_revision_hash == status.live_revision_hash

    # Тот же ingest как step реального RefreshJobService (index/sync — фейковые).
    calls: list[str] = []
    steps = [
        RefreshStepSpec(REFRESH_STEP_INGEST, lambda: f"tables={run_ingest(settings).tables_count}"),
        RefreshStepSpec(REFRESH_STEP_INDEX, lambda: calls.append("index") or "ok"),
        RefreshStepSpec(REFRESH_STEP_SYNC, lambda: calls.append("sync") or "ok"),
    ]
    store = PgRefreshJobs(writer_dsn)
    job_service = RefreshJobService(store=store, steps=steps)
    job = job_service.start_manual(actor_user_id=_ADMIN)
    job_service.process_job(job.job_id)
    done = store.get_job(job.job_id)
    assert done.status == "done"
    assert done.steps[0]["detail"] == "tables=7"
    assert calls == ["index", "sync"]
