"""Integration-тесты split-схемы и границ ролей (S11002, ADR-013).

Две независимые истории Alembic: control-объекты (`agent_*`, `query_trace`,
`settings_version`, `auth`) живут в control-БД (`POSTGRES_DSN`), 7 бизнес-таблиц
+ демо-данные + RLS + `agent_ro` — в business-БД (`BUSINESS_POSTGRES_DSN`).
Проверяются: идемпотентность обеих историй, разделение объектов, гранты и RLS,
read-only сессия `agent_ro`, append-only трейса/аудита, триггеры версий,
отсутствие control-грантов на business-объектах. Скипаются без инфры (conftest).
"""

import os
import re
import uuid
from pathlib import Path

import psycopg
import pytest
from psycopg.conninfo import make_conninfo

REPO_ROOT = Path(__file__).resolve().parents[3]

_BUSINESS_BASELINE = (
    REPO_ROOT
    / "src"
    / "migrations"
    / "business"
    / "versions"
    / "20261218_0001_business_baseline.py"
)
_CONTROL_BASELINE = (
    REPO_ROOT / "src" / "migrations" / "control" / "versions" / "20261218_0001_control_baseline.py"
)


def _business_tables_from_migration() -> tuple[str, ...]:
    """SoT списка бизнес-таблиц — business-baseline (S11002); control-история
    бизнес-таблиц не содержит по построению. Сверка с каталогом agent_data_sources
    (ADR-011) — test_catalog_matches_schema_migration."""
    sql = _BUSINESS_BASELINE.read_text(encoding="utf-8")
    return tuple(sorted(set(re.findall(r"CREATE TABLE (\w+) \(", sql))))


# Служебные таблицы control-плоскости (S11002: без бизнес-таблиц).
AGENT_TABLES = (
    "agent_permissions",
    "agent_user_roles",
    "agent_relationships",
    "agent_edge_proposals",
    "agent_data_sources",
    "agent_knowledge",
    "agent_schema_snapshot",
    "settings_version",
    "query_trace",
    "agent_audit",
)

DEMO_COUNTS = {
    "customers": 20,
    "campaigns": 6,
    "products": 30,
    "orders": 400,
    "order_items": 1000,
    "employees": 12,
    "bonuses": 7,
}

_CONTROL_ROLES = (
    "agent_planner",
    "agent_trace",
    "registry_writer",
    "agent_analytics",
    "auth_owner",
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


@pytest.fixture(scope="function")
def business_admin_conn(business_available):
    with psycopg.connect(_dsn("BUSINESS_POSTGRES_DSN")) as conn:
        yield conn


@pytest.fixture(scope="function")
def agent_ro_conn(business_available):
    with psycopg.connect(_dsn("AGENT_RO_DSN")) as conn:
        yield conn


@pytest.fixture(scope="function")
def trace_conn(postgres_available):
    with psycopg.connect(_dsn("AGENT_TRACE_DSN")) as conn:
        yield conn


@pytest.fixture(scope="function")
def writer_conn(postgres_available):
    """Соединение под registry_writer; пустой пароль при поднятой инфре — fail."""
    password = os.getenv("REGISTRY_WRITER_PASSWORD")
    if not password:
        pytest.fail(
            "REGISTRY_WRITER_PASSWORD не задан — скопируйте .env.example в .env: "
            "граница registry_writer не проверяема"
        )
    dsn = make_conninfo(_dsn("POSTGRES_DSN"), user="registry_writer", password=password)
    with psycopg.connect(dsn) as conn:
        yield conn


def test_alembic_upgrade_idempotent(postgres_available, business_available):
    """Обе истории Alembic идемпотентны и имеют независимые таблицы версий."""
    from alembic import command
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    control_cfg = Config(str(REPO_ROOT / "alembic.ini"))
    business_cfg = Config(str(REPO_ROOT / "alembic-business.ini"))
    control_head = ScriptDirectory.from_config(control_cfg).get_current_head()
    business_head = ScriptDirectory.from_config(business_cfg).get_current_head()

    command.upgrade(control_cfg, "head")
    command.upgrade(business_cfg, "head")
    with psycopg.connect(_dsn("POSTGRES_DSN")) as conn:
        (control_after_first,) = conn.execute(
            "SELECT version_num FROM alembic_version_control"
        ).fetchone()
    with psycopg.connect(_dsn("BUSINESS_POSTGRES_DSN")) as conn:
        (business_after_first,) = conn.execute(
            "SELECT version_num FROM alembic_version_business"
        ).fetchone()

    command.upgrade(control_cfg, "head")
    command.upgrade(business_cfg, "head")
    with psycopg.connect(_dsn("POSTGRES_DSN")) as conn:
        (control_after_second,) = conn.execute(
            "SELECT version_num FROM alembic_version_control"
        ).fetchone()
    with psycopg.connect(_dsn("BUSINESS_POSTGRES_DSN")) as conn:
        (business_after_second,) = conn.execute(
            "SELECT version_num FROM alembic_version_business"
        ).fetchone()

    assert control_after_first == control_after_second == control_head
    assert business_after_first == business_after_second == business_head


def test_schema_tables_separated_by_plane(admin_conn, business_admin_conn):
    """Control-БД содержит только control-объекты, business-БД — только 7 таблиц."""
    business_tables = set(_business_tables_from_migration())
    assert len(business_tables) == 7

    with admin_conn.cursor() as cur:
        cur.execute(
            "SELECT table_name FROM information_schema.tables WHERE table_schema = 'public'"
        )
        control_public = {row[0] for row in cur.fetchall()}
        cur.execute("SELECT table_name FROM information_schema.tables WHERE table_schema = 'auth'")
        auth_tables = {row[0] for row in cur.fetchall()}

    for table in AGENT_TABLES:
        assert table in control_public, f"control: отсутствует {table}"
    assert auth_tables == {"auth_users"}
    assert control_public.isdisjoint(business_tables), (
        f"control-БД содержит бизнес-таблицы: {sorted(control_public & business_tables)}"
    )

    with business_admin_conn.cursor() as cur:
        cur.execute(
            "SELECT table_name FROM information_schema.tables WHERE table_schema = 'public'"
        )
        business_public = {row[0] for row in cur.fetchall()}
        cur.execute("SELECT to_regnamespace('auth') IS NULL")
        assert cur.fetchone()[0] is True

    assert business_public - {"alembic_version_business"} == business_tables, (
        f"business-БД содержит лишние объекты: "
        f"{sorted(business_public - {'alembic_version_business'} - business_tables)}"
    )
    assert business_public.isdisjoint(set(AGENT_TABLES))


def test_catalog_matches_schema_migration(admin_conn):
    """Каталог agent_data_sources (control) = бизнес-таблицы business-baseline."""
    with admin_conn.cursor() as cur:
        cur.execute("SELECT table_name FROM agent_data_sources")
        catalog = {row[0] for row in cur.fetchall()}
    assert catalog == set(_business_tables_from_migration()), (
        f"каталог agent_data_sources {sorted(catalog)} ≠ business-baseline "
        f"{sorted(_business_tables_from_migration())}"
    )


def test_catalog_entity_metadata_seeded(admin_conn):
    """0016: display_name/description/aliases засеяны и нормализованы."""
    with admin_conn.cursor() as cur:
        cur.execute(
            "SELECT table_name, display_name, description, aliases "
            "FROM agent_data_sources ORDER BY table_name"
        )
        rows = cur.fetchall()
    by_table = {
        name: (display, description, aliases) for name, display, description, aliases in rows
    }
    assert set(by_table) == set(_business_tables_from_migration())
    for name, (display_name, description, aliases) in by_table.items():
        assert display_name, f"{name}: display_name не засеян"
        assert description, f"{name}: description не засеян"
        assert aliases, f"{name}: aliases не засеяны"
        for alias in aliases:
            assert alias == alias.casefold() and "ё" not in alias
            assert len(alias) >= 3
    flat = [alias for _, _, aliases in by_table.values() for alias in aliases]
    assert len(flat) == len(set(flat)), f"основы алиасов дублируются: {flat}"
    assert {"товар", "клиент"} <= set(flat)


def test_active_view_exists(admin_conn):
    """Вьюха agent_relationships_active отдаёт только active-рёбра (ADR-006 §4.2)."""
    with admin_conn.cursor() as cur:
        cur.execute(
            "SELECT count(*), count(*) FILTER (WHERE status <> 'active') "
            "FROM agent_relationships_active"
        )
        total, non_active = cur.fetchone()
        cur.execute("SELECT count(*) FROM agent_relationships WHERE status = 'active'")
        assert total == cur.fetchone()[0]
    assert non_active == 0


def test_vector_extension_installed(admin_conn):
    with admin_conn.cursor() as cur:
        cur.execute("SELECT 1 FROM pg_extension WHERE extname = 'vector'")
        assert cur.fetchone() is not None, "расширение vector не загружено"


def test_no_dblink_file_fdw(admin_conn, business_admin_conn):
    """dblink/file_fdw не установлены — иначе обход whitelist валидатора."""
    for conn in (admin_conn, business_admin_conn):
        with conn.cursor() as cur:
            cur.execute("SELECT extname FROM pg_extension WHERE extname IN ('dblink', 'file_fdw')")
            assert cur.fetchall() == []


def test_settings_version_bumped_by_triggers(admin_conn):
    """Любое изменение настроек инкрементирует счётчик (NFR-5, ADR-005 §4)."""
    with admin_conn.cursor() as cur:
        cur.execute("SELECT version FROM settings_version WHERE name = 'permissions'")
        (before,) = cur.fetchone()
        cur.execute(
            "INSERT INTO agent_permissions (role, table_name, columns, updated_by) "
            "VALUES ('__test_role__', '__test_table__', '*', 'test')"
        )
        cur.execute("SELECT version FROM settings_version WHERE name = 'permissions'")
        assert cur.fetchone()[0] == before + 1
        cur.execute(
            "DELETE FROM agent_permissions WHERE role = '__test_role__' "
            "AND table_name = '__test_table__'"
        )
        cur.execute("SELECT version FROM settings_version WHERE name = 'permissions'")
        assert cur.fetchone()[0] == before + 2
    admin_conn.rollback()


def _expect_denied(conn: psycopg.Connection, cur: psycopg.Cursor, sql: str) -> None:
    """Ожидаемый отказ прав (SQLSTATE 42501) + откат: отказ абортит транзакцию."""
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        cur.execute(sql)  # noqa: S608 — SQL только из фиксированных списков в тестах
        cur.fetchall()
    conn.rollback()


def test_agent_ro_reads_business_only(agent_ro_conn):
    """agent_ro: SELECT бизнес-таблиц ок (RLS по scope); control-объектов нет в БД."""
    with agent_ro_conn.cursor() as cur:
        cur.execute("SET LOCAL app.user_id = 'it-infra'")
        cur.execute("SET LOCAL app.allowed_tables = 'orders'")
        cur.execute("SELECT count(*) FROM orders")
        assert cur.fetchone()[0] == DEMO_COUNTS["orders"]
        cur.execute("SELECT count(*) FROM customers")
        assert cur.fetchone()[0] == 0
        # Control-объектов в business-БД нет вовсе (split по построению).
        cur.execute(
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema = 'public' AND table_name = ANY(%s)",
            (list(AGENT_TABLES),),
        )
        assert cur.fetchall() == []
        cur.execute(
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema = 'public' AND table_name = %s",
            ("customers",),
        )
        assert cur.fetchall() == [("customers",)]


def test_auth_schema_closed_to_agent_roles(admin_conn, business_admin_conn):
    """Схема auth живёт в control и закрыта для всех агентных ролей."""
    roles = ("agent_planner", "agent_trace", "registry_writer", "agent_analytics")
    with admin_conn.cursor() as cur:
        cur.execute("SELECT has_table_privilege('auth_owner', 'auth.auth_users', 'SELECT')")
        assert cur.fetchone()[0] is True
        cur.execute(
            "SELECT rolname, has_schema_privilege(rolname, 'auth', 'USAGE') "
            "FROM pg_roles WHERE rolname = ANY(%s)",
            (list(roles),),
        )
        assert dict(cur.fetchall()) == dict.fromkeys(roles, False)
        for role in _CONTROL_ROLES:
            cur.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,))
            assert cur.fetchone() is not None, f"control-роль {role} не создана"
    with admin_conn.cursor() as cur:
        cur.execute("SET LOCAL ROLE agent_planner")
        _expect_denied(admin_conn, cur, "SELECT password_hash FROM auth.auth_users")
    # В business-БД схемы auth нет вовсе.
    with business_admin_conn.cursor() as cur:
        cur.execute("SELECT to_regnamespace('auth') IS NULL")
        assert cur.fetchone()[0] is True


def test_business_tables_rls_single_allowed_tables_policy(business_admin_conn):
    """7 бизнес-таблиц под RLS, ровно одна политика agent_ro_allowed_tables."""
    tables = _business_tables_from_migration()
    assert len(tables) == 7, f"ожидались 7 бизнес-таблиц, найдено {tables}"
    with business_admin_conn.cursor() as cur:
        cur.execute(
            "SELECT relname, relrowsecurity FROM pg_class WHERE relname = ANY(%s)",
            (list(tables),),
        )
        flags = dict(cur.fetchall())
        assert flags == {table: True for table in tables}, "ENABLE RLS не на всех таблицах"
        cur.execute(
            "SELECT tablename, policyname, cmd, roles FROM pg_policies "
            "WHERE schemaname = 'public' AND tablename = ANY(%s)",
            (list(tables),),
        )
        policies = cur.fetchall()
    by_table: dict[str, list[tuple[str, str, list[str]]]] = {table: [] for table in tables}
    for tablename, policyname, cmd, roles in policies:
        by_table[tablename].append((policyname, cmd, roles))
    for table in tables:
        assert len(by_table[table]) == 1, f"{table}: ожидалась ровно одна политика"
        policyname, cmd, roles = by_table[table][0]
        assert policyname == "agent_ro_allowed_tables"
        assert cmd == "SELECT"
        assert roles == ["agent_ro"]
        assert policyname != "agent_ro_requires_user_id"


def test_control_roles_have_no_business_grants(business_admin_conn):
    """Control-роли не имеют грантов на business-объекты (split-кластеры)."""
    tables = _business_tables_from_migration()
    with business_admin_conn.cursor() as cur:
        cur.execute("SELECT current_user")
        owner = cur.fetchone()[0]
        cur.execute(
            "SELECT DISTINCT grantee FROM information_schema.role_table_grants "
            "WHERE table_schema = 'public' AND table_name = ANY(%s)",
            (list(tables),),
        )
        grantees = {row[0] for row in cur.fetchall()}
        assert "agent_ro" in grantees
        assert grantees.isdisjoint(set(_CONTROL_ROLES)), (
            f"control-роли получили гранты в business-БД: {sorted(grantees & set(_CONTROL_ROLES))}"
        )
        assert grantees <= {owner, "agent_ro"}, f"лишние grantees в business: {sorted(grantees)}"
        cur.execute(
            "SELECT rolname FROM pg_roles WHERE rolname = ANY(%s)",
            (list(_CONTROL_ROLES),),
        )
        # В отдельном кластере control-ролей нет; если роль осталась от старого
        # тома, грантов на business-объекты у неё всё равно нет (проверено выше).
        assert cur.fetchall() == []


def test_agent_ro_read_only_session(agent_ro_conn):
    """agent_ro: INSERT/CREATE отклонены на уровне сессии (read-only — рубеж 5)."""
    with agent_ro_conn.cursor() as cur:
        for sql in (
            "INSERT INTO customers (name, country) VALUES ('x', 'RU')",
            "CREATE TABLE __ro_test__ (id int)",
        ):
            with pytest.raises(
                (psycopg.errors.ReadOnlySqlTransaction, psycopg.errors.InsufficientPrivilege)
            ):
                cur.execute(sql)
            agent_ro_conn.rollback()


def test_agent_ro_cannot_set_config(agent_ro_conn):
    """0012: set_config отозван у PUBLIC/agent_ro — GUC рубежа не подделать."""
    with agent_ro_conn.cursor() as cur:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            cur.execute("SELECT set_config('app.allowed_tables', 'employees', true)")
        agent_ro_conn.rollback()


def test_agent_trace_insert_only(trace_conn):
    """agent_trace: INSERT в query_trace ок; SELECT/UPDATE/DELETE не выдаются."""
    with trace_conn.cursor() as cur:
        cur.execute(
            "INSERT INTO query_trace (trace_id, user_id, question, status) "
            "VALUES (%s, 'u_test', 'тестовый прогон', 'ok')",
            (str(uuid.uuid4()),),
        )
        trace_conn.rollback()
        for denied_sql in (
            "SELECT * FROM query_trace LIMIT 1",
            "UPDATE query_trace SET status = 'fail'",
            "DELETE FROM query_trace",
        ):
            with pytest.raises(
                (psycopg.errors.InsufficientPrivilege, psycopg.errors.RaiseException)
            ):
                cur.execute(denied_sql)
                cur.fetchall()
            trace_conn.rollback()


def test_registry_writer_no_delete(writer_conn):
    """registry_writer: UPDATE ребра ок, DELETE запрещён — устаревание вместо удаления."""
    with writer_conn.cursor() as cur:
        cur.execute("UPDATE agent_relationships SET usage_notes = 'touch'")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            cur.execute("DELETE FROM agent_relationships WHERE edge_id = 'e_customers_orders'")
        writer_conn.rollback()


def test_bump_not_hijacked_by_temp_table(admin_conn):
    """SECURITY DEFINER bump пишет в public.settings_version, а не в temp-двойник."""
    with admin_conn.cursor() as cur:
        cur.execute("SELECT version FROM public.settings_version WHERE name = 'relationships'")
        (before,) = cur.fetchone()
        cur.execute("CREATE TEMP TABLE settings_version (name text PRIMARY KEY, version bigint)")
        cur.execute("UPDATE agent_relationships SET usage_notes = 'touch'")
        cur.execute("SELECT version FROM public.settings_version WHERE name = 'relationships'")
        assert cur.fetchone()[0] == before + 1, "bump ушёл в temp-двойник (NFR-5)"
        cur.execute("SELECT count(*) FROM settings_version")
        assert cur.fetchone()[0] == 0
    admin_conn.rollback()


def test_demo_data_traps(business_admin_conn):
    """Ловушки данных на месте: NULL campaign_id, не все премированы."""
    with business_admin_conn.cursor() as cur:
        for table, expected in DEMO_COUNTS.items():
            cur.execute(f"SELECT count(*) FROM {table}")  # noqa: S608 — имя из фиксированного списка
            assert cur.fetchone()[0] == expected, f"{table}: объём демо-данных изменился"
        cur.execute("SELECT count(*) FROM orders WHERE campaign_id IS NULL")
        assert cur.fetchone()[0] >= 30, "ловушка INNER JOIN потеряна (campaign_id NULL < 30)"
        cur.execute(
            "SELECT count(*) FROM employees e LEFT JOIN bonuses b ON b.employee_id = e.employee_id "
            "WHERE b.bonus_id IS NULL"
        )
        assert cur.fetchone()[0] >= 5, "ловушка LEFT JOIN потеряна (все премированы)"
        cur.execute(
            "SELECT count(*) FROM orders o WHERE o.total <> "
            "(SELECT COALESCE(SUM(oi.quantity * oi.unit_price), 0) "
            "FROM order_items oi WHERE oi.order_id = o.order_id)"
        )
        assert cur.fetchone()[0] == 0, "orders.total не сходится с позициями"


def test_neo4j_bolt_auth(neo4j_available):
    """Neo4j отвечает по bolt, аутентификация по NEO4J_PASSWORD из .env."""
    from neo4j import GraphDatabase
    from neo4j.exceptions import AuthError, ServiceUnavailable

    uri = os.getenv("NEO4J_URI", "bolt://127.0.0.1:7687")
    user = os.getenv("NEO4J_USER", "neo4j")
    password = os.getenv("NEO4J_PASSWORD")
    if not password:
        pytest.skip("NEO4J_PASSWORD не задан — скопируйте .env.example в .env")
    driver = GraphDatabase.driver(uri, auth=(user, password))
    try:
        driver.verify_connectivity()
    except AuthError:
        pytest.fail("Neo4j отклонил креды из .env — проверьте NEO4J_PASSWORD")
    except ServiceUnavailable:
        pytest.skip("Neo4j bolt не поднялся — make infra-up")
    finally:
        driver.close()


def test_control_baseline_has_no_business_create_table() -> None:
    """Статический инвариант: control baseline не содержит CREATE TABLE бизнес-таблиц."""
    text = _CONTROL_BASELINE.read_text(encoding="utf-8")
    created = set(re.findall(r"CREATE TABLE (\w+) \(", text))
    assert created.isdisjoint(set(_business_tables_from_migration()))
    assert {"agent_knowledge", "query_trace", "agent_audit"} <= created
