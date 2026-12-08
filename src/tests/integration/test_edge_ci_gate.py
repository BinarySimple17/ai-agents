"""Интеграционные тесты CI-гейта рёбер (S83/BL-067 3.1; ADR-006 §4.2, ADR-013 §4a.9).

Гоняют живой контур: реестр control, текущий снимок каталога и пробы на data plane
под отдельной ролью `agent_ci_probe`. Draft-рёбра создаются фикстурой и удаляются
в teardown — production-сиды и active-строки не мутируются (ловушка S83-1).

Без инфраструктуры/канала `AGENT_CI_DSN` тесты скипаются с понятной причиной —
`make check` остаётся зелёным без Docker (правило 7 S00).
"""

import os
import uuid

import psycopg
import pytest
from psycopg import sql as pgsql

from apps.edge_ci_gate import _exit_code
from text_to_sql_agent.composition.edge_ci import EdgeCiGateRunner, build_edge_ci_gate
from text_to_sql_agent.config.settings import load_settings
from text_to_sql_agent.domain.edge_ci import (
    CHECK_ALLOWLIST,
    CHECK_COLUMNS,
    CHECK_FANOUT,
    CHECK_OPERATOR,
    CHECK_ORPHANS,
    CHECK_SNAPSHOT_FRESHNESS,
    EdgeDefinition,
    Verdict,
)
from text_to_sql_agent.domain.entities import Trace
from text_to_sql_agent.infrastructure.persistence.pg_edge_ci_probe import (
    EdgeCiProbeRoleError,
    EdgeCiWriteConflictError,
    PgEdgeCiProbe,
)


class RecordingTracer:
    """Фейковый Tracer: события в памяти, без JSONL-файла."""

    def __init__(self) -> None:
        self.events: list[Trace] = []

    def record(self, trace: Trace) -> None:
        self.events.append(trace)


def _env(name: str) -> str:
    return os.environ.get(name, "").strip()


def _control_dsn() -> str:
    return _env("POSTGRES_DSN")


def _probe_dsn() -> str:
    return _env("AGENT_CI_DSN")


@pytest.fixture(scope="module")
def ci_ready(postgres_available) -> str:
    """Канал проб обязан быть задан и роль agent_ci_probe — жива (миграция biz_0003)."""
    dsn = _probe_dsn()
    if not dsn:
        pytest.skip("AGENT_CI_DSN не задан — CI-пробы S83 не собраны (opциональный канал)")
    try:
        with psycopg.connect(dsn, connect_timeout=3) as conn:
            role = conn.execute("SELECT current_user").fetchone()[0]
    except psycopg.Error as exc:
        pytest.skip(f"роль agent_ci_probe недоступна ({exc.__class__.__name__}) — infra/migrate?")
    assert role == "agent_ci_probe"
    return dsn


@pytest.fixture()
def control_conn(postgres_available):
    with psycopg.connect(_control_dsn()) as conn:
        yield conn


@pytest.fixture()
def data_admin_conn(postgres_available, topology):
    dsn = _env("BUSINESS_POSTGRES_DSN") if topology == "split" else _control_dsn()
    with psycopg.connect(dsn) as conn:
        yield conn


@pytest.fixture()
def edge_factory(control_conn):
    """Вставляет draft-ребро в реестр; teardown удаляет все созданные строки."""
    created: list[str] = []

    def make(
        *,
        cardinality: str = "1:n",
        join_operator: str = "=",
        left_table: str = "customers",
        left_columns: str = "{customer_id}",
        right_table: str = "orders",
        right_columns: str = "{customer_id}",
    ) -> str:
        edge_id = f"ci_{uuid.uuid4().hex[:12]}"
        control_conn.execute(
            """
            INSERT INTO agent_relationships (
                edge_id, version, status, left_table, left_columns, right_table,
                right_columns, join_operator, cardinality, meaning, domain, owner
            ) VALUES (%s, 1, 'draft', %s, %s, %s, %s, %s, %s, 'ci test', 'sales', 'ci')
            """,
            (
                edge_id,
                left_table,
                left_columns,
                right_table,
                right_columns,
                join_operator,
                cardinality,
            ),
        )
        control_conn.commit()
        created.append(edge_id)
        return edge_id

    yield make
    if created:
        control_conn.execute("DELETE FROM agent_relationships WHERE edge_id = ANY(%s)", (created,))
        control_conn.commit()


def _gate(*, dry_run: bool = False) -> tuple[EdgeCiGateRunner, RecordingTracer]:
    tracer = RecordingTracer()
    runner = build_edge_ci_gate(load_settings(), tracer=tracer, dry_run=dry_run)
    return runner, tracer


def _check(report, name: str) -> object:
    return next(item for item in report.checks if item.name == name)


def test_gate_passes_seeded_edge_and_writes_report(ci_ready, edge_factory, control_conn) -> None:
    """customers(1) → orders(n): статика и пробы сходятся, отчёт записан, статус draft."""
    edge_id = edge_factory()
    runner, tracer = _gate()
    report = runner.run(edge_id)[0]

    assert report.verdict is Verdict.PASSING, report.as_json()
    assert report.edge_version == 1
    assert report.snapshot_revision
    assert report.probe_role == "agent_ci_probe"
    assert not report.errors
    for name, status in (
        (CHECK_OPERATOR, "passing"),
        (CHECK_COLUMNS, "passing"),
        (CHECK_FANOUT, "passing"),
        (CHECK_ORPHANS, "passing"),
    ):
        assert _check(report, name).status.value == status, _check(report, name)

    row = control_conn.execute(
        "SELECT status, version, ci_report->>'verdict' FROM agent_relationships WHERE edge_id = %s",
        (edge_id,),
    ).fetchone()
    assert row == ("draft", 1, "passing")
    events = [trace.event for trace in tracer.events]
    assert "edge_ci.verdict" in events
    assert "edge_ci.check" in events


def test_rerun_on_same_data_is_idempotent(ci_ready, edge_factory, control_conn) -> None:
    edge_id = edge_factory()
    runner, _ = _gate()
    runner.run(edge_id)
    first = control_conn.execute(
        "SELECT ci_report->>'probed_at', ci_report->>'fingerprint' FROM agent_relationships "
        "WHERE edge_id = %s",
        (edge_id,),
    ).fetchone()
    # Statement-триггер реестра стреляет и на UPDATE с 0 строк: no-op-запись
    # обязана НЕ выполняться вовсе (I2 ревью S83).
    control_conn.rollback()
    version_before = control_conn.execute(
        "SELECT version FROM settings_version WHERE name = 'relationships'"
    ).fetchone()[0]

    runner.run(edge_id)
    second = control_conn.execute(
        "SELECT ci_report->>'probed_at', ci_report->>'fingerprint' FROM agent_relationships "
        "WHERE edge_id = %s",
        (edge_id,),
    ).fetchone()
    control_conn.rollback()
    version_after = control_conn.execute(
        "SELECT version FROM settings_version WHERE name = 'relationships'"
    ).fetchone()[0]

    assert first == second
    assert version_after == version_before


def test_fanout_mismatch_fails(ci_ready, edge_factory) -> None:
    edge_id = edge_factory(cardinality="n:1")
    report = _gate()[0].run(edge_id)[0]
    assert report.verdict is Verdict.FAILING
    assert _check(report, CHECK_FANOUT).status.value == "failing"


def test_unsupported_operator_fails_without_probes(ci_ready, edge_factory) -> None:
    edge_id = edge_factory(join_operator="!=")
    report = _gate()[0].run(edge_id)[0]
    assert report.verdict is Verdict.FAILING
    assert _check(report, CHECK_OPERATOR).status.value == "failing"
    assert _check(report, CHECK_FANOUT).status.value == "skipped"


def test_missing_column_fails(ci_ready, edge_factory) -> None:
    edge_id = edge_factory(left_columns="{no_such_column}")
    report = _gate()[0].run(edge_id)[0]
    assert report.verdict is Verdict.FAILING
    assert _check(report, CHECK_COLUMNS).status.value == "failing"


def test_key_length_mismatch_is_failing_not_passing(ci_ready, edge_factory) -> None:
    """Critical ревью S83: 1 колонка слева против 2 справа — заявка не подтверждена."""
    edge_id = edge_factory(left_columns="{customer_id}", right_columns="{customer_id,status}")
    report = _gate()[0].run(edge_id)[0]
    assert report.verdict is Verdict.FAILING, report.as_json()
    columns = _check(report, CHECK_COLUMNS)
    assert columns.status.value == "failing"
    assert columns.code == "column_count_mismatch"
    # Пробы не идут по неполной заявке — они skipped, а не passing.
    assert _check(report, CHECK_FANOUT).status.value == "skipped"


def test_table_outside_allowlist_is_failing(ci_ready, edge_factory) -> None:
    """Опровергнутый allowlist — `failing`, свежесть не перетирается (I3)."""
    edge_id = edge_factory(left_table="settings_version")
    report = _gate()[0].run(edge_id)[0]
    assert _check(report, CHECK_ALLOWLIST).status.value == "failing"
    assert report.verdict is Verdict.FAILING, report.as_json()
    freshness = _check(report, CHECK_SNAPSHOT_FRESHNESS)
    assert freshness.status.value == "passing"
    assert _check(report, CHECK_COLUMNS).status.value == "skipped"
    assert _exit_code((report,), dry_run=False) == 1


def test_write_report_rejects_changed_edge_version(ci_ready, edge_factory) -> None:
    edge_id = edge_factory()
    runner, _ = _gate()
    report = runner.run(edge_id)[0]
    probe = PgEdgeCiProbe(
        _control_dsn(),
        _probe_dsn(),
        schema_name="public",
        max_scan_rows=200_000,
        overlap_rows=100,
        timeout_s=5,
    )
    with pytest.raises(EdgeCiWriteConflictError):
        probe.write_report(edge_id, report.edge_version + 1, report.as_json())


def test_dry_run_does_not_write_report(ci_ready, edge_factory, control_conn) -> None:
    edge_id = edge_factory()
    report = _gate(dry_run=True)[0].run(edge_id)[0]
    assert report.verdict is Verdict.ERROR
    probes = {item.name: item for item in report.checks}
    assert probes[CHECK_FANOUT].code == "dry_run"
    row = control_conn.execute(
        "SELECT ci_report FROM agent_relationships WHERE edge_id = %s", (edge_id,)
    ).fetchone()
    assert row == (None,)


def test_cast_retry_confirms_int_text_pair(ci_ready, data_admin_conn) -> None:
    """int↔text пара: plain join падает 42883, retry с ::text возвращает строку (I-1)."""
    suffix = uuid.uuid4().hex[:8]
    left_table = f"ci_cast_left_{suffix}"
    right_table = f"ci_cast_right_{suffix}"
    probe = PgEdgeCiProbe(
        _control_dsn(),
        _probe_dsn(),
        schema_name="public",
        max_scan_rows=1000,
        overlap_rows=100,
        timeout_s=5,
    )
    try:
        with data_admin_conn.cursor() as cur:
            cur.execute(
                pgsql.SQL("CREATE TABLE {} (id integer)").format(pgsql.Identifier(left_table))
            )
            cur.execute(
                pgsql.SQL("CREATE TABLE {} (id text)").format(pgsql.Identifier(right_table))
            )
            cur.execute(pgsql.SQL("INSERT INTO {} VALUES (1)").format(pgsql.Identifier(left_table)))
            cur.execute(
                pgsql.SQL("INSERT INTO {} VALUES ('1')").format(pgsql.Identifier(right_table))
            )
            cur.execute(
                pgsql.SQL("GRANT SELECT ON {}, {} TO agent_ci_probe").format(
                    pgsql.Identifier(left_table), pgsql.Identifier(right_table)
                )
            )
        data_admin_conn.commit()
        edge = EdgeDefinition(
            edge_id="cast-probe",
            version=1,
            status="draft",
            left_table=left_table,
            left_columns=("id",),
            right_table=right_table,
            right_columns=("id",),
            join_operator="=",
            join_type="inner",
            cardinality="1:1",
        )
        bundle = probe.measure(
            edge,
            left_columns=("id",),
            right_columns=("id",),
            cast_required=False,
        )
    finally:
        with data_admin_conn.cursor() as cur:
            cur.execute(pgsql.SQL("DROP TABLE IF EXISTS {}").format(pgsql.Identifier(left_table)))
            cur.execute(pgsql.SQL("DROP TABLE IF EXISTS {}").format(pgsql.Identifier(right_table)))
        data_admin_conn.commit()

    assert bundle.join_probe is not None
    assert bundle.join_probe.found is True
    assert bundle.join_probe.cast_retry is True
    assert bundle.overlap is not None
    assert bundle.overlap.matched == 1


def test_orphan_denominator_counts_null_keys(ci_ready, data_admin_conn) -> None:
    """NULL в ключе — сирота по семантике join: доля считается от ВСЕХ строк (регресс S83).

    Раньше знаменатель отбрасывал `IS NULL`, и строка с NULL-ключом не попадала
    ни в числитель (она сирота), ни в знаменатель — доля занижалась.
    """
    suffix = uuid.uuid4().hex[:8]
    parent_table = f"ci_orph_parent_{suffix}"
    child_table = f"ci_orph_child_{suffix}"
    probe = PgEdgeCiProbe(
        _control_dsn(),
        _probe_dsn(),
        schema_name="public",
        max_scan_rows=1000,
        overlap_rows=100,
        timeout_s=5,
    )
    try:
        with data_admin_conn.cursor() as cur:
            cur.execute(
                pgsql.SQL("CREATE TABLE {} (id integer)").format(pgsql.Identifier(parent_table))
            )
            cur.execute(
                pgsql.SQL("CREATE TABLE {} (id integer)").format(pgsql.Identifier(child_table))
            )
            cur.execute(
                pgsql.SQL("INSERT INTO {} VALUES (1)").format(pgsql.Identifier(parent_table))
            )
            cur.execute(
                pgsql.SQL("INSERT INTO {} VALUES (1), (NULL), (2)").format(
                    pgsql.Identifier(child_table)
                )
            )
            cur.execute(
                pgsql.SQL("GRANT SELECT ON {}, {} TO agent_ci_probe").format(
                    pgsql.Identifier(parent_table), pgsql.Identifier(child_table)
                )
            )
        data_admin_conn.commit()
        edge = EdgeDefinition(
            edge_id="null-key-probe",
            version=1,
            status="draft",
            left_table=parent_table,
            left_columns=("id",),
            right_table=child_table,
            right_columns=("id",),
            join_operator="=",
            join_type="inner",
            cardinality="1:n",
        )
        bundle = probe.measure(
            edge,
            left_columns=("id",),
            right_columns=("id",),
            cast_required=False,
        )
    finally:
        with data_admin_conn.cursor() as cur:
            cur.execute(pgsql.SQL("DROP TABLE IF EXISTS {}").format(pgsql.Identifier(child_table)))
            cur.execute(pgsql.SQL("DROP TABLE IF EXISTS {}").format(pgsql.Identifier(parent_table)))
        data_admin_conn.commit()

    right = bundle.orphans["right"]
    assert right.rows == 3, "знаменатель доли сирот — все строки, включая NULL-ключ"
    assert right.orphans == 2, "NULL-ключ и несуществующий id — обе строки сироты"


def test_probe_channel_with_foreign_role_is_rejected(ci_ready) -> None:
    """R3/I7: канал с правами владельца — не граница RBAC/RLS, пробы не идут."""
    probe = PgEdgeCiProbe(
        _control_dsn(),
        _control_dsn(),
        schema_name="public",
        max_scan_rows=1000,
        overlap_rows=100,
        timeout_s=5,
    )
    edge = EdgeDefinition(
        edge_id="foreign-role-probe",
        version=1,
        status="draft",
        left_table="customers",
        left_columns=("customer_id",),
        right_table="orders",
        right_columns=("customer_id",),
        join_operator="=",
        join_type="inner",
        cardinality="1:n",
    )
    with pytest.raises(EdgeCiProbeRoleError):
        probe.measure(
            edge,
            left_columns=("customer_id",),
            right_columns=("customer_id",),
            cast_required=False,
        )
