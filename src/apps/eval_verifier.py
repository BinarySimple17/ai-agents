"""Детерминированный верификатор eval-сета ДЗ-06 (S55/feat-032): без LLM-судьи.

Сравнивает результат gold SQL и результат прогона агента как мультимножества
строк: порядок строк не важен, порядок колонок — тоже (LLM выбирает
алиасы/порядок; сравниваем значения строки), числа — с именованным допуском
(Decimal/float приводятся явно — BL-059). Gold исполняется каналом `SQLExecutor`
под read-only ролью `agent_ro` с лимитами (LIMIT 1000, timeout 30 s) и табличным
скоупом проверенных прав identity (RLS совпадает с границей прав — ADR-005 §4);
SQL агента НЕ переисполняется — строки берутся из eval-only захвата фактического
исполнения (`CapturedRows`, S11011/D-072): сырые строки не хранятся в
state/чекпоинте/трассе/SSE/логах. Промах захвата (нет записи/рассогласование
row_count/truncated) — `indeterminate`, не ложный pass/fail.

Усечение (`truncated`) любой стороны делает сравнение неопределённым — исход
`indeterminate`, в accuracy не засчитывается (ловушка 4 сессии: иначе
«равенство» фиктивно). Ошибка gold SQL — тоже `indeterminate` (дефект датасета,
не качество агента); агент, не дошедший до `done`, отмечается `fail` раннером
до верификации.
"""

import math
from dataclasses import dataclass
from datetime import date, datetime
from decimal import MAX_PREC, Decimal, localcontext
from typing import Any, Literal

from text_to_sql_agent.application.ports.eval_rows import CapturedRows
from text_to_sql_agent.application.ports.sql_executor import (
    QueryRequest,
    QueryResult,
    SQLExecutionError,
    SQLExecutor,
)
from text_to_sql_agent.domain.entities import RunContext

# Допуск сравнения чисел: суммы/средние приходят Decimal с фиксированной шкалой;
# 1e-6 поглощает перестановку float-операций, не маскируя реальную разницу
# (значения стенда — рубли/штуки, «почти равных, но разных» ответов нет).
NUMERIC_ABS_TOL = 1e-6
NUMERIC_REL_TOL = 1e-6

VerificationStatus = Literal["pass", "fail", "indeterminate"]


@dataclass(frozen=True, slots=True)
class VerificationResult:
    """Итог сравнения: статус + человекочитаемая причина (для отчёта/лога)."""

    status: VerificationStatus
    reason: str = ""

    @property
    def passed(self) -> bool:
        return self.status == "pass"


def execute_query(
    executor: SQLExecutor,
    sql: str,
    *,
    user_id: str,
    tables: list[str],
    trace_id: str,
) -> QueryResult:
    """Исполнить запрос тем же каналом/ролью/scope, что прогон агента."""
    ctx = RunContext(trace_id=trace_id, user_id=user_id, scope={"tables": list(tables)})
    return executor.execute(QueryRequest(sql=sql), ctx=ctx)


def _as_number(value: Any) -> float | None:
    """Число → float; bool не число (иначе True == 1 маскировал бы тип)."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float, Decimal)):
        return float(value)
    return None


def _normalize_scalar(value: Any) -> Any:
    if value is None or isinstance(value, bool):
        return value
    number = _as_number(value)
    if number is not None:
        return ("num", number)
    if isinstance(value, (date, datetime)):
        return ("date", value.isoformat())
    if isinstance(value, str):
        return ("str", value)
    return ("other", repr(value))


def _values_match(left: Any, right: Any) -> bool:
    left_norm = _normalize_scalar(left)
    right_norm = _normalize_scalar(right)
    if isinstance(left_norm, tuple) and left_norm[0] == "num":
        if not (isinstance(right_norm, tuple) and right_norm[0] == "num"):
            return False
        return math.isclose(
            left_norm[1],
            right_norm[1],
            rel_tol=NUMERIC_REL_TOL,
            abs_tol=NUMERIC_ABS_TOL,
        )
    return left_norm == right_norm


def _row_values(row: dict[str, Any], columns: list[str]) -> tuple[Any, ...]:
    """Значения строки в порядке колонок результата (dict_row)."""
    return tuple(row.get(column) for column in columns)


def _rows_match(left: tuple[Any, ...], right: tuple[Any, ...]) -> bool:
    return len(left) == len(right) and all(
        _values_match(a, b) for a, b in zip(left, right, strict=True)
    )


def _numeric_token(value: int | float | Decimal) -> str:
    """Точный ключ числа: без float-конверсии (BL-080.1).

    ``repr(float(value))`` терял точность за 2^53 и коллапсировал огромные
    ``Decimal`` в ``inf`` (разные значения — одинаковый ключ порядка). Здесь —
    ``Decimal``: int — точно, float — через shortest-round-trip ``repr``,
    ``Decimal`` — как есть; ``normalize`` снимает хвостовые нули, знак нуля
    канонизируется.
    """
    if isinstance(value, Decimal):
        number = value
    elif isinstance(value, float):
        number = Decimal(repr(value))  # repr — кратчайшая обратная запись float
    else:
        number = Decimal(value)
    if number.is_finite():
        if number == 0:
            return "0"
        # normalize убирает хвостовые нули, но округляет по context.prec (28):
        # >28 значащих цифр коллапсировали в один токен. Точный контекст
        # сохраняет порядок (S63 review I-2); :f — без экспоненциальной формы.
        with localcontext() as ctx:
            ctx.prec = MAX_PREC
            normalized = number.normalize()
        return f"{normalized:f}"
    return str(number)  # inf/-inf/NaN — стабильная строка категории num


def _sort_token(value: Any) -> tuple[str, str]:
    """Ключ порядка значения: все числа — одна категория (Decimal/float/int).

    Категория по имени типа разводила `Decimal` и `float` в разные позиции
    строки — при смешанных числовых типах (gold `numeric`, кандидат `float`)
    сравнение давало ложный fail (находка Minor-1 re-review S55). Числовой
    токен — точный (BL-080.1): большие ``Decimal``/``>2^53`` не теряют порядок.
    """
    if isinstance(value, (int, float, Decimal)) and not isinstance(value, bool):
        return ("num", _numeric_token(value))
    return (type(value).__name__, repr(value))


def _sort_rows(rows: list[tuple[Any, ...]]) -> list[tuple[Any, ...]]:
    """Стабильный порядок мультимножества: значения строки сортируются внутри
    строки (порядок колонок не семантичен для сравнения — см. докстринг)."""

    def sort_key(row: tuple[Any, ...]) -> tuple[tuple[str, str], ...]:
        return tuple(_sort_token(value) for value in row)

    return sorted(
        (tuple(sorted(row, key=_sort_token)) for row in rows),
        key=sort_key,
    )


def verify_results(gold: QueryResult, agent: QueryResult) -> VerificationResult:
    """Сравнить два результата как мультимножества строк с допуском чисел."""
    if gold.truncated or agent.truncated:
        return VerificationResult(
            "indeterminate",
            f"усечение результата (gold={gold.truncated}, agent={agent.truncated}) — "
            "сравнение неопределённо",
        )
    if len(gold.columns) != len(agent.columns):
        return VerificationResult(
            "fail",
            f"разное число колонок: gold={len(gold.columns)}, agent={len(agent.columns)}",
        )
    remaining = _sort_rows([_row_values(row, agent.columns) for row in agent.rows])
    # Обе стороны нормализуются одинаково: порядок колонок не семантичен, поэтому
    # значения сортируются внутри строки и в gold — иначе многоколоночный ответ
    # всегда давал ложный fail (находка ревью S55, C1).
    for gold_values in _sort_rows([_row_values(row, gold.columns) for row in gold.rows]):
        for index, agent_row in enumerate(remaining):
            if _rows_match(gold_values, agent_row):
                remaining.pop(index)
                break
        else:
            return VerificationResult("fail", "в результате агента нет строки gold-результата")
    if remaining:
        return VerificationResult("fail", f"в результате агента {len(remaining)} лишних строк")
    return VerificationResult("pass", f"множества строк совпали ({len(gold.rows)} строк)")


def verify_agent_rows(
    gold: QueryResult,
    agent: CapturedRows | None,
) -> VerificationResult:
    """Сравнить gold с захваченным результатом исполнения агента (без повторного SQL).

    Строки кандидата уже исполнены узлом `execute_query` ПОСЛЕ валидатора и
    прав; eval-only захват (`CapturedRows`, S11011/D-072) привязан к
    `(trace_id, artifact.execution.sql)` и `row_count`/`truncated` исполнения.
    Промах захвата (`None`) — `indeterminate`: пустой список строк неотличим от
    отсутствия замера, иначе «оба результата пусты» дал бы ложный pass/fail.
    Колонки результата берутся из ключей первой строки; пустой результат
    агента при захваченном `row_count == 0` сравнивается с пустотой gold.
    """
    if agent is None:
        return VerificationResult(
            "indeterminate",
            "нет eval-захвата результата агента — сравнение неопределённо",
        )
    if gold.truncated or agent.truncated:
        return VerificationResult(
            "indeterminate",
            f"усечение результата (gold={gold.truncated}, agent={agent.truncated}) — "
            "сравнение неопределённо",
        )
    if not agent.rows:
        if not gold.rows:
            return VerificationResult("pass", "оба результата пусты")
        return VerificationResult("fail", "результат агента пуст, gold непуст")
    columns = list(agent.rows[0].keys())
    captured = QueryResult(
        columns=columns,
        rows=list(agent.rows),
        row_count=len(agent.rows),
        truncated=False,
    )
    return verify_results(gold, captured)


def verify_gold_against_state(
    executor: SQLExecutor,
    *,
    gold_sql: str,
    agent: CapturedRows | None,
    user_id: str,
    tables: list[str],
    trace_id: str,
) -> VerificationResult:
    """Исполнить ТОЛЬКО gold SQL и сравнить с захваченным результатом агента.

    `tables` — табличный скоуп проверенных прав identity (`resolve_access`),
    не таблицы фикстуры: gold и кандидат исполняются под одной границей RLS.
    `agent` — eval-only захват фактического исполнения агента (S11011/D-072;
    сырые строки не хранятся в state); `None` (промах/рассогласование) —
    `indeterminate` без ложного сравнения.
    """
    try:
        gold = execute_query(executor, gold_sql, user_id=user_id, tables=tables, trace_id=trace_id)
    except SQLExecutionError as exc:
        return VerificationResult(
            "indeterminate",
            f"gold SQL не исполняется ({exc.error_class.value}) — дефект датасета",
        )
    return verify_agent_rows(gold, agent)
