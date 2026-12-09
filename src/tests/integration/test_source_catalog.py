"""Интроспекция источника и GRANT-дрейф (S78/BL-067 2.2) — живой адаптер, обе топологии.

Проверяем на реальном стенде (single co-located и split — subset
`make check-topologies`): скоуп из реестра, физика под каналом каталога, явный
GRANT-дрейф (отзыв SELECT → `missing_select`; лишнее видимое отношение →
`extra_visible`), FK на объект вне allowlist не отдаётся, комментарии вне
allowlist не читаются, недоступный канал — fail-closed без DSN в тексте.

Тесты дрейфа работают под временной ролью каталога (SELECT только по объявленному
allowlist): отзыв гранта у реального `agent_planner` на общем стенде оставил бы
baseline красным при падении процесса между REVOKE и GRANT (ревью S78).
Скипаются без инфры (conftest).
"""

import os
import uuid
from dataclasses import replace

import psycopg
import pytest
from psycopg import sql as pgsql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from text_to_sql_agent.application.ports.permission_store import (
    DEFAULT_DS_ID,
    RightsUnavailableError,
)
from text_to_sql_agent.composition.source_catalog import declared_scopes
from text_to_sql_agent.composition.source_freshness import (
    REASON_AGE,
    REASON_DECLARED_MISSING,
    REASON_INCOMPLETE_ATTEMPT,
    REASON_REVISION_MISMATCH,
    PgSourceFreshnessProbe,
    SourceFreshnessStatus,
)
from text_to_sql_agent.config.settings import load_settings
from text_to_sql_agent.infrastructure.memory.knowledge_sources import (
    check_declared_references,
    snapshot_ddl_documents,
)
from text_to_sql_agent.infrastructure.persistence.pg_permission_store import PgPermissionStore
from text_to_sql_agent.infrastructure.persistence.snapshot_columns_catalog import (
    PgSnapshotCatalogReader,
    SnapshotCatalogCache,
)
from text_to_sql_agent.infrastructure.persistence.source_introspector import (
    PgSourceIntrospector,
    SourceGrantDrift,
)
from text_to_sql_agent.infrastructure.persistence.source_reconciliation import (
    CLASS_COLUMN_DRIFT,
    build_reconciliation,
)
from text_to_sql_agent.infrastructure.persistence.source_snapshot_reader import (
    PgSourceSnapshotReader,
    SourceSnapshotEmptyError,
    SourceSnapshotMissingError,
)
from text_to_sql_agent.infrastructure.persistence.source_snapshot_writer import (
    _INGEST_LOCK_KEY,
    ACTION_CREATED,
    ACTION_INCOMPLETE,
    ACTION_NOOP,
    ACTION_REACTIVATED,
    PgSourceSnapshotWriter,
    SnapshotCandidate,
    SourceIngestAlreadyRunningError,
)

_SEEDED_TABLES = frozenset(
    {"customers", "campaigns", "orders", "order_items", "products", "employees", "bonuses"}
)
_FOREIGN_COMMENT = "S78-FOREIGN-COMMENT"
_DSN_SENTINEL = "S78-INTROSPECTION-SENTINEL"


def _env(name: str) -> str:
    value = os.getenv(name)
    if not value:
        pytest.skip(f"{name} не задан — скопируйте .env.example в .env")
    return value


@pytest.fixture(scope="session")
def world_schema() -> str:
    return os.getenv("WORLD_SCHEMA", "public").strip().lower() or "public"


@pytest.fixture(scope="session")
def planner_dsn(postgres_available) -> str:
    return _env("AGENT_PLANNER_DSN")


@pytest.fixture(scope="session")
def catalog_dsn(postgres_available) -> str:
    """Канал интроспекции (S81/R3): роль исполнителя agent_ro на data plane."""
    return _env("AGENT_RO_DSN")


@pytest.fixture(scope="function")
def data_admin_conn(postgres_available, topology):
    """Админ data plane: control в single, business-PG в split (S75)."""
    dsn = _env("BUSINESS_POSTGRES_DSN") if topology == "split" else _env("POSTGRES_DSN")
    with psycopg.connect(dsn) as conn:
        yield conn


@pytest.fixture(scope="function")
def control_admin_conn(postgres_available):
    """Админ control plane — реестр `agent_data_sources` живёт только здесь (split)."""
    with psycopg.connect(_env("POSTGRES_DSN")) as conn:
        yield conn


def _grant_select(conn, schema: str, table: str, role: str) -> None:
    with conn.cursor() as cur:
        cur.execute(
            pgsql.SQL("GRANT SELECT ON {}.{} TO {}").format(
                pgsql.Identifier(schema), pgsql.Identifier(table), pgsql.Identifier(role)
            )
        )


@pytest.fixture(scope="function")
def temp_catalog(data_admin_conn, world_schema):
    """Временная роль каталога с SELECT по объявленному миру (+ DSN на data plane).

    Роль не трогает `agent_planner`; `DROP OWNED` в cleanup снимает гранты,
    поэтому падение теста не оставляет baseline с отозванным доступом.
    """
    role = f"s78_catalog_{uuid.uuid4().hex[:8]}"
    password = uuid.uuid4().hex
    with data_admin_conn.cursor() as cur:
        cur.execute(
            pgsql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(
                pgsql.Identifier(role), pgsql.Literal(password)
            )
        )
        cur.execute(
            pgsql.SQL("GRANT USAGE ON SCHEMA {} TO {}").format(
                pgsql.Identifier(world_schema), pgsql.Identifier(role)
            )
        )
    for table in sorted(_SEEDED_TABLES):
        _grant_select(data_admin_conn, world_schema, table, role)
    data_admin_conn.commit()
    dsn = make_conninfo(
        _env("AGENT_RO_DSN"),
        user=role,
        password=password,
    )
    try:
        yield role, dsn
    finally:
        with data_admin_conn.cursor() as cur:
            cur.execute(pgsql.SQL("DROP OWNED BY {}").format(pgsql.Identifier(role)))
            cur.execute(pgsql.SQL("DROP ROLE {}").format(pgsql.Identifier(role)))
        data_admin_conn.commit()


def _scope(planner_dsn: str, world_schema: str):
    store = PgPermissionStore(planner_dsn, world_schema=world_schema)
    scopes = declared_scopes(store, load_settings())
    assert len(scopes) == 1, scopes
    return store, scopes[0]


def _introspect(catalog_dsn: str, scope):
    return PgSourceIntrospector(catalog_dsn).introspect(scope.schema_name, scope.tables)


def test_introspect_seeded_world(planner_dsn: str, catalog_dsn: str, world_schema: str) -> None:
    """R1/R2: видимая физика всех объявленных таблиц, дрейфа нет, ключи/FK целы."""
    _, scope = _scope(planner_dsn, world_schema)
    assert scope.schema_name == world_schema  # декларация реестра = runtime-схема
    assert scope.tables == _SEEDED_TABLES

    result = _introspect(catalog_dsn, scope)
    assert set(result.table_names) == _SEEDED_TABLES
    assert result.schema_name == world_schema
    assert result.grants == SourceGrantDrift(), result.grants

    orders = next(table for table in result.tables if table.name == "orders")
    columns = {column.name for column in orders.columns}
    assert {"order_id", "customer_id", "total"}.issubset(columns)
    primary = [item for item in orders.constraints if item.kind == "p"]
    assert primary and primary[0].columns == ("order_id",)
    assert all(column.ordinal_position > 0 for column in orders.columns)

    order_items = next(table for table in result.tables if table.name == "order_items")
    fk_to_orders = [
        item
        for item in order_items.constraints
        if item.kind == "f" and item.referenced_table == "orders"
    ]
    assert fk_to_orders, order_items.constraints
    assert fk_to_orders[0].referenced_columns == ("order_id",)
    assert fk_to_orders[0].on_delete and fk_to_orders[0].on_update


def test_revoked_select_is_explicit_missing_drift(
    planner_dsn: str, temp_catalog, data_admin_conn, world_schema: str
) -> None:
    """R4: отзыв SELECT у роли каталога → missing_select непуст, extra пуст."""
    role, dsn = temp_catalog
    _, scope = _scope(planner_dsn, world_schema)
    assert _introspect(dsn, scope).grants == SourceGrantDrift()
    try:
        with data_admin_conn.cursor() as cur:
            cur.execute(
                pgsql.SQL("REVOKE SELECT ON {}.{} FROM {}").format(
                    pgsql.Identifier(world_schema),
                    pgsql.Identifier("products"),
                    pgsql.Identifier(role),
                )
            )
        data_admin_conn.commit()

        result = _introspect(dsn, scope)
        assert "products" in result.grants.missing_select
        assert "products" not in result.table_names
        assert result.grants.extra_visible == ()
    finally:
        _grant_select(data_admin_conn, world_schema, "products", role)
        data_admin_conn.commit()


def test_extra_visible_and_foreign_comment_do_not_leak(
    planner_dsn: str, temp_catalog, data_admin_conn, world_schema: str
) -> None:
    """R4/R5: отношение вне allowlist видно как extra, но его комментарий не читается."""
    role, dsn = temp_catalog
    foreign = f"s78_extra_{uuid.uuid4().hex[:8]}"
    try:
        with data_admin_conn.cursor() as cur:
            cur.execute(
                pgsql.SQL("CREATE TABLE {}.{} (id integer)").format(
                    pgsql.Identifier(world_schema), pgsql.Identifier(foreign)
                )
            )
            cur.execute(
                pgsql.SQL("COMMENT ON TABLE {}.{} IS {}").format(
                    pgsql.Identifier(world_schema),
                    pgsql.Identifier(foreign),
                    pgsql.Literal(_FOREIGN_COMMENT),
                )
            )
        _grant_select(data_admin_conn, world_schema, foreign, role)
        data_admin_conn.commit()

        _, scope = _scope(planner_dsn, world_schema)
        result = _introspect(dsn, scope)
        assert foreign in result.grants.extra_visible
        assert foreign not in result.table_names
        assert _FOREIGN_COMMENT not in repr(result)
    finally:
        with data_admin_conn.cursor() as cur:
            cur.execute(
                pgsql.SQL("DROP TABLE IF EXISTS {}.{}").format(
                    pgsql.Identifier(world_schema), pgsql.Identifier(foreign)
                )
            )
        data_admin_conn.commit()


def test_fk_outside_allowlist_is_not_reported(
    planner_dsn: str, temp_catalog, data_admin_conn, control_admin_conn, world_schema: str
) -> None:
    """R4: FK объявленной таблицы на отношение вне allowlist не утекает (NFR-4)."""
    role, dsn = temp_catalog
    parent = f"s78_parent_{uuid.uuid4().hex[:8]}"
    child = f"s78_child_{uuid.uuid4().hex[:8]}"
    try:
        with data_admin_conn.cursor() as cur:
            cur.execute(
                pgsql.SQL("CREATE TABLE {}.{} (id integer PRIMARY KEY)").format(
                    pgsql.Identifier(world_schema), pgsql.Identifier(parent)
                )
            )
            cur.execute(
                pgsql.SQL(
                    "CREATE TABLE {}.{} (id integer PRIMARY KEY, "
                    "parent_id integer REFERENCES {}.{}(id))"
                ).format(
                    pgsql.Identifier(world_schema),
                    pgsql.Identifier(child),
                    pgsql.Identifier(world_schema),
                    pgsql.Identifier(parent),
                )
            )
        _grant_select(data_admin_conn, world_schema, child, role)  # parent — вне allowlist
        data_admin_conn.commit()

        with control_admin_conn.cursor() as cur:
            cur.execute(
                "INSERT INTO agent_data_sources (table_name, ds_id, protocol) "
                "VALUES (%s, %s, 'sql') ON CONFLICT (table_name) DO NOTHING",
                (child, DEFAULT_DS_ID),
            )
        control_admin_conn.commit()

        _, scope = _scope(planner_dsn, world_schema)
        assert child in scope.tables
        result = _introspect(dsn, scope)
        child_table = next(table for table in result.tables if table.name == child)
        assert [item for item in child_table.constraints if item.kind == "f"] == []
        assert parent not in repr(result)  # имя чужого отношения не утекло
    finally:
        with control_admin_conn.cursor() as cur:
            cur.execute("DELETE FROM agent_data_sources WHERE table_name = %s", (child,))
        control_admin_conn.commit()
        with data_admin_conn.cursor() as cur:
            cur.execute(
                pgsql.SQL("DROP TABLE IF EXISTS {}.{}").format(
                    pgsql.Identifier(world_schema), pgsql.Identifier(child)
                )
            )
            cur.execute(
                pgsql.SQL("DROP TABLE IF EXISTS {}.{}").format(
                    pgsql.Identifier(world_schema), pgsql.Identifier(parent)
                )
            )
        data_admin_conn.commit()


def test_declared_ghost_is_missing_not_extra(
    planner_dsn: str, catalog_dsn: str, control_admin_conn, world_schema: str
) -> None:
    """R2/R4: реестр задаёт скоуп; объявленная, но отсутствующая таблица — missing."""
    ghost = f"s78_ghost_{uuid.uuid4().hex[:8]}"
    try:
        with control_admin_conn.cursor() as cur:
            cur.execute(
                "INSERT INTO agent_data_sources (table_name, ds_id, protocol) "
                "VALUES (%s, %s, 'sql') ON CONFLICT (table_name) DO NOTHING",
                (ghost, DEFAULT_DS_ID),
            )
        control_admin_conn.commit()

        _, scope = _scope(planner_dsn, world_schema)
        assert ghost in scope.tables
        result = _introspect(catalog_dsn, scope)
        assert ghost in result.grants.missing_select
        assert ghost not in result.grants.extra_visible
        assert ghost not in result.table_names
    finally:
        with control_admin_conn.cursor() as cur:
            cur.execute("DELETE FROM agent_data_sources WHERE table_name = %s", (ghost,))
        control_admin_conn.commit()


def test_unavailable_channel_does_not_leak_dsn(
    planner_dsn: str, catalog_dsn: str, world_schema: str
) -> None:
    """R5: сбой соединения — RightsUnavailableError без DSN/host/порта в тексте."""
    _, scope = _scope(planner_dsn, world_schema)
    bad_dsn = make_conninfo(catalog_dsn, password=_DSN_SENTINEL)
    with pytest.raises(RightsUnavailableError) as exc:
        _introspect(bad_dsn, scope)
    message = str(exc.value)
    assert _DSN_SENTINEL not in message
    port = conninfo_to_dict(catalog_dsn).get("port") or "5432"
    assert "127.0.0.1" not in message and port not in message


# --- Ingest-снимок и очередь FK-кандидатов (S79/BL-067 2.3–2.4) ---

_FAKE_REVISION = "v1:s79-test-newer"


@pytest.fixture(scope="function")
def ingest_ds_id(control_admin_conn):
    """Отдельный ds_id на тест: снимки/очередь S79 не смешиваются с боевыми."""
    ds_id = f"s79-test-{uuid.uuid4().hex[:8]}"
    yield ds_id
    with control_admin_conn.cursor() as cur:
        cur.execute("DELETE FROM agent_source_snapshots WHERE ds_id = %s", (ds_id,))
        cur.execute("DELETE FROM agent_fk_candidates WHERE ds_id = %s", (ds_id,))
    control_admin_conn.commit()


@pytest.fixture(scope="function")
def snapshot_writer(postgres_available):
    """Писатель снимка — сервисный DSN control (R4)."""
    return PgSourceSnapshotWriter(_env("POSTGRES_DSN"))


def _snapshot_introspection(planner_dsn: str, catalog_dsn: str, world_schema: str):
    _, scope = _scope(planner_dsn, world_schema)
    return PgSourceIntrospector(catalog_dsn).introspect(scope.schema_name, scope.tables)


def test_ingest_creates_snapshot_and_fk_queue(
    planner_dsn: str,
    catalog_dsn: str,
    world_schema: str,
    control_admin_conn,
    ingest_ds_id: str,
    snapshot_writer: PgSourceSnapshotWriter,
) -> None:
    """R1/R2/R3: снимок complete+current, дочерние строки и FK-очередь записаны."""
    introspection = _snapshot_introspection(planner_dsn, catalog_dsn, world_schema)
    result = snapshot_writer.write(ingest_ds_id, [introspection])[0]
    assert result.action == ACTION_CREATED
    assert result.table_count == len(introspection.tables)
    assert result.column_count == sum(len(table.columns) for table in introspection.tables)
    assert result.constraint_count == sum(len(table.constraints) for table in introspection.tables)
    assert result.fk_candidate_count > 0

    with control_admin_conn.cursor() as cur:
        snapshot = cur.execute(
            "SELECT status, is_current, revision FROM agent_source_snapshots "
            "WHERE snapshot_id = %s",
            (result.snapshot_id,),
        ).fetchone()
        assert snapshot == ("complete", True, result.revision)
        child_counts = cur.execute(
            "SELECT (SELECT count(*) FROM agent_source_tables WHERE snapshot_id = %s), "
            "(SELECT count(*) FROM agent_source_columns WHERE snapshot_id = %s), "
            "(SELECT count(*) FROM agent_source_constraints WHERE snapshot_id = %s)",
            (result.snapshot_id,) * 3,
        ).fetchone()
        assert child_counts == (
            result.table_count,
            result.column_count,
            result.constraint_count,
        )
        open_candidates = cur.execute(
            "SELECT left_columns, right_columns FROM agent_fk_candidates "
            "WHERE ds_id = %s AND status = 'open'",
            (ingest_ds_id,),
        ).fetchall()
        assert len(open_candidates) == result.fk_candidate_count
        assert all(left and right for left, right in open_candidates)


def test_ingest_second_run_is_noop(
    planner_dsn: str,
    catalog_dsn: str,
    world_schema: str,
    control_admin_conn,
    ingest_ds_id: str,
    snapshot_writer: PgSourceSnapshotWriter,
) -> None:
    """R2: та же ревизия — ноль записей, включая очередь; снимок один."""
    introspection = _snapshot_introspection(planner_dsn, catalog_dsn, world_schema)
    first = snapshot_writer.write(ingest_ds_id, [introspection])[0]
    second = snapshot_writer.write(ingest_ds_id, [introspection])[0]
    assert first.action == ACTION_CREATED
    assert second.action == ACTION_NOOP
    assert second.snapshot_id == first.snapshot_id
    assert second.fk_candidate_count == 0

    with control_admin_conn.cursor() as cur:
        assert (
            cur.execute(
                "SELECT count(*) FROM agent_source_snapshots WHERE ds_id = %s",
                (ingest_ds_id,),
            ).fetchone()[0]
            == 1
        )
        assert (
            cur.execute(
                "SELECT count(*) FROM agent_fk_candidates WHERE ds_id = %s",
                (ingest_ds_id,),
            ).fetchone()[0]
            == first.fk_candidate_count
        )


def test_ingest_reactivates_historical_revision(
    planner_dsn: str,
    catalog_dsn: str,
    world_schema: str,
    control_admin_conn,
    ingest_ds_id: str,
    snapshot_writer: PgSourceSnapshotWriter,
) -> None:
    """R2: возврат мира к прежней ревизии — переключение указателя, без вставок."""
    introspection = _snapshot_introspection(planner_dsn, catalog_dsn, world_schema)
    first = snapshot_writer.write(ingest_ds_id, [introspection])[0]
    # Имитация более новой ревизии B: снять указатель с A и поставить B текущей.
    with control_admin_conn.cursor() as cur:
        cur.execute(
            "UPDATE agent_source_snapshots SET is_current = false WHERE snapshot_id = %s",
            (first.snapshot_id,),
        )
        cur.execute(
            "INSERT INTO agent_source_snapshots "
            "(ds_id, schema_name, revision, status, is_current) "
            "VALUES (%s, %s, %s, 'complete', true)",
            (ingest_ds_id, first.schema_name, _FAKE_REVISION),
        )
    control_admin_conn.commit()

    again = snapshot_writer.write(ingest_ds_id, [introspection])[0]
    assert again.action == ACTION_REACTIVATED
    assert again.snapshot_id == first.snapshot_id
    assert again.fk_candidate_count == 0

    with control_admin_conn.cursor() as cur:
        current = cur.execute(
            "SELECT snapshot_id FROM agent_source_snapshots WHERE ds_id = %s AND is_current",
            (ingest_ds_id,),
        ).fetchall()
        assert current == [(first.snapshot_id,)]
        assert (
            cur.execute(
                "SELECT count(*) FROM agent_source_snapshots WHERE ds_id = %s",
                (ingest_ds_id,),
            ).fetchone()[0]
            == 2
        )
        assert (
            cur.execute(
                "SELECT count(*) FROM agent_fk_candidates WHERE ds_id = %s",
                (ingest_ds_id,),
            ).fetchone()[0]
            == first.fk_candidate_count
        )


def test_ingest_missing_select_writes_incomplete_and_keeps_pointer(
    planner_dsn: str,
    catalog_dsn: str,
    world_schema: str,
    control_admin_conn,
    ingest_ds_id: str,
    snapshot_writer: PgSourceSnapshotWriter,
) -> None:
    """R5: блокеры — служебная `incomplete`-строка без детей/очереди, указатель не сдвинут."""
    introspection = _snapshot_introspection(planner_dsn, catalog_dsn, world_schema)
    broken = replace(
        introspection,
        grants=SourceGrantDrift(
            missing_select=("ghost_table",),
            absent=("ghost_table",),
        ),
    )
    result = snapshot_writer.write(ingest_ds_id, [broken])[0]
    assert result.action == ACTION_INCOMPLETE
    assert result.status == "incomplete"
    assert result.class_counts["declared_missing"] == 1
    with control_admin_conn.cursor() as cur:
        row = cur.execute(
            "SELECT status, is_current, reconciliation FROM agent_source_snapshots "
            "WHERE ds_id = %s",
            (ingest_ds_id,),
        ).fetchall()
        assert len(row) == 1
        status, is_current, reconciliation = row[0]
        assert status == "incomplete"
        assert is_current is False
        assert reconciliation["verdict"] == "incomplete"
        assert reconciliation["classes"]["declared_missing"] == ["ghost_table"]
        assert (
            cur.execute(
                "SELECT count(*) FROM agent_source_tables WHERE snapshot_id = %s",
                (result.snapshot_id,),
            ).fetchone()[0]
            == 0
        )
        assert (
            cur.execute(
                "SELECT count(*) FROM agent_fk_candidates WHERE ds_id = %s",
                (ingest_ds_id,),
            ).fetchone()[0]
            == 0
        )


def test_ingest_writes_control_plane_only_in_split(
    planner_dsn: str,
    catalog_dsn: str,
    world_schema: str,
    topology: str,
    ingest_ds_id: str,
    snapshot_writer: PgSourceSnapshotWriter,
) -> None:
    """R5: split — снимок и очередь на control (5432), на business (5433) их нет."""
    if topology != "split":
        pytest.skip("пин split-топологии: в single control и data plane co-located")
    introspection = _snapshot_introspection(planner_dsn, catalog_dsn, world_schema)
    snapshot_writer.write(ingest_ds_id, [introspection])
    with psycopg.connect(_env("BUSINESS_POSTGRES_DSN")) as business:
        for table in ("agent_source_snapshots", "agent_fk_candidates"):
            assert (
                business.execute("SELECT to_regclass(%s)", (f"public.{table}",)).fetchone()[0]
                is None
            ), table


def test_fk_candidates_not_duplicated_across_revisions(
    planner_dsn: str,
    catalog_dsn: str,
    world_schema: str,
    control_admin_conn,
    ingest_ds_id: str,
    snapshot_writer: PgSourceSnapshotWriter,
) -> None:
    """R3: новая ревизия (дрейф) при тех же FK — ON CONFLICT DO NOTHING, дублей нет.

    No-op эту ветку не исполняет: здесь реально повторяется INSERT тех же
    кандидатов в новой транзакции — опечатка в constraint/колонках падает.
    """
    introspection = _snapshot_introspection(planner_dsn, catalog_dsn, world_schema)
    first = snapshot_writer.write(ingest_ds_id, [introspection])[0]
    # Самозащита: нулевая генерация кандидатов сделала бы равенство вырожденным.
    assert first.fk_candidate_count > 0
    changed = replace(
        introspection,
        grants=SourceGrantDrift(extra_visible=("s79_extra_relation",)),
    )
    second = snapshot_writer.write(ingest_ds_id, [changed])[0]
    assert second.action == ACTION_CREATED
    assert second.revision != first.revision
    assert second.fk_candidate_count == first.fk_candidate_count

    with control_admin_conn.cursor() as cur:
        assert (
            cur.execute(
                "SELECT count(*) FROM agent_source_snapshots WHERE ds_id = %s",
                (ingest_ds_id,),
            ).fetchone()[0]
            == 2
        )
        assert (
            cur.execute(
                "SELECT count(*) FROM agent_fk_candidates WHERE ds_id = %s",
                (ingest_ds_id,),
            ).fetchone()[0]
            == first.fk_candidate_count
        )


def test_ingest_refuses_when_advisory_lock_is_held(
    planner_dsn: str,
    catalog_dsn: str,
    world_schema: str,
    control_admin_conn,
    ingest_ds_id: str,
    snapshot_writer: PgSourceSnapshotWriter,
) -> None:
    """R2: чужой ingest держит advisory-lock — отказ без ожидания и без записей."""
    introspection = _snapshot_introspection(planner_dsn, catalog_dsn, world_schema)
    with psycopg.connect(_env("POSTGRES_DSN")) as lock_conn:
        lock_conn.execute("SELECT pg_advisory_lock(%s)", (_INGEST_LOCK_KEY,))
        try:
            with pytest.raises(SourceIngestAlreadyRunningError):
                snapshot_writer.write(ingest_ds_id, [introspection])
        finally:
            lock_conn.execute("SELECT pg_advisory_unlock(%s)", (_INGEST_LOCK_KEY,))
            lock_conn.commit()
    with control_admin_conn.cursor() as cur:
        assert (
            cur.execute(
                "SELECT count(*) FROM agent_source_snapshots WHERE ds_id = %s",
                (ingest_ds_id,),
            ).fetchone()[0]
            == 0
        )


def test_permission_store_error_does_not_leak_endpoint(planner_dsn: str) -> None:
    """S79 review (Important 1): отказ реестра не печатает host/port/user.

    CLI `make ingest-source-catalog` выводит `RightsUnavailableError` как есть;
    прежний текст `str(exc)` psycopg содержал endpoint/user (пароль — нет).
    """
    sentinel = "S79-PERMISSION-SENTINEL"
    bad_dsn = make_conninfo(planner_dsn, password=sentinel)
    store = PgPermissionStore(bad_dsn)
    with pytest.raises(RightsUnavailableError) as exc:
        store.data_sources()
    message = str(exc.value)
    port = conninfo_to_dict(planner_dsn).get("port") or "5432"
    assert sentinel not in message
    assert "127.0.0.1" not in message and port not in message


# --- DDL-доки из снимка (S80/BL-067 2.5) ---


@pytest.fixture(scope="function")
def ddl_ds_id(control_admin_conn):
    """Отдельный ds_id на тест: снимок S80 не смешивается с боевым (R5)."""
    ds_id = f"s80-test-{uuid.uuid4().hex[:8]}"
    yield ds_id
    with control_admin_conn.cursor() as cur:
        cur.execute("DELETE FROM agent_source_snapshots WHERE ds_id = %s", (ds_id,))
        cur.execute("DELETE FROM agent_source_descriptions WHERE ds_id = %s", (ds_id,))
        # Очередь FK-кандидатов — отдельная таблица без FK на снимок (ctrl_0005)
        cur.execute("DELETE FROM agent_fk_candidates WHERE ds_id = %s", (ds_id,))
    control_admin_conn.commit()


def _seed_descriptions(conn, ds_id: str, schema: str, rows: list[tuple[str, str | None, str]]):
    with conn.cursor() as cur:
        cur.executemany(
            "INSERT INTO agent_source_descriptions "
            "(ds_id, schema_name, table_name, column_name, description) "
            "VALUES (%s, %s, %s, %s, %s)",
            [(ds_id, schema, table, column, text) for table, column, text in rows],
        )
    conn.commit()


def test_ddl_documents_from_current_snapshot(
    planner_dsn: str,
    catalog_dsn: str,
    world_schema: str,
    control_admin_conn,
    ddl_ds_id: str,
    snapshot_writer: PgSourceSnapshotWriter,
) -> None:
    """R1/R5: DDL из текущего снимка — состав, описания, без FK-утечки, guard держит."""
    _, scope = _scope(planner_dsn, world_schema)
    introspection = PgSourceIntrospector(catalog_dsn).introspect(scope.schema_name, scope.tables)
    snapshot_writer.write(ddl_ds_id, [introspection])
    _seed_descriptions(
        control_admin_conn,
        ddl_ds_id,
        scope.schema_name,
        [
            ("orders", None, "Заказы клиентов"),
            ("orders", "campaign_id", "NULL = вне кампаний"),
        ],
    )
    reader = PgSourceSnapshotReader(_env("POSTGRES_DSN"))
    snapshot = reader.read_current(ddl_ds_id, scope.schema_name, scope.tables)
    # S89/BL-100: hash-контракт расширен (typmod/identity/CHECK) — ревизия v2.
    assert snapshot.revision.startswith("v2:")
    assert {table.name for table in snapshot.tables} == set(scope.tables)
    # Per-table сверка с интроспекцией: имена, типы, nullable, default — без
    # компенсации потерь в одной таблице выигрышем в другой.
    live = {table.name: table for table in snapshot.tables}
    introspected = {table.name: table for table in introspection.tables}
    assert live.keys() == introspected.keys()
    for table_name, intro_table in introspected.items():
        assert [
            (column.name, column.data_type, column.is_nullable, column.column_default)
            for column in live[table_name].columns
        ] == [
            (column.name, column.data_type, column.is_nullable, column.column_default)
            for column in intro_table.columns
        ]
    # S89: typmod/identity/CHECK доехали до снимка; data_type остался базовым
    # (`numeric`, не `numeric(12,2)`) — вход семейств CI-гейта не сдвинут.
    orders_total = next(column for column in live["orders"].columns if column.name == "total")
    assert orders_total.data_type == "numeric"
    assert orders_total.type_modifier == "numeric(12,2)"
    orders_checks = [
        constraint for constraint in live["orders"].constraints if constraint.kind == "c"
    ]
    assert orders_checks and all(constraint.definition for constraint in orders_checks)
    docs = snapshot_ddl_documents(
        snapshot, model_version="test", business_tables=sorted(scope.tables)
    )
    assert len(docs) == len(scope.tables)
    orders = next(doc for doc in docs if doc.table_name == "orders")
    assert 'CREATE TABLE "orders" (' in orders.content
    assert "REFERENCES" not in orders.content
    assert "customers" not in orders.content and "campaigns" not in orders.content
    assert "-- Описание: NULL = вне кампаний" in orders.content
    # Описание таблицы и guard: текст ⊆ объявленных таблиц
    check_declared_references(docs, business_tables=sorted(scope.tables))


def test_v1_snapshot_rows_read_and_render_without_fidelity_fields(
    world_schema: str, control_admin_conn, ddl_ds_id: str
) -> None:
    """S89/ревью M2: строки снимка v1 (NULL-колонки) читаются и рендерятся как раньше.

    Все прежние интеграционные прогоны пишут снимок через v2-writer (новые поля
    непустые); здесь строка v1-формы вставляется напрямую — путь
    «NULL из БД → DTO → рендер» иначе держался только на чтении кода.
    """
    schema = world_schema
    with control_admin_conn.cursor() as cur:
        snapshot_id = cur.execute(
            "INSERT INTO agent_source_snapshots "
            "(ds_id, schema_name, revision, status, is_current) "
            "VALUES (%s, %s, 'v1:test-form', 'complete', true) RETURNING snapshot_id",
            (ddl_ds_id, schema),
        ).fetchone()[0]
        cur.execute(
            "INSERT INTO agent_source_tables (snapshot_id, table_name) VALUES (%s, 'orders')",
            (snapshot_id,),
        )
        cur.executemany(
            "INSERT INTO agent_source_columns "
            "(snapshot_id, table_name, column_name, ordinal_position, data_type, is_nullable) "
            "VALUES (%s, 'orders', %s, %s, %s, %s)",
            [
                (snapshot_id, "order_id", 1, "integer", False),
                (snapshot_id, "total", 2, "numeric", False),
            ],
        )
        cur.executemany(
            "INSERT INTO agent_source_constraints "
            "(snapshot_id, table_name, constraint_name, constraint_type, columns) "
            "VALUES (%s, 'orders', %s, %s, %s)",
            [
                (snapshot_id, "orders_pkey", "p", ["order_id"]),
                (snapshot_id, "orders_total_check", "c", ["total"]),
            ],
        )
    control_admin_conn.commit()
    reader = PgSourceSnapshotReader(_env("POSTGRES_DSN"))
    snapshot = reader.read_current(ddl_ds_id, schema, {"orders"})
    orders = snapshot.table("orders")
    assert orders is not None
    assert all(column.type_modifier is None for column in orders.columns)
    assert all(column.is_identity is False for column in orders.columns)
    check = next(item for item in orders.constraints if item.kind == "c")
    assert check.definition is None
    (doc,) = snapshot_ddl_documents(snapshot, model_version="test", business_tables=("orders",))
    assert '"order_id" integer NOT NULL' in doc.content
    assert '"total" numeric NOT NULL' in doc.content
    assert "GENERATED" not in doc.content
    assert "CHECK" not in doc.content


def test_snapshot_reader_missing_snapshot_is_explicit(
    planner_dsn: str, world_schema: str, ddl_ds_id: str
) -> None:
    """R6: нет текущего снимка — ошибка с подсказкой ingest, не fallback."""
    _, scope = _scope(planner_dsn, world_schema)
    reader = PgSourceSnapshotReader(_env("POSTGRES_DSN"))
    with pytest.raises(SourceSnapshotMissingError, match="make ingest-source-catalog"):
        reader.read_current(ddl_ds_id, scope.schema_name, scope.tables)


def test_snapshot_reader_stale_snapshot_is_explicit(
    planner_dsn: str,
    catalog_dsn: str,
    world_schema: str,
    ddl_ds_id: str,
    snapshot_writer: PgSourceSnapshotWriter,
) -> None:
    """R6: таблица реестра отсутствует в снимке — «снимок устарел», не пустой мир."""
    _, scope = _scope(planner_dsn, world_schema)
    introspection = PgSourceIntrospector(catalog_dsn).introspect(scope.schema_name, {"orders"})
    snapshot_writer.write(ddl_ds_id, [introspection])
    reader = PgSourceSnapshotReader(_env("POSTGRES_DSN"))
    with pytest.raises(SourceSnapshotEmptyError, match="устарел относительно реестра"):
        reader.read_current(ddl_ds_id, scope.schema_name, {"orders", "bonuses"})


def test_snapshot_reader_empty_or_columnless_snapshot_is_explicit(
    planner_dsn: str, world_schema: str, control_admin_conn, ddl_ds_id: str
) -> None:
    """R6: пустой снимок и таблица без колонок — дефект стыка, не «0 документов»."""
    _, scope = _scope(planner_dsn, world_schema)
    with control_admin_conn.cursor() as cur:
        snapshot_id = cur.execute(
            "INSERT INTO agent_source_snapshots "
            "(ds_id, schema_name, revision, status, is_current) "
            "VALUES (%s, %s, %s, 'complete', true) RETURNING snapshot_id",
            (ddl_ds_id, scope.schema_name, "v1:s80-empty"),
        ).fetchone()[0]
    control_admin_conn.commit()
    reader = PgSourceSnapshotReader(_env("POSTGRES_DSN"))
    with pytest.raises(SourceSnapshotEmptyError, match="не содержит таблиц"):
        reader.read_current(ddl_ds_id, scope.schema_name, {"orders"})
    with control_admin_conn.cursor() as cur:
        cur.execute(
            "INSERT INTO agent_source_tables (snapshot_id, table_name, comment) "
            "VALUES (%s, 'orders', NULL)",
            (snapshot_id,),
        )
    control_admin_conn.commit()
    with pytest.raises(SourceSnapshotEmptyError, match="без колонок"):
        reader.read_current(ddl_ds_id, scope.schema_name, {"orders"})


# --- S81/BL-067 2.6: runtime-каталог из снимка (R1/R2/R5) ---


def _current_snapshot_header(conn, schema_name: str):
    return conn.execute(
        "SELECT snapshot_id, revision FROM agent_source_snapshots "
        "WHERE ds_id = %s AND schema_name = %s AND is_current",
        (DEFAULT_DS_ID, schema_name),
    ).fetchone()


def _require_current_snapshot(conn, schema_name: str):
    header = _current_snapshot_header(conn, schema_name)
    if header is None:
        pytest.skip("нет текущего снимка — выполните make ingest-source-catalog")
    return header


def test_snapshot_catalog_matches_executor_view(
    planner_dsn: str, catalog_dsn: str, world_schema: str, control_admin_conn
) -> None:
    """R1/R2: колонки из снимка совпадают с живой видимостью исполнителя."""
    _, scope = _scope(planner_dsn, world_schema)
    snapshot_id, revision = _require_current_snapshot(control_admin_conn, scope.schema_name)
    live = PgSourceIntrospector(catalog_dsn).introspect(scope.schema_name, scope.tables)
    cache = SnapshotCatalogCache(PgSnapshotCatalogReader(planner_dsn, world_schema=world_schema))

    catalog = cache.columns_catalog(scope.tables)

    expected = {
        table.name: frozenset(column.name for column in table.columns) for table in live.tables
    }
    assert catalog == expected
    assert cache.revision() == revision
    assert snapshot_id > 0


def test_snapshot_catalog_absent_table_is_not_an_error(
    planner_dsn: str, world_schema: str, control_admin_conn
) -> None:
    """Семантика S33: объявленной таблицы нет в снимке — её нет в результате."""
    _, scope = _scope(planner_dsn, world_schema)
    _require_current_snapshot(control_admin_conn, scope.schema_name)
    cache = SnapshotCatalogCache(PgSnapshotCatalogReader(planner_dsn, world_schema=world_schema))

    catalog = cache.columns_catalog(scope.tables | {"ghost_table"})

    assert "ghost_table" not in catalog
    assert set(catalog) == set(scope.tables)
    assert all(columns for columns in catalog.values())


def test_snapshot_catalog_fail_closed_without_current(
    planner_dsn: str, world_schema: str, control_admin_conn
) -> None:
    """R1: нет текущего снимка — отказ с подсказкой ingest, не пустой каталог."""
    _, scope = _scope(planner_dsn, world_schema)
    snapshot_id, _ = _require_current_snapshot(control_admin_conn, scope.schema_name)
    cache = SnapshotCatalogCache(PgSnapshotCatalogReader(planner_dsn, world_schema=world_schema))
    with control_admin_conn.cursor() as cur:
        cur.execute(
            "UPDATE agent_source_snapshots SET is_current = false "
            "WHERE ds_id = %s AND schema_name = %s AND is_current",
            (DEFAULT_DS_ID, scope.schema_name),
        )
    control_admin_conn.commit()
    try:
        with pytest.raises(RightsUnavailableError, match="ingest-source-catalog"):
            cache.revision()
        with pytest.raises(RightsUnavailableError, match="ingest-source-catalog"):
            cache.columns_catalog(frozenset({"orders"}))
    finally:
        with control_admin_conn.cursor() as cur:
            cur.execute(
                "UPDATE agent_source_snapshots SET is_current = true WHERE snapshot_id = %s",
                (snapshot_id,),
            )
        control_admin_conn.commit()


def test_snapshot_catalog_empty_snapshot_is_fail_closed(
    planner_dsn: str, control_admin_conn
) -> None:
    """R1: текущий снимок без таблиц — дефект ingest, не пустой мир (fail-closed).

    Отдельная схема-ключ с пустым текущим снимком: `_HAS_TABLES_SQL` отличает
    «объявленной таблицы нет» (семантика S33) от «снимок пуст» — вторая ветка
    без этого теста не исполнялась.
    """
    schema = f"s81_empty_{uuid.uuid4().hex[:8]}"
    with control_admin_conn.cursor() as cur:
        cur.execute(
            "INSERT INTO agent_source_snapshots "
            "(ds_id, schema_name, revision, status, is_current) "
            "VALUES (%s, %s, 'v1:s81-empty', 'complete', true)",
            (DEFAULT_DS_ID, schema),
        )
    control_admin_conn.commit()
    try:
        reader = PgSnapshotCatalogReader(planner_dsn, world_schema=schema)
        with pytest.raises(RightsUnavailableError, match="не содержит таблиц"):
            reader.revision_and_columns(frozenset({"orders"}))
    finally:
        with control_admin_conn.cursor() as cur:
            cur.execute(
                "DELETE FROM agent_source_snapshots WHERE ds_id = %s AND schema_name = %s",
                (DEFAULT_DS_ID, schema),
            )
        control_admin_conn.commit()


# --- S82/BL-067 2.7–2.8: reconciliation и гейт свежести (обе топологии) ---


def test_reconciliation_complete_report_stored_on_snapshot(
    planner_dsn: str,
    catalog_dsn: str,
    world_schema: str,
    control_admin_conn,
    ingest_ds_id: str,
    snapshot_writer: PgSourceSnapshotWriter,
) -> None:
    """R5/R8: complete-снимок хранит версионированный отчёт reconciliation."""
    _, scope = _scope(planner_dsn, world_schema)
    introspection = _snapshot_introspection(planner_dsn, catalog_dsn, world_schema)
    report = build_reconciliation(declared=scope.tables, current=introspection, previous=None)
    result = snapshot_writer.write(
        ingest_ds_id, [SnapshotCandidate(introspection=introspection, reconciliation=report)]
    )[0]
    assert result.action == ACTION_CREATED
    assert result.status == "complete"
    row = control_admin_conn.execute(
        "SELECT status, reconciliation FROM agent_source_snapshots WHERE ds_id = %s",
        (ingest_ds_id,),
    ).fetchone()
    assert row[0] == "complete"
    assert row[1]["version"] == 1
    assert row[1]["verdict"] == "complete"
    assert row[1]["compared_with"] is None
    assert row[1]["counts"] == {
        "declared_missing": 0,
        "declared_without_select": 0,
        "visible_outside_allowlist": 0,
        "table_drift": 0,
        "column_drift": 0,
        "constraint_drift": 0,
    }


def test_reconciliation_drift_against_previous_snapshot(
    planner_dsn: str,
    catalog_dsn: str,
    world_schema: str,
    ingest_ds_id: str,
    snapshot_writer: PgSourceSnapshotWriter,
) -> None:
    """R5: дрейф колонок против предыдущего complete — информационный класс."""
    _, scope = _scope(planner_dsn, world_schema)
    introspection = _snapshot_introspection(planner_dsn, catalog_dsn, world_schema)
    snapshot_writer.write(ingest_ds_id, [introspection])
    previous = PgSourceSnapshotReader(_env("POSTGRES_DSN")).read_current_any(
        ingest_ds_id, scope.schema_name
    )
    assert previous is not None
    first = introspection.tables[0]
    changed_column = replace(first.columns[0], data_type="text")
    changed_first = replace(first, columns=(changed_column, *first.columns[1:]))
    changed = replace(
        introspection,
        tables=(changed_first, *introspection.tables[1:]),
    )
    report = build_reconciliation(declared=scope.tables, current=changed, previous=previous)
    assert report.verdict == "complete"
    assert report.classes[CLASS_COLUMN_DRIFT]
    assert report.compared_with == {
        "snapshot_id": previous.snapshot_id,
        "revision": previous.revision,
    }


def _freshness_probe(
    planner_dsn: str, catalog_dsn: str, world_schema: str, *, max_age_s: int = 86400
) -> PgSourceFreshnessProbe:
    return PgSourceFreshnessProbe(
        store=PgPermissionStore(planner_dsn, world_schema=world_schema),
        reader=PgSnapshotCatalogReader(planner_dsn, world_schema=world_schema),
        introspector=PgSourceIntrospector(catalog_dsn),
        world_schema=world_schema,
        max_age_s=max_age_s,
    )


@pytest.fixture(scope="function")
def default_snapshot_preserved(control_admin_conn):
    """BL-103(1): снимки `DEFAULT_DS_ID` после теста — как до него.

    Reader принимает только боевой ds_id, поэтому freshness-тесты пишут в
    dev-БД. Удаляем лишь созданные тестом снимки (дочерние строки — каскадом)
    и возвращаем прежние флаги `is_current`: следов прогона не остаётся.
    """
    rows = control_admin_conn.execute(
        "SELECT snapshot_id, is_current FROM agent_source_snapshots WHERE ds_id = %s",
        (DEFAULT_DS_ID,),
    ).fetchall()
    known = [row[0] for row in rows]
    yield
    with control_admin_conn.cursor() as cur:
        cur.execute(
            "DELETE FROM agent_source_snapshots WHERE ds_id = %s AND snapshot_id <> ALL(%s)",
            (DEFAULT_DS_ID, known),
        )
        for snapshot_id, is_current in rows:
            cur.execute(
                "UPDATE agent_source_snapshots SET is_current = %s WHERE snapshot_id = %s",
                (is_current, snapshot_id),
            )
    control_admin_conn.commit()


def test_stale_gate_blocks_old_snapshot_by_age(
    planner_dsn: str,
    catalog_dsn: str,
    world_schema: str,
    control_admin_conn,
    default_snapshot_preserved,
    snapshot_writer: PgSourceSnapshotWriter,
) -> None:
    """R1/R2: возраст на часах БД выше порога → stale/age, гейт блокирует."""
    introspection = _snapshot_introspection(planner_dsn, catalog_dsn, world_schema)
    snapshot_writer.write(DEFAULT_DS_ID, [introspection])
    probe = _freshness_probe(planner_dsn, catalog_dsn, world_schema)
    assert probe.probe().status is SourceFreshnessStatus.OK
    with control_admin_conn.cursor() as cur:
        cur.execute(
            "UPDATE agent_source_snapshots SET taken_at = now() - interval '2 days' "
            "WHERE ds_id = %s AND schema_name = %s AND is_current",
            (DEFAULT_DS_ID, world_schema),
        )
    control_admin_conn.commit()
    try:
        report = probe.probe()
        assert report.status is SourceFreshnessStatus.STALE
        assert report.reason == REASON_AGE
        assert report.blocks_run()
    finally:
        with control_admin_conn.cursor() as cur:
            cur.execute(
                "UPDATE agent_source_snapshots SET taken_at = now() "
                "WHERE ds_id = %s AND schema_name = %s AND is_current",
                (DEFAULT_DS_ID, world_schema),
            )
        control_admin_conn.commit()


def test_stale_gate_blocks_revision_mismatch(
    planner_dsn: str,
    catalog_dsn: str,
    world_schema: str,
    control_admin_conn,
    default_snapshot_preserved,
    snapshot_writer: PgSourceSnapshotWriter,
) -> None:
    """R1: живая ревизия мира ≠ ревизия снимка → stale/revision_mismatch.

    S89-регресс: снимок, сохранённый до S89 (ревизия `v1:`), после смены
    hash-контракта не совпадает с живой `v2:`-ревизией — гейт блокирует прогон
    (503) до `make ingest-source-catalog` (ADR-013 §4a.8 R6).
    """
    introspection = _snapshot_introspection(planner_dsn, catalog_dsn, world_schema)
    snapshot_writer.write(DEFAULT_DS_ID, [introspection])
    original = control_admin_conn.execute(
        "SELECT revision FROM agent_source_snapshots "
        "WHERE ds_id = %s AND schema_name = %s AND is_current",
        (DEFAULT_DS_ID, world_schema),
    ).fetchone()[0]
    with control_admin_conn.cursor() as cur:
        cur.execute(
            "UPDATE agent_source_snapshots SET revision = 'v1:s82-forced-mismatch' "
            "WHERE ds_id = %s AND schema_name = %s AND is_current",
            (DEFAULT_DS_ID, world_schema),
        )
    control_admin_conn.commit()
    try:
        report = _freshness_probe(planner_dsn, catalog_dsn, world_schema).probe()
        assert report.status is SourceFreshnessStatus.STALE
        assert report.reason == REASON_REVISION_MISMATCH
        assert report.blocks_run()
    finally:
        with control_admin_conn.cursor() as cur:
            cur.execute(
                "UPDATE agent_source_snapshots SET revision = %s "
                "WHERE ds_id = %s AND schema_name = %s AND is_current",
                (original, DEFAULT_DS_ID, world_schema),
            )
        control_admin_conn.commit()


def test_stale_gate_blocks_declared_table_missing_from_snapshot(
    planner_dsn: str,
    catalog_dsn: str,
    world_schema: str,
    control_admin_conn,
    default_snapshot_preserved,
    snapshot_writer: PgSourceSnapshotWriter,
) -> None:
    """R6: реестр не вложен в таблицы снимка → incomplete/declared_missing."""
    introspection = _snapshot_introspection(planner_dsn, catalog_dsn, world_schema)
    snapshot_writer.write(DEFAULT_DS_ID, [introspection])
    ghost = f"s82_ghost_{uuid.uuid4().hex[:8]}"
    with control_admin_conn.cursor() as cur:
        cur.execute(
            "INSERT INTO agent_data_sources (table_name, ds_id, protocol, conn_ref, schema_name) "
            "VALUES (%s, %s, 'sql', 'AGENT_RO_DSN', %s)",
            (ghost, DEFAULT_DS_ID, world_schema),
        )
    control_admin_conn.commit()
    try:
        report = _freshness_probe(planner_dsn, catalog_dsn, world_schema).probe()
        assert report.status is SourceFreshnessStatus.INCOMPLETE
        assert report.reason == REASON_DECLARED_MISSING
        assert report.classes == {REASON_DECLARED_MISSING: 1}
        assert report.blocks_run()
    finally:
        with control_admin_conn.cursor() as cur:
            cur.execute("DELETE FROM agent_data_sources WHERE table_name = %s", (ghost,))
        control_admin_conn.commit()


def test_incomplete_snapshot_resolves_after_successful_ingest(
    planner_dsn: str,
    catalog_dsn: str,
    world_schema: str,
    control_admin_conn,
    default_snapshot_preserved,
    snapshot_writer: PgSourceSnapshotWriter,
) -> None:
    """Регресс C1 ревью S82: успешный complete-ingest снимает служебные строки.

    До фикса `_NEWER_INCOMPLETE_SQL` видел старую `incomplete` вечно (NOOP не
    писал ничего), и гейт оставался 503 после восстановления гранта.
    """
    introspection = _snapshot_introspection(planner_dsn, catalog_dsn, world_schema)
    snapshot_writer.write(DEFAULT_DS_ID, [introspection])
    target = introspection.tables[0].name
    incomplete = replace(
        introspection,
        tables=tuple(table for table in introspection.tables if table.name != target),
        grants=SourceGrantDrift(
            missing_select=(target,),
            absent=(target,),
            no_select=(),
        ),
    )
    snapshot_writer.write(DEFAULT_DS_ID, [incomplete])
    probe = _freshness_probe(planner_dsn, catalog_dsn, world_schema)
    try:
        report = probe.probe()
        assert report.status is SourceFreshnessStatus.INCOMPLETE
        assert report.reason == REASON_INCOMPLETE_ATTEMPT
        assert report.blocks_run()

        result = snapshot_writer.write(DEFAULT_DS_ID, [introspection])[0]
        assert result.action in (ACTION_NOOP, ACTION_REACTIVATED, ACTION_CREATED)
        with control_admin_conn.cursor() as cur:
            stale_rows = cur.execute(
                "SELECT count(*) FROM agent_source_snapshots "
                "WHERE ds_id = %s AND schema_name = %s AND status <> 'complete'",
                (DEFAULT_DS_ID, world_schema),
            ).fetchone()[0]
        assert stale_rows == 0
        assert probe.probe().status is SourceFreshnessStatus.OK
    finally:
        with control_admin_conn.cursor() as cur:
            cur.execute(
                "DELETE FROM agent_source_snapshots "
                "WHERE ds_id = %s AND schema_name = %s AND status <> 'complete'",
                (DEFAULT_DS_ID, world_schema),
            )
        control_admin_conn.commit()
