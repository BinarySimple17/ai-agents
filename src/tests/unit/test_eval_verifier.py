"""Unit-тесты детерминированного верификатора (S55/feat-032, Task 3).

Проверяется: равенство множеств строк независимо от порядка; допуск чисел;
несовпадение колонок/лишние строки — fail; усечение — indeterminate; пустой
результат агента — fail; ошибка gold SQL — indeterminate (дефект датасета);
промах eval-захвата — indeterminate (не ложный pass/fail, D-072 R3).
Строки агента берутся из eval-only захвата фактического исполнения — SQL
агента не переисполняется.
"""

from decimal import Decimal

from apps.eval_verifier import (
    _sort_token,
    verify_agent_rows,
    verify_gold_against_state,
    verify_results,
)
from text_to_sql_agent.application.ports.eval_rows import CapturedRows
from text_to_sql_agent.application.ports.sql_executor import (
    QueryRequest,
    QueryResult,
    SQLExecutionError,
    SQLFailureClass,
)


class _FakeExecutor:
    """Исполнитель-словарь: SQL → результат/исключение (без БД)."""

    def __init__(self, mapping: dict[str, QueryResult | Exception]) -> None:
        self._mapping = mapping

    def execute(self, request: QueryRequest, *, ctx: object) -> QueryResult:
        outcome = self._mapping[request.sql]
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def _result(columns: list[str], rows: list[dict], *, truncated: bool = False) -> QueryResult:
    return QueryResult(columns=columns, rows=rows, row_count=len(rows), truncated=truncated)


def _captured(rows: list[dict], *, truncated: bool = False) -> CapturedRows:
    return CapturedRows(rows=tuple(rows), row_count=len(rows), truncated=truncated)


def test_equal_sets_ignore_row_order() -> None:
    gold = _result(["amount"], [{"amount": 10}, {"amount": 20}])
    agent = _result(["amount"], [{"amount": 20}, {"amount": 10}])
    result = verify_results(gold, agent)
    assert result.status == "pass"
    assert "2 строк" in result.reason


def test_numeric_tolerance() -> None:
    gold = _result(["total"], [{"total": Decimal("112786.00")}])
    agent = _result(["total"], [{"total": 112786.0000001}])
    assert verify_results(gold, agent).status == "pass"


def test_numeric_difference_fails() -> None:
    gold = _result(["total"], [{"total": Decimal("112786.00")}])
    agent = _result(["total"], [{"total": 112787.0}])
    assert verify_results(gold, agent).status == "fail"


def test_column_count_mismatch_fails() -> None:
    gold = _result(["a"], [{"a": 1}])
    agent = _result(["a", "b"], [{"a": 1, "b": 2}])
    assert verify_results(gold, agent).status == "fail"


def test_multi_column_rows_pass_regardless_of_column_order() -> None:
    """Регрессия C1 ревью S55: раньше gold-строка сравнивалась неотсортированной."""
    gold = _result(
        ["channel", "amount"],
        [{"channel": "ads", "amount": Decimal("100.00")}],
    )
    agent = _result(
        ["amount", "channel"],
        [{"amount": 100.0, "channel": "ads"}],
    )
    assert verify_results(gold, agent).status == "pass"


def test_multi_column_mixed_numeric_types_pass() -> None:
    """Minor-1 re-review: Decimal и float — одна категория порядка строки."""
    gold = _result(
        ["label", "value"],
        [{"label": None, "value": Decimal("100.00")}],
    )
    agent = _result(
        ["label", "value"],
        [{"label": None, "value": 100.0}],
    )
    assert verify_results(gold, agent).status == "pass"


def test_multi_column_different_values_fail() -> None:
    gold = _result(["channel", "amount"], [{"channel": "ads", "amount": 100}])
    agent = _result(["amount", "channel"], [{"amount": 100, "channel": "email"}])
    assert verify_results(gold, agent).status == "fail"


def test_extra_row_fails() -> None:
    gold = _result(["a"], [{"a": 1}])
    agent = _result(["a"], [{"a": 1}, {"a": 2}])
    assert "лишних" in verify_results(gold, agent).reason


def test_missing_row_fails() -> None:
    gold = _result(["a"], [{"a": 1}, {"a": 2}])
    agent = _result(["a"], [{"a": 1}])
    assert verify_results(gold, agent).status == "fail"


def test_truncation_is_indeterminate() -> None:
    gold = _result(["a"], [{"a": 1}], truncated=True)
    agent = _result(["a"], [{"a": 1}])
    result = verify_results(gold, agent)
    assert result.status == "indeterminate"
    assert "усечение" in result.reason


def test_agent_rows_from_state_pass() -> None:
    gold = _result(["amount"], [{"amount": 10}, {"amount": 20}])
    result = verify_agent_rows(gold, _captured([{"amount": 20}, {"amount": 10}]))
    assert result.status == "pass"


def test_agent_empty_rows_fail() -> None:
    gold = _result(["amount"], [{"amount": 10}])
    result = verify_agent_rows(gold, _captured([]))
    assert result.status == "fail"
    assert "пуст" in result.reason


def test_both_empty_pass() -> None:
    gold = _result(["amount"], [])
    result = verify_agent_rows(gold, _captured([]))
    assert result.status == "pass"


def test_agent_truncation_is_indeterminate() -> None:
    gold = _result(["amount"], [{"amount": 10}])
    result = verify_agent_rows(gold, _captured([{"amount": 10}], truncated=True))
    assert result.status == "indeterminate"


def test_missing_capture_is_indeterminate_not_pass_or_fail() -> None:
    """D-072 R3: промах захвата неотличим от пустого результата — indeterminate."""
    gold = _result(["amount"], [{"amount": 10}])
    result = verify_agent_rows(gold, None)
    assert result.status == "indeterminate"
    assert "захват" in result.reason
    empty_gold = _result(["amount"], [])
    also_missing = verify_agent_rows(empty_gold, None)
    assert also_missing.status == "indeterminate"


def test_gold_sql_error_is_indeterminate() -> None:
    error = SQLExecutionError("boom", SQLFailureClass.SYNTAX)
    executor = _FakeExecutor({"SELECT broken": error})
    result = verify_gold_against_state(
        executor,
        gold_sql="SELECT broken",
        agent=_captured([{"x": 1}]),
        user_id="u_logist",
        tables=["orders"],
        trace_id="t1",
    )
    assert result.status == "indeterminate"


def test_context_scope_matches_rights() -> None:
    seen: dict[str, object] = {}

    class _CapturingExecutor:
        def execute(self, request: QueryRequest, *, ctx: object) -> QueryResult:
            seen["user_id"] = ctx.user_id
            seen["scope"] = ctx.scope
            return _result(["x"], [{"x": 1}])

    verify_gold_against_state(
        _CapturingExecutor(),
        gold_sql="SELECT 1",
        agent=_captured([{"x": 1}]),
        user_id="u_analyst",
        tables=["orders", "order_items"],
        trace_id="t1",
    )
    assert seen["user_id"] == "u_analyst"
    assert seen["scope"] == {"tables": ["orders", "order_items"]}


# --- BL-080.1: точность ключа порядка (без float-конверсии) ---


def test_sort_token_keeps_integers_above_float_precision() -> None:
    # 2^53 и 2^53+1 сливаются в один float — до фикса токены совпадали
    assert _sort_token(2**53) != _sort_token(2**53 + 1)
    # 2^53+2 представим во float, но порядок должен остаться точным
    assert _sort_token(2**53 + 1) != _sort_token(2**53 + 2)


def test_sort_token_does_not_collapse_huge_decimals_to_inf() -> None:
    huge = Decimal("1E+400")
    bigger = Decimal("2E+400")
    left, right = _sort_token(huge), _sort_token(bigger)
    assert left != right
    assert "inf" not in left[1].lower() and "inf" not in right[1].lower()


def test_sort_token_keeps_30_digit_numbers_exact() -> None:
    # S63 I-2: normalize() округлял по context.prec (28) — 10^30+1 и 10^30+2
    # давали один токен 1E+30. Точный контекст сохраняет порядок.
    first = Decimal("1000000000000000000000000000001")
    second = Decimal("1000000000000000000000000000002")
    assert _sort_token(first) != _sort_token(second)
    assert _sort_token(10**30 + 1) != _sort_token(10**30 + 2)


def test_sort_token_is_same_for_equal_numbers_of_any_type() -> None:
    token = _sort_token(1)
    assert _sort_token(1.0) == token
    assert _sort_token(Decimal("1.000")) == token
    assert _sort_token(-0.0) == _sort_token(Decimal("0"))
