"""Юнит-тесты админ-маршрутов каталога, схемы и refresh-job (S11028).

`GET/PUT/POST/DELETE /admin/catalog*`, `GET /admin/schema/status`,
`POST /admin/refresh`, `GET /admin/refresh/jobs*`: 401/403/CSRF/422/404/409/503,
события `admin.mutation` (`catalog.update/add/delete`, `refresh.start`) и
`admin.unavailable`, старт фонового потока (monkeypatch `_start_refresh_thread`).
Фейковый рантайм без инфры.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient

from apps import agent_api
from apps.agent_api import create_app
from text_to_sql_agent.application.ports.admin import (
    AdminConflictError,
    AdminNotFoundError,
    AdminUnavailableError,
    AdminValidationError,
    CatalogColumn,
    CatalogMetadata,
    CatalogMutationResult,
    CatalogTable,
    CatalogView,
    RefreshActiveError,
    RefreshJob,
    SchemaStatus,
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


def _meta(table_name: str = "orders", **overrides: Any) -> CatalogMetadata:
    base = dict(
        table_name=table_name,
        ds_id="pg",
        protocol="sql",
        display_name="Заказы",
        description="Заказы клиентов",
        aliases=("заказ",),
    )
    base.update(overrides)
    return CatalogMetadata(**base)


def _job(job_id: int = 1, status: str = "running") -> RefreshJob:
    return RefreshJob(
        job_id=job_id,
        status=status,
        steps=[
            {"name": "ingest_schema_snapshot", "status": "done", "detail": "таблиц: 7"},
            {"name": "index_knowledge", "status": "pending"},
            {"name": "sync_graph", "status": "pending"},
        ],
        error=None,
        started_by=_ADMIN,
        started_at=_NOW,
        finished_at=_NOW if status != "running" else None,
        rerun_requested=False,
    )


@dataclass
class _FakeRuntime:
    settings: Any = field(
        default_factory=lambda: type("S", (), {"auth_cookie_name": "auth_token"})()
    )
    version: str = "test"
    events: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    admins: set[str] = field(default_factory=lambda: {_ADMIN})
    calls: list[tuple[str, Any]] = field(default_factory=list)
    failed_jobs: list[int] = field(default_factory=list)
    down: bool = False
    catalog_tables: list[CatalogTable] = field(
        default_factory=lambda: [
            CatalogTable(
                table_name="orders",
                in_snapshot=True,
                in_catalog=True,
                snapshot_description="Заказы клиентов",
                columns=(
                    CatalogColumn("order_id", "integer", False, "ID заказа"),
                    CatalogColumn("customer_id", "integer", False, None),
                ),
                metadata=_meta(),
            ),
            CatalogTable(
                table_name="invoices",
                in_snapshot=True,
                in_catalog=False,
                snapshot_description=None,
                columns=(CatalogColumn("invoice_id", "integer", False, None),),
                metadata=None,
            ),
        ]
    )
    schema_status: SchemaStatus = field(
        default_factory=lambda: SchemaStatus(
            status="fresh",
            fresh=True,
            snapshot_revision_hash="rev-1",
            live_revision_hash="rev-1",
            tables_count=2,
            columns_count=3,
            taken_at=_NOW,
            live_error=None,
            last_job=_job(1, "done"),
        )
    )
    jobs: list[RefreshJob] = field(default_factory=lambda: [_job(2), _job(1, "done")])
    active_job_id: int | None = None
    next_job_id: int = 3
    raised: Exception | None = None

    def verify(self, token: str) -> str:
        return _FakeAuth().verify(token)

    def admin_is_admin(self, user_id: str) -> bool:
        return user_id in self.admins

    def record_event(self, event: str, payload: dict[str, Any]) -> None:
        self.events.append((event, payload))

    def close(self) -> None:
        return None

    def _check(self) -> None:
        if self.down:
            raise AdminUnavailableError("db down: secret-dsn")
        if self.raised is not None:
            raise self.raised

    def admin_list_catalog(self) -> CatalogView:
        self._check()
        return CatalogView(
            tables=list(self.catalog_tables),
            snapshot_present=True,
            revision_hash="rev-1",
            taken_at=_NOW,
        )

    def admin_schema_status(self) -> SchemaStatus:
        self._check()
        return self.schema_status

    def admin_update_catalog(self, **kwargs: Any) -> CatalogMutationResult:
        self._check()
        self.calls.append(("update", kwargs))
        meta = _meta(
            kwargs["table_name"],
            display_name=(kwargs["display_name"] or "").strip() or None,
            description=kwargs["description"],
            aliases=tuple(kwargs["aliases"] or ()),
        )
        return CatalogMutationResult(
            metadata=meta,
            refresh_job_id=None if self.active_job_id else 5,
            rerun_requested=self.active_job_id is not None,
        )

    def admin_add_catalog(self, **kwargs: Any) -> CatalogMutationResult:
        self._check()
        self.calls.append(("add", kwargs))
        table = kwargs["table_name"].lower()
        if table == "ghost":
            raise AdminValidationError("таблица отсутствует в снимке схемы")
        if table == "orders":
            raise AdminConflictError("таблица уже есть в каталоге")
        meta = _meta(table, ds_id="pg", protocol="sql")
        return CatalogMutationResult(metadata=meta, refresh_job_id=6, rerun_requested=False)

    def admin_delete_catalog(self, *, actor_user_id: str, table_name: str) -> CatalogMutationResult:
        self._check()
        self.calls.append(("delete", (actor_user_id, table_name)))
        table = table_name.lower()
        if table == "missing":
            raise AdminNotFoundError("таблица отсутствует в каталоге")
        if table == "orders":
            raise AdminConflictError("таблица используется в правах — удаление запрещено")
        return CatalogMutationResult(metadata=_meta(table), refresh_job_id=7)

    def admin_start_refresh(self, *, actor_user_id: str) -> RefreshJob:
        self._check()
        self.calls.append(("start", actor_user_id))
        if self.active_job_id is not None:
            raise RefreshActiveError(self.active_job_id)
        job = _job(self.next_job_id)
        self.next_job_id += 1
        return job

    def admin_list_refresh_jobs(self, limit: int) -> list[RefreshJob]:
        self._check()
        self.calls.append(("jobs", limit))
        return self.jobs[:limit]

    def admin_get_refresh_job(self, job_id: int) -> RefreshJob:
        self._check()
        if job_id == 404:
            raise AdminNotFoundError("задача обновления не найдена")
        return _job(job_id)

    def admin_fail_refresh_start(self, job_id: int) -> None:
        self.failed_jobs.append(job_id)


def _client(runtime: _FakeRuntime) -> TestClient:
    return TestClient(create_app(runtime=runtime))


def _auth(token: str = _ADMIN_TOKEN) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture()
def launched(monkeypatch: pytest.MonkeyPatch) -> list[tuple[Any, int]]:
    calls: list[tuple[Any, int]] = []

    def _record(runtime, job_id):
        calls.append((runtime, job_id))
        return True

    monkeypatch.setattr(agent_api, "_start_refresh_thread", _record)
    return calls


def test_catalog_list_auth_forbidden_unavailable_and_payload() -> None:
    runtime = _FakeRuntime()
    with _client(runtime) as client:
        assert client.get("/admin/catalog").status_code == 401
        assert client.get("/admin/catalog", headers=_auth(_USER_TOKEN)).status_code == 403
        response = client.get("/admin/catalog", headers=_auth())
        assert response.status_code == 200
        body = response.json()
        assert body["snapshot_present"] is True
        assert body["revision_hash"] == "rev-1"
        assert body["taken_at"] == _NOW.isoformat()
        tables = {row["table_name"]: row for row in body["tables"]}
        assert tables["orders"]["in_snapshot"] is True
        assert tables["orders"]["in_catalog"] is True
        assert tables["orders"]["columns"][0] == {
            "name": "order_id",
            "data_type": "integer",
            "nullable": False,
            "description": "ID заказа",
        }
        assert tables["orders"]["metadata"]["aliases"] == ["заказ"]
        assert tables["invoices"]["metadata"] is None

        runtime.down = True
        response = client.get("/admin/catalog", headers=_auth())
        assert response.status_code == 503
        assert response.json()["code"] == "admin_unavailable"
        assert runtime.events[-1][0] == "admin.unavailable"


def test_catalog_update_csrf_errors_success_event_and_launch(launched) -> None:
    runtime = _FakeRuntime()
    with _client(runtime) as client:
        no_csrf = client.put(
            "/admin/catalog/orders",
            headers=_auth(),
            json={"display_name": "Заказы"},
        )
        assert no_csrf.status_code == 403
        assert runtime.events[-1][0] == "admin.access_denied"

        runtime.raised = AdminValidationError("некорректное имя таблицы")
        response = client.put("/admin/catalog/bad name", headers={**_auth(), **_CSRF}, json={})
        assert response.status_code == 422
        assert response.json()["code"] == "validation_error"
        runtime.raised = None

        runtime.down = True
        response = client.put("/admin/catalog/orders", headers={**_auth(), **_CSRF}, json={})
        assert response.status_code == 503
        runtime.down = False

        response = client.put(
            "/admin/catalog/Orders",
            headers={**_auth(), **_CSRF},
            json={
                "display_name": "  Заказы клиентов  ",
                "description": "Описание",
                "aliases": ["заказ", "клиент"],
            },
        )
        assert response.status_code == 200
        body = response.json()
        assert body["table_name"] == "Orders"
        assert body["display_name"] == "Заказы клиентов"
        assert body["aliases"] == ["заказ", "клиент"]
        assert body["refresh_job_id"] == 5
        assert body["rerun_requested"] is False
        assert launched == [(runtime, 5)]
        assert runtime.calls[-1][0] == "update"
        event, payload = runtime.events[-1]
        assert event == "admin.mutation"
        assert payload == {
            "actor_user_id": _ADMIN,
            "action": "catalog.update",
            "object_type": "catalog",
            "object_id": "Orders",
            "table_name": "Orders",
        }

        # Мутация во время активного job → rerun_requested, новый поток не стартует.
        launched.clear()
        runtime.active_job_id = 2
        response = client.put(
            "/admin/catalog/orders", headers={**_auth(), **_CSRF}, json={"display_name": "X"}
        )
        assert response.status_code == 200
        assert response.json()["refresh_job_id"] is None
        assert response.json()["rerun_requested"] is True
        assert launched == []


def test_catalog_add_errors_success_and_event(launched) -> None:
    runtime = _FakeRuntime()
    with _client(runtime) as client:
        assert (
            client.post(
                "/admin/catalog", headers=_auth(), json={"table_name": "invoices"}
            ).status_code
            == 403
        )
        ghost = client.post(
            "/admin/catalog",
            headers={**_auth(), **_CSRF},
            json={"table_name": "ghost"},
        )
        assert ghost.status_code == 422
        duplicate = client.post(
            "/admin/catalog",
            headers={**_auth(), **_CSRF},
            json={"table_name": "orders"},
        )
        assert duplicate.status_code == 409
        assert duplicate.json()["code"] == "conflict"

        response = client.post(
            "/admin/catalog",
            headers={**_auth(), **_CSRF},
            json={
                "table_name": "invoices",
                "display_name": "Счета",
                "description": "Счета клиентов",
                "aliases": ["счёт"],
            },
        )
        assert response.status_code == 200
        body = response.json()
        assert body["table_name"] == "invoices"
        assert body["refresh_job_id"] == 6
        assert launched == [(runtime, 6)]
        event, payload = runtime.events[-1]
        assert event == "admin.mutation"
        assert payload["action"] == "catalog.add"
        assert payload["object_type"] == "catalog"
        assert payload["object_id"] == "invoices"

        # Паттерн валидации: лишнее поле и пустое имя → 422 pydantic.
        extra = client.post(
            "/admin/catalog",
            headers={**_auth(), **_CSRF},
            json={"table_name": "invoices", "extra": 1},
        )
        assert extra.status_code == 422
        empty = client.post("/admin/catalog", headers={**_auth(), **_CSRF}, json={"table_name": ""})
        assert empty.status_code == 422


def test_catalog_delete_conflict_not_found_success_and_event(launched) -> None:
    runtime = _FakeRuntime()
    with _client(runtime) as client:
        assert client.delete("/admin/catalog/invoices", headers=_auth()).status_code == 403
        conflict = client.delete("/admin/catalog/orders", headers={**_auth(), **_CSRF})
        assert conflict.status_code == 409
        assert conflict.json()["code"] == "conflict"
        missing = client.delete("/admin/catalog/missing", headers={**_auth(), **_CSRF})
        assert missing.status_code == 404
        assert missing.json()["code"] == "not_found"

        response = client.delete("/admin/catalog/Invoices", headers={**_auth(), **_CSRF})
        assert response.status_code == 200
        assert response.json() == {
            "table_name": "invoices",
            "deleted": True,
            "refresh_job_id": 7,
            "rerun_requested": False,
        }
        assert launched == [(runtime, 7)]
        event, payload = runtime.events[-1]
        assert event == "admin.mutation"
        assert payload["action"] == "catalog.delete"
        assert payload["object_id"] == "invoices"


def test_schema_status_payload_and_unavailable() -> None:
    runtime = _FakeRuntime()
    with _client(runtime) as client:
        assert client.get("/admin/schema/status").status_code == 401
        assert client.get("/admin/schema/status", headers=_auth(_USER_TOKEN)).status_code == 403
        response = client.get("/admin/schema/status", headers=_auth())
        assert response.status_code == 200
        body = response.json()
        assert body["status"] == "fresh"
        assert body["fresh"] is True
        assert body["snapshot_revision_hash"] == "rev-1"
        assert body["live_revision_hash"] == "rev-1"
        assert body["tables_count"] == 2
        assert body["columns_count"] == 3
        assert body["last_job"]["job_id"] == 1
        assert body["last_job"]["status"] == "done"

        runtime.down = True
        response = client.get("/admin/schema/status", headers=_auth())
        assert response.status_code == 503
        assert runtime.events[-1][0] == "admin.unavailable"


def test_refresh_start_202_conflict_csrf_and_event(launched) -> None:
    runtime = _FakeRuntime()
    with _client(runtime) as client:
        assert client.post("/admin/refresh", headers=_auth()).status_code == 403
        assert client.post("/admin/refresh", headers=_auth(_USER_TOKEN), json={}).status_code == 403

        response = client.post("/admin/refresh", headers={**_auth(), **_CSRF})
        assert response.status_code == 202
        body = response.json()
        assert body["job_id"] == 3
        assert body["status"] == "running"
        assert body["steps"][0] == {
            "name": "ingest_schema_snapshot",
            "status": "done",
            "detail": "таблиц: 7",
        }
        assert launched == [(runtime, 3)]
        event, payload = runtime.events[-1]
        assert event == "admin.mutation"
        assert payload == {
            "actor_user_id": _ADMIN,
            "action": "refresh.start",
            "object_type": "refresh_job",
            "object_id": "3",
        }

        launched.clear()
        runtime.active_job_id = 2
        conflict = client.post("/admin/refresh", headers={**_auth(), **_CSRF})
        assert conflict.status_code == 409
        assert conflict.json()["code"] == "conflict"
        assert conflict.json()["job_id"] == 2
        assert launched == []

        runtime.active_job_id = None
        runtime.down = True
        response = client.post("/admin/refresh", headers={**_auth(), **_CSRF})
        assert response.status_code == 503


def test_refresh_jobs_list_and_detail() -> None:
    runtime = _FakeRuntime()
    with _client(runtime) as client:
        assert client.get("/admin/refresh/jobs").status_code == 401
        assert client.get("/admin/refresh/jobs", headers=_auth(_USER_TOKEN)).status_code == 403

        listed = client.get("/admin/refresh/jobs?limit=1", headers=_auth())
        assert listed.status_code == 200
        assert [job["job_id"] for job in listed.json()["jobs"]] == [2]
        assert runtime.calls[-1] == ("jobs", 1)

        bad_limit = client.get("/admin/refresh/jobs?limit=0", headers=_auth())
        assert bad_limit.status_code == 422
        too_big = client.get("/admin/refresh/jobs?limit=101", headers=_auth())
        assert too_big.status_code == 422

        detail = client.get("/admin/refresh/jobs/5", headers=_auth())
        assert detail.status_code == 200
        assert detail.json()["job_id"] == 5
        assert detail.json()["started_at"] == _NOW.isoformat()

        missing = client.get("/admin/refresh/jobs/404", headers=_auth())
        assert missing.status_code == 404
        assert missing.json()["code"] == "not_found"

        runtime.down = True
        response = client.get("/admin/refresh/jobs", headers=_auth())
        assert response.status_code == 503
        assert runtime.events[-1][0] == "admin.unavailable"


def test_lifespan_calls_admin_startup_hook_and_tolerates_failure() -> None:
    runtime = _FakeRuntime()
    called: list[str] = []
    runtime.admin_on_startup = lambda: called.append("startup") or 0  # type: ignore[attr-defined]
    with TestClient(create_app(runtime=runtime)):
        pass
    assert called == ["startup"]

    failing = _FakeRuntime()

    def _boom() -> int:
        raise AdminUnavailableError("db down")

    failing.admin_on_startup = _boom  # type: ignore[attr-defined]
    with TestClient(create_app(runtime=failing)) as client:
        assert client.get("/livez").status_code == 200


def test_routes_without_admin_runtime_methods_still_401() -> None:
    """Маршруты закрыты identity-гардом до вызова админ-сервисов."""

    @dataclass
    class _Bare:
        settings: Any = field(
            default_factory=lambda: type("S", (), {"auth_cookie_name": "auth_token"})()
        )
        version: str = "test"

        def verify(self, token: str) -> str:
            return _FakeAuth().verify(token)

        def admin_is_admin(self, user_id: str) -> bool:
            return user_id in {_ADMIN}

        def record_event(self, event: str, payload: dict[str, Any]) -> None:
            pass

        def close(self) -> None:
            return None

    with TestClient(create_app(runtime=_Bare())) as client:  # type: ignore[arg-type]
        assert client.get("/admin/catalog").status_code == 401
        assert client.get("/admin/refresh/jobs").status_code == 401


def test_refresh_start_launch_failure_returns_503_and_records_unavailable(monkeypatch) -> None:
    runtime = _FakeRuntime()
    monkeypatch.setattr(agent_api, "_start_refresh_thread", lambda runtime, job_id: False)
    with _client(runtime) as client:
        response = client.post("/admin/refresh", headers={**_auth(), **_CSRF})
    assert response.status_code == 503
    assert response.json()["code"] == "admin_unavailable"
    assert runtime.events[-1][0] == "admin.unavailable"
    assert runtime.calls[-1] == ("start", _ADMIN)


def test_catalog_mutation_launch_failure_logs_warning_keeps_payload(monkeypatch) -> None:
    """BL-121/R1: провал авто-старта потока — WARNING, payload 200 без изменений."""
    captured: list[tuple[str, tuple[object, ...]]] = []
    monkeypatch.setattr(
        logging.getLogger(agent_api.__name__),
        "warning",
        lambda message, *args: captured.append((message, args)),
    )
    runtime = _FakeRuntime()
    monkeypatch.setattr(agent_api, "_start_refresh_thread", lambda runtime, job_id: False)
    with _client(runtime) as client:
        response = client.put(
            "/admin/catalog/orders",
            headers={**_auth(), **_CSRF},
            json={"display_name": "X"},
        )
    assert response.status_code == 200
    assert response.json()["refresh_job_id"] == 5
    assert not any(event == "admin.unavailable" for event, _ in runtime.events)
    messages = [message % args for message, args in captured]
    assert any("refresh-job 5" in message for message in messages)
    assert any("после авто-мутации" in message for message in messages)


def test_start_refresh_thread_failure_marks_job_failed(monkeypatch) -> None:
    runtime = _FakeRuntime()

    class _BadThread:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        def start(self) -> None:
            raise RuntimeError("cannot start thread")

    monkeypatch.setattr(agent_api.threading, "Thread", _BadThread)
    assert agent_api._start_refresh_thread(runtime, 7) is False
    assert runtime.failed_jobs == [7]
