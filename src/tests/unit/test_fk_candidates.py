"""Unit-тесты evidence и ранжирования очереди FK-кандидатов (S90/BL-105).

Проверяют чистую часть (domain): статику типов, сборку evidence, fingerprint
(идемпотентность R2) и детерминированный рейтинг (R5). SQL/БД — integration.
"""

from text_to_sql_agent.domain.edge_ci import (
    CHECK_JOIN_PROBE,
    CHECK_TYPES,
    CHECK_VALUE_OVERLAP,
    CODE_NOT_APPLICABLE,
    CODE_TYPE_INCOMPATIBLE,
    CODE_TYPES_CAST_REQUIRED,
    CheckStatus,
    JoinProbeMeasurement,
    OverlapMeasurement,
    ProbeBundle,
    Verdict,
)
from text_to_sql_agent.domain.fk_candidates import (
    FkCandidateRow,
    build_candidate_evidence,
    candidate_types_check,
    rank_candidates,
)


def _candidate(candidate_id: int = 1) -> FkCandidateRow:
    return FkCandidateRow(
        candidate_id=candidate_id,
        ds_id="pg",
        schema_name="public",
        left_table="orders",
        left_columns=("customer_id",),
        right_table="customers",
        right_columns=("customer_id",),
    )


def _types_ok() -> object:
    return candidate_types_check(
        ("customer_id",),
        ("customer_id",),
        {"customer_id": "bigint"},
        {"customer_id": "bigint"},
    )


def _bundle(*, matched: int = 3, sampled: int = 10, found: bool = True) -> ProbeBundle:
    return ProbeBundle(
        overlap=OverlapMeasurement(sampled=sampled, matched=matched),
        join_probe=JoinProbeMeasurement(found=found, cast_retry=False),
        cost={"statements": 2, "elapsed_ms": 12},
    )


def test_types_cast_retry_and_incompatible() -> None:
    cast = candidate_types_check(("status",), ("id",), {"status": "text"}, {"id": "bigint"})
    assert cast.status is CheckStatus.PASSING
    assert cast.code == CODE_TYPES_CAST_REQUIRED

    incompatible = candidate_types_check(
        ("customer_id",), ("hired_at",), {"customer_id": "bigint"}, {"hired_at": "date"}
    )
    assert incompatible.status is CheckStatus.FAILING
    assert incompatible.code == CODE_TYPE_INCOMPATIBLE


def test_types_missing_column_is_failing() -> None:
    result = candidate_types_check(("missing",), ("id",), {"other": "bigint"}, {"id": "bigint"})
    assert result.status is CheckStatus.FAILING
    assert result.evidence["missing"]["left"] == ["missing"]


def test_types_failing_skips_probes() -> None:
    types = candidate_types_check(
        ("customer_id",), ("hired_at",), {"customer_id": "bigint"}, {"hired_at": "date"}
    )
    evidence = build_candidate_evidence(
        _candidate(), "v2:" + "a" * 64, types_check=types, bundle=None
    )
    assert evidence.verdict is Verdict.FAILING
    by_name = {item.name: item for item in evidence.checks}
    assert by_name[CHECK_VALUE_OVERLAP].status is CheckStatus.SKIPPED
    assert by_name[CHECK_JOIN_PROBE].status is CheckStatus.SKIPPED
    assert by_name[CHECK_VALUE_OVERLAP].code == CODE_NOT_APPLICABLE


def test_probe_failure_is_error_not_ok() -> None:
    evidence = build_candidate_evidence(
        _candidate(), "v2:" + "b" * 64, types_check=_types_ok(), bundle=None
    )
    assert evidence.verdict is Verdict.ERROR
    measured = [item for item in evidence.checks if item.name != CHECK_TYPES]
    assert all(item.status is CheckStatus.ERROR for item in measured)


def test_fingerprint_ignores_time_and_estimates() -> None:
    first = build_candidate_evidence(
        _candidate(), "v2:" + "c" * 64, types_check=_types_ok(), bundle=_bundle(matched=3)
    )
    second = build_candidate_evidence(
        _candidate(), "v2:" + "c" * 64, types_check=_types_ok(), bundle=_bundle(matched=3)
    )
    second = type(second)(
        candidate=second.candidate,
        snapshot_revision=second.snapshot_revision,
        verdict=second.verdict,
        checks=second.checks,
        cost={**second.cost, "elapsed_ms": 999, "estimated_orders": 400},
        errors=second.errors,
    )
    assert first.fingerprint() == second.fingerprint()
    changed = build_candidate_evidence(
        _candidate(), "v2:" + "c" * 64, types_check=_types_ok(), bundle=_bundle(matched=4)
    )
    assert first.fingerprint() != changed.fingerprint()


def test_rank_confirmed_by_overlap_then_unmeasured_by_id() -> None:
    first = build_candidate_evidence(
        _candidate(1), "v2:" + "d" * 64, types_check=_types_ok(), bundle=_bundle(matched=5)
    )
    second = build_candidate_evidence(
        _candidate(2), "v2:" + "d" * 64, types_check=_types_ok(), bundle=_bundle(matched=9)
    )
    third = build_candidate_evidence(
        _candidate(3),
        "v2:" + "d" * 64,
        types_check=_types_ok(),
        bundle=_bundle(matched=0, found=False),
    )
    ranking = rank_candidates({1: first, 2: second, 3: third}, open_candidate_ids=(4, 3, 2, 1))
    assert [item.candidate_id for item in ranking] == [2, 1, 3, 4]
    assert [item.rank for item in ranking] == [1, 2, 3, 4]
    assert ranking[-1].verdict is None
    assert ranking[0].overlap_matched == 9


def test_rank_error_group_is_ordered_by_candidate_id_not_overlap() -> None:
    """R5: error — по `candidate_id`; измеренная доля overlap не влияет.

    Случай достижим: value-overlap прошёл (`matched > 0`), join-probe упал —
    evidence `error` с ненулевой долей. Регресс: ранжирование не должно
    поднимать такой кандидат по доле (раньше группа error сортировалась по ней).
    """

    def error_with_overlap(candidate_id: int, matched: int) -> object:
        bundle = ProbeBundle(
            overlap=OverlapMeasurement(sampled=10, matched=matched),
            cost={"statements": 1},
        )
        return build_candidate_evidence(
            _candidate(candidate_id), "v2:" + "e" * 64, types_check=_types_ok(), bundle=bundle
        )

    evidence = {1: error_with_overlap(1, matched=1), 2: error_with_overlap(2, matched=9)}
    assert all(item.verdict is Verdict.ERROR for item in evidence.values())
    ranking = rank_candidates(evidence, open_candidate_ids=(1, 2))
    assert [item.candidate_id for item in ranking] == [1, 2]
