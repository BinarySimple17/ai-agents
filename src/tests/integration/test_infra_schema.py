"""Integration-тесты схемы v1.5 (+ миграция 006 S06: agent_knowledge) — S02_session.md.

Пункты behavior feat-002: идемпотентность alembic; состав таблиц v1.5; расширение
vector; границы ролей (agent_ro read-only whitelist, agent_trace INSERT-only,
registry_writer без DELETE); триггеры settings_version; вьюха active;
dblink/file_fdw не установлены; Neo4j по bolt с паролем из .env.
Скипаются без инфры с понятной причиной (conftest).
"""

import os
import re
import uuid
from pathlib import Path

import psycopg
import pytest

from tests.unit.test_role_planes import CONTROL_ROLES_AUTH_BOUNDARY

REPO_ROOT = Path(__file__).resolve().parents[3]


def _business_tables_from_migration() -> tuple[str, ...]:
    """BL-009 M1 (S26): локальная константа BUSINESS_TABLES устранена — дубль
    дрейфует молча при добавлении таблицы. SoT: живая business-история (S73:
    `src/migrations/business/` — только 7 бизнес-таблиц; legacy 0001 заморожена
    и не пополняется); сверка с каталогом `agent_data_sources` (ADR-011) —
    test_catalog_matches_schema_migration."""
    sql = (
        REPO_ROOT
        / "src"
        / "migrations"
        / "business"
        / "versions"
        / "20261206_0001_business_baseline.py"
    ).read_text(encoding="utf-8")
    all_tables = set(re.findall(r"CREATE TABLE (\w+) \(", sql))
    business = (
        all_tables
        - {t for t in all_tables if t.startswith("agent_")}
        - {
            "settings_version",
            "query_trace",
        }
    )
    return tuple(sorted(business))


AGENT_TABLES = (
    "agent_permissions",
    "agent_user_roles",
    "agent_relationships",
    "agent_edge_proposals",
    "agent_data_sources",
    "agent_knowledge",  # векторная память знаний (S06, feat-006)
    "agent_source_snapshots",  # снимок каталога источника (S77, BL-067 2.1)
    "agent_source_tables",
    "agent_source_columns",
    "agent_source_constraints",
    "agent_source_descriptions",
    "agent_source_suppressions",  # политика подавления комментариев (S90, BL-101)
    "agent_fk_candidates",  # очередь FK-кандидатов (S79, BL-067 2.4)
    "agent_fk_candidate_evidence",  # evidence CI-проб очереди (S90, BL-105)
    "settings_version",
    "query_trace",
    "agent_audit",
)

# Демо-объёмы — зафиксированы в S02_session.md (Task 4, FIX-007):
# order_items = 1000 (1–4 позиции на заказ: Σ(1 + order_id % 4) по 400 заказам)
DEMO_COUNTS = {
    "customers": 20,
    "campaigns": 6,
    "products": 30,
    "orders": 400,
    "order_items": 1000,
    "employees": 12,
    "bonuses": 7,
}


def _dsn(env_var: str) -> str:
    dsn = os.getenv(env_var)
    if not dsn:
        pytest.skip(f"{env_var} не задан — скопируйте .env.example в .env")
    return dsn


def _required_dsn(env_var: str) -> str:
    """Обязательный канал карты DSN: отсутствие — fail, не skip (canon-check S72 R4)."""
    dsn = os.getenv(env_var)
    if not dsn:
        pytest.fail(f"{env_var} не задан — скопируйте .env.example в .env")
    return dsn


@pytest.fixture(scope="function")
def admin_conn(postgres_available):
    with psycopg.connect(_dsn("POSTGRES_DSN")) as conn:
        yield conn


@pytest.fixture(scope="function")
def agent_ro_conn(postgres_available):
    with psycopg.connect(_dsn("AGENT_RO_DSN")) as conn:
        yield conn


@pytest.fixture(scope="function")
def trace_conn(postgres_available):
    with psycopg.connect(_dsn("AGENT_TRACE_DSN")) as conn:
        yield conn


@pytest.fixture(scope="function")
def business_admin_conn(postgres_available, topology):
    """Владелец бизнес-схемы (S75): single — control-PG, split — business-PG."""
    dsn = _required_dsn("BUSINESS_POSTGRES_DSN") if topology == "split" else _dsn("POSTGRES_DSN")
    with psycopg.connect(dsn) as conn:
        yield conn


@pytest.fixture(scope="function")
def writer_conn(postgres_available):
    """Соединение под `registry_writer`: канал продукта (S84) или сборка кред.

    S84/BL-067 3.2 добавил контрольный канал `REGISTRY_WRITER_DSN` (активация
    рёбер); тест использует его, когда он задан. Legacy-сборка `make_conninfo`
    оставлена для стендов со старым `.env` без ключа: объекты реестра — control
    plane, endpoint базы `POSTGRES_DSN` верен в обеих топологиях (single/split).

    Пустой пароль при поднятой инфре — явный fail, а не skip: иначе зелёная
    верификация не отличает «граница проверена» от «границы пропущена» (ревью Minor-4).
    """
    from psycopg.conninfo import make_conninfo

    channel = os.getenv("REGISTRY_WRITER_DSN", "").strip()
    if channel:
        with psycopg.connect(channel) as conn:
            yield conn
        return
    password = os.getenv("REGISTRY_WRITER_PASSWORD")
    if not password:
        pytest.fail(
            "REGISTRY_WRITER_DSN/REGISTRY_WRITER_PASSWORD не заданы — скопируйте "
            ".env.example в .env: граница registry_writer не проверяема"
        )
    dsn = make_conninfo(_dsn("POSTGRES_DSN"), user="registry_writer", password=password)
    with psycopg.connect(dsn) as conn:
        yield conn


def test_alembic_histories_idempotent(postgres_available, topology):
    """Две истории Alembic (S73/BL-067 1.3): единый вход идемпотентен, версии —
    в собственных таблицах (`alembic_version_control` / `alembic_version_business`).

    Прогон — через `apps.db_migrate.migrate` (review I-3): на ещё не
    сконвертированном legacy-томе он сделает stamp; прямой `upgrade head`
    исполнил бы baseline-DDL поверх существующих объектов (`DuplicateTable`) и
    ломал restartability `./init.sh` до ручного `make infra-migrate`.
    """
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    from apps.db_migrate import SplitTopologyMismatch, migrate

    if topology == "split":
        # R5 S75: единый вход двух историй на один DSN запрещён — split мигрирует
        # scripts/migrate-split.sh; здесь пин guard'а и head'ов на двух инстансах.
        with pytest.raises(SplitTopologyMismatch):
            migrate()
        business_dsn = _required_dsn("BUSINESS_POSTGRES_DSN")
        for config_name, dsn in (
            ("alembic.ini", _dsn("POSTGRES_DSN")),
            ("alembic-business.ini", business_dsn),
        ):
            cfg = Config(str(REPO_ROOT / config_name))
            version_table = cfg.get_main_option("version_table")
            head = ScriptDirectory.from_config(cfg).get_current_head()
            with psycopg.connect(dsn) as conn, conn.cursor() as cur:
                cur.execute(f"SELECT version_num FROM {version_table}")  # noqa: S608
                (version,) = cur.fetchone()
            assert version == head, f"{config_name}: {version} != head {head} на своём PG"
        return

    # BL-095(6): `migrate()` поднимает обе истории одним вызовом — цикл по ini
    # гонял его четырежды. Версии читаем тем же DSN-входом, что и `migrate`
    # (resolve_dsn предпочитает ALEMBIC_DSN — читать из POSTGRES_DSN значило бы
    # проверять не тот инстанс).
    from apps.db_migrate import resolve_dsn

    heads = {}
    for config_name in ("alembic.ini", "alembic-business.ini"):
        cfg = Config(str(REPO_ROOT / config_name))
        version_table = cfg.get_main_option("version_table")
        assert version_table, f"{config_name}: не задан [alembic] version_table (R1)"
        heads[config_name] = (version_table, ScriptDirectory.from_config(cfg).get_current_head())

    def _version_from(dsn: str, table: str) -> str:
        with psycopg.connect(dsn) as conn, conn.cursor() as cur:
            cur.execute(f"SELECT version_num FROM {table}")  # noqa: S608 — имя из ini
            (version,) = cur.fetchone()
        return version

    migrate()
    dsn = resolve_dsn()
    for config_name, (table, head) in heads.items():
        assert _version_from(dsn, table) == head, f"{config_name}: версия не head после прогона"

    migrate()
    for config_name, (table, head) in heads.items():
        assert _version_from(dsn, table) == head, f"{config_name}: единый вход не идемпотентен"


def test_schema_tables_exist(admin_conn, business_admin_conn):
    """Таблицы обеих плоскостей: 15 служебных на control, 7 бизнес — на data plane.

    single: обе группы на одном PG; split: контроль — control-PG, бизнес —
    business-PG (S75; разделение проверяется фактом разных DSN).
    """
    with admin_conn.cursor() as cur:
        cur.execute(
            "SELECT table_name FROM information_schema.tables WHERE table_schema = 'public'"
        )
        control_tables = {row[0] for row in cur.fetchall()}
    with business_admin_conn.cursor() as cur:
        cur.execute(
            "SELECT table_name FROM information_schema.tables WHERE table_schema = 'public'"
        )
        business_tables = {row[0] for row in cur.fetchall()}
    for table in AGENT_TABLES:
        assert table in control_tables, f"control-таблица {table} отсутствует"
    for table in _business_tables_from_migration():
        assert table in business_tables, f"бизнес-таблица {table} отсутствует"


def test_split_planes_are_separate_instances(admin_conn, business_admin_conn, topology):
    """R1/R2 S75 sentinel: разделение — факт разных кластеров, не только DSN.

    `system_identifier` различает кластеры: подмена «оба DSN на один PG» (тогда
    split-набор зеленел бы на co-located копии) ловится здесь. Отсутствие
    бизнес-таблиц на control не проверяется: переходный control-том работал в
    single и может хранить остатки (ADR-013 §4a; их снимает cutover/волна 2).
    """
    if topology != "split":
        pytest.skip("split-only: single — сознательно co-located (ADR-013 §4a.1)")
    with admin_conn.cursor() as cur:
        cur.execute("SELECT system_identifier FROM pg_control_system()")
        control_identifier = cur.fetchone()[0]
        cur.execute("SELECT to_regclass('public.agent_permissions') IS NOT NULL")
        assert cur.fetchone()[0] is True, "control-PG должен содержать служебные таблицы"
    with business_admin_conn.cursor() as cur:
        cur.execute("SELECT system_identifier FROM pg_control_system()")
        business_identifier = cur.fetchone()[0]
        cur.execute("SELECT to_regclass('public.orders') IS NOT NULL")
        assert cur.fetchone()[0] is True, "business-PG должен содержать бизнес-таблицы"
    assert control_identifier != business_identifier, (
        "split-проба ходит в один кластер — data plane не отделён"
    )


def test_catalog_matches_schema_migration(admin_conn):
    """BL-009 M1 (S26): SoT списка бизнес-таблиц — каталог agent_data_sources
    (ADR-011): строки каталога = бизнес-таблицы миграции 0001. Расхождение
    означает: таблица есть в схеме, но индексатор её молча не увидит (или наоборот)."""
    with admin_conn.cursor() as cur:
        cur.execute("SELECT table_name FROM agent_data_sources")
        catalog = {row[0] for row in cur.fetchall()}
    assert catalog == set(_business_tables_from_migration()), (
        f"каталог agent_data_sources {sorted(catalog)} ≠ CREATE TABLE миграции 0001 "
        f"{list(_business_tables_from_migration())} — засейте каталог синхронно со схемой"
    )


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


def test_vector_extension_installed(admin_conn, business_admin_conn, topology):
    with admin_conn.cursor() as cur:
        cur.execute("SELECT 1 FROM pg_extension WHERE extname = 'vector'")
        assert cur.fetchone() is not None, "расширение vector не загружено"
    if topology == "split":
        # R2 S75: business-PG — vanilla postgres:17, pgvector там не нужен и
        # не должен появиться (бизнес-история его не создаёт).
        with business_admin_conn.cursor() as cur:
            cur.execute("SELECT 1 FROM pg_extension WHERE extname = 'vector'")
            assert cur.fetchone() is None, "business-PG не должен нести pgvector (split)"


def test_no_dblink_file_fdw(admin_conn, business_admin_conn):
    """dblink/file_fdw не установлены — иначе обход whitelist валидатора (security §2.1)."""
    for conn in (admin_conn, business_admin_conn):
        with conn.cursor() as cur:
            cur.execute("SELECT extname FROM pg_extension WHERE extname IN ('dblink', 'file_fdw')")
            assert cur.fetchall() == []


def test_settings_version_bumped_by_triggers(admin_conn):
    """Любое изменение настроек инкрементирует счётчик (INSERT/DELETE — NFR-5, ADR-005 §4)."""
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
    """Ожидаемый отказ прав (SQLSTATE 42501) + откат: отказ абортит транзакцию,
    без rollback следующий стейтмент упал бы InFailedSqlTransaction."""
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        cur.execute(sql)  # noqa: S608 — SQL только из фиксированных списков в тестах
        cur.fetchall()
    conn.rollback()


def test_agent_ro_reads_business_only(agent_ro_conn, topology):
    """agent_ro: SELECT бизнес-таблиц ок (в скоупе прав); query_trace/agent_* нечитаемы.

    0011 (S35): RLS по списку `app.allowed_tables` — выставляем identity и скоуп
    прогона; таблица вне списка возвращает 0 строк даже с грантом (граница прав).
    split (S75): служебные таблицы живут на control-PG — для agent_ro их не
    существует (UndefinedTable), доступ тоже закрыт, граница сильнее грантовой.
    """
    with agent_ro_conn.cursor() as cur:
        # SET LOCAL (не set_config: EXECUTE отозван миграцией 0012 — C1 S35)
        cur.execute("SET LOCAL app.user_id = 'it-infra'")
        cur.execute("SET LOCAL app.allowed_tables = 'orders'")
        cur.execute("SELECT count(*) FROM orders")
        assert cur.fetchone()[0] == DEMO_COUNTS["orders"]
        # таблица в грантах 0002, но не в скоупе прогона → 0 строк (RLS 0011)
        cur.execute("SELECT count(*) FROM customers")
        assert cur.fetchone()[0] == 0
        for denied in ("query_trace", "agent_permissions", "agent_audit", "agent_relationships"):
            if topology == "split":
                with pytest.raises(
                    (psycopg.errors.InsufficientPrivilege, psycopg.errors.UndefinedTable)
                ):
                    cur.execute(f"SELECT * FROM {denied} LIMIT 1")  # noqa: S608
                    cur.fetchall()
                agent_ro_conn.rollback()
            else:
                _expect_denied(agent_ro_conn, cur, f"SELECT * FROM {denied} LIMIT 1")


@pytest.fixture()
def ci_probe_conn(postgres_available):
    """Канал CI-проб (S83/R3): отдельная роль agent_ci_probe; без DSN — скип."""
    dsn = os.environ.get("AGENT_CI_DSN", "").strip()
    if not dsn:
        pytest.skip("AGENT_CI_DSN не задан — роль CI-проб не собрана (S83)")
    try:
        with psycopg.connect(dsn) as conn:
            yield conn
    except psycopg.OperationalError as exc:
        pytest.skip(f"роль agent_ci_probe недоступна ({exc.__class__.__name__}) — infra/migrate?")


def test_ci_probe_role_is_read_only_business_only(ci_probe_conn, topology):
    """biz_0003 (S83/R3): роль проб читает бизнес-данные, но не пишет и не видит control.

    Пробы — данные источника вне пользовательского запроса, поэтому у роли свой
    read-only дефолт и RLS `USING (true)`; реестр/права/трейс ей недоступны.
    """
    with ci_probe_conn.cursor() as cur:
        cur.execute("SELECT count(*) FROM orders")
        assert cur.fetchone()[0] == DEMO_COUNTS["orders"]
        with pytest.raises(psycopg.errors.ReadOnlySqlTransaction):
            cur.execute("INSERT INTO customers (name) VALUES ('ci-probe')")
        ci_probe_conn.rollback()
        for denied in ("query_trace", "agent_permissions", "agent_relationships"):
            if topology == "split":
                with pytest.raises(
                    (psycopg.errors.InsufficientPrivilege, psycopg.errors.UndefinedTable)
                ):
                    cur.execute(f"SELECT * FROM {denied} LIMIT 1")  # noqa: S608
                    cur.fetchall()
                ci_probe_conn.rollback()
            else:
                _expect_denied(ci_probe_conn, cur, f"SELECT * FROM {denied} LIMIT 1")


def test_auth_schema_closed_to_agent_roles(admin_conn, agent_ro_conn, topology):
    """S53/0014 (ADR-005): схема `auth` с паролями закрыта для всех агентных ролей.

    Положительный контроль под владельцем — иначе 42501 мог бы означать «схемы
    нет»; `has_schema_privilege` подтверждает отсутствие USAGE у остальных ролей.
    """
    # Роли проверяются на том инстансе, где они существуют (review I-1 S75):
    # agent_ro создаёт business-история; в split-прогоне гейта он может остаться
    # на control как остаток single-истории (штатно, ADR-013 §4a), поэтому здесь
    # на control проверяются только control-роли, а граница agent_ro — на business
    # (to_regnamespace('auth') IS NULL ниже) и в single-ноге. Список — из единого
    # source of truth unit-пина (review M-2).
    control_roles = CONTROL_ROLES_AUTH_BOUNDARY
    roles = ("agent_ro", *control_roles) if topology == "single" else control_roles
    with admin_conn.cursor() as cur:
        # Положительный контроль владельца схемы (иначе «нет прав» могло бы
        # означать «схемы нет»): привилегия SELECT на таблицу паролей есть.
        cur.execute("SELECT has_table_privilege('auth_owner', 'auth.auth_users', 'SELECT')")
        assert cur.fetchone()[0] is True
        cur.execute(
            "SELECT rolname, has_schema_privilege(rolname, 'auth', 'USAGE') "
            "FROM pg_roles WHERE rolname = ANY(%s)",
            (list(roles),),
        )
        assert dict(cur.fetchall()) == dict.fromkeys(roles, False)

    if topology == "split":
        # agent_ro в split живёт на business-PG: схемы auth там нет вовсе —
        # граница сильнее грантовой (Отдельный инстанс, S75/R2).
        with agent_ro_conn.cursor() as cur:
            cur.execute("SELECT to_regnamespace('auth') IS NULL")
            assert cur.fetchone()[0] is True, "auth-схема не должна существовать на business-PG"
    else:
        with agent_ro_conn.cursor() as cur:
            _expect_denied(agent_ro_conn, cur, "SELECT password_hash FROM auth.auth_users")
    # Второй агентный канал прав — planner: тот же отказ (SET LOCAL ROLE в транзакции)
    with admin_conn.cursor() as cur:
        cur.execute("SET LOCAL ROLE agent_planner")
        _expect_denied(admin_conn, cur, "SELECT password_hash FROM auth.auth_users")


def test_business_tables_rls_policies(business_admin_conn):
    """0011 (S35) + biz_0003 (S83): 7 бизнес-таблиц под RLS; ровно две политики —
    `agent_ro_allowed_tables` (исполнитель, fail-closed по `app.user_id`) и
    `agent_ci_allowed_tables` (роль CI-проб, USING true); политики 0004
    `agent_ro_requires_user_id` нет (PERMISSIVE-политика расширила бы доступ через ИЛИ).
    """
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
    expected = {
        "agent_ro_allowed_tables": ["agent_ro"],
        "agent_ci_allowed_tables": ["agent_ci_probe"],
    }
    for table in tables:
        assert len(by_table[table]) == 2, f"{table}: ожидались две политики"
        got = {name: (cmd, roles) for name, cmd, roles in by_table[table]}
        assert set(got) == set(expected), f"{table}: {sorted(got)}"
        for policyname, expected_roles in expected.items():
            cmd, roles = got[policyname]
            assert cmd == "SELECT"
            assert roles == expected_roles
        assert "agent_ro_requires_user_id" not in got


def test_planner_business_grants_revoked(business_admin_conn):
    """S81/R3 (business-ревизия 2.6): SELECT планёра на 7 бизнес-таблицах отозван.

    До 2.6 грант был нужен live-каталогу; после — runtime читает снимок control
    plane, интроспекция ingest идёт под ролью исполнителя `agent_ro`. Роль
    `agent_planner` на business сохраняет USAGE (в single это planner кластера),
    но бизнес-таблицы ей больше не видны; `information_schema.columns` под
    `agent_ro` остаётся читаемым (RLS фильтрует строки, не метаданные).
    """
    with business_admin_conn.cursor() as cur:
        for table in _business_tables_from_migration():
            allowed = cur.execute(
                "SELECT has_table_privilege('agent_planner', %s, 'SELECT')", (table,)
            ).fetchone()[0]
            assert allowed is False, f"planner SELECT на {table} должен быть отозван (S81/R3)"
        assert (
            cur.execute("SELECT has_table_privilege('agent_ro', 'orders', 'SELECT')").fetchone()[0]
            is True
        )
        # Инвариант миграции: отозван только SELECT таблиц — USAGE схемы у роли остаётся.
        assert (
            cur.execute(
                "SELECT has_schema_privilege('agent_planner', 'public', 'USAGE')"
            ).fetchone()[0]
            is True
        ), "planner сохраняет USAGE на public (S81/R3): отозван только SELECT бизнес-таблиц"
    # Метаданные под ролью исполнителя (на ней же строится снимок ingest).
    with business_admin_conn.transaction():
        business_admin_conn.execute("SET LOCAL ROLE agent_ro")
        columns = business_admin_conn.execute(
            "SELECT count(*) FROM information_schema.columns WHERE table_name = 'orders'"
        ).fetchone()[0]
    assert columns > 0, "information_schema.columns под agent_ro обязан остаться читаемым"


def test_agent_ro_read_only_session(agent_ro_conn):
    """agent_ro: INSERT/CREATE отклонены на уровне сессии (read-only — рубеж 5 ADR-005)."""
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


def test_agent_trace_insert_only(trace_conn):
    """agent_trace: INSERT в query_trace ок; SELECT/UPDATE/DELETE не выдаются (security §2.2)."""
    with trace_conn.cursor() as cur:
        cur.execute(
            "INSERT INTO query_trace (trace_id, user_id, question, status) "
            "VALUES (%s, 'u_test', 'тестовый прогон', 'ok')",
            (str(uuid.uuid4()),),
        )
        trace_conn.rollback()  # тестовые данные не оставляем (append-only таблица)
        for denied_sql in (
            "SELECT * FROM query_trace LIMIT 1",
            "UPDATE query_trace SET status = 'fail'",
            "DELETE FROM query_trace",
        ):
            # грант отсутствует (42501); если выдадут позже — сработает триггер (P0001
            # → RaiseException, который наследует ProgrammingError — ревью Minor-1)
            with pytest.raises(
                (psycopg.errors.InsufficientPrivilege, psycopg.errors.RaiseException)
            ):
                cur.execute(denied_sql)
                cur.fetchall()
            trace_conn.rollback()


def test_registry_writer_no_delete(writer_conn):
    """registry_writer: UPDATE ребра ок, DELETE запрещён — устаревание вместо удаления."""
    with writer_conn.cursor() as cur:
        # UPDATE без чтения колонок: WHERE/SET x = x требуют ещё и SELECT
        # (грант-семантика PostgreSQL), которого у writer нет — минимальный грант.
        # Без WHERE, с откатом: тест проверяет только UPDATE-грант.
        cur.execute("UPDATE agent_relationships SET usage_notes = 'touch'")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            cur.execute("DELETE FROM agent_relationships WHERE edge_id = 'e_customers_orders'")
        writer_conn.rollback()


def test_bump_not_hijacked_by_temp_table(admin_conn):
    """SECURITY DEFINER bump пишет в public.settings_version, а не в temp-двойник
    сессии (ревью Important-1: pg_temp резолвится раньше public — иначе обходится
    инвариант NFR-5). Один транзакционный проход под админом: до/после/откат —
    функцию исполняет definer, caller-привилегии на разрешение имён не влияют."""
    with admin_conn.cursor() as cur:
        cur.execute("SELECT version FROM public.settings_version WHERE name = 'relationships'")
        (before,) = cur.fetchone()
        cur.execute("CREATE TEMP TABLE settings_version (name text PRIMARY KEY, version bigint)")
        cur.execute("UPDATE agent_relationships SET usage_notes = 'touch'")
        # реальный счётчик инкрементирован…
        cur.execute("SELECT version FROM public.settings_version WHERE name = 'relationships'")
        assert cur.fetchone()[0] == before + 1, (
            "bump ушёл в temp-двойник — счётчик версий обходится (NFR-5)"
        )
        # …а temp-двойник пуст (запись не перехвачена)
        cur.execute("SELECT count(*) FROM settings_version")
        assert cur.fetchone()[0] == 0
    admin_conn.rollback()  # UPDATE + bump откатываются — демо-данные не тронуты


def test_demo_data_traps(business_admin_conn):
    """Ловушки данных на месте: NULL campaign_id, не все премированы (er-data-model)."""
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
        assert cur.fetchone()[0] == 0, "orders.total не сходится с позициями (ревью Minor-9)"


def test_neo4j_bolt_auth(neo4j_available):
    """Neo4j отвечает по bolt, аутентификация по NEO4J_PASSWORD из .env (behavior feat-002)."""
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


def test_migration_0010_downgrade_survives_noise_rows(postgres_available):
    """C1 ревью S26 (регресс): DOWNGRADE_SQL отрабатывает при живых noise-строках.

    ADD CONSTRAINT валидирует существующие строки — до фикса downgrade на корпусе
    с шумом детерминированно падал CheckViolation (верификационный путь фичи сам
    наполняет корпус 300 дистракторами); фикс удаляет шум ДО восстановления CHECK
    (шум — измерительная инфраструктура, побитово регенерируется генератором).
    Тест транзакционный: DDL+DML одной транзакцией, ROLLBACK — схема и данные живы;
    на до-фиксовом коде падает на ADD CONSTRAINT.
    """
    import importlib.util

    mig_path = REPO_ROOT / "src" / "migrations" / "versions" / "20261121_0010_hybrid_memory_fts.py"
    spec = importlib.util.spec_from_file_location("mig0010", mig_path)
    mig = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mig)
    with psycopg.connect(_dsn("POSTGRES_DSN")) as conn:
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO agent_knowledge (doc_kind, table_name, referenced_tables,"
                    " content, embedding, model_version, source_ref)"
                    " VALUES ('noise', NULL, '{orders}', '[шум: orders] регресс downgrade C1',"
                    " '[" + "0," * 1023 + "0]'::vector, 'synthetic', 'it-downgrade:noise')"
                )
                # До фикса здесь psycopg.errors.CheckViolation (ADD CONSTRAINT)
                cur.execute(mig.DOWNGRADE_SQL)
                noise_left = cur.execute(
                    "SELECT count(*) FROM agent_knowledge WHERE doc_kind = 'noise'"
                ).fetchone()[0]
                assert noise_left == 0, "downgrade обязан удалить noise-строки перед CHECK"
        finally:
            conn.rollback()  # транзакционный DDL — схема и данные не тронуты


# === S77/BL-067 2.1: снимок каталога источника (control plane, ADR-013 §4a.3) ===

_SOURCE_PLANNER_READ_TABLES = (
    "agent_source_snapshots",
    "agent_source_tables",
    "agent_source_columns",
    "agent_source_descriptions",
)


def _insert_snapshot(
    cur,
    *,
    ds_id: str = "pg",
    schema_name: str = "public",
    revision: str = "rev-a",
    status: str = "complete",
    is_current: bool = False,
) -> int:
    row = cur.execute(
        "INSERT INTO agent_source_snapshots"
        " (ds_id, schema_name, revision, status, is_current)"
        " VALUES (%s, %s, %s, %s, %s) RETURNING snapshot_id",
        (ds_id, schema_name, revision, status, is_current),
    ).fetchone()
    assert row is not None
    return row[0]


def test_source_snapshot_tables_and_grants(admin_conn):
    """R1/R4 (canon-check S77): снимок — control-объекты, planner читает снимок,
    но не constraints; записи у planner нет, agent_ro (business) не видит вовсе."""
    with admin_conn.cursor() as cur:
        cur.execute(
            "SELECT tablename FROM pg_tables"
            " WHERE schemaname = 'public' AND tablename LIKE 'agent_source_%'"
        )
        assert {row[0] for row in cur.fetchall()} == {
            "agent_source_snapshots",
            "agent_source_tables",
            "agent_source_columns",
            "agent_source_constraints",
            "agent_source_descriptions",
            "agent_source_suppressions",
        }, "состав объектов снимка разошёлся с DDL ctrl_0003/ctrl_0012"
        for table in (
            *_SOURCE_PLANNER_READ_TABLES,
            "agent_source_constraints",
            "agent_source_suppressions",
        ):
            expected_select = table in _SOURCE_PLANNER_READ_TABLES
            select_allowed = cur.execute(
                "SELECT has_table_privilege('agent_planner', %s, 'SELECT')", (table,)
            ).fetchone()[0]
            assert select_allowed is expected_select, (
                f"planner SELECT на {table}: {select_allowed}, ожидалось {expected_select} (R4)"
            )
            for privilege in ("INSERT", "UPDATE", "DELETE"):
                allowed = cur.execute(
                    "SELECT has_table_privilege('agent_planner', %s, %s)", (table, privilege)
                ).fetchone()[0]
                assert allowed is False, f"planner {privilege} на {table} запрещён (R4)"
        # role_table_grants работает и без роли в кластере (split: agent_ro — business-PG).
        agent_ro_grants = cur.execute(
            "SELECT count(*) FROM information_schema.role_table_grants"
            " WHERE grantee = 'agent_ro' AND table_name LIKE 'agent_source_%'"
        ).fetchone()[0]
        assert agent_ro_grants == 0, "снимок — control plane, agent_ro грантов не имеет (R1)"


def test_fk_candidates_queue_has_no_agent_grants(admin_conn):
    """R3/R4 (S79): очередь FK-кандидатов — только владелец/сервисный DSN.

    Грант агентной роли на очередь размыл бы append-only-контракт и решения
    владельца; проба негативная, как у снимка (S77)."""
    with admin_conn.cursor() as cur:
        for privilege in ("SELECT", "INSERT", "UPDATE", "DELETE"):
            allowed = cur.execute(
                "SELECT has_table_privilege('agent_planner', 'agent_fk_candidates', %s)",
                (privilege,),
            ).fetchone()[0]
            assert allowed is False, f"planner {privilege} на agent_fk_candidates запрещён (S79)"
        # role_table_grants работает и без роли в кластере (split: agent_ro — business-PG).
        agent_ro_grants = cur.execute(
            "SELECT count(*) FROM information_schema.role_table_grants"
            " WHERE grantee = 'agent_ro' AND table_name = 'agent_fk_candidates'"
        ).fetchone()[0]
        assert agent_ro_grants == 0, "очередь — control plane, agent_ro грантов не имеет"


def test_fk_candidate_evidence_oracles(admin_conn):
    """S90/R1/R2: evidence — append-only, только владелец, FK/уникальность/CHECK."""
    with admin_conn.cursor() as cur:
        for privilege in ("SELECT", "INSERT", "UPDATE", "DELETE"):
            allowed = cur.execute(
                "SELECT has_table_privilege('agent_planner', 'agent_fk_candidate_evidence', %s)",
                (privilege,),
            ).fetchone()[0]
            assert allowed is False, (
                f"planner {privilege} на agent_fk_candidate_evidence запрещён (S90/R1)"
            )
        agent_ro_grants = cur.execute(
            "SELECT count(*) FROM information_schema.role_table_grants"
            " WHERE grantee = 'agent_ro' AND table_name = 'agent_fk_candidate_evidence'"
        ).fetchone()[0]
        assert agent_ro_grants == 0, "evidence — control plane, agent_ro грантов не имеет"
    revision = "v2:" + "0" * 64
    fingerprint = "1" * 64
    with admin_conn.transaction(force_rollback=True):
        with admin_conn.cursor() as cur:
            candidate_id = cur.execute(
                "INSERT INTO agent_fk_candidates"
                " (ds_id, schema_name, left_table, left_columns, right_table, right_columns)"
                " VALUES ('pg', 'public', 'orders', '{customer_id}', 'customers', '{id}')"
                " RETURNING candidate_id"
            ).fetchone()[0]
            insert = (
                "INSERT INTO agent_fk_candidate_evidence"
                " (candidate_id, snapshot_revision, fingerprint, verdict, checks)"
                " VALUES (%s, %s, %s, 'failing', '[]'::jsonb)"
            )
            cur.execute(insert, (candidate_id, revision, fingerprint))
        with pytest.raises(psycopg.errors.UniqueViolation):
            with admin_conn.transaction():
                admin_conn.execute(insert, (candidate_id, revision, fingerprint))
        with pytest.raises(psycopg.errors.RaiseException):
            with admin_conn.transaction():
                admin_conn.execute(
                    "UPDATE agent_fk_candidate_evidence SET verdict = 'passing'"
                    " WHERE candidate_id = %s",
                    (candidate_id,),
                )
        with pytest.raises(psycopg.errors.RaiseException):
            with admin_conn.transaction():
                admin_conn.execute(
                    "DELETE FROM agent_fk_candidate_evidence WHERE candidate_id = %s",
                    (candidate_id,),
                )
        with pytest.raises(psycopg.errors.CheckViolation):
            with admin_conn.transaction():
                admin_conn.execute(
                    "INSERT INTO agent_fk_candidate_evidence"
                    " (candidate_id, snapshot_revision, fingerprint, verdict, checks)"
                    " VALUES (%s, %s, %s, 'ok', '[]'::jsonb)",
                    (candidate_id, revision, "2" * 64),
                )
        with pytest.raises(psycopg.errors.ForeignKeyViolation):
            with admin_conn.transaction():
                admin_conn.execute(insert, (-1, revision, fingerprint))


def test_source_snapshot_reserved_columns(admin_conn):
    """Task 1: `reconciliation` — резерв под 2.7 (jsonb, nullable), `taken_at` —
    DEFAULT now(), `revision` — NOT NULL; иначе S82 не запишет отчёт без новой DDL."""
    with admin_conn.cursor() as cur:
        cur.execute(
            "SELECT column_name, data_type, is_nullable, column_default"
            " FROM information_schema.columns"
            " WHERE table_name = 'agent_source_snapshots'"
            "   AND column_name IN ('reconciliation', 'taken_at', 'revision', 'is_current')"
        )
        columns = {row[0]: row[1:] for row in cur.fetchall()}
    assert columns["reconciliation"][:2] == ("jsonb", "YES"), "reconciliation — jsonb, nullable"
    assert columns["taken_at"][2] and columns["taken_at"][2].startswith("now()"), (
        "taken_at обязан иметь DEFAULT now()"
    )
    assert columns["revision"][1] == "NO", "revision — NOT NULL"
    assert columns["is_current"][2] in ("false", "false::boolean"), "is_current DEFAULT false"


def test_source_snapshot_current_and_revision_uniqueness(admin_conn):
    """R2/V1: один текущий снимок на (ds_id, schema_name); ревизия уникальна только
    для complete — перезапуск после incomplete/error не блокируется."""
    # Изоляция от реального текущего снимка (S79: `make ingest-source-catalog`
    # оставляет current на (pg, public)) — своя временная схема, не мировой state.
    schema = f"s79_{uuid.uuid4().hex[:8]}"
    with admin_conn.transaction(force_rollback=True):
        with admin_conn.cursor() as cur:
            _insert_snapshot(cur, schema_name=schema, revision="rev-current", is_current=True)
            _insert_snapshot(cur, schema_name=schema, revision="rev-history")
            _insert_snapshot(cur, schema_name=schema, revision="rev-fail-1", status="incomplete")
            _insert_snapshot(cur, schema_name=schema, revision="rev-fail-1", status="incomplete")
        # Второй «текущий» на тот же (ds_id, schema_name) — уникальный индекс.
        with pytest.raises(psycopg.errors.UniqueViolation):
            with admin_conn.transaction():
                with admin_conn.cursor() as cur:
                    _insert_snapshot(
                        cur,
                        schema_name=schema,
                        revision="rev-current-2",
                        is_current=True,
                    )
        # Дубль успешной ревизии запрещён (идемпотентность ingest).
        with pytest.raises(psycopg.errors.UniqueViolation):
            with admin_conn.transaction():
                with admin_conn.cursor() as cur:
                    _insert_snapshot(cur, schema_name=schema, revision="rev-history")
        # Текущим может быть только complete (иначе читатели получат неполный каталог).
        # Другая схема — чтобы сработал именно CHECK current_complete, не partial unique.
        with pytest.raises(psycopg.errors.CheckViolation):
            with admin_conn.transaction():
                with admin_conn.cursor() as cur:
                    _insert_snapshot(
                        cur,
                        schema_name=f"{schema}_bad",
                        revision="rev-bad",
                        status="incomplete",
                        is_current=True,
                    )


def test_source_snapshot_check_contract(admin_conn):
    """R5 (ревью S77): CHECK-и снимка не декоративны — негативная проба каждой формы.

    Без этих проб удаление/ослабление CHECK прошло бы зелёным (прецедент S74 —
    негативные CHECK-пробы ctrl_0002).
    """
    with admin_conn.transaction(force_rollback=True):
        with admin_conn.cursor() as cur:
            snapshot_id = _insert_snapshot(cur)
            cur.execute(
                "INSERT INTO agent_source_tables (snapshot_id, table_name) VALUES (%s, 'orders')",
                (snapshot_id,),
            )
        for case in (
            {"revision": ""},  # revision nonempty
            {"revision": "r", "status": "unknown"},  # status-коллекция
            {"revision": "r", "schema_name": "Public"},  # формат схемы
        ):
            with pytest.raises(psycopg.errors.CheckViolation):
                with admin_conn.transaction():
                    with admin_conn.cursor() as cur:
                        _insert_snapshot(cur, **case)
        # ordinal_position > 0
        with pytest.raises(psycopg.errors.CheckViolation):
            with admin_conn.transaction():
                with admin_conn.cursor() as cur:
                    cur.execute(
                        "INSERT INTO agent_source_columns"
                        " (snapshot_id, table_name, column_name, ordinal_position,"
                        "  data_type, is_nullable)"
                        " VALUES (%s, 'orders', 'id', 0, 'integer', false)",
                        (snapshot_id,),
                    )
        # Форма constraint-строки: тип, FK-поля и actions (ctrl_0004).
        constraint_cases = (
            ("bad-type", "x", ["id"], None, None, None, None),
            ("fk-no-table", "f", ["id"], None, ["id"], "a", "a"),
            ("fk-no-cols", "f", ["id"], "orders", None, "a", "a"),
            ("fk-no-delete", "f", ["id"], "orders", ["id"], None, "a"),
            ("fk-no-update", "f", ["id"], "orders", ["id"], "a", None),
            ("nonfk-ref", "p", ["id"], "orders", ["id"], None, None),
            ("nonfk-actions", "p", ["id"], None, None, "a", "a"),
        )
        for name, ctype, cols, ref_table, ref_cols, on_delete, on_update in constraint_cases:
            with pytest.raises(psycopg.errors.CheckViolation):
                with admin_conn.transaction():
                    with admin_conn.cursor() as cur:
                        cur.execute(
                            "INSERT INTO agent_source_constraints"
                            " (snapshot_id, table_name, constraint_name, constraint_type,"
                            "  columns, referenced_table, referenced_columns,"
                            "  on_delete, on_update)"
                            " VALUES (%s, 'orders', %s, %s, %s, %s, %s, %s, %s)",
                            (
                                snapshot_id,
                                name,
                                ctype,
                                cols,
                                ref_table,
                                ref_cols,
                                on_delete,
                                on_update,
                            ),
                        )


def test_ddl_fidelity_check_contract(admin_conn):
    """S89/ctrl_0009+ctrl_0010: форма identity и CHECK-предиката зафиксирована DDL.

    Негативные пробы: identity_generation вне {ALWAYS, BY DEFAULT}, генерация без
    флага identity, флаг identity без генерации, `definition` у не-CHECK строки.
    Без них ослабление CHECK прошло бы зелёным.
    """
    with admin_conn.transaction(force_rollback=True):
        with admin_conn.cursor() as cur:
            snapshot_id = _insert_snapshot(cur)
            cur.execute(
                "INSERT INTO agent_source_tables (snapshot_id, table_name) VALUES (%s, 'orders')",
                (snapshot_id,),
            )
        with admin_conn.transaction():
            with admin_conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO agent_source_columns"
                    " (snapshot_id, table_name, column_name, ordinal_position,"
                    "  data_type, is_nullable, type_modifier, is_identity, identity_generation)"
                    " VALUES (%s, 'orders', 'id', 1, 'bigint', false, 'bigint', true, 'ALWAYS')",
                    (snapshot_id,),
                )
        column_cases = (
            # генерация без допустимой формы
            ("bad-generation", False, "SOMETIMES"),
            # флаг identity без формы генерации
            ("identity-no-generation", True, None),
            # форма генерации без флага identity
            ("generation-without-identity", False, "ALWAYS"),
            # ctrl_0010 (ревью I-1): NULL-флаг + генерация — не «строка v1».
            ("null-identity-with-generation", None, "ALWAYS"),
        )
        for name, is_identity, generation in column_cases:
            with pytest.raises(psycopg.errors.CheckViolation):
                with admin_conn.transaction():
                    with admin_conn.cursor() as cur:
                        cur.execute(
                            "INSERT INTO agent_source_columns"
                            " (snapshot_id, table_name, column_name, ordinal_position,"
                            "  data_type, is_nullable, is_identity, identity_generation)"
                            " VALUES (%s, 'orders', %s, 2, 'integer', false, %s, %s)",
                            (snapshot_id, name, is_identity, generation),
                        )
        # Предикат — только у CHECK (contype='c').
        with pytest.raises(psycopg.errors.CheckViolation):
            with admin_conn.transaction():
                with admin_conn.cursor() as cur:
                    cur.execute(
                        "INSERT INTO agent_source_constraints"
                        " (snapshot_id, table_name, constraint_name, constraint_type,"
                        "  columns, definition)"
                        " VALUES (%s, 'orders', 'orders_pkey', 'p', '{id}',"
                        "  'PRIMARY KEY (id)')",
                        (snapshot_id,),
                    )


def test_source_snapshot_cascade_on_snapshot_delete(admin_conn):
    """V2: snapshot → tables → columns/constraints — composite FK ON DELETE CASCADE;
    удаление снимка не оставляет orphan-строк (ER v1.17 = DDL)."""
    with admin_conn.transaction(force_rollback=True):
        with admin_conn.cursor() as cur:
            snapshot_id = _insert_snapshot(cur)
            cur.execute(
                "INSERT INTO agent_source_tables (snapshot_id, table_name) VALUES (%s, 'orders')",
                (snapshot_id,),
            )
            cur.execute(
                "INSERT INTO agent_source_columns"
                " (snapshot_id, table_name, column_name, ordinal_position, data_type, is_nullable)"
                " VALUES (%s, 'orders', 'id', 1, 'integer', false)",
                (snapshot_id,),
            )
            cur.execute(
                "INSERT INTO agent_source_constraints"
                " (snapshot_id, table_name, constraint_name, constraint_type, columns)"
                " VALUES (%s, 'orders', 'orders_pkey', 'p', '{id}')",
                (snapshot_id,),
            )
            cur.execute("DELETE FROM agent_source_snapshots WHERE snapshot_id = %s", (snapshot_id,))
            counts = cur.execute(
                "SELECT (SELECT count(*) FROM agent_source_tables WHERE snapshot_id = %s),"
                " (SELECT count(*) FROM agent_source_columns WHERE snapshot_id = %s),"
                " (SELECT count(*) FROM agent_source_constraints WHERE snapshot_id = %s)",
                (snapshot_id, snapshot_id, snapshot_id),
            ).fetchone()
        assert counts == (0, 0, 0), f"каскад не сработал: осталось {counts}"


def test_source_descriptions_survive_snapshot_and_unique(admin_conn):
    """R3: описания — вне снимка (без snapshot_id) и уникальны частичными индексами:
    NULL-колонка (описание таблицы) не даёт дублей — обычный PK/UNIQUE допустил бы их.

    Таблица-проба изолирована от сида `ctrl_0006_desc_seed` (S80): счётчик
    `left` — по своей таблице, а не по всем описаниям `orders`.
    """
    probe = "s80_descriptions_probe"
    with admin_conn.transaction(force_rollback=True):
        with admin_conn.cursor() as cur:
            cur.execute(
                "INSERT INTO agent_source_descriptions"
                " (ds_id, schema_name, table_name, column_name, description)"
                " VALUES ('pg', 'public', %s, NULL, 'Заказы'),"
                "        ('pg', 'public', %s, 'id', 'Идентификатор заказа')",
                (probe, probe),
            )
            # Описание таблицы уникально (column_name IS NULL).
            with pytest.raises(psycopg.errors.UniqueViolation):
                with admin_conn.transaction():
                    with admin_conn.cursor() as cur:
                        cur.execute(
                            "INSERT INTO agent_source_descriptions"
                            " (ds_id, schema_name, table_name, column_name, description)"
                            " VALUES ('pg', 'public', %s, NULL, 'Дубль')",
                            (probe,),
                        )
            # Описание колонки уникально.
            with pytest.raises(psycopg.errors.UniqueViolation):
                with admin_conn.transaction():
                    with admin_conn.cursor() as cur:
                        cur.execute(
                            "INSERT INTO agent_source_descriptions"
                            " (ds_id, schema_name, table_name, column_name, description)"
                            " VALUES ('pg', 'public', %s, 'id', 'Дубль')",
                            (probe,),
                        )
            # Описания независимы от снимка: удаление снимков их не трогает.
            with admin_conn.cursor() as cur_after:
                cur_after.execute("DELETE FROM agent_source_snapshots")
                left = cur_after.execute(
                    "SELECT count(*) FROM agent_source_descriptions"
                    " WHERE ds_id = 'pg' AND table_name = %s",
                    (probe,),
                ).fetchone()[0]
        assert left == 2, "кураторские описания обязаны переживать ingest/удаление снимка"
