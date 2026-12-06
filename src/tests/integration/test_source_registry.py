"""Реестр источников: conn_ref/schema_name (S74/BL-067 1.2, рулинги R1–R4).

Проверяется миграция `ctrl_0002_registry_connections`:
- колонки/дефолты/CHECK: `conn_ref` — имя env-переменной, `schema_name` — схема скаляром;
- секретов нет: URI-DSN и key=value-DSN падают на CHECK (форма, не denylist);
- реестр — декларация: `schema_name` совпадает с `agent_permissions.schema_name`
  для 7 таблиц (runtime-истина схемы до волны 2 — `Settings.world_schema`, R3);
- `data_catalog()` не изменился (7 таблиц, R9);
- головная control-ревизия применена (повторный `make infra-migrate` — no-op,
  проверяется самопроверкой сессии).

Скипаются без инфры с понятной причиной (conftest).
"""

import os
import uuid
from pathlib import Path

import psycopg
import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from psycopg.errors import CheckViolation

from text_to_sql_agent.application.ports.permission_store import DEFAULT_DS_ID
from text_to_sql_agent.config.settings import DATA_DSN_FIELD
from text_to_sql_agent.infrastructure.persistence.pg_permission_store import PgPermissionStore

REPO_ROOT = Path(__file__).resolve().parents[3]

# Пин S74: волна 1.2 меняет только декларацию подключения, не состав мира.
# SoT списка — контрольная миграция; общий parity «каталог ↔ бизнес-схема» держит
# test_infra_schema.test_catalog_matches_schema_migration.
_SEEDED_TABLES = frozenset(
    {"customers", "campaigns", "orders", "order_items", "products", "employees", "bonuses"}
)


def _dsn(env_var: str) -> str:
    dsn = os.getenv(env_var)
    if not dsn:
        pytest.skip(f"{env_var} не задан — скопируйте .env.example в .env")
    return dsn


@pytest.fixture(scope="function")
def admin_conn(postgres_available):
    with psycopg.connect(_dsn("POSTGRES_DSN")) as conn:
        yield conn


@pytest.fixture(scope="session")
def planner_dsn(postgres_available) -> str:
    return _dsn("AGENT_PLANNER_DSN")


def _column_spec(conn: psycopg.Connection, column: str) -> tuple[str, str | None]:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT is_nullable, column_default FROM information_schema.columns "
            "WHERE table_schema = 'public' AND table_name = 'agent_data_sources' "
            "AND column_name = %s",
            (column,),
        )
        row = cur.fetchone()
    assert row is not None, f"колонка agent_data_sources.{column} отсутствует"
    return row


class TestRegistryColumns:
    def test_conn_ref_is_env_name_with_check(self, admin_conn) -> None:
        nullable, default = _column_spec(admin_conn, "conn_ref")
        assert nullable == "NO"
        assert default is not None and "AGENT_RO_DSN" in default
        with admin_conn.cursor() as cur:
            cur.execute(
                "SELECT conname FROM pg_constraint "
                "WHERE conrelid = 'public.agent_data_sources'::regclass AND contype = 'c'"
            )
            checks = {row[0] for row in cur.fetchall()}
        assert "agent_data_sources_conn_ref_env_name" in checks
        assert "agent_data_sources_schema_name_format" in checks

    def test_schema_name_is_scalar_with_default(self, admin_conn) -> None:
        nullable, default = _column_spec(admin_conn, "schema_name")
        assert nullable == "NO"
        assert default is not None and "public" in default

    def test_seeded_rows_are_clean(self, admin_conn) -> None:
        with admin_conn.cursor() as cur:
            cur.execute("SELECT table_name, conn_ref, schema_name FROM agent_data_sources")
            rows = cur.fetchall()
        assert {row[0] for row in rows} == _SEEDED_TABLES
        refs = {row[1] for row in rows}
        assert refs == {DATA_DSN_FIELD.upper()}, "conn_ref — канал data plane по умолчанию"
        assert {row[2] for row in rows} == {"public"}


class TestNoSecretsInRegistry:
    """Форма записи исключает DSN/пароли: CHECK, а не denylist по текущим строкам."""

    @pytest.fixture()
    def scratch_row(self, admin_conn) -> str:
        table_name = f"registry_check_{uuid.uuid4().hex[:8]}"
        with admin_conn.cursor() as cur:
            cur.execute(
                "INSERT INTO agent_data_sources (table_name, ds_id, protocol) "
                "VALUES (%s, 'pg', 'sql')",
                (table_name,),
            )
        yield table_name
        with admin_conn.cursor() as cur:
            cur.execute("DELETE FROM agent_data_sources WHERE table_name = %s", (table_name,))

    @pytest.mark.parametrize(
        "bad_ref",
        [
            "postgresql://user:secret@host:5432/db",
            "host=db user=u password=secret",
            "agent_ro_dsn",
        ],
        ids=["uri-dsn", "key-value-dsn", "lowercase-name"],
    )
    def test_conn_ref_rejects_non_env_values(self, admin_conn, scratch_row, bad_ref) -> None:
        with pytest.raises(CheckViolation):
            with admin_conn.transaction():
                with admin_conn.cursor() as cur:
                    cur.execute(
                        "UPDATE agent_data_sources SET conn_ref = %s WHERE table_name = %s",
                        (bad_ref, scratch_row),
                    )

    @pytest.mark.parametrize(
        "bad_schema", ["Public", "a;drop", ""], ids=["upper", "inject", "empty"]
    )
    def test_schema_name_rejects_bad_format(self, admin_conn, scratch_row, bad_schema) -> None:
        with pytest.raises(CheckViolation):
            with admin_conn.transaction():
                with admin_conn.cursor() as cur:
                    cur.execute(
                        "UPDATE agent_data_sources SET schema_name = %s WHERE table_name = %s",
                        (bad_schema, scratch_row),
                    )


class TestRegistryIsDeclaration:
    def test_permissions_schema_matches_registry(self, admin_conn) -> None:
        with admin_conn.cursor() as cur:
            cur.execute(
                "SELECT count(*) FROM agent_permissions p "
                "JOIN agent_data_sources s USING (table_name) "
                "WHERE p.schema_name <> s.schema_name"
            )
            assert cur.fetchone()[0] == 0
            cur.execute(
                "SELECT count(DISTINCT p.table_name) FROM agent_permissions p "
                "JOIN agent_data_sources s USING (table_name)"
            )
            assert cur.fetchone()[0] == len(_SEEDED_TABLES)


class TestCatalogUnchanged:
    def test_data_catalog_has_seeded_seven_tables(self, planner_dsn) -> None:
        catalog = PgPermissionStore(planner_dsn).data_catalog()
        assert set(catalog) == _SEEDED_TABLES
        assert PgPermissionStore(planner_dsn).data_catalog(DEFAULT_DS_ID) == catalog

    def test_control_head_is_applied(self, admin_conn) -> None:
        config = Config(str(REPO_ROOT / "alembic.ini"))
        head = ScriptDirectory.from_config(config).get_current_head()
        with admin_conn.cursor() as cur:
            cur.execute("SELECT version_num FROM alembic_version_control")
            assert cur.fetchone()[0] == head
