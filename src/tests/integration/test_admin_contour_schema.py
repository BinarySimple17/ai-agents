"""Integration-тесты control-миграций админ-контура (S11025–S11026, ADR-015).

Свежие scratch-БД control-кластера: применяется control-история Alembic,
проверяются объекты `ctrl_0003_admin_contour` (agent_admins/agent_admin_audit_log/
agent_refresh_jobs, granted_by/at, CHECK join_operator), `ctrl_0004_admin_user_grant`
(DELETE agent_admins у auth_owner, REVOKE EXECUTE trigger-функции аудита),
append-only аудит, гранты `registry_writer` и `auth_owner`, downgrade/повторный
upgrade. Скипаются без инфры с понятной причиной (conftest).
"""

from __future__ import annotations

import os
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from psycopg.conninfo import make_conninfo

REPO_ROOT = Path(__file__).resolve().parents[3]
_SCRATCH_PREFIX = "agent_s11025_it_"
_HEAD = "ctrl_0004_admin_user_grant"
# Полный откат control-истории до ctrl_0002 (проверка ctrl_0003+ctrl_0004).
_PREV = "ctrl_0002_schema_snapshot"


def _env(var: str) -> str:
    value = os.getenv(var, "").strip()
    if not value:
        pytest.skip(f"{var} не задан — скопируйте .env.example в .env")
    return value


def _with_database(dsn: str, dbname: str) -> str:
    parts = urlsplit(dsn)
    return urlunsplit((parts.scheme, parts.netloc, f"/{dbname}", parts.query, parts.fragment))


@contextmanager
def _scratch_control() -> Iterator[tuple[str, str]]:
    admin_dsn = _env("POSTGRES_DSN")
    name = f"{_SCRATCH_PREFIX}{uuid.uuid4().hex[:10]}"
    with psycopg.connect(admin_dsn, autocommit=True) as conn:
        conn.execute(f'CREATE DATABASE "{name}"')
    try:
        yield name, _with_database(admin_dsn, name)
    finally:
        with psycopg.connect(admin_dsn, autocommit=True) as conn:
            conn.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


def _config(dsn: str) -> Config:
    config = Config(str(REPO_ROOT / "alembic.ini"))
    # ConfigParser интерполирует % — percent-encoded пароли экранируются.
    config.set_main_option("sqlalchemy.url", dsn.replace("%", "%%"))
    return config


def _upgrade(dsn: str) -> None:
    command.upgrade(_config(dsn), "head")


def _downgrade(dsn: str, target: str) -> None:
    command.downgrade(_config(dsn), target)


def _version(conn: psycopg.Connection) -> str:
    (value,) = conn.execute("SELECT version_num FROM alembic_version_control").fetchone()
    return str(value)


def _privilege(conn: psycopg.Connection, role: str, table: str, privilege: str) -> bool:
    (value,) = conn.execute(
        "SELECT has_table_privilege(%s, %s, %s)", (role, table, privilege)
    ).fetchone()
    return bool(value)


def _schema_privilege(conn: psycopg.Connection, role: str, schema: str) -> bool:
    (value,) = conn.execute(
        "SELECT has_schema_privilege(%s, %s, 'USAGE')", (role, schema)
    ).fetchone()
    return bool(value)


def _direct_schema_grants(conn: psycopg.Connection, role: str, schema: str) -> set[str]:
    """Прямые ACL-гранты роли на схему (не через PUBLIC)."""
    rows = conn.execute(
        "SELECT a.privilege_type FROM pg_namespace n, aclexplode(n.nspacl) a "
        "WHERE n.nspname = %s AND a.grantee = %s::regrole",
        (schema, role),
    ).fetchall()
    return {row[0] for row in rows}


@pytest.fixture()
def scratch_control(postgres_available) -> Iterator[str]:
    with _scratch_control() as (_name, dsn):
        _upgrade(dsn)
        yield dsn


def test_admin_contour_objects_seed_and_checks(scratch_control: str) -> None:
    """ctrl_0003 создаёт таблицы/колонки/CHECK и сидирует u_admin."""
    with psycopg.connect(scratch_control) as conn:
        assert _version(conn) == _HEAD
        tables = {
            row[0]
            for row in conn.execute(
                "SELECT table_name FROM information_schema.tables "
                "WHERE table_schema = 'public' AND table_name = ANY(%s)",
                (
                    [
                        "agent_admins",
                        "agent_admin_audit_log",
                        "agent_refresh_jobs",
                    ],
                ),
            ).fetchall()
        }
        assert tables == {"agent_admins", "agent_admin_audit_log", "agent_refresh_jobs"}

        # Seed демо-админа: platform_admin, created_by='migration', без бизнес-ролей.
        admin_rows = conn.execute("SELECT user_id, role, created_by FROM agent_admins").fetchall()
        assert admin_rows == [("u_admin", "platform_admin", "migration")]
        assert (
            conn.execute(
                "SELECT count(*) FROM agent_user_roles WHERE user_id = 'u_admin'"
            ).fetchone()[0]
            == 0
        )

        # BL-029: nullable granted_by/granted_at.
        cols = dict(
            conn.execute(
                "SELECT column_name, is_nullable FROM information_schema.columns "
                "WHERE table_schema = 'public' AND table_name = 'agent_user_roles' "
                "AND column_name IN ('granted_by', 'granted_at')"
            ).fetchall()
        )
        assert cols == {"granted_by": "YES", "granted_at": "YES"}

        # refresh_jobs: rerun_requested default false; частичный уникальный индекс.
        (rerun_default,) = conn.execute(
            "SELECT column_default FROM information_schema.columns "
            "WHERE table_schema = 'public' AND table_name = 'agent_refresh_jobs' "
            "AND column_name = 'rerun_requested'"
        ).fetchone()
        assert rerun_default == "false"
        idx = conn.execute(
            "SELECT indexdef FROM pg_indexes "
            "WHERE indexname = 'uq_agent_refresh_jobs_single_running'"
        ).fetchone()
        assert idx is not None and "UNIQUE" in idx[0] and "status = 'running'" in idx[0]

        # CHECK join_operator: active-ребро только с '=', draft — любой оператор.
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute(
                "UPDATE agent_relationships SET join_operator = '!=' "
                "WHERE edge_id = 'e_customers_orders'"
            )
        conn.rollback()
        with psycopg.connect(scratch_control) as other:
            other.execute(
                "INSERT INTO agent_relationships ("
                "edge_id, left_table, left_columns, right_table, right_columns, "
                "cardinality, meaning, domain, owner, status, join_operator) "
                "VALUES ('e_test_draft', 'customers', '{customer_id}', 'orders', "
                "'{customer_id}', '1:n', 'draft edge', 'test', 'owner', 'draft', '!=')"
            )
        with psycopg.connect(scratch_control) as conn:
            # Не более одного running-job; done/failed — сколько угодно.
            conn.execute(
                "INSERT INTO agent_refresh_jobs (status, started_by) VALUES ('running', 'u_admin')"
            )
            conn.commit()
            with pytest.raises(psycopg.errors.UniqueViolation):
                conn.execute(
                    "INSERT INTO agent_refresh_jobs (status, started_by) "
                    "VALUES ('running', 'u_admin')"
                )
            conn.rollback()
            conn.execute(
                "INSERT INTO agent_refresh_jobs (status, started_by, finished_at) "
                "VALUES ('done', 'u_admin', now()), ('failed', 'u_admin', now())"
            )
            conn.rollback()


def test_admin_audit_append_only_trigger(scratch_control: str) -> None:
    """Аудит append-only: триггер запрещает UPDATE/DELETE даже владельцу таблицы."""
    with psycopg.connect(scratch_control) as conn:
        (log_id,) = conn.execute(
            "INSERT INTO agent_admin_audit_log "
            "(actor_user_id, action, object_type, object_id) "
            "VALUES ('u_admin', 'test.action', 'user', 'u_test') RETURNING log_id"
        ).fetchone()
        with pytest.raises(psycopg.errors.RaiseException):
            conn.execute(
                "UPDATE agent_admin_audit_log SET action = 'tamper' WHERE log_id = %s",
                (log_id,),
            )
        conn.rollback()
        (log_id,) = conn.execute(
            "INSERT INTO agent_admin_audit_log "
            "(actor_user_id, action, object_type, object_id) "
            "VALUES ('u_admin', 'test.action', 'user', 'u_test') RETURNING log_id"
        ).fetchone()
        with pytest.raises(psycopg.errors.RaiseException):
            conn.execute("DELETE FROM agent_admin_audit_log WHERE log_id = %s", (log_id,))
        conn.rollback()


def test_registry_writer_grants_allowlist(scratch_control: str) -> None:
    """registry_writer: расширенные гранты, без DELETE на реестре/заявках/аудите/refresh."""
    with psycopg.connect(scratch_control) as conn:
        for privilege in ("SELECT", "INSERT", "UPDATE", "DELETE"):
            for table in ("agent_permissions", "agent_user_roles", "agent_data_sources"):
                assert _privilege(conn, "registry_writer", table, privilege), (
                    f"registry_writer: {privilege} на {table} должен быть"
                )
        for privilege in ("SELECT", "INSERT", "UPDATE"):
            assert _privilege(conn, "registry_writer", "agent_relationships", privilege)
        assert not _privilege(conn, "registry_writer", "agent_relationships", "DELETE")

        # Заявки: dismiss = UPDATE status; INSERT остаётся у планировщика.
        assert _privilege(conn, "registry_writer", "agent_edge_proposals", "SELECT")
        assert _privilege(conn, "registry_writer", "agent_edge_proposals", "UPDATE")
        assert not _privilege(conn, "registry_writer", "agent_edge_proposals", "INSERT")
        assert not _privilege(conn, "registry_writer", "agent_edge_proposals", "DELETE")
        assert _privilege(conn, "agent_planner", "agent_edge_proposals", "INSERT")

        for privilege in ("SELECT", "INSERT", "UPDATE"):
            assert _privilege(conn, "registry_writer", "agent_refresh_jobs", privilege)
        assert not _privilege(conn, "registry_writer", "agent_refresh_jobs", "DELETE")

        assert _privilege(conn, "registry_writer", "agent_admin_audit_log", "SELECT")
        assert _privilege(conn, "registry_writer", "agent_admin_audit_log", "INSERT")
        assert not _privilege(conn, "registry_writer", "agent_admin_audit_log", "UPDATE")
        assert not _privilege(conn, "registry_writer", "agent_admin_audit_log", "DELETE")

        assert _privilege(conn, "registry_writer", "agent_admins", "SELECT")
        assert not _privilege(conn, "registry_writer", "agent_admins", "INSERT")
        assert not _privilege(conn, "registry_writer", "agent_admins", "UPDATE")
        assert not _privilege(conn, "registry_writer", "agent_admins", "DELETE")
        assert _privilege(conn, "registry_writer", "settings_version", "SELECT")

        assert not _schema_privilege(conn, "registry_writer", "auth")
        assert not _privilege(conn, "registry_writer", "auth.auth_users", "SELECT")


def test_registry_writer_live_boundaries(scratch_control: str) -> None:
    """Живая проверка под registry_writer: разрешённое проходит, запрещённое — нет."""
    password = _env("REGISTRY_WRITER_PASSWORD")
    parts = urlsplit(scratch_control)
    writer_dsn = make_conninfo(
        scratch_control, user="registry_writer", password=password, dbname=parts.path.lstrip("/")
    )
    with psycopg.connect(writer_dsn) as conn:
        conn.execute(
            "INSERT INTO agent_permissions (role, table_name, columns) "
            "VALUES ('admin_test_role', 'orders', '*')"
        )
        conn.execute(
            "INSERT INTO agent_admin_audit_log (actor_user_id, action, object_type) "
            "VALUES ('u_admin', 'test.action', 'permission')"
        )
        conn.rollback()

        for denied_sql in (
            "DELETE FROM agent_relationships WHERE edge_id = 'e_customers_orders'",
            "INSERT INTO agent_edge_proposals (left_table, right_table, question_sample) "
            "VALUES ('orders', 'customers', 'q')",
            "DELETE FROM agent_edge_proposals",
            "UPDATE agent_admin_audit_log SET action = 'x'",
            "DELETE FROM agent_admin_audit_log",
            "DELETE FROM agent_refresh_jobs",
        ):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                conn.execute(denied_sql)
            conn.rollback()


def test_auth_owner_grants_allowlist(scratch_control: str) -> None:
    """auth_owner: USAGE public + SELECT/DELETE agent_admins + INSERT аудита."""
    with psycopg.connect(scratch_control) as conn:
        # Явный прямой грант (PUBLIC-дефолт USAGE на public не считается).
        assert _direct_schema_grants(conn, "auth_owner", "public") == {"USAGE"}
        assert _privilege(conn, "auth_owner", "agent_admins", "SELECT")
        assert not _privilege(conn, "auth_owner", "agent_admins", "INSERT")
        assert not _privilege(conn, "auth_owner", "agent_admins", "UPDATE")
        # S11026/ctrl_0004: точечный DELETE — деактивация администратора.
        assert _privilege(conn, "auth_owner", "agent_admins", "DELETE")

        assert _privilege(conn, "auth_owner", "agent_admin_audit_log", "INSERT")
        assert not _privilege(conn, "auth_owner", "agent_admin_audit_log", "SELECT")
        assert not _privilege(conn, "auth_owner", "agent_admin_audit_log", "UPDATE")
        assert not _privilege(conn, "auth_owner", "agent_admin_audit_log", "DELETE")
        seq = conn.execute(
            "SELECT has_sequence_privilege('auth_owner', "
            "'agent_admin_audit_log_log_id_seq', 'USAGE')"
        ).fetchone()[0]
        assert seq is True

        for table in (
            "agent_permissions",
            "agent_user_roles",
            "agent_relationships",
            "agent_edge_proposals",
            "agent_data_sources",
            "agent_refresh_jobs",
            "settings_version",
            "agent_knowledge",
            "query_trace",
        ):
            assert not _privilege(conn, "auth_owner", table, "SELECT"), table
            assert not _privilege(conn, "auth_owner", table, "INSERT"), table


def test_auth_owner_live_boundaries(scratch_control: str) -> None:
    """Живая проверка под auth_owner: два точечных действия работают, прочее — нет."""
    password = _env("AUTH_OWNER_PASSWORD")
    parts = urlsplit(scratch_control)
    owner_dsn = make_conninfo(
        scratch_control, user="auth_owner", password=password, dbname=parts.path.lstrip("/")
    )
    with psycopg.connect(owner_dsn) as conn:
        assert conn.execute("SELECT count(*) FROM agent_admins").fetchone()[0] == 1
        conn.execute(
            "INSERT INTO agent_admin_audit_log (actor_user_id, action, object_type) "
            "VALUES ('u_admin', 'user.create', 'user')"
        )
        conn.rollback()
        # S11026/ctrl_0004: DELETE agent_admins разрешён (деактивация админа).
        conn.execute("DELETE FROM agent_admins WHERE user_id = 'u_admin'")
        assert conn.execute("SELECT count(*) FROM agent_admins").fetchone()[0] == 0
        conn.rollback()
        for denied_sql in (
            "SELECT * FROM agent_permissions LIMIT 1",
            "SELECT * FROM agent_user_roles LIMIT 1",
            "SELECT * FROM query_trace LIMIT 1",
            "UPDATE agent_admin_audit_log SET action = 'x'",
        ):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                conn.execute(denied_sql).fetchall()
            conn.rollback()


def test_downgrade_restores_previous_state(scratch_control: str) -> None:
    """downgrade до ctrl_0002 снимает объекты/триггер/CHECK и возвращает baseline-грант."""
    # Сначала откатываем только ctrl_0004: проверяем его обратимые эффекты на месте.
    _downgrade(scratch_control, "ctrl_0003_admin_contour")
    with psycopg.connect(scratch_control) as conn:
        assert _version(conn) == "ctrl_0003_admin_contour"
        assert not _privilege(conn, "auth_owner", "agent_admins", "DELETE")
        public_execute = conn.execute(
            "SELECT has_function_privilege('public', 'forbid_admin_audit_mutation()', 'EXECUTE')"
        ).fetchone()[0]
        assert public_execute is True
    _upgrade(scratch_control)
    with psycopg.connect(scratch_control) as conn:
        assert _version(conn) == _HEAD
        assert _privilege(conn, "auth_owner", "agent_admins", "DELETE")
        public_execute = conn.execute(
            "SELECT has_function_privilege('public', 'forbid_admin_audit_mutation()', 'EXECUTE')"
        ).fetchone()[0]
        assert public_execute is False

    _downgrade(scratch_control, _PREV)
    with psycopg.connect(scratch_control) as conn:
        assert _version(conn) == _PREV
        remaining = {
            row[0]
            for row in conn.execute(
                "SELECT table_name FROM information_schema.tables "
                "WHERE table_schema = 'public' AND table_name = ANY(%s)",
                (["agent_admins", "agent_admin_audit_log", "agent_refresh_jobs"],),
            ).fetchall()
        }
        assert remaining == set()
        cols = conn.execute(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_schema = 'public' AND table_name = 'agent_user_roles' "
            "AND column_name IN ('granted_by', 'granted_at')"
        ).fetchall()
        assert cols == []
        constraint = conn.execute(
            "SELECT 1 FROM pg_constraint WHERE conname = "
            "'ck_agent_relationships_active_join_operator'"
        ).fetchone()
        assert constraint is None
        function = conn.execute(
            "SELECT 1 FROM pg_proc WHERE proname = 'forbid_admin_audit_mutation'"
        ).fetchone()
        assert function is None

        # Baseline-гранты восстановлены: INSERT на заявки у registry_writer снова есть,
        # а новых грантов auth_owner/аудита нет.
        assert _privilege(conn, "registry_writer", "agent_edge_proposals", "INSERT")
        assert _privilege(conn, "registry_writer", "agent_edge_proposals", "UPDATE")
        assert not _privilege(conn, "registry_writer", "agent_relationships", "SELECT")
        assert not _privilege(conn, "registry_writer", "agent_permissions", "SELECT")
        assert not _privilege(conn, "auth_owner", "agent_permissions", "SELECT")
        # settings_version в baseline был только у agent_planner — новый SELECT снят.
        assert not _privilege(conn, "registry_writer", "settings_version", "SELECT")
        assert _direct_schema_grants(conn, "auth_owner", "public") == set()

    _upgrade(scratch_control)
    with psycopg.connect(scratch_control) as conn:
        assert _version(conn) == _HEAD
        assert (
            conn.execute("SELECT count(*) FROM agent_admins WHERE user_id = 'u_admin'").fetchone()[
                0
            ]
            == 1
        )
        # ctrl_0004: DELETE agent_admins у auth_owner и запрет PUBLIC на trigger-функцию.
        assert _privilege(conn, "auth_owner", "agent_admins", "DELETE")
        public_execute = conn.execute(
            "SELECT has_function_privilege('public', 'forbid_admin_audit_mutation()', 'EXECUTE')"
        ).fetchone()[0]
        assert public_execute is False
