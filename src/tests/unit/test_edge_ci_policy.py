"""Юнит-тесты политики CI-гейта рёбер (S83/BL-067 3.1; ADR-006 §4.2).

Проверяют чистые решения domain: совместимость типов, форму fan-out, стороны
уникальности/сирот, вердикт (включая `skipped`), проверки статики и проб,
контракт отчёта (порядок, fingerprint без времени).
"""

import json

import pytest

from text_to_sql_agent.domain.edge_ci import (
    CHECK_ALLOWLIST,
    CHECK_COLUMNS,
    CHECK_FANOUT,
    CHECK_JOIN_PROBE,
    CHECK_ORDER,
    CHECK_ORPHANS,
    CHECK_UNIQUENESS,
    CHECK_VALUE_OVERLAP,
    CODE_COLUMN_COUNT_MISMATCH,
    CODE_FANOUT_MISMATCH,
    CODE_JOIN_NO_ROWS,
    CODE_KEY_NOT_UNIQUE,
    CODE_NO_ROWS,
    CODE_NOT_APPLICABLE,
    CODE_OPERATOR_UNSUPPORTED,
    CODE_ORPHANS_PRESENT,
    CODE_TYPE_INCOMPATIBLE,
    CODE_TYPES_CAST_REQUIRED,
    CODE_TYPES_COMPATIBLE,
    CODE_UNIQUE_DECLARED,
    CODE_VALUE_OVERLAP_ZERO,
    CheckStatus,
    CiReport,
    EdgeDefinition,
    JoinProbeMeasurement,
    OrphanMeasurement,
    OverlapMeasurement,
    SideMeasurement,
    TableFacts,
    Verdict,
    columns_check,
    decide_verdict,
    declared_keys_check,
    fanout_check,
    fanout_matches,
    join_probe_check,
    key_declared_check,
    operator_check,
    orphans_check,
    orphans_required,
    parse_cardinality,
    types_check,
    types_compatible,
    unique_sides,
    uniqueness_check,
    value_overlap_check,
)
from text_to_sql_agent.domain.edge_ci import check as make_check


def _edge(**overrides: object) -> EdgeDefinition:
    values: dict[str, object] = {
        "edge_id": "e_test",
        "version": 1,
        "status": "draft",
        "left_table": "customers",
        "left_columns": ("customer_id",),
        "right_table": "orders",
        "right_columns": ("customer_id",),
        "join_operator": "=",
        "join_type": "inner",
        "cardinality": "1:n",
    }
    values.update(overrides)
    return EdgeDefinition(**values)  # type: ignore[arg-type]


def _facts() -> dict[str, TableFacts]:
    return {
        "customers": TableFacts(
            table="customers",
            columns={"customer_id": "integer", "email": "text"},
            unique_keys=(("customer_id",),),
        ),
        "orders": TableFacts(
            table="orders",
            columns={"order_id": "integer", "customer_id": "integer"},
            unique_keys=(("order_id",),),
        ),
    }


def _report(checks: tuple) -> CiReport:
    return CiReport(
        edge_id="e_test",
        edge_version=3,
        verdict=decide_verdict(checks),
        checks=checks,
        snapshot_revision="v1:abc",
        ds_id="pg",
        schema_name="public",
        conn_ref="AGENT_RO_DSN",
        probe_role="agent_ci_probe",
        cost={"statements": 5, "elapsed_ms": 12, "estimated_customers": 20},
        errors=(),
        probed_at="2026-12-08T00:00:00+00:00",
    )


# --- Типы ---


@pytest.mark.parametrize(
    ("left", "right", "expected"),
    [
        ("integer", "integer", CODE_TYPES_COMPATIBLE),
        ("integer", "numeric", CODE_TYPES_COMPATIBLE),
        ("character varying", "text", CODE_TYPES_COMPATIBLE),
        ("uuid", "text", CODE_TYPES_CAST_REQUIRED),
        ("integer", "text", CODE_TYPES_CAST_REQUIRED),
        ("numeric", "character varying", CODE_TYPES_CAST_REQUIRED),
        ("uuid", "integer", CODE_TYPE_INCOMPATIBLE),
        ("timestamp with time zone", "integer", CODE_TYPE_INCOMPATIBLE),
        ("jsonb", "text", CODE_TYPE_INCOMPATIBLE),
    ],
)
def test_types_compatible_matrix(left: str, right: str, expected: str) -> None:
    assert types_compatible(left, right) == expected


def test_typmod_type_string_is_not_a_family_input() -> None:
    """S89/BL-100: семейства CI-гейта — по базовому `data_type`.

    `type_modifier` (`numeric(12, 2)`) — отдельное поле рендера DDL; если бы им
    подменяли `data_type`, семейство стало бы `unknown` и совместимая пара
    `numeric ↔ integer` ложно провалилась бы.
    """
    assert types_compatible("numeric", "integer") == CODE_TYPES_COMPATIBLE
    assert types_compatible("numeric(12, 2)", "integer") == CODE_TYPE_INCOMPATIBLE


def test_types_check_cast_required_is_passing_with_code() -> None:
    edge = _edge(left_columns=("email",), right_columns=("customer_id",))
    facts = _facts()
    result = types_check(edge, facts)
    assert result.status is CheckStatus.PASSING
    assert result.code == CODE_TYPES_CAST_REQUIRED


def test_types_check_incompatible_is_failing() -> None:
    facts = _facts()
    facts["orders"].columns["customer_id"] = "uuid"
    result = types_check(_edge(), facts)
    assert result.status is CheckStatus.FAILING
    assert result.code == CODE_TYPE_INCOMPATIBLE


# --- Колонки/оператор/объявленный ключ ---


def test_columns_check_missing_column_is_failing() -> None:
    result = columns_check(_edge(left_columns=("absent",)), _facts())
    assert result.status is CheckStatus.FAILING
    assert result.evidence["missing"] == {"left": ["absent"]}


@pytest.mark.parametrize(
    ("left_columns", "right_columns"),
    [
        (("customer_id",), ("customer_id", "order_id")),
        ((), ("customer_id",)),
        (("customer_id",), ()),
        ((), ()),
    ],
)
def test_columns_check_rejects_invalid_key_shape(
    left_columns: tuple[str, ...], right_columns: tuple[str, ...]
) -> None:
    """Critical ревью S83: разная длина/пустота ключа — failing, не «сравнили префикс»."""
    result = columns_check(_edge(left_columns=left_columns, right_columns=right_columns), _facts())
    assert result.status is CheckStatus.FAILING
    assert result.code == CODE_COLUMN_COUNT_MISMATCH
    assert result.evidence == {
        "left_columns": len(left_columns),
        "right_columns": len(right_columns),
    }


def test_types_check_rejects_invalid_key_shape() -> None:
    """Defense in depth: types не имеет права молча zip-нуть префикс пар."""
    result = types_check(
        _edge(left_columns=("customer_id",), right_columns=("customer_id", "order_id")),
        _facts(),
    )
    assert result.status is CheckStatus.FAILING
    assert result.code == CODE_COLUMN_COUNT_MISMATCH


def test_operator_check_rejects_non_equality() -> None:
    result = operator_check(_edge(join_operator="!="))
    assert result.status is CheckStatus.FAILING
    assert result.code == CODE_OPERATOR_UNSUPPORTED


def test_key_declared_exact_columns_only() -> None:
    facts = _facts()
    declared, result = key_declared_check(_edge(), facts, side="left")
    assert declared is True
    assert result.code == CODE_UNIQUE_DECLARED
    # Правая сторона (n) ключ не объявлен — UNIQUE(order_id) не про customer_id.
    declared_right, result_right = key_declared_check(_edge(), facts, side="right")
    assert declared_right is False
    assert result_right.evidence == {"declared": []}


def test_declared_keys_check_aggregates_sides_in_domain() -> None:
    """Production-путь `key_declared` — доменная агрегация, не копия в composition."""
    result, declared = declared_keys_check(_edge(), _facts())
    assert declared == {"left": True}
    assert result.status is CheckStatus.PASSING
    assert result.code == CODE_UNIQUE_DECLARED
    assert result.evidence == {"declared": ["left"]}


# --- Кардинальность ---


def test_parse_cardinality_normalizes_and_rejects_unknown() -> None:
    assert parse_cardinality(" 1 : N ") == "1:n"
    assert parse_cardinality("many-to-one") is None
    assert unique_sides("1:n") == ("left",)
    assert unique_sides("n:1") == ("right",)
    assert orphans_required("n:1") == ("left",)


@pytest.mark.parametrize(
    ("cardinality", "left_max", "right_max", "matches"),
    [
        ("1:n", 1, 20, True),
        ("1:n", 1, 1, False),
        ("n:1", 20, 1, True),
        ("1:1", 1, 1, True),
        ("1:1", 1, 2, False),
        ("n:m", 3, 4, True),
    ],
)
def test_fanout_matches(cardinality: str, left_max: int, right_max: int, matches: bool) -> None:
    ok, declared = fanout_matches(cardinality, left_max, right_max)
    assert ok is matches
    assert declared["expected"] == cardinality


def test_fanout_check_unknown_cardinality_is_error() -> None:
    measurements = {
        "left": SideMeasurement("customers", 20, 1),
        "right": SideMeasurement("orders", 400, 20),
    }
    result = fanout_check("many-to-many", measurements)
    assert result.status is CheckStatus.ERROR


def test_fanout_check_mismatch_is_failing() -> None:
    measurements = {
        "left": SideMeasurement("customers", 20, 1),
        "right": SideMeasurement("orders", 400, 20),
    }
    result = fanout_check("1:1", measurements)
    assert result.status is CheckStatus.FAILING
    assert result.code == CODE_FANOUT_MISMATCH


# --- Уникальность/сироты/overlap/join-probe ---


def test_uniqueness_declared_wins_over_measurement() -> None:
    measurements = {"left": SideMeasurement("customers", 20, 5)}
    result = uniqueness_check("1:n", measurements, {"left": True})
    assert result.status is CheckStatus.PASSING
    assert result.evidence["left_source"] == "snapshot"


def test_uniqueness_measured_duplicates_is_failing() -> None:
    result = uniqueness_check("1:n", {"left": SideMeasurement("customers", 20, 2)}, {"left": False})
    assert result.status is CheckStatus.FAILING
    assert result.code == CODE_KEY_NOT_UNIQUE


def test_uniqueness_empty_table_is_error() -> None:
    result = uniqueness_check("1:n", {"left": SideMeasurement("customers", 0, 0)}, {"left": False})
    assert result.status is CheckStatus.ERROR
    assert result.code == CODE_NO_ROWS


def test_uniqueness_missing_measurement_is_error() -> None:
    result = uniqueness_check("1:n", {}, {"left": False})
    assert result.status is CheckStatus.ERROR


def test_orphans_present_is_failing() -> None:
    result = orphans_check("1:n", {"right": OrphanMeasurement("orders", 400, 30)}, {"left": True})
    assert result.status is CheckStatus.FAILING
    assert result.code == CODE_ORPHANS_PRESENT


def test_orphans_zero_is_passing() -> None:
    result = orphans_check("1:n", {"right": OrphanMeasurement("orders", 400, 0)}, {"left": True})
    assert result.status is CheckStatus.PASSING


def test_value_overlap_zero_is_failing() -> None:
    result = value_overlap_check(OverlapMeasurement(sampled=100, matched=0))
    assert result.status is CheckStatus.FAILING
    assert result.code == CODE_VALUE_OVERLAP_ZERO


def test_value_overlap_empty_sample_is_error() -> None:
    result = value_overlap_check(OverlapMeasurement(sampled=0, matched=0))
    assert result.status is CheckStatus.ERROR


def test_join_probe_no_rows_is_failing() -> None:
    result = join_probe_check(JoinProbeMeasurement(found=False, cast_retry=False))
    assert result.status is CheckStatus.FAILING
    assert result.code == CODE_JOIN_NO_ROWS


def test_join_probe_cast_retry_found_is_passing() -> None:
    result = join_probe_check(JoinProbeMeasurement(found=True, cast_retry=True))
    assert result.status is CheckStatus.PASSING
    assert result.evidence == {"cast_retry": True}


# --- Вердикт и контракт отчёта ---


def test_decide_verdict_precedence() -> None:
    passing = make_check(CHECK_ALLOWLIST, CheckStatus.PASSING, "ok")
    failing = make_check(CHECK_FANOUT, CheckStatus.FAILING, "fanout_mismatch")
    error = make_check(CHECK_JOIN_PROBE, CheckStatus.ERROR, "probe_failed")
    skipped = make_check(CHECK_ORPHANS, CheckStatus.SKIPPED, CODE_NOT_APPLICABLE)
    assert decide_verdict((passing,)) is Verdict.PASSING
    assert decide_verdict((passing, failing, skipped)) is Verdict.FAILING
    assert decide_verdict((failing, error)) is Verdict.ERROR
    assert decide_verdict((skipped,)) is Verdict.ERROR
    assert decide_verdict(()) is Verdict.ERROR


def test_check_order_is_unique_and_covers_report() -> None:
    assert len(CHECK_ORDER) == len(set(CHECK_ORDER))
    assert CHECK_ORDER[0] == "snapshot_freshness"
    assert CHECK_COLUMNS in CHECK_ORDER
    assert CHECK_UNIQUENESS in CHECK_ORDER
    assert CHECK_VALUE_OVERLAP in CHECK_ORDER


def test_report_fingerprint_ignores_time_and_estimates() -> None:
    checks = (make_check(CHECK_ALLOWLIST, CheckStatus.PASSING, "ok"),)
    first = _report(checks)
    second = CiReport(
        edge_id=first.edge_id,
        edge_version=first.edge_version,
        verdict=first.verdict,
        checks=checks,
        snapshot_revision=first.snapshot_revision,
        ds_id=first.ds_id,
        schema_name=first.schema_name,
        conn_ref=first.conn_ref,
        probe_role=first.probe_role,
        cost={"statements": 5, "elapsed_ms": 999, "estimated_customers": 999},
        errors=(),
        probed_at="2027-01-01T00:00:00+00:00",
    )
    assert first.fingerprint() == second.fingerprint()


def test_report_fingerprint_changes_with_verdict() -> None:
    passing = _report((make_check(CHECK_ALLOWLIST, CheckStatus.PASSING, "ok"),))
    failing = _report((make_check(CHECK_ALLOWLIST, CheckStatus.FAILING, "denied"),))
    assert passing.fingerprint() != failing.fingerprint()


def test_report_json_has_contract_fields_and_no_dsn() -> None:
    payload = _report((make_check(CHECK_ALLOWLIST, CheckStatus.PASSING, "ok"),)).as_json()
    for key in (
        "version",
        "edge_id",
        "edge_version",
        "verdict",
        "checks",
        "snapshot_revision",
        "probe_role",
        "cost",
        "errors",
        "probed_at",
        "fingerprint",
    ):
        assert key in payload
    serialized = json.dumps(payload, ensure_ascii=False)
    assert "postgresql://" not in serialized
    assert payload["checks"][0]["status"] == "passing"
