"""Интеграционные тесты админ-реестра связей (S11029, ADR-015 §4 п.8).

Свежая scratch control-БД на head control-миграций и реальные `PgAdminRelationships`,
`PgAdminCatalog`, `PgSchemaSnapshotStore`, `AdminRelationshipsService`: жизненный
цикл `draft → active → deprecated`, транзакционная замена активного ребра,
active-вьюха, `settings_version('relationships')`, аудит, авто-refresh,
`registry_writer` без DELETE, конфликты 409/422/503 и rollback при сбое БД.
Скипаются без инфры.
"""

from __future__ import annotations

import json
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
from text_to_sql_agent.application.ports.admin import AdminUnavailableError
from text_to_sql_agent.application.ports.auth_provider import AuthenticationError
from text_to_sql_agent.application.ports.schema_snapshot import (
    BUSINESS_SOURCE_KEY,
    DEFAULT_SCHEMA_NAME,
    SchemaSnapshot,
)
from text_to_sql_agent.application.services.admin_relationships_service import (
    AdminRelationshipsService,
)
from text_to_sql_agent.application.services.refresh_job_service import (
    RefreshJobService,
    RefreshStepSpec,
)
from text_to_sql_agent.composition.admin_runtime import AdminRuntime
from text_to_sql_agent.composition.runtime import AppRuntime
from text_to_sql_agent.config.settings import load_settings
from text_to_sql_agent.domain.entities import Trace
from text_to_sql_agent.infrastructure.observability.sse_sink_tracer import SseSinkTracer
from text_to_sql_agent.infrastructure.persistence.pg_admin_audit_log import PgAdminAuditLog
from text_to_sql_agent.infrastructure.persistence.pg_admin_catalog import PgAdminCatalog
from text_to_sql_agent.infrastructure.persistence.pg_admin_directory import PgAdminDirectory
from text_to_sql_agent.infrastructure.persistence.pg_admin_relationships import (
    PgAdminRelationships,
)
from text_to_sql_agent.infrastructure.persistence.pg_refresh_jobs import PgRefreshJobs
from text_to_sql_agent.infrastructure.persistence.pg_schema_snapshot_store import (
    PgSchemaSnapshotStore,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
_SCRATCH_PREFIX = "agent_s11029_rel_"
_ADMIN_TOKEN = "admin-token-s11029"
_USER_TOKEN = "user-token-s11029"
_ADMIN = "u_admin"
_ORIGIN = "http://testserver"
_CSRF = {"X-Admin-CSRF": "1", "Origin": _ORIGIN}

_SNAPSHOT_TABLES = [
    {
        "table": "orders",
        "description": "Заказы клиентов",
        "columns": [
            {"name": "order_id", "type": "integer", "nullable": False},
            {"name": "customer_id", "type": "integer", "nullable": False},
            {"name": "campaign_id", "type": "integer", "nullable": True},
            {"name": "status", "type": "text", "nullable": False},
            {"name": "created_at", "type": "timestamp without time zone", "nullable": False},
        ],
    },
    {
        "table": "customers",
        "description": "Клиенты",
        "columns": [
            {"name": "customer_id", "type": "integer", "nullable": False},
            {"name": "email", "type": "text", "nullable": True},
            {"name": "created_at", "type": "timestamp without time zone", "nullable": False},
        ],
    },
    {
        "table": "order_items",
        "columns": [
            {"name": "order_id", "type": "integer", "nullable": False},
            {"name": "product_id", "type": "integer", "nullable": False},
            {"name": "order_item_id", "type": "integer", "nullable": False},
        ],
    },
    {
        "table": "employees",
        "columns": [
            {"name": "employee_id", "type": "integer", "nullable": False},
        ],
    },
    {
        "table": "bonuses",
        "columns": [
            {"name": "bonus_id", "type": "integer", "nullable": False},
            {"name": "employee_id", "type": "integer", "nullable": False},
            {"name": "amount", "type": "numeric(12,2)", "nullable": True},
        ],
    },
    {
        "table": "campaigns",
        "columns": [
            {"name": "campaign_id", "type": "integer", "nullable": False},
            {"name": "name", "type": "text", "nullable": True},
        ],
    },
    {
        "table": "products",
        "columns": [
            {"name": "product_id", "type": "integer", "nullable": False},
            {"name": "sku", "type": "text", "nullable": True},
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


def _seed_snapshot(scratch_admin_dsn: str, revision_hash: str = "rev-s11029") -> None:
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


def _scratch_settings(scratch_admin_dsn: str):
    return load_settings().model_copy(
        update={
            "postgres_dsn": SecretStr(scratch_admin_dsn),
            "agent_dev_tokens": SecretStr(f"u_admin:{_ADMIN_TOKEN},u_analyst:{_USER_TOKEN}"),
        }
    )


def _runtime(scratch_admin_dsn: str) -> tuple[AppRuntime, _MinimalContainer, list[int]]:
    settings = _scratch_settings(scratch_admin_dsn)
    container = _MinimalContainer()
    writer_dsn = settings.registry_writer_dsn
    planner_dsn = settings.agent_planner_dsn
    refresh_jobs = PgRefreshJobs(writer_dsn)
    catalog = PgAdminCatalog(writer_dsn)
    relationships = AdminRelationshipsService(
        relationships=PgAdminRelationships(writer_dsn),
        catalog=catalog,
        snapshots=PgSchemaSnapshotStore(read_dsn=planner_dsn),
    )

    def _record_event(event: str, payload: dict) -> None:
        container.tracer.record(Trace(event=event, payload=payload))

    refresh = RefreshJobService(
        store=refresh_jobs,
        steps=[
            RefreshStepSpec("ingest_schema_snapshot", lambda: "ok"),
            RefreshStepSpec("index_knowledge", lambda: "ok"),
            RefreshStepSpec("sync_graph", lambda: "ok"),
        ],
        record_event=_record_event,
    )
    launched: list[int] = []
    admin = AdminRuntime(
        settings=settings,
        directory=PgAdminDirectory(writer_dsn),
        audit=PgAdminAuditLog(writer_dsn),
        catalog=None,
        refresh=refresh,
        refresh_jobs=refresh_jobs,
        relationships=relationships,
    )
    runtime = AppRuntime.from_parts(settings, container, event_sink=SseSinkTracer(), admin=admin)
    return runtime, container, launched


@pytest.fixture()
def launches(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    recorded: list[int] = []

    def _record(runtime, job_id):
        recorded.append(job_id)
        return True

    monkeypatch.setattr(agent_api, "_start_refresh_thread", _record)
    return recorded


def _auth(token: str = _ADMIN_TOKEN) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _payload(**overrides: object) -> dict[str, object]:
    base: dict[str, object] = {
        "left_table": "orders",
        "left_columns": ["customer_id"],
        "right_table": "customers",
        "right_columns": ["customer_id"],
        "join_operator": "=",
        "join_type": "inner",
        "cardinality": "n:1",
        "fanout_guard": False,
        "mandatory_predicates": {"orders.status": "paid"},
        "temporal": None,
        "meaning": "заказ принадлежит клиенту",
        "intent_tags": ["buyer"],
        "usage_notes": None,
        "weight": 1.0,
        "domain": "sales",
        "owner": "curator",
    }
    base.update(overrides)
    return base


def _create_draft(client: TestClient, edge_id: str = "e_orders_customers", **overrides: object):
    return client.post(
        "/admin/relationships",
        headers={**_auth(), **_CSRF},
        json={"edge_id": edge_id, **_payload(**overrides)},
    )


def _audit(conn: psycopg.Connection) -> list[tuple[object, ...]]:
    return conn.execute(
        "SELECT actor_user_id, action, object_type, object_id, before, after "
        "FROM agent_admin_audit_log ORDER BY log_id"
    ).fetchall()


def _relationships_version(conn: psycopg.Connection) -> int:
    row = conn.execute(
        "SELECT version FROM settings_version WHERE name = 'relationships'"
    ).fetchone()
    return int(row[0]) if row else 0


def _active_view(conn: psycopg.Connection) -> dict[str, tuple[object, ...]]:
    rows = conn.execute(
        "SELECT edge_id, status, version, replaced_by FROM agent_relationships_active"
    ).fetchall()
    return {str(row[0]): row[1:] for row in rows}


def _job_rows(conn: psycopg.Connection) -> list[tuple[object, ...]]:
    return conn.execute(
        "SELECT job_id, status, started_by, rerun_requested FROM agent_refresh_jobs ORDER BY job_id"
    ).fetchall()


def _events(container: _MinimalContainer, event: str) -> list[dict]:
    return [trace.payload for trace in container.tracer.events if trace.event == event]


def test_relationship_lifecycle_http_audit_refresh_and_active_view(
    scratch_control: str, launches: list[int]
) -> None:
    runtime, container, _ = _runtime(scratch_control)
    with TestClient(create_app(runtime=runtime)) as client:
        listed = client.get("/admin/relationships", headers=_auth())
        assert listed.status_code == 200, listed.text
        by_id = {row["edge_id"]: row for row in listed.json()["relationships"]}
        assert by_id["e_customers_orders"]["status"] == "active"
        assert by_id["e_orders_items_v0"]["status"] == "deprecated"
        assert by_id["e_orders_items_v0"]["replaced_by"] == "e_orders_items"
        active_only = client.get(
            "/admin/relationships?status=active&table=orders&domain=sales", headers=_auth()
        )
        assert active_only.status_code == 200
        assert [row["edge_id"] for row in active_only.json()["relationships"]] == [
            "e_customers_orders",
            "e_orders_items",
        ]
        assert list(launches) == []

        with psycopg.connect(scratch_control) as conn:
            version_before = _relationships_version(conn)
            audits_before = len(_audit(conn))

        created = _create_draft(client)
        assert created.status_code == 200, created.text
        created_body = created.json()
        rel = created_body["relationship"]
        assert rel["edge_id"] == "e_orders_customers"
        assert rel["status"] == "draft"
        assert rel["version"] == 1
        assert rel["reviewed_at"] is None
        assert rel["ci_report"] is None
        assert rel["mandatory_predicates"] == {"orders.status": "paid"}
        assert created_body["replaced_edge_id"] is None
        assert created_body["refresh_job_id"] is None
        assert created_body["rerun_requested"] is False
        assert launches == []

        with psycopg.connect(scratch_control) as conn:
            assert _relationships_version(conn) > version_before
            version_before = _relationships_version(conn)
            audits = _audit(conn)
            assert len(audits) == audits_before + 1
            assert audits[-1][0] == _ADMIN
            assert audits[-1][1] == "relationship.create"
            assert audits[-1][2] == "relationship"
            assert audits[-1][3] == "e_orders_customers"
            assert audits[-1][4] is None
            assert audits[-1][5]["status"] == "draft"
            assert "e_orders_customers" not in _active_view(conn)

        duplicate = _create_draft(client)
        assert duplicate.status_code == 409
        assert duplicate.json()["code"] == "conflict"
        assert launches == []

        updated = client.put(
            "/admin/relationships/e_orders_customers",
            headers={**_auth(), **_CSRF},
            json=_payload(meaning="обновлённый смысл", weight=2.5),
        )
        assert updated.status_code == 200, updated.text
        assert updated.json()["relationship"]["meaning"] == "обновлённый смысл"
        assert updated.json()["relationship"]["version"] == 1
        assert updated.json()["relationship"]["status"] == "draft"
        assert updated.json()["replaced_edge_id"] is None
        assert launches == []
        with psycopg.connect(scratch_control) as conn:
            audits = _audit(conn)
            assert audits[-1][1] == "relationship.update"
            assert audits[-1][3] == "e_orders_customers"
            assert audits[-1][4]["meaning"] == "заказ принадлежит клиенту"
            assert audits[-1][5]["meaning"] == "обновлённый смысл"

        activated = client.post(
            "/admin/relationships/e_orders_customers/activate", headers={**_auth(), **_CSRF}
        )
        assert activated.status_code == 200, activated.text
        active_body = activated.json()
        activated_rel = active_body["relationship"]
        assert activated_rel["status"] == "active"
        assert activated_rel["reviewed_at"] is not None
        assert activated_rel["ci_report"] == {"deferred": "BL-026"}
        first_job = active_body["refresh_job_id"]
        assert first_job is not None
        assert active_body["rerun_requested"] is False
        assert launches == [first_job]
        with psycopg.connect(scratch_control) as conn:
            assert _relationships_version(conn) > version_before
            version_before = _relationships_version(conn)
            assert "e_orders_customers" in _active_view(conn)
            jobs = _job_rows(conn)
            assert jobs == [(first_job, "running", _ADMIN, False)]
            audits = _audit(conn)
            assert audits[-1][1] == "relationship.activate"
            assert audits[-1][5]["status"] == "active"
            assert audits[-1][5]["reviewed_at"] is not None

        replaced = client.put(
            "/admin/relationships/e_orders_customers",
            headers={**_auth(), **_CSRF},
            json={
                "new_edge_id": "e_orders_customers_v2",
                **_payload(meaning="версия два", usage_notes="новое ребро"),
            },
        )
        assert replaced.status_code == 200, replaced.text
        replaced_body = replaced.json()
        new_rel = replaced_body["relationship"]
        assert new_rel["edge_id"] == "e_orders_customers_v2"
        assert new_rel["version"] == 2
        assert new_rel["status"] == "draft"
        assert new_rel["replaced_by"] is None
        assert replaced_body["replaced_edge_id"] == "e_orders_customers"
        assert replaced_body["refresh_job_id"] is None
        assert replaced_body["rerun_requested"] is True
        assert launches == [first_job]
        with psycopg.connect(scratch_control) as conn:
            old_row = conn.execute(
                "SELECT status, replaced_by, version FROM agent_relationships "
                "WHERE edge_id = 'e_orders_customers'"
            ).fetchone()
            assert old_row == ("deprecated", "e_orders_customers_v2", 1)
            new_row = conn.execute(
                "SELECT status, version FROM agent_relationships "
                "WHERE edge_id = 'e_orders_customers_v2'"
            ).fetchone()
            assert new_row == ("draft", 2)
            active = _active_view(conn)
            assert "e_orders_customers" not in active
            assert "e_orders_customers_v2" not in active
            audits = _audit(conn)
            assert [row[1] for row in audits[-2:]] == [
                "relationship.replace",
                "relationship.replace",
            ]
            assert [row[3] for row in audits[-2:]] == [
                "e_orders_customers",
                "e_orders_customers_v2",
            ]
            assert audits[-2][5]["status"] == "deprecated"
            assert audits[-2][5]["replaced_by"] == "e_orders_customers_v2"
            assert audits[-1][5]["status"] == "draft"
            assert audits[-1][5]["version"] == 2
            jobs = _job_rows(conn)
            assert jobs[0][3] is True  # rerun_requested на активном job

        v2_activated = client.post(
            "/admin/relationships/e_orders_customers_v2/activate", headers={**_auth(), **_CSRF}
        )
        assert v2_activated.status_code == 200, v2_activated.text
        assert v2_activated.json()["relationship"]["status"] == "active"
        assert v2_activated.json()["relationship"]["version"] == 2
        assert v2_activated.json()["refresh_job_id"] is None
        assert v2_activated.json()["rerun_requested"] is True
        assert launches == [first_job]
        with psycopg.connect(scratch_control) as conn:
            assert "e_orders_customers_v2" in _active_view(conn)

        deprecated = client.post(
            "/admin/relationships/e_orders_customers_v2/deprecate",
            headers={**_auth(), **_CSRF},
            json={"replaced_by": "e_customers_orders"},
        )
        assert deprecated.status_code == 200, deprecated.text
        assert deprecated.json()["relationship"]["status"] == "deprecated"
        assert deprecated.json()["relationship"]["replaced_by"] == "e_customers_orders"
        assert deprecated.json()["rerun_requested"] is True
        assert launches == [first_job]
        with psycopg.connect(scratch_control) as conn:
            assert "e_orders_customers_v2" not in _active_view(conn)
            audits = _audit(conn)
            assert audits[-1][1] == "relationship.deprecate"
            assert audits[-1][5]["replaced_by"] == "e_customers_orders"
            assert _relationships_version(conn) > version_before

        again = client.post(
            "/admin/relationships/e_orders_customers_v2/deprecate", headers={**_auth(), **_CSRF}
        )
        assert again.status_code == 409

    actions = [payload["action"] for payload in _events(container, "admin.mutation")]
    assert actions == [
        "relationship.create",
        "relationship.update",
        "relationship.activate",
        "relationship.replace",
        "relationship.activate",
        "relationship.deprecate",
    ]
    replace_events = [
        payload
        for payload in _events(container, "admin.mutation")
        if payload["action"] == "relationship.replace"
    ]
    assert replace_events == [
        {
            "actor_user_id": _ADMIN,
            "action": "relationship.replace",
            "object_type": "relationship",
            "object_id": "e_orders_customers",
            "new_edge_id": "e_orders_customers_v2",
        }
    ]


def test_relationship_validation_errors_auth_grants_and_draft_discard(
    scratch_control: str, launches: list[int]
) -> None:
    runtime, _, _ = _runtime(scratch_control)
    with TestClient(create_app(runtime=runtime)) as client:
        assert client.get("/admin/relationships").status_code == 401
        assert client.get("/admin/relationships", headers=_auth(_USER_TOKEN)).status_code == 403
        no_csrf = client.post(
            "/admin/relationships",
            headers=_auth(),
            json={"edge_id": "e_no_csrf", **_payload()},
        )
        assert no_csrf.status_code == 403
        assert (
            client.get("/admin/relationships?status=archived", headers=_auth()).status_code == 422
        )

        invalid_payloads = [
            _payload(right_columns=["missing"]),
            _payload(join_operator="<>"),
            _payload(cardinality="1:1", fanout_guard=True),
            _payload(right_columns=["email"]),
            _payload(left_columns=["customer_id", "order_id"]),
            _payload(right_table="orders"),
            _payload(meaning="   "),
            _payload(mandatory_predicates={"customers.missing": "x"}),
            _payload(mandatory_predicates={"customer_id": ["not-scalar"]}),
        ]
        for index, payload in enumerate(invalid_payloads):
            bad = client.post(
                "/admin/relationships",
                headers={**_auth(), **_CSRF},
                json={"edge_id": f"e_bad_{index}", **payload},
            )
            assert bad.status_code == 422, (index, bad.text)
            assert bad.json()["code"] == "validation_error"

        with psycopg.connect(scratch_control) as conn:
            assert conn.execute("SELECT count(*) FROM agent_admin_audit_log").fetchone()[0] == 0
            assert (
                conn.execute(
                    "SELECT count(*) FROM agent_relationships WHERE edge_id LIKE 'e_bad_%'"
                ).fetchone()[0]
                == 0
            )

        not_found = client.put(
            "/admin/relationships/e_missing",
            headers={**_auth(), **_CSRF},
            json=_payload(),
        )
        assert not_found.status_code == 404
        assert (
            client.post(
                "/admin/relationships/e_missing/activate", headers={**_auth(), **_CSRF}
            ).status_code
            == 404
        )
        assert (
            client.post(
                "/admin/relationships/e_missing/deprecate", headers={**_auth(), **_CSRF}
            ).status_code
            == 404
        )
        assert (
            client.post(
                "/admin/relationships/e_customers_orders/activate", headers={**_auth(), **_CSRF}
            ).status_code
            == 409
        )
        assert (
            client.post(
                "/admin/relationships/e_orders_items_v0/deprecate", headers={**_auth(), **_CSRF}
            ).status_code
            == 409
        )
        assert (
            client.put(
                "/admin/relationships/e_orders_items_v0",
                headers={**_auth(), **_CSRF},
                json=_payload(),
            ).status_code
            == 409
        )
        assert (
            client.post(
                "/admin/relationships/e_orders_items_v0/activate", headers={**_auth(), **_CSRF}
            ).status_code
            == 409
        )

        draft = _create_draft(client, "e_discard_me")
        assert draft.status_code == 200
        bad_replacement = client.post(
            "/admin/relationships/e_discard_me/deprecate",
            headers={**_auth(), **_CSRF},
            json={"replaced_by": "e_discard_me"},
        )
        assert bad_replacement.status_code == 422
        missing_replacement = client.post(
            "/admin/relationships/e_discard_me/deprecate",
            headers={**_auth(), **_CSRF},
            json={"replaced_by": "e_no_such"},
        )
        assert missing_replacement.status_code == 422
        other_draft = _create_draft(client, "e_other_draft")
        assert other_draft.status_code == 200
        draft_replacement = client.post(
            "/admin/relationships/e_discard_me/deprecate",
            headers={**_auth(), **_CSRF},
            json={"replaced_by": "e_other_draft"},
        )
        assert draft_replacement.status_code == 422

        discarded = client.post(
            "/admin/relationships/e_discard_me/deprecate", headers={**_auth(), **_CSRF}
        )
        assert discarded.status_code == 200
        assert discarded.json()["relationship"]["status"] == "deprecated"
        assert discarded.json()["refresh_job_id"] is None
        assert discarded.json()["rerun_requested"] is False
        assert launches == []
        with psycopg.connect(scratch_control) as conn:
            assert _job_rows(conn) == []

        with psycopg.connect(scratch_control) as conn:
            allowed = conn.execute(
                "SELECT has_table_privilege('registry_writer', 'agent_relationships', 'DELETE')"
            ).fetchone()[0]
            assert allowed is False
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                conn.execute("SET ROLE registry_writer")
                try:
                    conn.execute(
                        "DELETE FROM agent_relationships WHERE edge_id = 'e_customers_orders'"
                    )
                finally:
                    conn.execute("ROLLBACK")
                    conn.execute("RESET ROLE")
            with pytest.raises(psycopg.errors.CheckViolation):
                conn.execute(
                    "UPDATE agent_relationships SET status = 'active', join_operator = '<>' "
                    "WHERE edge_id = 'e_customers_orders'"
                )
            conn.rollback()

        with psycopg.connect(scratch_control) as conn:
            conn.execute("DELETE FROM agent_schema_snapshot")
        no_snapshot = _create_draft(client, "e_no_snapshot")
        assert no_snapshot.status_code == 503
        assert no_snapshot.json()["code"] == "admin_unavailable"

    assert launches == []


def test_replace_rolls_back_on_database_failure(scratch_control: str, launches: list[int]) -> None:
    with psycopg.connect(scratch_control) as conn:
        conn.execute(
            "CREATE OR REPLACE FUNCTION fail_relationship_deprecate() RETURNS trigger "
            "LANGUAGE plpgsql AS $$ BEGIN "
            "IF NEW.edge_id = 'e_customers_orders' AND NEW.status = 'deprecated' THEN "
            "RAISE EXCEPTION 'forced failure'; "
            "END IF; RETURN NEW; END $$"
        )
        conn.execute(
            "CREATE TRIGGER fail_relationship_deprecate BEFORE UPDATE ON agent_relationships "
            "FOR EACH ROW EXECUTE FUNCTION fail_relationship_deprecate()"
        )
        version_before = _relationships_version(conn)
    runtime, _, _ = _runtime(scratch_control)
    with TestClient(create_app(runtime=runtime)) as client:
        failed = client.put(
            "/admin/relationships/e_customers_orders",
            headers={**_auth(), **_CSRF},
            json={"new_edge_id": "e_customers_orders_v2", **_payload()},
        )
        assert failed.status_code == 503
        assert failed.json()["code"] == "admin_unavailable"

    with psycopg.connect(scratch_control) as conn:
        old = conn.execute(
            "SELECT status, replaced_by, version FROM agent_relationships "
            "WHERE edge_id = 'e_customers_orders'"
        ).fetchone()
        assert old == ("active", None, 1)
        assert (
            conn.execute(
                "SELECT count(*) FROM agent_relationships WHERE edge_id = 'e_customers_orders_v2'"
            ).fetchone()[0]
            == 0
        )
        assert conn.execute("SELECT count(*) FROM agent_admin_audit_log").fetchone()[0] == 0
        assert _job_rows(conn) == []
        assert _relationships_version(conn) == version_before
        assert "e_customers_orders" in _active_view(conn)
    assert launches == []


def test_replace_conflict_and_activation_revalidation(
    scratch_control: str, launches: list[int]
) -> None:
    runtime, _, _ = _runtime(scratch_control)
    with TestClient(create_app(runtime=runtime)) as client:
        conflict = client.put(
            "/admin/relationships/e_customers_orders",
            headers={**_auth(), **_CSRF},
            json={"new_edge_id": "e_orders_items", **_payload()},
        )
        assert conflict.status_code == 409
        assert conflict.json()["code"] == "conflict"
        with psycopg.connect(scratch_control) as conn:
            old = conn.execute(
                "SELECT status, replaced_by, version FROM agent_relationships "
                "WHERE edge_id = 'e_customers_orders'"
            ).fetchone()
            assert old == ("active", None, 1)
            assert conn.execute("SELECT count(*) FROM agent_admin_audit_log").fetchone()[0] == 0
            assert _job_rows(conn) == []

        draft = _create_draft(client, "e_revalidate")
        assert draft.status_code == 200
        with psycopg.connect(scratch_control) as conn:
            columns = conn.execute("SELECT columns FROM agent_schema_snapshot").fetchone()[0]
            for table in columns["tables"]:
                if table["table"] == "orders":
                    table["columns"] = [
                        column for column in table["columns"] if column["name"] != "status"
                    ]
            conn.execute(
                "UPDATE agent_schema_snapshot SET columns = %s::jsonb",
                (json.dumps(columns, ensure_ascii=False),),
            )
            audits_before = conn.execute("SELECT count(*) FROM agent_admin_audit_log").fetchone()[0]
        revalidation = client.post(
            "/admin/relationships/e_revalidate/activate", headers={**_auth(), **_CSRF}
        )
        assert revalidation.status_code == 422
        assert revalidation.json()["code"] == "validation_error"
        with psycopg.connect(scratch_control) as conn:
            status = conn.execute(
                "SELECT status FROM agent_relationships WHERE edge_id = 'e_revalidate'"
            ).fetchone()[0]
            assert status == "draft"
            assert (
                conn.execute("SELECT count(*) FROM agent_admin_audit_log").fetchone()[0]
                == audits_before
            )
            assert _job_rows(conn) == []
    assert launches == []


def test_corrupted_jsonb_fields_return_safe_503(scratch_control: str) -> None:
    runtime, _, _ = _runtime(scratch_control)
    corruptions = [
        ("mandatory_predicates", '["bad"]'),
        ("temporal", '"bad"'),
        ("ci_report", '["bad"]'),
    ]
    with TestClient(create_app(runtime=runtime)) as client:
        for column, value in corruptions:
            with psycopg.connect(scratch_control) as conn:
                # Базовая строка восстанавливается перед каждой итерацией: иначе
                # порча mandatory_predicates маскирует проверку temporal/ci_report.
                conn.execute(
                    "UPDATE agent_relationships SET mandatory_predicates = %s::jsonb, "
                    "temporal = NULL, ci_report = NULL WHERE edge_id = 'e_customers_orders'",
                    ('{"orders.status":"paid"}',),
                )
                conn.execute(
                    f"UPDATE agent_relationships SET {column} = %s::jsonb "  # noqa: S608 — whitelist
                    "WHERE edge_id = 'e_customers_orders'",
                    (value,),
                )
            listed = client.get("/admin/relationships", headers=_auth())
            assert listed.status_code == 503, (column, listed.text)
            assert listed.json()["code"] == "admin_unavailable"
            with pytest.raises(AdminUnavailableError):
                PgAdminRelationships(
                    _scratch_settings(scratch_control).registry_writer_dsn
                ).list_relationships()
