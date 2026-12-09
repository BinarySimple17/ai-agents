"""Integration-тесты evidence очереди FK-кандидатов (S90/BL-105).

Живой контур: очередь `agent_fk_candidates` (control), текущий снимок каталога и
пробы под ролью `agent_ci_probe`. Кандидаты создаются фикстурой и удаляются в
teardown (append-only trigger снимается точечно — прецедент `test_query_trace_writer`);
production-очередь и строки снимка не мутируются.

Без `AGENT_CI_DSN`/infra тесты скипаются с понятной причиной — `make check`
остаётся зелёным без Docker.
"""

import os

import psycopg
import pytest

from text_to_sql_agent.composition.edge_ci import EdgeCiCandidateRunner, build_fk_candidate_runner
from text_to_sql_agent.config.settings import load_settings
from text_to_sql_agent.domain.edge_ci import JoinProbeMeasurement, OverlapMeasurement, ProbeBundle
from text_to_sql_agent.domain.entities import Trace
from text_to_sql_agent.domain.fk_candidates import (
    FkCandidateRow,
    build_candidate_evidence,
    candidate_types_check,
)
from text_to_sql_agent.infrastructure.persistence.pg_fk_candidate_evidence import (
    PgFkCandidateStore,
)

_APPEND_ONLY_TRIGGER = "fk_candidate_evidence_append_only"


class RecordingTracer:
    def __init__(self) -> None:
        self.events: list[Trace] = []

    def record(self, trace: Trace) -> None:
        self.events.append(trace)


class _OnlyStore(PgFkCandidateStore):
    """Очередь, суженная до кандидатов теста: production-строки не трогаем."""

    def __init__(self, dsn: str, ids: set[int]) -> None:
        super().__init__(dsn)
        self._ids = ids

    def read_open(self, ds_id: str, schema_name: str) -> tuple[FkCandidateRow, ...]:
        return tuple(
            row for row in super().read_open(ds_id, schema_name) if row.candidate_id in self._ids
        )


def _env(name: str) -> str:
    return os.environ.get(name, "").strip()


@pytest.fixture(scope="module")
def ci_ready(postgres_available) -> str:
    dsn = _env("AGENT_CI_DSN")
    if not dsn:
        pytest.skip("AGENT_CI_DSN не задан — пробы S90 не собраны (опциональный канал)")
    try:
        with psycopg.connect(dsn, connect_timeout=3) as conn:
            role = conn.execute("SELECT current_user").fetchone()[0]
    except psycopg.Error as exc:
        pytest.skip(f"роль agent_ci_probe недоступна ({exc.__class__.__name__}) — infra/migrate?")
    assert role == "agent_ci_probe"
    return dsn


@pytest.fixture()
def control_conn(postgres_available):
    with psycopg.connect(_env("POSTGRES_DSN")) as conn:
        yield conn


@pytest.fixture()
def candidate_factory(control_conn):
    """Вставляет open-кандидата; teardown снимает trigger и удаляет свои строки."""
    created: list[int] = []

    def make(
        *,
        left_table: str = "orders",
        left_columns: tuple[str, ...] = ("status",),
        right_table: str = "customers",
        right_columns: tuple[str, ...] = ("country",),
    ) -> int:
        row = control_conn.execute(
            """
            INSERT INTO agent_fk_candidates
                (ds_id, schema_name, left_table, left_columns, right_table, right_columns)
            VALUES ('pg', 'public', %s, %s, %s, %s)
            RETURNING candidate_id
            """,
            (left_table, list(left_columns), right_table, list(right_columns)),
        ).fetchone()
        control_conn.commit()
        created.append(int(row[0]))
        return int(row[0])

    yield make
    if created:
        control_conn.execute(
            f"ALTER TABLE agent_fk_candidate_evidence DISABLE TRIGGER {_APPEND_ONLY_TRIGGER}"
        )
        control_conn.execute(
            "DELETE FROM agent_fk_candidate_evidence WHERE candidate_id = ANY(%s)", (created,)
        )
        control_conn.execute(
            f"ALTER TABLE agent_fk_candidate_evidence ENABLE TRIGGER {_APPEND_ONLY_TRIGGER}"
        )
        control_conn.execute(
            "DELETE FROM agent_fk_candidates WHERE candidate_id = ANY(%s)", (created,)
        )
        control_conn.commit()


def _runner(ids: set[int]) -> tuple[EdgeCiCandidateRunner, RecordingTracer]:
    tracer = RecordingTracer()
    runner = build_fk_candidate_runner(
        load_settings(),
        tracer=tracer,
        store=_OnlyStore(load_settings().postgres_dsn.get_secret_value(), ids),
    )
    return runner, tracer


def _evidence_rows(conn, candidate_id: int) -> list[tuple]:
    return conn.execute(
        "SELECT verdict, checks, cost, errors, fingerprint"
        " FROM agent_fk_candidate_evidence WHERE candidate_id = %s",
        (candidate_id,),
    ).fetchall()


def test_read_open_returns_candidate_identity(ci_ready, candidate_factory) -> None:
    candidate_id = candidate_factory()
    store = PgFkCandidateStore(load_settings().postgres_dsn.get_secret_value())
    rows = store.read_open("pg", "public")
    row = next(item for item in rows if item.candidate_id == candidate_id)
    assert row.left_table == "orders"
    assert row.left_columns == ("status",)
    assert row.right_table == "customers"
    assert row.right_columns == ("country",)


def test_evidence_written_once_and_repeat_is_idempotent(
    ci_ready, candidate_factory, control_conn
) -> None:
    candidate_id = candidate_factory()
    runner, tracer = _runner({candidate_id})

    first = runner.run()
    assert first.verdict.value in {"passing", "failing"}
    evidence = next(item for item in first.evidence if item.candidate.candidate_id == candidate_id)
    assert evidence.snapshot_revision.startswith("v")
    rows = _evidence_rows(control_conn, candidate_id)
    assert len(rows) == 1
    assert first.writes["written"] == 1

    second = runner.run()
    again = next(item for item in second.evidence if item.candidate.candidate_id == candidate_id)
    assert again.fingerprint() == evidence.fingerprint()
    assert second.writes["unchanged"] == 1
    assert len(_evidence_rows(control_conn, candidate_id)) == 1
    assert any(event.event == "fk_candidate.run" for event in tracer.events)


def test_zero_overlap_is_failing_but_recorded(ci_ready, candidate_factory, control_conn) -> None:
    candidate_id = candidate_factory(
        left_table="orders",
        left_columns=("status",),
        right_table="customers",
        right_columns=("name",),
    )
    runner, _ = _runner({candidate_id})
    report = runner.run()
    evidence = next(item for item in report.evidence if item.candidate.candidate_id == candidate_id)
    assert evidence.verdict.value == "failing"
    overlap = next(item for item in evidence.checks if item.name == "value_overlap")
    assert overlap.measured.get("sampled", 0) > 0
    assert len(_evidence_rows(control_conn, candidate_id)) == 1


def test_cast_required_pair_is_measured_with_cast(ci_ready, candidate_factory) -> None:
    candidate_id = candidate_factory(
        left_table="orders",
        left_columns=("status",),
        right_table="campaigns",
        right_columns=("campaign_id",),
    )
    runner, _ = _runner({candidate_id})
    report = runner.run()
    evidence = next(item for item in report.evidence if item.candidate.candidate_id == candidate_id)
    types = evidence.checks[0]
    assert types.code == "cast_required"
    assert types.status.value == "passing"
    # Проба обязана реально выполниться с retry-кастом, а не уйти в error.
    overlap = next(item for item in evidence.checks if item.name == "value_overlap")
    assert overlap.measured.get("sampled", 0) > 0
    assert "probe_failed" not in {error.get("code") for error in evidence.errors}


def test_table_outside_allowlist_is_error_without_evidence(
    ci_ready, candidate_factory, control_conn
) -> None:
    candidate_id = candidate_factory(
        left_table="secret_ledger",
        left_columns=("id",),
        right_table="customers",
        right_columns=("customer_id",),
    )
    runner, _ = _runner({candidate_id})
    report = runner.run()
    assert report.verdict.value == "error"
    assert any(
        error.get("candidate_id") == str(candidate_id)
        and error.get("code") == "table_not_allowlisted"
        for error in report.errors
    )
    assert _evidence_rows(control_conn, candidate_id) == []


def test_evidence_is_append_only(ci_ready, candidate_factory, control_conn) -> None:
    candidate_id = candidate_factory()
    runner, _ = _runner({candidate_id})
    runner.run()
    with pytest.raises(psycopg.errors.RaiseException):
        control_conn.execute(
            "UPDATE agent_fk_candidate_evidence SET verdict = 'passing' WHERE candidate_id = %s",
            (candidate_id,),
        )
    control_conn.rollback()
    with pytest.raises(psycopg.errors.RaiseException):
        control_conn.execute(
            "DELETE FROM agent_fk_candidate_evidence WHERE candidate_id = %s", (candidate_id,)
        )
    control_conn.rollback()


def test_evidence_writer_rejects_duplicate_fingerprint_directly(
    ci_ready, candidate_factory, control_conn
) -> None:
    """Уникальность (candidate_id, snapshot_revision, fingerprint) держит БД."""
    candidate_id = candidate_factory()
    store = PgFkCandidateStore(load_settings().postgres_dsn.get_secret_value())
    evidence = build_candidate_evidence(
        FkCandidateRow(
            candidate_id=candidate_id,
            ds_id="pg",
            schema_name="public",
            left_table="orders",
            left_columns=("status",),
            right_table="customers",
            right_columns=("country",),
        ),
        "v2:" + "e" * 64,
        types_check=candidate_types_check(
            ("status",),
            ("country",),
            {"status": "text"},
            {"country": "text"},
        ),
        bundle=ProbeBundle(
            overlap=OverlapMeasurement(sampled=10, matched=5),
            join_probe=JoinProbeMeasurement(found=True, cast_retry=False),
            cost={"statements": 2},
        ),
    )
    assert store.write_evidence(evidence) == "written"
    assert store.write_evidence(evidence) == "unchanged"
    assert len(_evidence_rows(control_conn, candidate_id)) == 1
