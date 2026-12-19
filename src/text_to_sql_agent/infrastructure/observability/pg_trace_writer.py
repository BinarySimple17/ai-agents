"""Писатель трейса в БД (S49/feat-026, BL-021): второй sink порта `Tracer`.

Пишет одну append-only строку `query_trace` на терминальный исход прогона и
строку `agent_audit` на прогон с отказом по правам/валидатору (FR-11, S8).
Канал записи — отдельная INSERT-only роль `agent_trace` (security §2.2), DSN —
`Settings.agent_trace_dsn`; соединение короткоживущее (CLI), без пула.

Две роли одного адаптера:
- `record(Trace)` — sink событий: копит `node_timings` из `llm.*` (node/attempt
  восстанавливаются корреляцией по `graph.node` — адаптер шлюза их не знает,
  observability §2.1) и факты ACL-отказов из `solve.tool` (`policy_denied`);
- `write_run(state, latency_ms=…)` — канал PII-полей: снимок терминального state
  передаёт composition-обёртка (`composition/trace_finalizer_runner.py`), тексты
  вопроса/SQL в поток `Tracer` не попадают (observability §2.2). Целевой
  ReAct-state (S11013): план и ревизия графа читаются из `solve.artifact`,
  стоимость — из `budget_used`.

Fail-open — канон (security §2.2, observability §2.2): недоступная БД трейса не
ломает прогон; сбой записи даёт событие `trace_write_failed` в fallback-трейсер
(JSONL/консоль), ответ пользователю не теряется.
"""

import threading
import warnings
from datetime import date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import psycopg
from psycopg.types.json import Jsonb

from text_to_sql_agent.application.ports.tracer import (
    EVENT_GRAPH_NODE,
    EVENT_LLM_COMPLETE,
    EVENT_LLM_REJECT,
    EVENT_LLM_TIMEOUT,
    EVENT_SOLVE_TOOL,
    EVENT_TRACE_WRITE_FAILED,
    PAYLOAD_ATTEMPT,
    PAYLOAD_CACHE_HIT,
    PAYLOAD_NODE,
    PAYLOAD_POLICY_DENIED,
    PAYLOAD_TIMEOUT,
    PAYLOAD_TIMEOUT_S,
    PAYLOAD_TTFT_MS,
    Tracer,
)
from text_to_sql_agent.domain.entities import Trace
from text_to_sql_agent.infrastructure.observability.terminal_status import terminal_status

# Классы аудита (security §2, S8): ACL-отказ инструмента / identity.
_CLASS_ACL_DENIED = "acl_denied"
_CLASS_IDENTITY_REJECTED = "identity_rejected"

# Таймаут соединения трейс-канала: fail-open не должен задерживать ответ
# пользователю. libpq на Windows без явного лимита ждёт ~130 с на недоступный
# хост — 2 с покрывают локальный стенд и не превращают сбой трейса в простой.
_CONNECT_TIMEOUT_S = 2
# Соединение уже установлено, но сервер завис — statement_timeout не даёт
# fail-open writer'у держать ответ пользователю дольше пары секунд.
_STATEMENT_TIMEOUT_MS = 5000

_QUERY_TRACE_INSERT = """
INSERT INTO query_trace (
    trace_id, user_id, question, assumptions, join_plan, graph_version,
    query_plan, sql, retry_count, latency_ms, ttft_ms, cost_rub, node_timings,
    cache_hit, truncated, approximate, incomplete, status
) VALUES (
    %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s
)
"""

_AGENT_AUDIT_INSERT = """
INSERT INTO agent_audit (
    user_id, question, sql, edge_ids, graph_version, row_count, refusals,
    cost_rub, model_levels
) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
"""


def _jsonable(value: Any) -> Any:
    """Маппинг state/событий на типы jsonb (BL-059: Decimal валит json.dumps)."""
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, UUID):
        return str(value)
    if hasattr(value, "model_dump"):
        return _jsonable(value.model_dump(mode="json"))
    if isinstance(value, dict):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_jsonable(item) for item in value]
    return value


def _as_uuid(value: Any) -> UUID:
    """trace_id ER — uuid, в коде — строка (`RunContext.trace_id`): приводим на границе."""
    if isinstance(value, UUID):
        return value
    if isinstance(value, str):
        try:
            return UUID(value)
        except ValueError:
            pass
    return uuid4()


def _optional_int(value: Any) -> int | None:
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _field(value: Any, key: str) -> Any:
    """Поле вложенного state: Mapping или pydantic-модель целевого solve."""
    if isinstance(value, dict):
        return value.get(key)
    return getattr(value, key, None)


def _solve_plan_parts(state: dict[str, Any]) -> tuple[Any, Any]:
    """Целевой `solve.artifact`: (QueryPlan, JoinPlan) или (None, None)."""
    artifact = _field(state.get("solve"), "artifact")
    query_plan = _field(artifact, "query_plan")
    join_plan = _field(query_plan, "join_plan")
    return query_plan, join_plan


def _target_plan(state: dict[str, Any]) -> tuple[Any, dict[str, Any]]:
    """План снимка state: целевой `solve.artifact` или V5-совместимые поля."""
    solve_query_plan, solve_join_plan = _solve_plan_parts(state)
    query_plan = state.get("query_plan")
    if query_plan is None:
        query_plan = solve_query_plan
    raw_plan = state.get("join_plan")
    if not raw_plan:
        raw_plan = solve_join_plan
    plan = _jsonable(raw_plan) if raw_plan is not None else {}
    if not isinstance(plan, dict):
        plan = {}
    return query_plan, plan


def _solve_runtime_parts(state: dict[str, Any]) -> tuple[Any, Any, Any]:
    """Целевой solve: (artifact, execution, final) из `state.solve`."""
    solve = state.get("solve")
    artifact = _field(solve, "artifact")
    return artifact, _field(artifact, "execution"), _field(solve, "final")


def _graph_version(state: dict[str, Any], plan: dict[str, Any], query_plan: Any) -> Any:
    """Пин ревизии графа: план артефакта → query_plan → V5-совместимый state."""
    graph_version = plan.get("graph_version")
    if graph_version is None:
        graph_version = _field(query_plan, "graph_version")
    if graph_version is None:
        graph_version = state.get("graph_version")
    return graph_version


def _target_sql(state: dict[str, Any], artifact: Any) -> Any:
    """SQL прогона: валидированный артефакт solve, иначе V5-совместимый state."""
    sql = _field(artifact, "validated_sql")
    return sql if sql is not None else state.get("sql")


def _execution_fact(state: dict[str, Any], execution: Any, key: str) -> Any:
    """Факт исполнения solve (`execution.*`), иначе V5-совместимый state."""
    value = _field(execution, key)
    return value if value is not None else state.get(key)


def _plan_edge_ids(plan: Any) -> list[str]:
    """`edge_id` рёбер плана из снимка state (FR-11).

    `join_plan` в state — `JoinPlan.model_dump()`, ключ ребра — `rel_id`
    (каноничное имя доменной сущности `JoinPlanEdge`); `edge_id` — исторический
    ключ ранних фикстур, оставлен fallback'ом. До S55 писатель читал только
    `edge_id`, и в `query_trace`/`agent_audit` реальные прогоны писали пустой
    список (найдено eval-сетом; регрессия — test_query_trace_writer).
    """
    if not isinstance(plan, dict):
        return []
    return [
        str(edge.get("rel_id") or edge.get("edge_id"))
        for edge in (plan.get("edges") or [])
        if isinstance(edge, dict) and (edge.get("rel_id") or edge.get("edge_id"))
    ]


class PgTraceWriter:
    """Sink `Tracer` + запись `query_trace`/`agent_audit` под ролью `agent_trace`.

    Один экземпляр — один активный прогон в процессе (CLI/тесты): события `llm.*`
    не несут trace_id, буфер общий. Многопоточный agent-api (S50) собирает
    писателя/раннер на прогон (ADR-012) — здесь concurrency не моделируется.
    """

    def __init__(self, dsn: str, *, fallback_tracer: Tracer | None = None) -> None:
        self._dsn = dsn
        self._fallback = fallback_tracer
        self._lock = threading.Lock()
        self._node: str | None = None
        self._attempt = 0
        self._node_timings: list[dict[str, Any]] = []
        self._refusals: list[dict[str, Any]] = []
        self._latency_by_trace: dict[UUID, int] = {}

    # --- Порт Tracer ---------------------------------------------------------
    def record(self, trace: Trace) -> None:
        """Best-effort приём события: сбой буфера не рвёт прогон (observability §2.2)."""
        try:
            with self._lock:
                self._capture(trace)
        except Exception as exc:  # noqa: BLE001 — fail-open канон
            warnings.warn(
                f"PgTraceWriter: событие {trace.event} не обработано ({exc}) — прогон продолжается",
                RuntimeWarning,
                stacklevel=2,
            )

    def _capture(self, trace: Trace) -> None:
        event = trace.event
        payload = trace.payload
        if event == EVENT_GRAPH_NODE:
            self._node = payload.get(PAYLOAD_NODE)
            self._attempt = 0  # attempt — порядковый llm.*-вызов внутри визита узла
            return
        if event == EVENT_SOLVE_TOOL and payload.get(PAYLOAD_POLICY_DENIED) is True:
            # ReAct-шлюз (S11004): политический/ACL-отказ инструмента — строка
            # append-only agent_audit (класс acl_denied).
            self._refusals.append({"class": _CLASS_ACL_DENIED, "issues_count": None})
            return
        if event == EVENT_LLM_COMPLETE:
            self._append_timing(payload, timeout=False)
            return
        if event == EVENT_LLM_TIMEOUT:
            self._append_timing(payload, timeout=True)
            return
        if event == EVENT_LLM_REJECT:
            # Конфиг-отказ шлюза — попытка вызова без токенов/стоимости
            self._append_timing(payload, timeout=False, reject=True)

    def _append_timing(
        self, payload: dict[str, Any], *, timeout: bool, reject: bool = False
    ) -> None:
        self._attempt += 1
        entry: dict[str, Any] = {
            PAYLOAD_NODE: self._node,
            "role": payload.get("role"),
            "model": payload.get("model"),
            PAYLOAD_ATTEMPT: self._attempt,
            PAYLOAD_TTFT_MS: payload.get(PAYLOAD_TTFT_MS),
            "latency_ms": payload.get("latency_ms", payload.get("elapsed_ms")),
            "tokens_in": payload.get("tokens_in", 0),
            "tokens_out": payload.get("tokens_out", 0),
            "cost_rub": payload.get("cost_rub", 0.0),
            PAYLOAD_CACHE_HIT: False,
            PAYLOAD_TIMEOUT: timeout,
        }
        if reject:
            entry["reject"] = True
            entry["status_code"] = payload.get("status_code")
        if timeout:
            entry[PAYLOAD_TIMEOUT_S] = payload.get(PAYLOAD_TIMEOUT_S)
        self._node_timings.append(entry)

    # --- Канал PII-полей: терминальный state ---------------------------------
    def write_run(self, state: dict[str, Any], *, latency_ms: int | None = None) -> None:
        """Записать строку прогона (и аудит при отказе); fail-open.

        Построение строки — тоже в `try`: исключение маппинга (Decimal/jsonb/форма
        state) не должно уронить прогон — канон security §2.2. `finally` сбрасывает
        буфер в любом случае, иначе события прогона приклеились бы к следующему.
        """
        try:
            with self._lock:
                trace_id = _as_uuid(state.get("trace_id"))
                if latency_ms is not None:
                    self._latency_by_trace[trace_id] = (
                        self._latency_by_trace.get(trace_id, 0) + latency_ms
                    )
                total_latency = self._latency_by_trace.get(trace_id)
                timings = list(self._node_timings)
                refusals = list(self._refusals)

            row = self._build_row(state, timings, total_latency)
            audit = self._build_audit(state, timings, refusals)
            with (
                psycopg.connect(
                    self._dsn,
                    connect_timeout=_CONNECT_TIMEOUT_S,
                    options=f"-c statement_timeout={_STATEMENT_TIMEOUT_MS}",
                ) as conn,
                conn.cursor() as cur,
            ):
                cur.execute(_QUERY_TRACE_INSERT, row)
                if audit is not None:
                    cur.execute(_AGENT_AUDIT_INSERT, audit)
        except Exception as exc:  # noqa: BLE001 — fail-open: потеря строки допустима
            self._report_failure(exc)
        finally:
            with self._lock:
                self._reset()

    def _reset(self) -> None:
        self._node = None
        self._attempt = 0
        self._node_timings.clear()
        self._refusals.clear()
        self._latency_by_trace.clear()

    def _report_failure(self, exc: Exception) -> None:
        if self._fallback is not None:
            self._fallback.record(
                Trace(event=EVENT_TRACE_WRITE_FAILED, payload={"detail": str(exc)})
            )
        else:
            warnings.warn(
                f"PgTraceWriter: запись трейса не удалась ({exc}) — "
                "строка потеряна, прогон завершён",
                RuntimeWarning,
                stacklevel=2,
            )

    def _build_row(
        self,
        state: dict[str, Any],
        timings: list[dict[str, Any]],
        latency_ms: int | None,
    ) -> tuple[Any, ...]:
        """Снимок state → параметры INSERT (юнит-тесты проверяют маппинг)."""
        # План: целевой solve.artifact (QueryPlan — единственный план артефакта)
        # или совместимый верхний уровень state (V5-фикстуры).
        query_plan, plan = _target_plan(state)
        edge_ids = _plan_edge_ids(plan)
        join_plan = (
            {"edge_ids": edge_ids, "tables": list(plan.get("tables") or [])} if plan else None
        )
        budget = state.get("budget_used") or {}
        cost = budget.get("rub")
        ttft = next(
            (
                timing.get(PAYLOAD_TTFT_MS)
                for timing in timings
                if timing.get(PAYLOAD_TTFT_MS) is not None
            ),
            None,
        )
        artifact, execution, final = _solve_runtime_parts(state)
        graph_version = _graph_version(state, plan, query_plan)
        retry_count = _optional_int(state.get("retry_count")) or 0
        if retry_count == 0:
            counters = _field(state.get("solve"), "counters")
            retry_count = _optional_int(_field(counters, "sql_failures")) or 0
        truncated = _execution_fact(state, execution, "truncated")
        approximate = state.get("approximate")
        compact = _field(execution, "compact")
        if not approximate:
            approximate = _field(compact, "approximate")
        incomplete = bool(state.get("incomplete") or _field(final, "incomplete"))
        return (
            _as_uuid(state.get("trace_id")),
            state.get("user_id") or "",
            state.get("question") or "",
            Jsonb(_jsonable(state.get("assumptions") or [])),
            Jsonb(join_plan) if join_plan is not None else None,
            str(graph_version) if graph_version is not None else None,
            Jsonb(_jsonable(query_plan)) if query_plan is not None else None,
            _target_sql(state, artifact),
            retry_count,
            latency_ms,
            ttft,
            Decimal(str(cost)) if cost is not None else None,
            Jsonb(_jsonable(timings)),
            False,  # семантический кэш не построен (S16) — cache_hit фиксирован
            bool(truncated),
            bool(approximate),
            incomplete,
            terminal_status(state),
        )

    def _build_audit(
        self,
        state: dict[str, Any],
        timings: list[dict[str, Any]],
        refusals: list[dict[str, Any]],
    ) -> tuple[Any, ...] | None:
        """Строка `agent_audit` только для прогона с отказом (S8, security §2)."""
        collected = list(refusals)
        outcome = state.get("outcome")
        if outcome == "rejected":
            collected.append({"class": _CLASS_IDENTITY_REJECTED, "issues_count": None})
        if not collected:
            return None
        # Дедупликация по классу: событие и state могут сообщить один отказ;
        # первым остаётся событие (несёт issues_count)
        by_class: dict[str, dict[str, Any]] = {}
        for item in collected:
            by_class.setdefault(item["class"], item)
        unique = list(by_class.values())
        for item in unique:
            item["outcome"] = outcome
        query_plan, plan = _target_plan(state)
        edge_ids = _plan_edge_ids(plan)
        budget = state.get("budget_used") or {}
        cost = budget.get("rub")
        model_levels = [
            {
                PAYLOAD_NODE: timing.get(PAYLOAD_NODE),
                "role": timing.get("role"),
                "model": timing.get("model"),
            }
            for timing in timings
            if timing.get("model") is not None
        ]
        artifact, execution, _final = _solve_runtime_parts(state)
        graph_version = _graph_version(state, plan, query_plan)
        row_count = _execution_fact(state, execution, "row_count")
        return (
            state.get("user_id") or "",
            state.get("question") or "",
            _target_sql(state, artifact),
            ",".join(edge_ids) if edge_ids else None,
            str(graph_version) if graph_version is not None else None,
            _optional_int(row_count),
            Jsonb(_jsonable(unique)),
            Decimal(str(cost)) if cost is not None else None,
            Jsonb(_jsonable(model_levels)),
        )


# Публичные помощники для тестов/композиции не нужны: класс самодостаточен.
__all__ = ["PgTraceWriter"]
