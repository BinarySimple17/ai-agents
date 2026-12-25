"""E2E админ-контура через дверь Envoy (S11031, feat-105, ADR-015).

Живой сценарий: `u_admin` входит через `/auth/login`, далее все операции идут
только через Envoy (`/admin`, `/api/admin/*`, `/auth/admin/*`). Проверяются
пользователи/роли/права (`settings_version` и ``ResolveAccessService`` — тот же
путь, которым права читает следующий запрос агента), каталог/свежесть,
refresh-job (честный `failed` при недоступном эмбеддере), жизненный цикл связей,
заявки (dismiss), аудит и секреты. Без поднятой двери/тестового `u_admin`
тест скипается с причиной — `./init.sh` остаётся зелёным без gateway.
"""

from __future__ import annotations

import os
import secrets
import socket
import subprocess
import time
import uuid
from collections.abc import Iterator
from pathlib import Path

import httpx
import psycopg
import pytest

from text_to_sql_agent.application.services.resolve_access_service import ResolveAccessService
from text_to_sql_agent.config.settings import load_settings
from text_to_sql_agent.domain.entities import RunContext
from text_to_sql_agent.infrastructure.persistence.edge_proposal_store import PgEdgeProposalStore
from text_to_sql_agent.infrastructure.persistence.pg_permission_store import PgPermissionStore

_REPO_ROOT = Path(__file__).resolve().parents[3]
_COOKIE_NAME = os.getenv("AUTH_COOKIE_NAME", "auth_token")
_TIMEOUT_S = 30.0
_JOB_TIMEOUT_S = 180.0
_POLL_S = 0.5
_CSRF = {"X-Admin-CSRF": "1"}
_JOB_STATUSES_TERMINAL = frozenset({"done", "failed"})
_CATALOG_PROTECTED_TABLE = "orders"
_PROPOSAL_MISSING_ID = 2_000_000_000


def _reachable(host: str, port: int) -> bool:
    with socket.socket() as sock:
        sock.settimeout(0.5)
        try:
            sock.connect((host, port))
        except OSError:
            return False
    return True


@pytest.fixture(scope="module")
def gateway_url() -> str:
    host = os.getenv("GATEWAY_HOST", "127.0.0.1")
    port = int(os.getenv("GATEWAY_PORT", "8088"))
    if not _reachable(host, port):
        pytest.skip(f"дверь недоступна на {host}:{port} — make infra-gateway-up")
    return f"http://{host}:{port}"


@pytest.fixture(scope="module")
def credentials() -> dict[str, str]:
    settings = load_settings()
    mapping = settings.auth_demo_map
    if not mapping.get("u_admin") or not mapping.get("u_analyst"):
        pytest.skip("AUTH_DEMO_USERS без u_admin/u_analyst — тестовый вход через дверь недоступен")
    return mapping


def _login(client: httpx.Client, username: str, password: str) -> None:
    response = client.post("/auth/login", data={"username": username, "password": password})
    assert response.status_code == 303, response.text
    assert client.cookies.get(_COOKIE_NAME)


@pytest.fixture(scope="module")
def admin_client(gateway_url: str, credentials: dict[str, str]) -> Iterator[httpx.Client]:
    with httpx.Client(
        base_url=gateway_url,
        timeout=httpx.Timeout(_TIMEOUT_S, connect=5.0),
        follow_redirects=False,
    ) as client:
        _login(client, "u_admin", credentials["u_admin"])
        yield client


@pytest.fixture(scope="module")
def analyst_client(gateway_url: str, credentials: dict[str, str]) -> Iterator[httpx.Client]:
    with httpx.Client(
        base_url=gateway_url,
        timeout=httpx.Timeout(_TIMEOUT_S, connect=5.0),
        follow_redirects=False,
    ) as client:
        _login(client, "u_analyst", credentials["u_analyst"])
        yield client


@pytest.fixture()
def created_edges(admin_client: httpx.Client, gateway_url: str) -> Iterator[list[str]]:
    """Гарантированно выводит созданные E2E-рёбра из active/draft даже при падении теста.

    DELETE в реестре нет (ADR-015 §4 п.8), поэтому очистка — штатный `deprecate`:
    active → 200, draft → 200 (discard), уже deprecated → 409, не создано → 404.
    """
    edge_ids: list[str] = []
    yield edge_ids
    headers = _csrf(gateway_url)
    for edge_id in edge_ids:
        response = admin_client.post(
            f"/api/admin/relationships/{edge_id}/deprecate", headers=headers, json={}
        )
        assert response.status_code in {200, 404, 409}, response.text


@pytest.fixture()
def created_users(admin_client: httpx.Client, gateway_url: str) -> Iterator[list[str]]:
    """Снимает роли и деактивирует созданного E2E-пользователя даже при падении теста."""
    user_ids: list[str] = []
    yield user_ids
    headers = _csrf(gateway_url)
    for user_id in user_ids:
        cleared = admin_client.delete(f"/api/admin/users/{user_id}/roles", headers=headers)
        assert cleared.status_code == 200, cleared.text
        deactivated = admin_client.post(
            f"/auth/admin/users/{user_id}/active", headers=headers, json={"active": False}
        )
        assert deactivated.status_code in {200, 404}, deactivated.text


@pytest.fixture()
def managed_permissions(
    admin_client: httpx.Client, gateway_url: str
) -> Iterator[list[tuple[str, str]]]:
    """Удаляет выданные тестом права, если тест упал до явного DELETE."""
    permissions: list[tuple[str, str]] = []
    yield permissions
    headers = _csrf(gateway_url)
    for role, table_name in permissions:
        response = admin_client.delete(
            f"/api/admin/permissions/{role}/{table_name}", headers=headers
        )
        assert response.status_code in {200, 404}, response.text


def _csrf(origin: str, *, header: bool = True, origin_value: str | None = None) -> dict[str, str]:
    headers = {"Origin": origin_value or origin}
    if header:
        headers.update(_CSRF)
    return headers


def _audit_count(dsn: str) -> int:
    with psycopg.connect(dsn) as conn:
        return int(conn.execute("SELECT count(*) FROM agent_admin_audit_log").fetchone()[0])


def _audit_rows(
    dsn: str,
    *,
    action: str | None = None,
    after_log_id: int | None = None,
) -> list[tuple[object, ...]]:
    sql = (
        "SELECT log_id, actor_user_id, action, object_type, object_id, before, after "
        "FROM agent_admin_audit_log"
    )
    clauses: list[str] = []
    params: list[object] = []
    if action is not None:
        clauses.append("action = %s")
        params.append(action)
    if after_log_id is not None:
        clauses.append("log_id > %s")
        params.append(after_log_id)
    if clauses:
        sql += " WHERE " + " AND ".join(clauses)
    sql += " ORDER BY log_id"
    with psycopg.connect(dsn) as conn:
        return conn.execute(sql, tuple(params)).fetchall()


def _running_jobs(client: httpx.Client) -> list[dict[str, object]]:
    response = client.get("/api/admin/refresh/jobs?limit=50")
    assert response.status_code == 200, response.text
    return [job for job in response.json()["jobs"] if job["status"] == "running"]


def _wait_jobs_idle(client: httpx.Client, timeout_s: float = _JOB_TIMEOUT_S) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if not _running_jobs(client):
            return
        time.sleep(_POLL_S)
    pytest.fail(f"refresh-job не завершился за {timeout_s} с")


def _wait_job_terminal(
    client: httpx.Client, job_id: int, timeout_s: float = _JOB_TIMEOUT_S
) -> dict[str, object]:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        response = client.get(f"/api/admin/refresh/jobs/{job_id}")
        assert response.status_code == 200, response.text
        job = response.json()
        if job["status"] in _JOB_STATUSES_TERMINAL:
            return job
        time.sleep(_POLL_S)
    pytest.fail(f"refresh-job {job_id} не завершился за {timeout_s} с")
    raise AssertionError("unreachable")


def _relationship_payload(meaning: str) -> dict[str, object]:
    return {
        "left_table": "orders",
        "left_columns": ["customer_id"],
        "right_table": "customers",
        "right_columns": ["customer_id"],
        "join_operator": "=",
        "join_type": "inner",
        "cardinality": "n:1",
        "fanout_guard": False,
        "mandatory_predicates": {},
        "temporal": None,
        "meaning": meaning,
        "intent_tags": ["e2e"],
        "usage_notes": None,
        "weight": 1.0,
        "domain": "sales",
        "owner": "e2e",
    }


def _docker_output(*args: str) -> str:
    result = subprocess.run(
        ["docker", "compose", *args],
        cwd=_REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    return (result.stdout or "") + (result.stderr or "")


def test_admin_access_control_and_csrf_through_gateway(
    gateway_url: str,
    admin_client: httpx.Client,
    analyst_client: httpx.Client,
) -> None:
    settings = load_settings()
    admin_dsn = settings.postgres_dsn.get_secret_value()
    audit_before = _audit_count(admin_dsn)

    # Без cookie дверь отклоняет и /api/admin, и /auth/admin до backend.
    with httpx.Client(base_url=gateway_url, timeout=_TIMEOUT_S, follow_redirects=False) as anon:
        for path in ("/api/admin/whoami", "/auth/admin/users", "/api/admin/proposals"):
            response = anon.get(path)
            assert response.status_code == 401, (path, response.text)
            assert response.headers.get("server") == "text-to-sql-gateway"

    # Не-админ: identity есть, но членства в agent_admins нет — 403 на обеих группах.
    for path in ("/api/admin/whoami", "/auth/admin/users", "/api/admin/audit"):
        response = analyst_client.get(path)
        assert response.status_code == 403, (path, response.text)
        assert response.json()["code"] == "forbidden"

    whoami = admin_client.get("/api/admin/whoami")
    assert whoami.status_code == 200
    assert whoami.json() == {"user_id": "u_admin", "is_admin": True}

    page = admin_client.get("/admin")
    assert page.status_code == 200
    assert "_nicegui" in page.text
    with httpx.Client(base_url=gateway_url, timeout=_TIMEOUT_S, follow_redirects=False) as anon:
        redirect = anon.get("/admin")
        assert redirect.status_code == 303
        assert redirect.headers["location"] == "/login"

    # CSRF/Origin: без заголовка или с чужим Origin мутация отклоняется и не аудируется.
    user_id = f"u_csrf_{uuid.uuid4().hex[:8]}"
    for headers in (
        _csrf(gateway_url, header=False),
        _csrf(gateway_url, origin_value="http://evil.example"),
    ):
        denied_auth = admin_client.post(
            "/auth/admin/users",
            headers=headers,
            json={"user_id": user_id, "password": secrets.token_urlsafe(12)},
        )
        assert denied_auth.status_code == 403
        denied_api = admin_client.post("/api/admin/refresh", headers=headers)
        assert denied_api.status_code == 403
    assert _audit_count(admin_dsn) == audit_before
    assert admin_client.get(f"/api/admin/users/{user_id}/roles").json()["roles"] == []


def test_admin_contour_e2e_through_gateway(
    gateway_url: str,
    admin_client: httpx.Client,
    created_edges: list[str],
    created_users: list[str],
    managed_permissions: list[tuple[str, str]],
) -> None:
    settings = load_settings()
    admin_dsn = settings.postgres_dsn.get_secret_value()
    planner_dsn = settings.agent_planner_dsn
    suffix = uuid.uuid4().hex[:10]
    csrf = _csrf(gateway_url)
    with psycopg.connect(admin_dsn) as conn:
        audit_before_id = int(
            conn.execute("SELECT coalesce(max(log_id), 0) FROM agent_admin_audit_log").fetchone()[0]
        )

    # --- 1. Пользователи через auth ---------------------------------------
    new_user = f"u_e2e_{suffix}"
    old_password = f"E2e-old-{secrets.token_urlsafe(12)}"
    new_password = f"E2e-new-{secrets.token_urlsafe(12)}"
    created = admin_client.post(
        "/auth/admin/users",
        headers=csrf,
        json={"user_id": new_user, "password": old_password},
    )
    assert created.status_code == 201, created.text
    created_users.append(new_user)
    assert created.json() == {"user_id": new_user, "is_active": True, "is_admin": False}
    assert old_password not in created.text and "hash" not in created.text

    duplicate = admin_client.post(
        "/auth/admin/users",
        headers=csrf,
        json={"user_id": new_user, "password": old_password},
    )
    assert duplicate.status_code == 409
    assert duplicate.json()["code"] == "conflict"

    # --- 2. Роли и матрица прав: settings_version + следующий запрос агента ---
    resolve = ResolveAccessService(PgPermissionStore(planner_dsn))
    before_user = resolve.resolve("u_analyst")
    before_new_user = resolve.resolve(new_user)
    assert before_new_user.user_known is False
    assert "customers" not in before_user.tables

    assigned = admin_client.post(
        f"/api/admin/users/{new_user}/roles",
        headers=csrf,
        json={"role": "analyst"},
    )
    assert assigned.status_code == 200, assigned.text
    assert assigned.json() == {"user_id": new_user, "roles": ["analyst"]}
    after_role = resolve.resolve(new_user)
    assert after_role.user_known is True
    assert "analyst" in after_role.roles
    assert "customers" not in after_role.tables

    with psycopg.connect(admin_dsn) as conn:
        version_before = int(
            conn.execute(
                "SELECT version FROM settings_version WHERE name = 'permissions'"
            ).fetchone()[0]
        )
    managed_permissions.append(("analyst", "customers"))
    upserted = admin_client.put(
        "/api/admin/permissions",
        headers=csrf,
        json={"role": "analyst", "table_name": "Customers", "columns": "Customer_ID,Country"},
    )
    assert upserted.status_code == 200, upserted.text
    assert upserted.json()["table_name"] == "customers"
    assert upserted.json()["columns"] == "customer_id,country"
    assert upserted.json()["updated_by"] == "u_admin"
    with psycopg.connect(admin_dsn) as conn:
        version_after = int(
            conn.execute(
                "SELECT version FROM settings_version WHERE name = 'permissions'"
            ).fetchone()[0]
        )
    assert version_after > version_before
    # Тот же экземпляр ResolveAccessService (кэш с проверкой settings_version):
    # следующий запрос агента видит новую строку прав.
    after_permission = resolve.resolve(new_user)
    assert after_permission.tables.get("customers") == ("customer_id", "country")
    analyst_after = resolve.resolve("u_analyst")
    assert analyst_after.tables.get("customers") == ("customer_id", "country")

    deleted_permission = admin_client.delete(
        "/api/admin/permissions/analyst/customers", headers=csrf
    )
    assert deleted_permission.status_code == 200, deleted_permission.text
    assert deleted_permission.json() == {
        "role": "analyst",
        "table_name": "customers",
        "deleted": True,
    }
    restored_rights = resolve.resolve("u_analyst")
    assert "customers" not in restored_rights.tables

    # Сброс пароля: старый не работает, новый выдаёт cookie; хэш/пароль не светятся.
    reset = admin_client.post(
        f"/auth/admin/users/{new_user}/password",
        headers=csrf,
        json={"password": new_password},
    )
    assert reset.status_code == 200, reset.text
    assert reset.json() == {"user_id": new_user, "password_reset": True}
    assert new_password not in reset.text and "hash" not in reset.text
    with httpx.Client(base_url=gateway_url, timeout=_TIMEOUT_S, follow_redirects=False) as fresh:
        failed_old = fresh.post(
            "/auth/login", data={"username": new_user, "password": old_password}
        )
        assert failed_old.status_code == 303
        assert fresh.cookies.get(_COOKIE_NAME) is None
        _login(fresh, new_user, new_password)
        assert fresh.get("/api/admin/whoami").status_code == 403

    # --- 3. Каталог, метаданные, защита удаления, свежесть --------------------
    catalog = admin_client.get("/api/admin/catalog")
    assert catalog.status_code == 200, catalog.text
    by_name = {table["table_name"]: table for table in catalog.json()["tables"]}
    original_meta = by_name[_CATALOG_PROTECTED_TABLE]["metadata"]
    assert original_meta is not None
    original_payload = {
        "display_name": original_meta["display_name"],
        "description": original_meta["description"],
        "aliases": original_meta["aliases"],
    }
    try:
        updated = admin_client.put(
            f"/api/admin/catalog/{_CATALOG_PROTECTED_TABLE}",
            headers=csrf,
            json={
                "display_name": f"E2E Заказы {suffix}",
                "description": "Временное описание E2E",
                "aliases": ["e2e-заказ"],
            },
        )
        assert updated.status_code == 200, updated.text
        assert updated.json()["display_name"] == f"E2E Заказы {suffix}"
        with psycopg.connect(admin_dsn) as conn:
            stored = conn.execute(
                "SELECT display_name FROM agent_data_sources WHERE table_name = %s",
                (_CATALOG_PROTECTED_TABLE,),
            ).fetchone()
        assert stored == (f"E2E Заказы {suffix}",)
    finally:
        restored = admin_client.put(
            f"/api/admin/catalog/{_CATALOG_PROTECTED_TABLE}",
            headers=csrf,
            json=original_payload,
        )
        assert restored.status_code == 200, restored.text
        assert restored.json()["display_name"] == original_meta["display_name"]

    protected = admin_client.delete(f"/api/admin/catalog/{_CATALOG_PROTECTED_TABLE}", headers=csrf)
    assert protected.status_code == 409
    assert protected.json()["code"] == "conflict"
    duplicate_add = admin_client.post(
        "/api/admin/catalog",
        headers=csrf,
        json={"table_name": _CATALOG_PROTECTED_TABLE},
    )
    assert duplicate_add.status_code == 409
    missing_add = admin_client.post(
        "/api/admin/catalog", headers=csrf, json={"table_name": f"ghost_{suffix}"}
    )
    assert missing_add.status_code == 422

    status = admin_client.get("/api/admin/schema/status")
    assert status.status_code == 200, status.text
    schema = status.json()
    assert schema["status"] in {"fresh", "stale"}
    assert schema["snapshot_revision_hash"]
    assert schema["tables_count"] >= len(by_name)
    if schema["status"] == "fresh":
        assert schema["fresh"] is True

    # --- 4. Связи: draft → active → замена → active → deprecated ---------------
    edge_v1 = f"e_e2e_{suffix}"
    edge_v2 = f"e_e2e_{suffix}_v2"
    created_edges.extend((edge_v1, edge_v2))
    draft = admin_client.post(
        "/api/admin/relationships",
        headers=csrf,
        json={"edge_id": edge_v1, **_relationship_payload(f"e2e связь {suffix}")},
    )
    assert draft.status_code == 200, draft.text
    assert draft.json()["relationship"]["status"] == "draft"
    assert draft.json()["relationship"]["version"] == 1
    assert draft.json()["refresh_job_id"] is None

    no_delete = admin_client.delete(f"/api/admin/relationships/{edge_v1}", headers=csrf)
    assert no_delete.status_code in {404, 405}

    with psycopg.connect(admin_dsn) as conn:
        rel_version_before = int(
            conn.execute(
                "SELECT version FROM settings_version WHERE name = 'relationships'"
            ).fetchone()[0]
        )
    activated = admin_client.post(f"/api/admin/relationships/{edge_v1}/activate", headers=csrf)
    assert activated.status_code == 200, activated.text
    activated_rel = activated.json()["relationship"]
    assert activated_rel["status"] == "active"
    assert activated_rel["reviewed_at"] is not None
    assert activated_rel["ci_report"] == {"deferred": "BL-026"}
    activated_body = activated.json()
    assert activated_body["refresh_job_id"] is not None or activated_body["rerun_requested"] is True
    with psycopg.connect(admin_dsn) as conn:
        active_row = conn.execute(
            "SELECT status FROM agent_relationships_active WHERE edge_id = %s", (edge_v1,)
        ).fetchone()
        rel_version_after = int(
            conn.execute(
                "SELECT version FROM settings_version WHERE name = 'relationships'"
            ).fetchone()[0]
        )
    assert active_row == ("active",)
    assert rel_version_after > rel_version_before

    bad_operator = admin_client.post(
        "/api/admin/relationships",
        headers=csrf,
        json={
            "edge_id": f"e_bad_{suffix}",
            **_relationship_payload("неверный оператор"),
            "join_operator": "<>",
        },
    )
    assert bad_operator.status_code == 422

    replaced = admin_client.put(
        f"/api/admin/relationships/{edge_v1}",
        headers=csrf,
        json={
            "new_edge_id": edge_v2,
            **_relationship_payload(f"e2e связь v2 {suffix}"),
        },
    )
    assert replaced.status_code == 200, replaced.text
    assert replaced.json()["replaced_edge_id"] == edge_v1
    assert replaced.json()["relationship"]["edge_id"] == edge_v2
    assert replaced.json()["relationship"]["version"] == 2
    assert replaced.json()["relationship"]["status"] == "draft"
    with psycopg.connect(admin_dsn) as conn:
        old_row = conn.execute(
            "SELECT status, replaced_by FROM agent_relationships WHERE edge_id = %s",
            (edge_v1,),
        ).fetchone()
        active_old = conn.execute(
            "SELECT edge_id FROM agent_relationships_active WHERE edge_id IN (%s, %s)",
            (edge_v1, edge_v2),
        ).fetchall()
    assert old_row == ("deprecated", edge_v2)
    assert active_old == []

    activated_v2 = admin_client.post(f"/api/admin/relationships/{edge_v2}/activate", headers=csrf)
    assert activated_v2.status_code == 200, activated_v2.text
    assert activated_v2.json()["relationship"]["status"] == "active"
    with psycopg.connect(admin_dsn) as conn:
        active_v2 = conn.execute(
            "SELECT edge_id FROM agent_relationships_active WHERE edge_id IN (%s, %s)",
            (edge_v1, edge_v2),
        ).fetchall()
    assert active_v2 == [(edge_v2,)]

    deprecated = admin_client.post(
        f"/api/admin/relationships/{edge_v2}/deprecate", headers=csrf, json={}
    )
    assert deprecated.status_code == 200, deprecated.text
    assert deprecated.json()["relationship"]["status"] == "deprecated"
    again_deprecate = admin_client.post(
        f"/api/admin/relationships/{edge_v2}/deprecate", headers=csrf, json={}
    )
    assert again_deprecate.status_code == 409

    filtered = admin_client.get("/api/admin/relationships?status=deprecated&domain=sales")
    assert filtered.status_code == 200, filtered.text
    deprecated_ids = {row["edge_id"] for row in filtered.json()["relationships"]}
    assert {edge_v1, edge_v2} <= deprecated_ids

    # --- 5. Заявки: список, отказ без CSRF, dismiss, повторный 409 -------------
    sample = f"E2E заявка {suffix}: связь заказов и клиентов"
    store = PgEdgeProposalStore(planner_dsn)
    store.record_missing_edge(
        left_table="orders",
        right_table="customers",
        question_sample=sample,
        ctx=RunContext(trace_id=f"e2e-{suffix}", user_id="u_admin"),
    )
    listed = admin_client.get("/api/admin/proposals?limit=50")
    assert listed.status_code == 200, listed.text
    matches = [p for p in listed.json()["proposals"] if p["question_sample"] == sample]
    assert len(matches) == 1, listed.text
    proposal = matches[0]
    proposal_id = int(proposal["proposal_id"])
    assert proposal["status"] == "open"
    assert proposal["hits"] >= 1

    audit_before_refusal = _audit_count(admin_dsn)
    refused = admin_client.post(
        f"/api/admin/proposals/{proposal_id}/dismiss",
        headers={"Origin": gateway_url},
    )
    assert refused.status_code == 403
    assert _audit_count(admin_dsn) == audit_before_refusal
    with psycopg.connect(admin_dsn) as conn:
        still_open = conn.execute(
            "SELECT status FROM agent_edge_proposals WHERE proposal_id = %s", (proposal_id,)
        ).fetchone()
    assert still_open == ("open",)

    dismissed = admin_client.post(f"/api/admin/proposals/{proposal_id}/dismiss", headers=csrf)
    assert dismissed.status_code == 200, dismissed.text
    assert dismissed.json() == {"proposal_id": proposal_id, "status": "rejected"}
    repeat = admin_client.post(f"/api/admin/proposals/{proposal_id}/dismiss", headers=csrf)
    assert repeat.status_code == 409
    assert (
        admin_client.post(
            f"/api/admin/proposals/{_PROPOSAL_MISSING_ID}/dismiss", headers=csrf
        ).status_code
        == 404
    )
    assert admin_client.post("/api/admin/proposals/abc/dismiss", headers=csrf).status_code == 422
    after_dismiss = admin_client.get("/api/admin/proposals?limit=50")
    assert proposal_id not in {p["proposal_id"] for p in after_dismiss.json()["proposals"]}

    # --- 6. Refresh-job: ручной запуск, 409 при running, честный терминал ------
    _wait_jobs_idle(admin_client)
    first_start = admin_client.post("/api/admin/refresh", headers=csrf)
    assert first_start.status_code == 202, first_start.text
    first_job_id = int(first_start.json()["job_id"])
    assert first_start.json()["status"] == "running"
    second_start = admin_client.post("/api/admin/refresh", headers=csrf)
    if second_start.status_code == 409:
        assert second_start.json()["code"] == "conflict"
        assert second_start.json()["job_id"] == first_job_id
        job = _wait_job_terminal(admin_client, first_job_id)
    else:
        # Гонка: job успел завершиться до второго запроса — второй реально создан.
        assert second_start.status_code == 202, second_start.text
        second_job_id = int(second_start.json()["job_id"])
        _wait_job_terminal(admin_client, first_job_id)
        job = _wait_job_terminal(admin_client, second_job_id)
    assert job["status"] in _JOB_STATUSES_TERMINAL
    assert job["finished_at"] is not None
    if job["status"] == "failed":
        assert job["error"]
        assert any(step["status"] == "failed" for step in job["steps"])
    else:
        assert all(step["status"] == "done" for step in job["steps"])
    _wait_jobs_idle(admin_client)
    # readyz внутренний: наружу дверь его не публикует (404), но контейнер жив.
    internal = _docker_output(
        "exec",
        "-T",
        "agent-api",
        "python",
        "-c",
        "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:8000/readyz').status)",
    )
    assert "200" in internal, internal[-500:]
    assert admin_client.get("/api/admin/whoami").status_code == 200

    # --- 7. Деактивация пользователя снимает роли ------------------------------
    # Штатный порядок S11026/ADR-015 §4 п.3: роли (control-плоскость) → auth.
    cleared_roles = admin_client.delete(f"/api/admin/users/{new_user}/roles", headers=csrf)
    assert cleared_roles.status_code == 200, cleared_roles.text
    assert cleared_roles.json() == {"user_id": new_user, "roles": []}
    deactivated = admin_client.post(
        f"/auth/admin/users/{new_user}/active", headers=csrf, json={"active": False}
    )
    assert deactivated.status_code == 200, deactivated.text
    assert deactivated.json() == {"user_id": new_user, "is_active": False, "is_admin": False}
    roles_after = admin_client.get(f"/api/admin/users/{new_user}/roles")
    assert roles_after.status_code == 200
    assert roles_after.json()["roles"] == []
    with httpx.Client(base_url=gateway_url, timeout=_TIMEOUT_S, follow_redirects=False) as fresh:
        login_after = fresh.post(
            "/auth/login", data={"username": new_user, "password": new_password}
        )
        assert login_after.status_code == 303
        assert fresh.cookies.get(_COOKIE_NAME) is None

    # --- 8. Аудит и секреты -----------------------------------------------------
    expected_actions = {
        "user.create",
        "user_role.assign",
        "user_role.unassign",
        "permission.upsert",
        "permission.delete",
        "user.password_reset",
        "catalog.update",
        "relationship.create",
        "relationship.activate",
        "relationship.replace",
        "relationship.deprecate",
        "proposal.dismiss",
        "refresh.start",
        "user.deactivate",
    }
    audit_rows = _audit_rows(admin_dsn, after_log_id=audit_before_id)
    actions = {str(row[2]) for row in audit_rows}
    missing_actions = expected_actions - actions
    assert not missing_actions, f"в аудите нет действий: {sorted(missing_actions)}"

    dismiss_rows = _audit_rows(admin_dsn, action="proposal.dismiss", after_log_id=audit_before_id)
    assert dismiss_rows
    dismiss_row = next(row for row in dismiss_rows if str(row[4]) == str(proposal_id))
    assert dismiss_row[1] == "u_admin"
    assert dismiss_row[3] == "proposal"
    assert dismiss_row[5] == {"status": "open"}
    assert dismiss_row[6] == {"status": "rejected"}
    assert "question_sample" not in str(dismiss_row[5]) + str(dismiss_row[6])

    audit_api = admin_client.get("/api/admin/audit?limit=200")
    assert audit_api.status_code == 200, audit_api.text
    audit_text = audit_api.text
    all_audit_rows = _audit_rows(admin_dsn)
    audit_blob = " ".join(str(value) for row in all_audit_rows for value in row)
    token = admin_client.cookies.get(_COOKIE_NAME) or ""
    for secret in (old_password, new_password, token, "postgresql://"):
        assert secret not in audit_text
        assert secret not in audit_blob
    if token:
        logs = _docker_output("logs", "--no-color", "--tail=500", "auth", "agent-api", "envoy")
        for secret in (old_password, new_password, token, "postgresql://"):
            assert secret not in logs
    env_example = (_REPO_ROOT / ".env.example").read_text(encoding="utf-8")
    assert new_password not in env_example
    assert "AUTH_DEMO_USERS=u_admin:" not in env_example
