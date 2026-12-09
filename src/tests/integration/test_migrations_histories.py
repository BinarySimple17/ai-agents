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
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from psycopg.conninfo import conninfo_to_dict
from sqlalchemy.engine import URL

from apps.db_migrate import (
    HISTORIES,
    LEGACY_REVISION,
    LEGACY_VERSION_TABLE,
    LegacyRevisionMismatch,
    migrate,
    version_table,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
_SCRATCH_PREFIX = "agent_s73_test_"
_CONFIG_FILES = {"control": "alembic.ini", "business": "alembic-business.ini"}


@pytest.fixture(autouse=True)
def _co_located_intent(monkeypatch: pytest.MonkeyPatch) -> None:
    """Скретч-БД — co-located механика обеих историй (S73/R5).

    CI выставляет `DB_TOPOLOGY=split` явно, а гвард `migrate()` смотрит на env
    до явного DSN: без снятия переменной тесты конвертации историй падали бы
    `SplitTopologyMismatch`. Отказ split-входа пинит unit-тест
    `test_split_topology_refused_before_any_connection`; здесь — намерение
    вызывающего (явный DSN скретч-базы, S86/R4).
    """
    monkeypatch.delenv("DB_TOPOLOGY", raising=False)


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


_ROLES = (
    "agent_ro",
    "agent_planner",
    "agent_trace",
    "registry_writer",
    "agent_analytics",
    "auth_owner",
)
_GRANTEES = ("agent_ro", "agent_planner", "agent_trace", "agent_analytics", "registry_writer")
_VERSION_TABLES = tuple([LEGACY_VERSION_TABLE, *(version_table(h) for h in HISTORIES)])
_COUNTED_TABLES = (
    "customers",
    "campaigns",
    "products",
    "orders",
    "order_items",
    "employees",
    "bonuses",
    "agent_permissions",
    "agent_user_roles",
    "agent_relationships",
    "agent_edge_proposals",
    "agent_data_sources",
    "agent_knowledge",
    "agent_audit",
    "query_trace",
)


def _with_percent_param(dsn: str) -> str:
    """Добавить percent-encoded параметр: проверяет экранирование % в ConfigParser.

    S72 декларирует percent-encoded пароли; unescaped `%` в ConfigParser даёт
    `ValueError: invalid interpolation syntax` (ревью I-1). application_name —
    безопасный носитель `%5F` (подчёркивание), на подключение не влияет.
    """
    separator = "&" if "?" in dsn else "?"
    return f"{dsn}{separator}application_name=s73%5Fparity"


def _legacy_upgrade(dsn: str) -> None:
    """Прогнать замороженную legacy-цепочку 0001–0015 на scratch-БД (R5).

    Legacy env.py читает только POSTGRES_DSN — выставляем его локально на
    scratch-DSN и восстанавливаем: экспортированный окружением адрес (в т.ч.
    ALEMBIC_DSN split-стенда S75) не должен уводить прогон на живой том.

    Осознанный side effect (BL-095(4)): legacy-ревизии кластера исполняют
    cluster-wide `ALTER ROLE … PASSWORD/SET` для шести ролей на каждом прогоне.
    На стенде это no-op при совпадении `.env`; на чужом кластере тест меняет
    атрибуты ролей — тест только для проектного стенда.
    """
    previous = os.environ.get("POSTGRES_DSN")
    os.environ["POSTGRES_DSN"] = dsn
    try:
        config = Config(str(REPO_ROOT / "alembic-legacy.ini"))
        command.upgrade(config, "head")
    finally:
        if previous is None:
            os.environ.pop("POSTGRES_DSN", None)
        else:
            os.environ["POSTGRES_DSN"] = previous


def _assert_scratch_db(dsn: str) -> None:
    """Деструктивные шаги тестов — только на scratch-БД (живой том `agent` не трогается)."""
    with psycopg.connect(dsn) as conn:
        name = conn.execute("SELECT current_database()").fetchone()[0]
    assert name.startswith(_SCRATCH_PREFIX), f"не scratch-БД: {name}"


def _schema_snapshot(dsn: str) -> dict[str, object]:
    """Нормализованный DDL-снимок public без version-таблиц (parity-сверка)."""
    version_tables = list(_VERSION_TABLES)
    with psycopg.connect(dsn) as conn:
        return {
            "columns": conn.execute(
                "SELECT table_name, ordinal_position, column_name, data_type, udt_name, "
                "is_nullable, coalesce(column_default, ''), is_identity, is_generated, "
                "coalesce(generation_expression, '') "
                "FROM information_schema.columns "
                "WHERE table_schema = 'public' AND table_name <> ALL(%s) "
                "ORDER BY table_name, ordinal_position",
                (version_tables,),
            ).fetchall(),
            "indexes": conn.execute(
                "SELECT tablename, indexname, indexdef FROM pg_indexes "
                "WHERE schemaname = 'public' AND tablename <> ALL(%s) ORDER BY 1, 2",
                (version_tables,),
            ).fetchall(),
            "constraints": conn.execute(
                "SELECT conrelid::regclass::text, conname, pg_get_constraintdef(oid) "
                "FROM pg_constraint WHERE connamespace = 'public'::regnamespace "
                "AND conrelid::regclass::text <> ALL(%s) ORDER BY 1, 2",
                (version_tables,),
            ).fetchall(),
            "policies": conn.execute(
                "SELECT tablename, policyname, cmd, roles::text, coalesce(qual, '') "
                "FROM pg_policies WHERE schemaname = 'public' ORDER BY 1, 2"
            ).fetchall(),
            "grants": conn.execute(
                "SELECT table_name, grantee, privilege_type "
                "FROM information_schema.role_table_grants "
                "WHERE table_schema = 'public' AND grantee = ANY(%s) "
                "AND table_name <> ALL(%s) ORDER BY 1, 2, 3",
                (list(_GRANTEES), version_tables),
            ).fetchall(),
            "sequence_grants": conn.execute(
                "SELECT object_name, grantee, privilege_type "
                "FROM information_schema.role_usage_grants "
                "WHERE object_type = 'SEQUENCE' AND grantee = ANY(%s) ORDER BY 1, 2",
                (list(_GRANTEES),),
            ).fetchall(),
            # BL-095(1): USAGE на схему и владелец auth-таблиц вне public-скоупа —
            # расхождение прав/ownership иначе не видно (auth.auth_users).
            "schema_grants": conn.execute(
                "SELECT object_name, grantee, privilege_type "
                "FROM information_schema.role_usage_grants "
                "WHERE object_type = 'SCHEMA' AND grantee = ANY(%s) ORDER BY 1, 2, 3",
                (list(_GRANTEES),),
            ).fetchall(),
            "auth_columns": conn.execute(
                "SELECT c.table_name, c.ordinal_position, c.column_name, c.data_type, "
                "c.udt_name, c.is_nullable, coalesce(c.column_default, ''), "
                "pg_get_userbyid(t.relowner) "
                "FROM information_schema.columns c "
                "JOIN pg_class t ON t.relname = c.table_name AND t.relkind = 'r' "
                "JOIN pg_namespace n ON n.oid = t.relnamespace AND n.nspname = c.table_schema "
                "WHERE c.table_schema = 'auth' ORDER BY 1, 2"
            ).fetchall(),
            # set_config должен быть отозван у agent_ro в обеих историях (0002/S35).
            "set_config_execute": conn.execute(
                "SELECT has_function_privilege('agent_ro', "
                "'pg_catalog.set_config(text,text,boolean)', 'EXECUTE')"
            ).fetchone(),
            "views": conn.execute(
                "SELECT table_name, view_definition FROM information_schema.views "
                "WHERE table_schema = 'public' AND table_name <> ALL(%s) ORDER BY 1",
                (version_tables,),
            ).fetchall(),
            "triggers": conn.execute(
                "SELECT event_object_table, trigger_name, event_manipulation, action_timing "
                "FROM information_schema.triggers WHERE trigger_schema = 'public' "
                "ORDER BY 1, 2, 3, 4"
            ).fetchall(),
            "functions": conn.execute(
                "SELECT p.proname, p.prosecdef, coalesce(p.proconfig::text, '') "
                "FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace "
                "WHERE n.nspname = 'public' ORDER BY 1"
            ).fetchall(),
            "sequences": conn.execute(
                "SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                "WHERE n.nspname = 'public' AND c.relkind = 'S' ORDER BY 1"
            ).fetchall(),
            "counts": {
                table: conn.execute(f'SELECT count(*) FROM "{table}"').fetchone()[0]  # noqa: S608
                for table in _COUNTED_TABLES
            },
        }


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
    """Legacy-том на terminal-ревизии: stamp обоих baseline без потери данных.

    Том строится реальной legacy-цепочкой (0001–0015): после S74 `upgrade head`
    исполняет post-baseline ревизии, которым нужны реальные объекты. Успешный
    `migrate` поверх существующей схемы сам доказывает stamp: исполнение baseline
    упало бы на CREATE TABLE «already exists».
    """
    control_version_table, control_head = _history_head("control")
    business_version_table, business_head = _history_head("business")

    with _scratch_database() as dsn:
        # Реальный legacy-том: схема и демо-данные 0001–0015.
        _legacy_upgrade(dsn)
        with psycopg.connect(dsn) as conn:
            assert conn.execute("SELECT count(*) FROM orders").fetchone()[0] == 400
            assert conn.execute("SELECT count(*) FROM agent_data_sources").fetchone()[0] == 7

        migrate(dsn)

        with psycopg.connect(dsn) as conn:
            # stamp не пересоздавал объекты: демо-данные и каталог на месте
            assert conn.execute("SELECT count(*) FROM orders").fetchone()[0] == 400
            assert conn.execute("SELECT count(*) FROM agent_data_sources").fetchone()[0] == 7
            # post-baseline ревизия S74 доехала до legacy-тома
            columns = {
                row[0]
                for row in conn.execute(
                    "SELECT column_name FROM information_schema.columns "
                    "WHERE table_schema = 'public' AND table_name = 'agent_data_sources'"
                ).fetchall()
            }
            assert {"conn_ref", "schema_name"} <= columns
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


def test_empty_legacy_version_table_refused(postgres_available):
    """Пустая `alembic_version` — неоднозначный маркер: отказ, не «свежий том» (M-7)."""
    control_version_table, _ = _history_head("control")

    with _scratch_database() as dsn:
        with psycopg.connect(dsn) as conn:
            conn.execute("CREATE TABLE alembic_version (version_num varchar(32) PRIMARY KEY)")

        with pytest.raises(LegacyRevisionMismatch):
            migrate(dsn)

        assert not _relation_exists(dsn, control_version_table)


def test_role_attributes_pinned(postgres_available):
    """R2: роли обеих плоскостей — LOGIN, NOSUPERUSER, NOINHERIT (как legacy 0002/0013/0014)."""
    with _scratch_database() as dsn:
        migrate(dsn)
        with psycopg.connect(dsn) as conn:
            rows = conn.execute(
                "SELECT rolname, rolsuper, rolcanlogin, rolinherit FROM pg_roles "
                "WHERE rolname = ANY(%s) ORDER BY 1",
                (list(_ROLES),),
            ).fetchall()

    assert [row[0] for row in rows] == sorted(_ROLES), "не все роли созданы"
    for name, superuser, login, inherit in rows:
        assert superuser is False, f"{name}: rolsuper должен быть false"
        assert login is True, f"{name}: rolcanlogin должен быть true"
        assert inherit is False, f"{name}: rolinherit должен быть false"


def test_baseline_parity_with_legacy_chain(postgres_available):
    """Parity (review I-2): fresh-том из двух baseline ≡ чистая legacy-цепочка.

    Главный риск ручных baseline — расхождение с final-state 0001–0015. Здесь
    legacy-цепочка прогоняется на scratch-БД A (R5), единый вход `migrate` —
    на B; сравнивается нормализованный DDL-снимок (колонки/порядок, индексы,
    constraints, политики, гранты, views, триггеры, функции, последовательности)
    и счётчики сидов. DSN содержит percent-encoded параметр — заодно проверяет
    экранирование `%` в ConfigParser для обеих env (I-1).
    """
    with _scratch_database() as legacy_dsn, _scratch_database() as two_history_dsn:
        _legacy_upgrade(_with_percent_param(legacy_dsn))
        migrate(_with_percent_param(two_history_dsn))

        # Parity — только baseline: post-baseline ревизии (S74, S79–S81) законно
        # меняют состояние поверх final-state 0001–0015. Обе истории возвращаются
        # к своей baseline-ревизии (`get_base()` = ctrl_0001/biz_0001, не
        # alembic-«base» — иначе parity потерял бы сам baseline) штатным
        # downgrade (заодно проверяет обратимость, включая re-GRANT biz_0002).
        # DSN — явным url: окружение не должно уводить деструктивный шаг на живой том.
        _assert_scratch_db(two_history_dsn)
        for ini in ("alembic.ini", "alembic-business.ini"):
            history_config = Config(str(REPO_ROOT / ini))
            history_config.set_main_option(
                "sqlalchemy.url", _with_percent_param(two_history_dsn).replace("%", "%%")
            )
            command.downgrade(
                history_config, ScriptDirectory.from_config(history_config).get_base()
            )

        legacy_snapshot = _schema_snapshot(legacy_dsn)
        fresh_snapshot = _schema_snapshot(two_history_dsn)

    for section in legacy_snapshot:
        assert fresh_snapshot[section] == legacy_snapshot[section], (
            f"расхождение baseline с legacy-цепочкой в разделе «{section}» — "
            "baseline обязан повторять final-state 0001–0015"
        )
