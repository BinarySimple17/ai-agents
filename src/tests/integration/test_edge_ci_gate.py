"""Интеграционные тесты CI-гейта рёбер (S83/BL-067 3.1; ADR-006 §4.2, ADR-013 §4a.9).

Гоняют живой контур: реестр control, текущий снимок каталога и пробы на data plane
под отдельной ролью `agent_ci_probe`. Draft-рёбра создаются фикстурой и удаляются
в teardown — production-сиды и active-строки не мутируются (ловушка S83-1).

Без инфраструктуры/канала `AGENT_CI_DSN` тесты скипаются с понятной причиной —
`make check` остаётся зелёным без Docker (правило 7 S00).
"""

import json
import os
import uuid

import psycopg
import pytest
from psycopg import sql as pgsql

from apps.edge_ci_gate import _exit_code
from text_to_sql_agent.composition.edge_ci import (
    EdgeActivationRefused,
    EdgeCiGateRunner,
    build_edge_activator,
    build_edge_ci_gate,
)
from text_to_sql_agent.config.settings import load_settings
from text_to_sql_agent.domain.edge_ci import (
    CHECK_ALLOWLIST,
    CHECK_COLUMNS,
    CHECK_FANOUT,
    CHECK_JOIN_PROBE,
    CHECK_OPERATOR,
    CHECK_ORPHANS,
    CHECK_SNAPSHOT_FRESHNESS,
    CHECK_TYPES,
    CHECK_UNIQUENESS,
    CHECK_VALUE_OVERLAP,
    CODE_COST_GUARD,
    CODE_FANOUT_MISMATCH,
    CODE_JOIN_NO_ROWS,
    CODE_KEY_NOT_UNIQUE,
    CODE_PROBE_FAILED,
    CODE_TYPE_INCOMPATIBLE,
    CODE_VALUE_OVERLAP_ZERO,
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
def writer_conn(postgres_available):
    """Канал владельца реестра (S84/R3): активация и негативные проверки грантов."""
    dsn = _env("REGISTRY_WRITER_DSN")
    if not dsn:
        pytest.skip("REGISTRY_WRITER_DSN не задан — канал активации не собран (S84)")
    try:
        conn = psycopg.connect(dsn, connect_timeout=3)
    except psycopg.Error as exc:
        pytest.skip(f"канал registry_writer недоступен ({exc.__class__.__name__}) — infra?")
    yield conn
    conn.close()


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


def _gate_with(registry: PgEdgeCiProbe) -> EdgeCiGateRunner:
    """Гейт с подменённым каналом проб (недоступный источник, cost-guard)."""
    return build_edge_ci_gate(load_settings(), tracer=RecordingTracer(), registry=registry)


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


def test_type_mismatch_is_failing_and_probes_skipped(ci_ready, edge_factory) -> None:
    """int vs date: заявка опровергнута снимком — `failing`, пробы не тратятся.

    Проба такого ключа упала бы на несовместимом операторе и превратила бы
    `failing` в `error` (матрица S85: несовместимые типы).
    """
    edge_id = edge_factory(
        left_table="customers",
        left_columns="{customer_id}",
        right_table="campaigns",
        right_columns="{started_at}",
    )
    report = _gate()[0].run(edge_id)[0]
    types = _check(report, CHECK_TYPES)
    assert types.status.value == "failing", report.as_json()
    assert types.code == CODE_TYPE_INCOMPATIBLE
    assert report.verdict is Verdict.FAILING, report.as_json()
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


def test_fanout_mismatch_reverse_direction_fails(ci_ready, edge_factory) -> None:
    """Обратная сторона: заявлено `1:n` на orders→customers при фактическом n:1."""
    edge_id = edge_factory(
        left_table="orders",
        left_columns="{customer_id}",
        right_table="customers",
        right_columns="{customer_id}",
        cardinality="1:n",
    )
    report = _gate()[0].run(edge_id)[0]
    fanout = _check(report, CHECK_FANOUT)
    assert fanout.status.value == "failing", report.as_json()
    assert fanout.code == CODE_FANOUT_MISMATCH
    assert report.verdict is Verdict.FAILING


def test_measured_duplicate_key_fails_uniqueness(ci_ready, edge_factory) -> None:
    """Сторона «1» не уникальна по данным (повторы customer_id в orders)."""
    edge_id = edge_factory(
        left_table="orders",
        left_columns="{customer_id}",
        right_table="customers",
        right_columns="{customer_id}",
        cardinality="1:n",
    )
    report = _gate()[0].run(edge_id)[0]
    uniqueness = _check(report, CHECK_UNIQUENESS)
    assert uniqueness.status.value == "failing", report.as_json()
    assert uniqueness.code == CODE_KEY_NOT_UNIQUE
    assert uniqueness.declared["unique_sides"] == ["left"]


def test_zero_value_overlap_fails(ci_ready, edge_factory) -> None:
    """Связность данными: у ключей нет ни одного общего значения (country vs status)."""
    edge_id = edge_factory(
        left_table="customers",
        left_columns="{country}",
        right_table="orders",
        right_columns="{status}",
    )
    report = _gate()[0].run(edge_id)[0]
    overlap = _check(report, CHECK_VALUE_OVERLAP)
    assert overlap.status.value == "failing", report.as_json()
    assert overlap.code == CODE_VALUE_OVERLAP_ZERO


def test_empty_join_probe_fails(ci_ready, edge_factory) -> None:
    """join-probe не нашёл ни одной строки: заявка не подтверждена данными."""
    edge_id = edge_factory(
        left_table="customers",
        left_columns="{country}",
        right_table="orders",
        right_columns="{status}",
    )
    report = _gate()[0].run(edge_id)[0]
    probe = _check(report, CHECK_JOIN_PROBE)
    assert probe.status.value == "failing", report.as_json()
    assert probe.code == CODE_JOIN_NO_ROWS


def test_probe_cost_guard_is_error(ci_ready, edge_factory) -> None:
    """Предел скана ниже размера таблицы — `error`, а не «выборочный passing»."""
    edge_id = edge_factory()
    registry = PgEdgeCiProbe(
        _control_dsn(),
        _probe_dsn(),
        schema_name="public",
        max_scan_rows=10,
        overlap_rows=100,
        timeout_s=5,
    )
    report = _gate_with(registry).run(edge_id)[0]
    assert report.verdict is Verdict.ERROR, report.as_json()
    assert any(item["code"] == CODE_COST_GUARD for item in report.errors)
    # Уникальность PK проходит по объявленному ключу снимка, а fan-out без
    # измерений сторон — error, а не «выборочно passing».
    assert _check(report, CHECK_FANOUT).status.value == "error"


def test_source_unavailable_is_error_not_traceback(ci_ready, edge_factory, control_conn) -> None:
    """Источник проб недоступен: отчёт `error` и запись, а не падение прогона."""
    edge_id = edge_factory()
    # Keyword-форма без пароля: порт 1 закрыт, DSN не похож на credential.
    unreachable = (
        "host=127.0.0.1 port=1 user=agent_ci_probe dbname=agent_ci_probe connect_timeout=2"
    )
    registry = PgEdgeCiProbe(
        _control_dsn(),
        unreachable,
        schema_name="public",
        max_scan_rows=1000,
        overlap_rows=100,
        timeout_s=2,
        connect_timeout_s=2,
    )
    report = _gate_with(registry).run(edge_id)[0]
    assert report.verdict is Verdict.ERROR, report.as_json()
    assert any(item["code"] == CODE_PROBE_FAILED for item in report.errors)
    row = control_conn.execute(
        "SELECT status, ci_report->>'verdict' FROM agent_relationships WHERE edge_id = %s",
        (edge_id,),
    ).fetchone()
    control_conn.rollback()
    assert row == ("draft", "error")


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


# --- Активация draft → active и DB-защита (S84/BL-067 3.2–3.3; ADR-013 §4a.10) ---


def _activator():
    """Живой активатор: composition + канал registry_writer + свежесть S82."""
    tracer = RecordingTracer()
    return build_edge_activator(load_settings(), tracer=tracer), tracer


def _edge_row(control_conn, edge_id: str) -> tuple:
    row = control_conn.execute(
        "SELECT status, version, reviewed_at IS NOT NULL, ci_report->>'verdict' "
        "FROM agent_relationships WHERE edge_id = %s",
        (edge_id,),
    ).fetchone()
    control_conn.rollback()
    return row


def test_activate_passing_draft_sets_active_without_version_bump(
    ci_ready, edge_factory, control_conn
) -> None:
    """Happy path: passing-отчёт гейта → active, reviewed_at, версия не растёт (W1)."""
    edge_id = edge_factory()
    _gate()[0].run(edge_id)
    activator, tracer = _activator()
    record = activator.activate(edge_id)

    assert record["status"] == "active"
    assert record["version"] == 1
    assert _edge_row(control_conn, edge_id) == ("active", 1, True, "passing")
    assert any(trace.event == "edge_ci.activated" for trace in tracer.events)


def test_activate_requires_passing_report(ci_ready, edge_factory, control_conn) -> None:
    """failing-отчёт — отказ без изменений; событие refused с машинным кодом."""
    edge_id = edge_factory(cardinality="n:1")  # заявка опровергается пробами
    _gate()[0].run(edge_id)
    activator, tracer = _activator()
    with pytest.raises(EdgeActivationRefused) as exc:
        activator.activate(edge_id)
    assert exc.value.code == "report_not_passing"
    assert _edge_row(control_conn, edge_id) == ("draft", 1, False, "failing")
    refused = [trace for trace in tracer.events if trace.event == "edge_ci.refused"]
    assert refused and refused[-1].payload["code"] == "report_not_passing"


def test_activate_error_report_refused(ci_ready, edge_factory, control_conn) -> None:
    """`error`-отчёт (недоступность/таймаут) так же не активирует ребро, как failing."""
    edge_id = edge_factory()
    report = {
        "version": "1",
        "verdict": "error",
        "edge_version": 1,
        "snapshot_revision": "v1:error",
        "ds_id": "pg",
        "schema_name": "public",
        "fingerprint": "test",
    }
    control_conn.execute(
        "UPDATE agent_relationships SET ci_report = %s::jsonb WHERE edge_id = %s",
        (json.dumps(report), edge_id),
    )
    control_conn.commit()
    with pytest.raises(EdgeActivationRefused) as exc:
        _activator()[0].activate(edge_id)
    assert exc.value.code == "report_not_passing"
    assert _edge_row(control_conn, edge_id) == ("draft", 1, False, "error")


def test_activate_without_report_refused(ci_ready, edge_factory, control_conn) -> None:
    edge_id = edge_factory()
    with pytest.raises(EdgeActivationRefused) as exc:
        _activator()[0].activate(edge_id)
    assert exc.value.code == "no_report"
    assert _edge_row(control_conn, edge_id) == ("draft", 1, False, None)


def test_activate_with_stale_snapshot_refused(ci_ready, edge_factory, control_conn) -> None:
    """Отчёт по другому снимку: более новый снимок — проверяли другую реальность."""
    edge_id = edge_factory()
    report = {
        "version": "1",
        "verdict": "passing",
        "edge_version": 1,
        "snapshot_revision": "v1:outdated",
        "ds_id": "pg",
        "schema_name": "public",
        "fingerprint": "test",
    }
    control_conn.execute(
        "UPDATE agent_relationships SET ci_report = %s::jsonb WHERE edge_id = %s",
        (json.dumps(report), edge_id),
    )
    control_conn.commit()
    with pytest.raises(EdgeActivationRefused) as exc:
        _activator()[0].activate(edge_id)
    assert exc.value.code == "snapshot_stale"
    assert _edge_row(control_conn, edge_id)[0] == "draft"


def test_activate_non_draft_refused(ci_ready) -> None:
    with pytest.raises(EdgeActivationRefused) as exc:
        _activator()[0].activate("e_customers_orders")
    assert exc.value.code == "not_draft"


def test_registry_writer_cannot_select_or_activate_by_update(
    ci_ready, edge_factory, writer_conn, control_conn
) -> None:
    """Роль без SELECT: отчёт не читается клиентом; прямой UPDATE упирается в гейт.

    Полнотабличный UPDATE без WHERE не требует SELECT (грант UPDATE) — именно он
    и должен быть отклонён триггером `ctrl_0007`, а не правами.
    """
    edge_id = edge_factory()
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        writer_conn.execute("SELECT ci_report FROM agent_relationships LIMIT 1")
    writer_conn.rollback()
    with pytest.raises(psycopg.errors.RaiseException, match="edge_activation_refused"):
        writer_conn.execute("UPDATE agent_relationships SET status = 'active'")
    writer_conn.rollback()
    assert _edge_row(control_conn, edge_id)[0] == "draft"


def test_agent_role_cannot_write_registry(ci_ready, control_conn) -> None:
    """Агентская роль (`agent_planner`) реестр читает, но не пишет — только владелец."""
    privileges = control_conn.execute(
        "SELECT has_table_privilege('agent_planner', 'agent_relationships', 'INSERT'), "
        "has_table_privilege('agent_planner', 'agent_relationships', 'UPDATE'), "
        "has_table_privilege('agent_planner', 'agent_relationships', 'DELETE'), "
        "has_table_privilege('agent_planner', 'agent_relationships_active', 'SELECT')"
    ).fetchone()
    control_conn.rollback()
    assert privileges == (False, False, False, True)


def test_registry_writer_cannot_spoof_ci_report(
    ci_ready, edge_factory, writer_conn, control_conn
) -> None:
    """W5: подмена отчёта не владельцем таблицы отклоняется триггером."""
    edge_id = edge_factory()
    with pytest.raises(psycopg.errors.RaiseException, match="ci_report"):
        writer_conn.execute("UPDATE agent_relationships SET ci_report = '{}'::jsonb")
    writer_conn.rollback()
    assert _edge_row(control_conn, edge_id)[3] is None


def test_registry_writer_cannot_insert_active(ci_ready, writer_conn, control_conn) -> None:
    """R2: INSERT в active гейтится так же — отчёта нет, активации нет."""
    edge_id = f"ci_{uuid.uuid4().hex[:12]}"
    with pytest.raises(psycopg.errors.RaiseException, match="no_report"):
        writer_conn.execute(
            """
            INSERT INTO agent_relationships (
                edge_id, version, status, left_table, left_columns, right_table,
                right_columns, cardinality, meaning, domain, owner
            ) VALUES (%s, 1, 'active', 'customers', '{customer_id}', 'orders',
                      '{customer_id}', '1:n', 'ci insert', 'sales', 'ci')
            """,
            (edge_id,),
        )
    writer_conn.rollback()
    assert control_conn.execute(
        "SELECT count(*) FROM agent_relationships WHERE edge_id = %s", (edge_id,)
    ).fetchone() == (0,)
    control_conn.rollback()


def test_guard_rejects_owner_activation_without_report(
    ci_ready, edge_factory, control_conn
) -> None:
    """DB-гейт держит и владельца: UPDATE в active без отчёта — отказ."""
    edge_id = edge_factory()
    with pytest.raises(psycopg.errors.RaiseException, match="edge_activation_refused"):
        control_conn.execute(
            "UPDATE agent_relationships SET status = 'active' WHERE edge_id = %s", (edge_id,)
        )
    control_conn.rollback()
    assert _edge_row(control_conn, edge_id)[0] == "draft"


def test_guard_rejects_checked_columns_change_on_active(ci_ready, control_conn) -> None:
    """W7: заявка active-ребра не меняется без понижения в draft."""
    with pytest.raises(psycopg.errors.RaiseException, match="проверяемых CI колонок"):
        control_conn.execute(
            "UPDATE agent_relationships SET cardinality = '1:1' "
            "WHERE edge_id = 'e_customers_orders'"
        )
    control_conn.rollback()


def test_activation_function_privileges(ci_ready, control_conn) -> None:
    """R1: EXECUTE только registry_writer; PUBLIC и агентские роли — без права.

    Харденинг ctrl_0008: `search_path` функции — только `pg_catalog` (без
    `public`); иначе temp-двойники в `pg_temp` подменяли бы отношения (Critical
    ревью S84).
    """
    planner, writer, public = control_conn.execute(
        "SELECT has_function_privilege('agent_planner', 'agent_activate_edge(text)', 'execute'), "
        "has_function_privilege('registry_writer', 'agent_activate_edge(text)', 'execute'), "
        "has_function_privilege('public', 'agent_activate_edge(text)', 'execute')"
    ).fetchone()
    # BL-106(1): ключ — сигнатура (`regprocedure`), а не `proname`: перегрузка
    # функции свернула бы строки и проверка стала бы неполной.
    configs = dict(
        control_conn.execute(
            "SELECT p.proname || '(' || pg_get_function_identity_arguments(p.oid) || ')', "
            "p.proconfig FROM pg_proc p "
            "JOIN pg_namespace n ON n.oid = p.pronamespace "
            "WHERE p.proname = ANY(%s) AND n.nspname = 'public'",
            (["agent_activate_edge", "guard_edge_registry", "edge_activation_refusal"],),
        ).fetchall()
    )
    control_conn.rollback()
    assert planner is False
    assert writer is True
    assert public is False
    assert len(configs) == 3, f"ожидались три функции, получено: {sorted(configs)}"
    assert {signature.split("(")[0] for signature in configs} == {
        "agent_activate_edge",
        "guard_edge_registry",
        "edge_activation_refusal",
    }
    assert set(map(tuple, configs.values())) == {("search_path=pg_catalog",)}


def test_temp_tables_do_not_bypass_activation_guard(
    ci_ready, edge_factory, writer_conn, control_conn
) -> None:
    """Critical ревью S84: temp-двойники не обходят SECURITY DEFINER гейт.

    `registry_writer` может создать TEMP TABLE `pg_class`/`agent_source_snapshots`.
    До харденинга `ctrl_0007` (`search_path` c `public`, неквалифицированные имена)
    функция признавала роль владельцем таблицы (обход W5) и «свежий» снимок
    (обход snapshot_stale). После `ctrl_0008` — отказы сохраняются.
    """
    edge_id = edge_factory()
    control_conn.execute(
        "UPDATE agent_relationships SET ci_report = %s::jsonb WHERE edge_id = %s",
        (
            json.dumps(
                {
                    "version": "1",
                    "verdict": "passing",
                    "edge_version": 1,
                    "snapshot_revision": "v1:outdated",
                    "ds_id": "pg",
                    "schema_name": "public",
                    "fingerprint": "temp-shadow",
                }
            ),
            edge_id,
        ),
    )
    control_conn.commit()

    with writer_conn.cursor() as cur:
        cur.execute("CREATE TEMP TABLE pg_class (oid oid, relowner oid)")
        cur.execute(
            "INSERT INTO pg_class VALUES "
            "('agent_relationships'::regclass, current_user::regrole::oid)"
        )
        cur.execute(
            "CREATE TEMP TABLE agent_source_snapshots "
            "(ds_id text, schema_name text, revision text, is_current boolean)"
        )
        cur.execute(
            "INSERT INTO agent_source_snapshots VALUES ('pg', 'public', 'v1:outdated', true)"
        )
    # COMMIT важен: ROLLBACK после упавшего UPDATE отменил бы СОЗДАНИЕ
    # temp-таблиц (DDL транзакционен) — вторая половина теста (свежесть)
    # исполнялась бы без двойников и не проверяла бы snapshot-вектор Critical.
    writer_conn.commit()

    # W5: подмена отчёта не становится «владельческой» из-за temp pg_class.
    with pytest.raises(psycopg.errors.RaiseException, match="ci_report"):
        writer_conn.execute("UPDATE agent_relationships SET ci_report = '{}'::jsonb")
    writer_conn.rollback()
    # Свежесть: функция видит реальный public-снимок, а не temp-двойник.
    with pytest.raises(psycopg.errors.RaiseException, match="snapshot_stale"):
        writer_conn.execute("SELECT agent_activate_edge(%s)", (edge_id,))
    writer_conn.rollback()
    assert _edge_row(control_conn, edge_id)[0] == "draft"
