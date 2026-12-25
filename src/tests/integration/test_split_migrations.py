"""Integration-тесты split-миграций (S11002, ADR-013): свежие scratch-БД.

Каждый тест создаёт временные БД в control/business кластерах, применяет обе
истории Alembic и удаляет БД (живой том не трогается — D-028). Проверяются:
- обе истории на чистой схеме, повторный `upgrade head` — no-op;
- разделение control/business объектов и ролей/грантов/RLS;
- read-only `agent_ro` + RLS by scope + second-lock `PostgresExecutor`;
- preflight fail-closed на legacy-томе (`alembic_version` без новой таблицы).
Скипаются без инфры с понятной причиной (conftest).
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

from migrations.preflight import check_target
from text_to_sql_agent.application.ports.sql_executor import QueryRequest
from text_to_sql_agent.domain.entities import RunContext
from text_to_sql_agent.infrastructure.persistence.pg_catalog_revision import PgCatalogRevision
from text_to_sql_agent.infrastructure.persistence.postgres_executor import PostgresExecutor

REPO_ROOT = Path(__file__).resolve().parents[3]
_SCRATCH_PREFIX = "agent_s11002_it_"
_BUSINESS_TABLES = {
    "customers",
    "campaigns",
    "products",
    "orders",
    "order_items",
    "employees",
    "bonuses",
}
_CONTROL_TABLES = {
    "agent_permissions",
    "agent_user_roles",
    "agent_relationships",
    "agent_edge_proposals",
    "agent_data_sources",
    "agent_knowledge",
    "agent_schema_snapshot",
    "agent_admins",
    "agent_admin_audit_log",
    "agent_refresh_jobs",
    "settings_version",
    "query_trace",
    "agent_audit",
}
_CONTROL_ROLES = {
    "agent_planner",
    "agent_trace",
    "registry_writer",
    "agent_analytics",
    "auth_owner",
}


def _env_dsn(var: str) -> str:
    dsn = os.getenv(var, "").strip()
    if not dsn:
        pytest.skip(f"{var} не задан — скопируйте .env.example в .env")
    return dsn


def _with_database(dsn: str, dbname: str) -> str:
    parts = urlsplit(dsn)
    return urlunsplit((parts.scheme, parts.netloc, f"/{dbname}", parts.query, parts.fragment))


@contextmanager
def _scratch_db(admin_dsn: str) -> Iterator[tuple[str, str]]:
    name = f"{_SCRATCH_PREFIX}{uuid.uuid4().hex[:10]}"
    with psycopg.connect(admin_dsn, autocommit=True) as conn:
        conn.execute(f'CREATE DATABASE "{name}"')
    try:
        yield name, _with_database(admin_dsn, name)
    finally:
        with psycopg.connect(admin_dsn, autocommit=True) as conn:
            conn.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


def _upgrade(config_file: str, dsn: str) -> None:
    config = Config(str(REPO_ROOT / config_file))
    # ConfigParser интерполирует % — percent-encoded пароли экранируются.
    config.set_main_option("sqlalchemy.url", dsn.replace("%", "%%"))
    command.upgrade(config, "head")


def _downgrade(config_file: str, dsn: str, target: str) -> None:
    config = Config(str(REPO_ROOT / config_file))
    config.set_main_option("sqlalchemy.url", dsn.replace("%", "%%"))
    command.downgrade(config, target)


def _version(dsn: str, table: str) -> str | None:
    with psycopg.connect(dsn) as conn:
        row = conn.execute(f"SELECT version_num FROM {table}").fetchone()  # noqa: S608
    return row[0] if row else None


def _public_tables(dsn: str) -> set[str]:
    with psycopg.connect(dsn) as conn:
        rows = conn.execute(
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema = 'public' AND table_type = 'BASE TABLE'"
        ).fetchall()
    return {row[0] for row in rows}


def test_fresh_scratch_both_histories_roles_rls_and_idempotent(
    postgres_available, business_available
) -> None:
    control_admin = _env_dsn("POSTGRES_DSN")
    business_admin = _env_dsn("BUSINESS_POSTGRES_DSN")
    with (
        _scratch_db(control_admin) as (_control_name, control_dsn),
        _scratch_db(business_admin) as (business_name, business_dsn),
    ):
        _upgrade("alembic.ini", control_dsn)
        _upgrade("alembic-business.ini", business_dsn)

        assert _version(control_dsn, "alembic_version_control") == "ctrl_0004_admin_user_grant"
        assert _version(business_dsn, "alembic_version_business") == "biz_0002_comments"
        assert _public_tables(control_dsn) == _CONTROL_TABLES | {"alembic_version_control"}
        assert _public_tables(business_dsn) == _BUSINESS_TABLES | {"alembic_version_business"}

        with psycopg.connect(control_dsn) as conn:
            roles = {
                row[0]
                for row in conn.execute(
                    "SELECT rolname FROM pg_roles WHERE rolname = ANY(%s)",
                    (list(_CONTROL_ROLES | {"agent_ro"}),),
                ).fetchall()
            }
            assert _CONTROL_ROLES <= roles and "agent_ro" not in roles
            assert conn.execute(
                "SELECT count(*) FROM agent_data_sources WHERE display_name IS NOT NULL"
            ).fetchone()[0] == len(_BUSINESS_TABLES)

        with psycopg.connect(business_dsn) as conn:
            business_roles = {
                row[0]
                for row in conn.execute(
                    "SELECT rolname FROM pg_roles WHERE rolname = ANY(%s)",
                    (list(_CONTROL_ROLES | {"agent_ro"}),),
                ).fetchall()
            }
            assert business_roles == {"agent_ro"}
            grantees = {
                row[0]
                for row in conn.execute(
                    "SELECT DISTINCT grantee FROM information_schema.role_table_grants "
                    "WHERE table_schema = 'public' AND table_name = ANY(%s)",
                    (list(_BUSINESS_TABLES),),
                ).fetchall()
            }
            owner = conn.execute("SELECT current_user").fetchone()[0]
            assert grantees <= {owner, "agent_ro"}
            assert conn.execute(
                "SELECT count(*) FROM pg_policies "
                "WHERE schemaname = 'public' AND policyname = 'agent_ro_allowed_tables'"
            ).fetchone()[0] == len(_BUSINESS_TABLES)

        # Повторный прогон обеих историй — no-op (та же версия, те же объёмы).
        _upgrade("alembic.ini", control_dsn)
        _upgrade("alembic-business.ini", business_dsn)
        assert _version(control_dsn, "alembic_version_control") == "ctrl_0004_admin_user_grant"
        assert _version(business_dsn, "alembic_version_business") == "biz_0002_comments"
        with psycopg.connect(business_dsn) as conn:
            assert conn.execute("SELECT count(*) FROM orders").fetchone()[0] == 400
            assert conn.execute("SELECT count(*) FROM customers").fetchone()[0] == 20

        # S11014 (BL-101): комментарии business-ревизии; downgrade -1 снимает их,
        # повторный upgrade возвращает — fingerprint без комментариев другой.
        scratch_ro_dsn = make_conninfo(_env_dsn("AGENT_RO_DSN"), dbname=business_name)
        with psycopg.connect(business_dsn) as conn:
            assert (
                conn.execute(
                    "SELECT obj_description('public.orders'::regclass, 'pg_class')"
                ).fetchone()[0]
                == "Заказы клиентов (шапка заказа)"
            )
            assert (
                conn.execute(
                    "SELECT col_description('public.orders'::regclass, attnum) "
                    "FROM pg_attribute WHERE attrelid = 'public.orders'::regclass "
                    "AND attname = 'campaign_id'"
                ).fetchone()[0]
                == "NULL — заказ вне кампаний"
            )
        commented_hash = PgCatalogRevision(scratch_ro_dsn).revision()
        _downgrade("alembic-business.ini", business_dsn, "biz_0001_baseline")
        assert _version(business_dsn, "alembic_version_business") == "biz_0001_baseline"
        assert PgCatalogRevision(scratch_ro_dsn).revision() != commented_hash
        with psycopg.connect(business_dsn) as conn:
            assert (
                conn.execute(
                    "SELECT obj_description('public.orders'::regclass, 'pg_class')"
                ).fetchone()[0]
                is None
            )
            assert (
                conn.execute(
                    "SELECT col_description('public.orders'::regclass, attnum) "
                    "FROM pg_attribute WHERE attrelid = 'public.orders'::regclass "
                    "AND attname = 'campaign_id'"
                ).fetchone()[0]
                is None
            )
        _upgrade("alembic-business.ini", business_dsn)
        assert _version(business_dsn, "alembic_version_business") == "biz_0002_comments"
        assert PgCatalogRevision(scratch_ro_dsn).revision() == commented_hash

        # agent_ro на scratch business-БД: RLS by scope, read-only, set_config revoked.
        ro_dsn = scratch_ro_dsn
        with psycopg.connect(ro_dsn) as conn:
            conn.execute("SET LOCAL app.user_id = 'it-split'")
            conn.execute("SET LOCAL app.allowed_tables = 'orders'")
            assert conn.execute("SELECT count(*) FROM orders").fetchone()[0] == 400
            assert conn.execute("SELECT count(*) FROM customers").fetchone()[0] == 0
            conn.rollback()
            with pytest.raises(psycopg.errors.ReadOnlySqlTransaction):
                conn.execute("INSERT INTO customers (name, country) VALUES ('probe', 'RU')")
            conn.rollback()
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                conn.execute("SELECT set_config('app.allowed_tables', 'employees', true)")
            conn.rollback()

        # Второй замок read-only — PostgresExecutor поверх split business-БД.
        executor = PostgresExecutor(ro_dsn)
        ctx = RunContext(
            trace_id="it-split-executor",
            user_id="it-split",
            scope={"tables": ["orders"]},
        )
        ro_state = executor.execute(
            QueryRequest(sql="SELECT current_setting('transaction_read_only') AS ro"), ctx=ctx
        )
        assert ro_state.rows == [{"ro": "on"}]
        result = executor.execute(QueryRequest(sql="SELECT count(*) AS n FROM orders"), ctx=ctx)
        assert result.rows == [{"n": 400}]
        assert result.truncated is False


def test_preflight_refuses_legacy_volume(
    postgres_available, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Legacy-том V5: alembic_version без alembic_version_control → отказ."""
    control_admin = _env_dsn("POSTGRES_DSN")
    with _scratch_db(control_admin) as (_name, scratch_dsn):
        with psycopg.connect(scratch_dsn) as conn:
            conn.execute(
                "CREATE TABLE alembic_version (version_num varchar(32) NOT NULL PRIMARY KEY)"
            )
            conn.execute("INSERT INTO alembic_version VALUES ('s99042_0016_table_metadata')")
            conn.commit()
        monkeypatch.setenv("POSTGRES_DSN", scratch_dsn)
        with pytest.raises(RuntimeError, match="legacy-том V5"):
            check_target(
                plane="control",
                env_var="POSTGRES_DSN",
                version_table="alembic_version_control",
            )
        # Новая таблица версий рядом с legacy снимает отказ (том уже сконвертирован).
        with psycopg.connect(scratch_dsn) as conn:
            conn.execute(
                "CREATE TABLE alembic_version_control "
                "(version_num varchar(32) NOT NULL PRIMARY KEY)"
            )
            conn.commit()
        check_target(
            plane="control",
            env_var="POSTGRES_DSN",
            version_table="alembic_version_control",
        )
