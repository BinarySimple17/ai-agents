"""Две истории Alembic: конвертация legacy-тома и clean-room схема (S73/BL-067 1.3).

Каждый тест создаёт временную БД в поднятом кластере, прогоняет сценарий
`apps.db_migrate` и удаляет её (DROP DATABASE … WITH FORCE). Живой том `agent`
не трогается — `down -v` и удаление томов запрещены (S00/D-028). Скипаются без
инфры с понятной причиной (conftest).

Покрытие рулингов ARCH-GATE S73: R4 — stamp только при terminal-ревизии,
fail-closed на отставшем томе, stamp по ID baseline; single = обе истории на
одном PG (co-located); legacy `alembic_version` не удаляется (R3).
"""

import os
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import psycopg
import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from psycopg.conninfo import conninfo_to_dict
from sqlalchemy.engine import URL

from apps.db_migrate import (
    HISTORIES,
    LEGACY_REVISION,
    LegacyRevisionMismatch,
    migrate,
    version_table,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
_SCRATCH_PREFIX = "agent_s73_test_"
_CONFIG_FILES = {"control": "alembic.ini", "business": "alembic-business.ini"}


def _admin_dsn() -> str:
    dsn = os.getenv("POSTGRES_DSN")
    if not dsn:
        pytest.fail("POSTGRES_DSN не задан — скопируйте .env.example в .env")
    return dsn


def _history_head(history_name: str) -> tuple[str, str]:
    """(version_table, head) истории — из ini, без хардкода ревизий."""
    config = Config(str(REPO_ROOT / _CONFIG_FILES[history_name]))
    table = config.get_main_option("version_table")
    assert table, f"{_CONFIG_FILES[history_name]}: не задан version_table (R1)"
    return table, ScriptDirectory.from_config(config).get_current_head()


@contextmanager
def _scratch_database() -> Iterator[str]:
    """Временная БД в кластере: DSN-URL для `migrate`, удаление — гарантированно."""
    name = f"{_SCRATCH_PREFIX}{uuid.uuid4().hex[:10]}"
    admin = _admin_dsn()
    with psycopg.connect(admin, autocommit=True) as conn:
        conn.execute(f'CREATE DATABASE "{name}"')
    scratch_dsn = _scratch_url(admin, name)
    try:
        yield scratch_dsn
    finally:
        with psycopg.connect(admin, autocommit=True) as conn:
            conn.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


def _scratch_url(admin_dsn: str, dbname: str) -> str:
    """URL-форма DSN (SQLAlchemy не парсит keyword-conninfo, psycopg — да)."""
    params = conninfo_to_dict(admin_dsn)
    url = URL.create(
        "postgresql",
        username=params.get("user"),
        password=params.get("password"),
        host=params.get("host", "127.0.0.1"),
        port=int(params["port"]) if params.get("port") else None,
        database=dbname,
    )
    return url.render_as_string(hide_password=False)


def _version(dsn: str, table: str) -> str | None:
    with psycopg.connect(dsn) as conn:
        row = conn.execute(f"SELECT version_num FROM {table}").fetchone()  # noqa: S608 — имя из ini
    return row[0] if row else None


def _relation_exists(dsn: str, table: str) -> bool:
    with psycopg.connect(dsn) as conn:
        return bool(
            conn.execute("SELECT to_regclass(%s) IS NOT NULL", (f"public.{table}",)).fetchone()[0]
        )


def test_fresh_volume_upgrades_both_histories(postgres_available):
    """Свежий том: upgrade head control → business; обе схемы и RLS на месте."""
    control_version_table, control_head = _history_head("control")
    business_version_table, business_head = _history_head("business")
    tables = {h.name: version_table(h) for h in HISTORIES}
    assert tables["control"] == control_version_table
    assert tables["business"] == business_version_table

    with _scratch_database() as dsn:
        migrate(dsn)
        assert _version(dsn, control_version_table) == control_head
        assert _version(dsn, business_version_table) == business_head
        # legacy-таблица на свежем томе не появляется
        assert not _relation_exists(dsn, "alembic_version")

        with psycopg.connect(dsn) as conn:
            assert conn.execute("SELECT count(*) FROM orders").fetchone()[0] == 400
            assert conn.execute("SELECT count(*) FROM agent_permissions").fetchone()[0] == 10
            policies = conn.execute(
                "SELECT count(*) FROM pg_policies "
                "WHERE schemaname = 'public' AND policyname = 'agent_ro_allowed_tables'"
            ).fetchone()[0]
            assert policies == 7
            assert conn.execute(
                "SELECT has_table_privilege('agent_ro', 'public.orders', 'SELECT')"
            ).fetchone()[0]
            assert conn.execute(
                "SELECT has_table_privilege('agent_trace', 'public.query_trace', 'INSERT')"
            ).fetchone()[0]

        # Повторный прогон — no-op (та же версия обеих историй).
        migrate(dsn)
        assert _version(dsn, control_version_table) == control_head
        assert _version(dsn, business_version_table) == business_head


def test_legacy_volume_stamped_without_ddl(postgres_available):
    """Legacy-том на terminal-ревизии: stamp обоих baseline без DDL и потери данных."""
    control_version_table, control_head = _history_head("control")
    business_version_table, business_head = _history_head("business")

    with _scratch_database() as dsn:
        with psycopg.connect(dsn) as conn:
            conn.execute("CREATE TABLE alembic_version (version_num varchar(32) PRIMARY KEY)")
            conn.execute("INSERT INTO alembic_version VALUES (%s)", (LEGACY_REVISION,))
            conn.execute("CREATE TABLE legacy_sentinel AS SELECT 42 AS answer")

        migrate(dsn)

        with psycopg.connect(dsn) as conn:
            assert conn.execute("SELECT answer FROM legacy_sentinel").fetchone()[0] == 42
            # DDL не исполнялся: бизнес-таблицы не созданы
            assert conn.execute("SELECT to_regclass('public.customers') IS NULL").fetchone()[0]
            # legacy-таблица сохранена (R3) и не переписана
            assert (
                conn.execute("SELECT version_num FROM alembic_version").fetchone()[0]
                == LEGACY_REVISION
            )
        assert _version(dsn, control_version_table) == control_head
        assert _version(dsn, business_version_table) == business_head

        # Идемпотентность: повторный прогон не делает ничего нового.
        migrate(dsn)
        assert _version(dsn, control_version_table) == control_head
        assert _version(dsn, business_version_table) == business_head


def test_stale_legacy_volume_refused_fail_closed(postgres_available):
    """Отставший legacy-том (не terminal-ревизия) — отказ до записи версий (R4)."""
    control_version_table, _ = _history_head("control")

    with _scratch_database() as dsn:
        with psycopg.connect(dsn) as conn:
            conn.execute("CREATE TABLE alembic_version (version_num varchar(32) PRIMARY KEY)")
            conn.execute("INSERT INTO alembic_version VALUES ('s35_0012_revoke_set_config')")

        with pytest.raises(LegacyRevisionMismatch):
            migrate(dsn)

        # Fail-closed: ни одной таблицы версий новых историй, legacy не тронут.
        assert not _relation_exists(dsn, control_version_table)
        with psycopg.connect(dsn) as conn:
            assert conn.execute("SELECT version_num FROM alembic_version").fetchone()[0] == (
                "s35_0012_revoke_set_config"
            )
