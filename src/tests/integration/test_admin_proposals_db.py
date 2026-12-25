"""Интеграционные тесты очереди заявок (S11030, ADR-006 §4.4, ADR-015 §4 п.8).

Свежая scratch control-БД на head control-миграций, реальные `PgAdminProposals`,
`PgAdminDirectory`, `PgAdminAuditLog` и `PgEdgeProposalStore`: open-список с
`hits = COUNT(*)` пары и SQL-сортировкой, dismiss `open → rejected`, аудит
`proposal.dismiss` и событие `admin.mutation` в той же транзакции, CSRF/403/404/409/422,
откат при сбое аудита, `registry_writer` без DELETE/INSERT; планировщик
(`agent_planner`) по-прежнему пишет заявки. Скипаются без инфры.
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
from text_to_sql_agent.application.ports.admin import (
    ADMIN_ACTION_PROPOSAL_DISMISS,
    ADMIN_OBJECT_TYPE_PROPOSAL,
    ADMIN_PROPOSAL_STATUS_REJECTED,
    AdminProposal,
)
from text_to_sql_agent.application.ports.auth_provider import AuthenticationError
from text_to_sql_agent.composition.admin_runtime import AdminRuntime
from text_to_sql_agent.composition.runtime import AppRuntime
from text_to_sql_agent.config.settings import load_settings
from text_to_sql_agent.domain.entities import RunContext
from text_to_sql_agent.infrastructure.observability.sse_sink_tracer import SseSinkTracer
from text_to_sql_agent.infrastructure.persistence.edge_proposal_store import PgEdgeProposalStore
from text_to_sql_agent.infrastructure.persistence.pg_admin_audit_log import PgAdminAuditLog
from text_to_sql_agent.infrastructure.persistence.pg_admin_directory import PgAdminDirectory
from text_to_sql_agent.infrastructure.persistence.pg_admin_proposals import PgAdminProposals

REPO_ROOT = Path(__file__).resolve().parents[3]
_SCRATCH_PREFIX = "agent_s11030_prop_"
_ADMIN_TOKEN = "admin-token-s11030"
_USER_TOKEN = "user-token-s11030"
_ADMIN = "u_admin"
_USER = "u_analyst"
_ORIGIN = "http://testserver"
_CSRF = {"X-Admin-CSRF": "1", "Origin": _ORIGIN}
_TIMES = (
    "2026-12-25T10:00:00+00:00",
    "2026-12-25T11:00:00+00:00",
    "2026-12-25T12:00:00+00:00",
)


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


@pytest.fixture()
def scratch_control(postgres_available) -> Iterator[str]:
    with _scratch_control() as dsn:
        yield dsn


class _FakeAuth:
    def __init__(self) -> None:
        self._tokens = {_ADMIN_TOKEN: _ADMIN, _USER_TOKEN: _USER}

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


def _runtime(scratch_admin_dsn: str) -> tuple[AppRuntime, _MinimalContainer]:
    settings = _scratch_settings(scratch_admin_dsn)
    container = _MinimalContainer()
    writer_dsn = settings.registry_writer_dsn
    proposals = PgAdminProposals(writer_dsn)
    admin = AdminRuntime(
        settings=settings,
        directory=PgAdminDirectory(writer_dsn),
        audit=PgAdminAuditLog(writer_dsn),
        proposals=proposals,
    )
    runtime = AppRuntime.from_parts(settings, container, event_sink=SseSinkTracer(), admin=admin)
    return runtime, container


def _seed_planner_proposals(scratch_admin_dsn: str) -> dict[str, int]:
    """Три open-заявки через реальный INSERT планировщика + детерминированные даты."""
    planner_dsn = _role_dsn(scratch_admin_dsn, load_settings().agent_planner_dsn)
    store = PgEdgeProposalStore(planner_dsn)
    ctx = RunContext(trace_id="trace-s11030", user_id=_USER)
    samples = (
        ("orders", "shipments", "Какие отправления у заказа?"),
        ("orders", "shipments", "Где посылки по заказу?"),
        ("customers", "invoices", "Какие счета у клиента?"),
    )
    for left, right, sample in samples:
        store.record_missing_edge(
            left_table=left,
            right_table=right,
            question_sample=sample,
            ctx=ctx,
        )
    with psycopg.connect(scratch_admin_dsn) as conn:
        rows = conn.execute(
            "SELECT proposal_id, question_sample FROM agent_edge_proposals ORDER BY proposal_id"
        ).fetchall()
        by_sample = {sample: int(pid) for pid, sample in rows}
        for sample, created_at in zip((sample for _, _, sample in samples), _TIMES, strict=True):
            conn.execute(
                "UPDATE agent_edge_proposals SET created_at = %s::timestamptz "
                "WHERE proposal_id = %s",
                (created_at, by_sample[sample]),
            )
    return by_sample


def _auth(token: str = _ADMIN_TOKEN) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _audit_rows(scratch_admin_dsn: str) -> list[tuple[object, ...]]:
    with psycopg.connect(scratch_admin_dsn) as conn:
        return conn.execute(
            "SELECT actor_user_id, action, object_type, object_id, before, after "
            "FROM agent_admin_audit_log ORDER BY log_id"
        ).fetchall()


def test_http_list_sort_dismiss_audit_events_and_errors(scratch_control: str) -> None:
    by_sample = _seed_planner_proposals(scratch_control)
    first = by_sample["Какие отправления у заказа?"]
    second = by_sample["Где посылки по заказу?"]
    third = by_sample["Какие счета у клиента?"]
    runtime, container = _runtime(scratch_control)

    with TestClient(create_app(runtime=runtime)) as client:
        assert client.get("/admin/proposals").status_code == 401
        assert client.get("/admin/proposals", headers=_auth(_USER_TOKEN)).status_code == 403

        listed = client.get("/admin/proposals", headers=_auth())
        assert listed.status_code == 200
        proposals = listed.json()["proposals"]
        assert [item["proposal_id"] for item in proposals] == [second, first, third]
        assert [item["hits"] for item in proposals] == [2, 2, 1]
        assert proposals[0]["status"] == "open"
        assert proposals[0]["created_at"] == "2026-12-25T11:00:00+00:00"
        assert proposals[0]["question_sample"] == "Где посылки по заказу?"

        limited = client.get("/admin/proposals?limit=2", headers=_auth())
        assert limited.status_code == 200
        assert [item["proposal_id"] for item in limited.json()["proposals"]] == [
            second,
            first,
        ]
        for bad in ("0", "201", "abc"):
            assert client.get(f"/admin/proposals?limit={bad}", headers=_auth()).status_code == 422

        csrf_missing = client.post(
            f"/admin/proposals/{first}/dismiss",
            headers=_auth(),
        )
        assert csrf_missing.status_code == 403
        assert _audit_rows(scratch_control) == []

        dismissed = client.post(
            f"/admin/proposals/{first}/dismiss",
            headers={**_auth(), **_CSRF},
        )
        assert dismissed.status_code == 200
        assert dismissed.json() == {
            "proposal_id": first,
            "status": ADMIN_PROPOSAL_STATUS_REJECTED,
        }
        audit = _audit_rows(scratch_control)
        assert len(audit) == 1
        actor, action, object_type, object_id, before, after = audit[0]
        assert (actor, action, object_type, object_id) == (
            _ADMIN,
            ADMIN_ACTION_PROPOSAL_DISMISS,
            ADMIN_OBJECT_TYPE_PROPOSAL,
            str(first),
        )
        assert (before, after) == ({"status": "open"}, {"status": "rejected"})
        assert "question_sample" not in str(before) + str(after)
        mutation_events = [
            trace.payload for trace in container.tracer.events if trace.event == "admin.mutation"
        ]
        assert mutation_events == [
            {
                "actor_user_id": _ADMIN,
                "action": ADMIN_ACTION_PROPOSAL_DISMISS,
                "object_type": ADMIN_OBJECT_TYPE_PROPOSAL,
                "object_id": str(first),
            }
        ]

        repeated = client.post(
            f"/admin/proposals/{first}/dismiss",
            headers={**_auth(), **_CSRF},
        )
        assert repeated.status_code == 409
        assert repeated.json()["code"] == "conflict"
        missing = client.post(
            "/admin/proposals/999999/dismiss",
            headers={**_auth(), **_CSRF},
        )
        assert missing.status_code == 404
        assert missing.json()["code"] == "not_found"
        non_int = client.post(
            "/admin/proposals/abc/dismiss",
            headers={**_auth(), **_CSRF},
        )
        assert non_int.status_code == 422
        assert len(_audit_rows(scratch_control)) == 1
        assert (
            len([trace for trace in container.tracer.events if trace.event == "admin.mutation"])
            == 1
        )

        after = client.get("/admin/proposals", headers=_auth()).json()["proposals"]
        assert [item["proposal_id"] for item in after] == [third, second]
        assert [item["hits"] for item in after] == [1, 1]

    with psycopg.connect(scratch_control) as conn:
        statuses = dict(
            conn.execute(
                "SELECT proposal_id, status FROM agent_edge_proposals ORDER BY proposal_id"
            ).fetchall()
        )
    assert statuses == {
        first: "rejected",
        second: "open",
        third: "open",
    }


def test_list_open_tie_break_proposal_id_desc(scratch_control: str) -> None:
    """BL-123: при равных hits/created_at open-строки одной пары — proposal_id DESC."""
    by_sample = _seed_planner_proposals(scratch_control)
    first = by_sample["Какие отправления у заказа?"]
    second = by_sample["Где посылки по заказу?"]
    with psycopg.connect(scratch_control) as conn:
        conn.execute(
            "UPDATE agent_edge_proposals SET created_at = %s::timestamptz "
            "WHERE proposal_id IN (%s, %s)",
            (_TIMES[0], first, second),
        )
    adapter = PgAdminProposals(_scratch_settings(scratch_control).registry_writer_dsn)
    listed = adapter.list_open(limit=10)
    assert [item.proposal_id for item in listed[:2]] == sorted([first, second], reverse=True)


def test_registry_writer_grants_and_planner_writes(scratch_control: str) -> None:
    settings = _scratch_settings(scratch_control)
    writer_dsn = settings.registry_writer_dsn
    for sql in (
        "DELETE FROM agent_edge_proposals",
        "INSERT INTO agent_edge_proposals (left_table, right_table, question_sample) "
        "VALUES ('a', 'b', 'q')",
    ):
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            with psycopg.connect(writer_dsn) as conn:
                conn.execute(sql)

    _seed_planner_proposals(scratch_control)
    adapter = PgAdminProposals(writer_dsn)
    proposals = adapter.list_open(limit=10)
    assert all(isinstance(item, AdminProposal) for item in proposals)
    assert len(proposals) == 3
    with pytest.raises(ValueError):
        adapter.list_open(limit=0)
    with pytest.raises(ValueError):
        adapter.list_open(limit=201)
    with pytest.raises(ValueError):
        adapter.dismiss(actor_user_id=_ADMIN, proposal_id="bad")  # type: ignore[arg-type]


def test_audit_failure_rolls_back_dismiss(scratch_control: str) -> None:
    by_sample = _seed_planner_proposals(scratch_control)
    target = by_sample["Какие отправления у заказа?"]
    with psycopg.connect(scratch_control) as conn:
        conn.execute(
            "CREATE FUNCTION fail_proposal_audit() RETURNS trigger AS $$ "
            "BEGIN RAISE EXCEPTION 'audit failed'; END $$ LANGUAGE plpgsql"
        )
        conn.execute(
            "CREATE TRIGGER fail_proposal_audit BEFORE INSERT ON agent_admin_audit_log "
            "FOR EACH ROW WHEN (NEW.action = 'proposal.dismiss') "
            "EXECUTE FUNCTION fail_proposal_audit()"
        )
    runtime, container = _runtime(scratch_control)
    with TestClient(create_app(runtime=runtime)) as client:
        response = client.post(
            f"/admin/proposals/{target}/dismiss",
            headers={**_auth(), **_CSRF},
        )
    assert response.status_code == 503
    assert response.json()["code"] == "admin_unavailable"
    with psycopg.connect(scratch_control) as conn:
        status = conn.execute(
            "SELECT status FROM agent_edge_proposals WHERE proposal_id = %s",
            (target,),
        ).fetchone()[0]
    assert status == "open"
    assert _audit_rows(scratch_control) == []
    assert not any(trace.event == "admin.mutation" for trace in container.tracer.events)
