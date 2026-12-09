"""CI-пробы ребра на источнике и чтение/запись протокола (S83/BL-067 3.1).

Рулинги ARCH-GATE S83 (ADR-013 §4a.9, ADR-006 §4.2):

- **R3 — отдельная роль проб.** Данные источника читает `agent_ci_probe` (создаёт
  business-история, `biz_0003`): `default_transaction_read_only`, `statement_timeout`,
  `GRANT SELECT` по allowlist и своя RLS-политика. `agent_ro` не используется —
  его политика требует `app.user_id`, а подстановка чужого scope в аудит БД
  недопустима.
- **R4 — одна транзакция на ребро.** Все пробы ребра — в одной
  `REPEATABLE READ, READ ONLY` транзакции: измерения относятся к одному состоянию
  данных; каждая проба — savepoint (сбой одной не рушит остальные). Идентификаторы —
  только из снимка/ребра через `sql.Identifier`, значения — не передаются вовсе.
- **R5/R6 — протокол.** `read_draft` читает строки реестра сервисным DSN (control);
  `write_report` пишет `ci_report` **только** для `status='draft' AND version=<прочитанная>`
  и только если fingerprint отличается. Совпадение проверяется `SELECT … FOR UPDATE`
  до UPDATE: statement-триггер реестра стреляет и на UPDATE с нулём строк, поэтому
  «no-op UPDATE» всё равно двигал бы `settings_version.relationships`.
- **R3 — проверка роли.** `measure` сверяет `current_user` с `agent_ci_probe` до
  измерений: канал с правами владельца — не граница RBAC/RLS, это `error`.
- **R8 — cost-guard.** Полный скан без предела не запускается: сначала bounded-count
  (`LIMIT cap+1`), превышение — `cost_guard_refused` (`error`), а не «проверим на
  части данных». Оценка `reltuples` — только информативная (в fingerprint не входит).
- **R9 — PII.** Наружу уходят только агрегаты: строки, максимумы на ключ, доли
  парой целых, булевы. Строки ключей через соединение не покидают источник, SQL с
  литералами не логируется.

Ошибки стыка: `EdgeCiRegistryError` (реестр недоступен/дефект строки),
`EdgeCiProbeError` (источник недоступен), `EdgeCiWriteConflictError` (ребро
изменилось/не `draft` между чтением и записью). Текст ошибок безопасен (sqlstate).
"""

import json
import time
from collections.abc import Iterable

import psycopg
from psycopg import sql as pgsql

from text_to_sql_agent.application.ports.sql_executor import CONNECT_TIMEOUT_S
from text_to_sql_agent.domain.edge_ci import (
    CODE_COLUMN_COUNT_MISMATCH,
    CODE_COST_GUARD,
    CODE_JOIN_CAST_FAILED,
    CODE_PROBE_FAILED,
    CODE_PROBE_ROLE_MISMATCH,
    PROBE_ROLE,
    EdgeDefinition,
    JoinProbeMeasurement,
    OrphanMeasurement,
    OverlapMeasurement,
    ProbeBundle,
    SideMeasurement,
)

_MS_PER_SECOND = 1000
# Ожидание строковой блокировки при записи отчёта: зависшая owner-транзакция
# не должна вешать CLI без диагностики; одна строка реестра держится мгновения.
_LOCK_TIMEOUT_MS = 5_000
_SNAPSHOT_SQL = "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"

# SQLSTATE «оператор/приведение не найдены» — повод join-probe retry с cast в text
# (I-1: int↔text, uuid↔text). Прочие ошибки — сбой пробы, не «нет связи».
_CAST_RETRY_SQLSTATES = frozenset({"42883", "42846", "42725", "42583"})

_DRAFT_STATUS = "draft"

_READ_DRAFT_SQL = """
SELECT edge_id, version, status, left_table, left_columns, right_table,
       right_columns, join_operator, join_type, cardinality
FROM agent_relationships
WHERE status = %s
"""

_WRITE_REPORT_SQL = """
UPDATE agent_relationships
SET ci_report = %s::jsonb
WHERE edge_id = %s
  AND status = %s
  AND version = %s
  AND (ci_report IS NULL OR ci_report->>'fingerprint' IS DISTINCT FROM %s)
RETURNING edge_id
"""

_REPORT_STATE_SQL = """
SELECT status, version, ci_report->>'fingerprint'
FROM agent_relationships
WHERE edge_id = %s
FOR UPDATE
"""

_ESTIMATE_SQL = """
SELECT c.reltuples::bigint
FROM pg_class c
JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname = %s AND c.relname = %s
"""

_ROW_COUNT_SQL = "SELECT count(*) FROM (SELECT 1 FROM {table} LIMIT {cap}) s"

_MAX_PER_KEY_SQL = (
    "SELECT max(c) FROM (SELECT count(*) AS c FROM {table} WHERE {notnull} GROUP BY {columns}) g"
)

_ORPHANS_SQL = """
SELECT count(*) FROM (
    SELECT 1 FROM {child} AS c
    WHERE NOT EXISTS (
        SELECT 1 FROM {parent} AS p
        WHERE {match}
    )
    LIMIT {cap}
) s
"""

_OVERLAP_SQL = """
WITH sample AS (
    SELECT DISTINCT {columns} FROM {left_table}
    WHERE {notnull} ORDER BY {ordinals} LIMIT %s
)
SELECT (SELECT count(*) FROM sample),
       (SELECT count(*) FROM sample AS s
        WHERE EXISTS (SELECT 1 FROM {right_table} AS r WHERE {match}))
"""

_JOIN_PROBE_SQL = "SELECT 1 FROM {left_table} AS l JOIN {right_table} AS r ON {match} LIMIT 1"


class EdgeCiProbeError(RuntimeError):
    """Сбой соединения/исполнения пробы или чтения реестра (безопасный текст)."""

    # Код причины для `errors[]`/зависимых проверок; подклассы уточняют.
    code: str = CODE_PROBE_FAILED


class EdgeCiRegistryError(EdgeCiProbeError):
    """Дефект реестра/строки ребра — отказ, не «пустое ребро»."""


class EdgeCiWriteConflictError(EdgeCiProbeError):
    """Ребро изменилось или ушло из `draft` между чтением и записью отчёта."""


class EdgeCiProbeRoleError(EdgeCiProbeError):
    """Канал проб исполняется не ролью `agent_ci_probe` (R3) — до измерений."""

    code = CODE_PROBE_ROLE_MISMATCH


class EdgeCiKeyShapeError(EdgeCiProbeError):
    """Форма ключа ребра невалидна (пусто/разная длина) — измерять нечего."""

    code = CODE_COLUMN_COUNT_MISMATCH


def _error_reason(exc: psycopg.Error) -> str:
    """Безопасная причина: sqlstate/класс, без host/user из `str(exc)` (прецедент S78)."""
    sqlstate = getattr(exc, "sqlstate", None) or "unknown"
    return f"sqlstate={sqlstate}, {type(exc).__name__}"


def _error_entry(check: str, exc: psycopg.Error, code: str) -> dict[str, str]:
    """Строка `errors[]` контракта: без текста исключения (R5)."""
    return {
        "check": check,
        "code": code,
        "sqlstate": str(getattr(exc, "sqlstate", None) or "unknown"),
    }


def _qualified(schema_name: str, table: str) -> pgsql.Composable:
    return pgsql.SQL("{}.{}").format(pgsql.Identifier(schema_name), pgsql.Identifier(table))


def _quote_ident(name: str) -> pgsql.Identifier:
    return pgsql.Identifier(name)


class PgEdgeCiProbe:
    """Чтение draft-рёбер, пробы на источнике и запись `ci_report`.

    Контроль (реестр, запись отчёта) — сервисный `control_dsn`; пробы — data-канал
    роли `agent_ci_probe`. Топологии не ветвятся: в split control и data — разные
    инстансы по карте DSN (ADR-013 §4a.1).
    """

    def __init__(
        self,
        control_dsn: str,
        data_dsn: str,
        *,
        schema_name: str,
        max_scan_rows: int,
        overlap_rows: int,
        timeout_s: float,
        connect_timeout_s: float = CONNECT_TIMEOUT_S,
    ) -> None:
        if max_scan_rows <= 0 or overlap_rows <= 0 or timeout_s <= 0:
            raise ValueError("лимиты проб должны быть положительными")
        self._control_dsn = control_dsn
        self._data_dsn = data_dsn
        self._schema_name = schema_name.strip().lower()
        self._max_scan_rows = max_scan_rows
        self._overlap_rows = overlap_rows
        self._timeout_s = timeout_s
        self._connect_timeout_s = connect_timeout_s

    # --- Реестр (control plane, сервисный DSN) ---

    def read_draft(self, edge_id: str | None = None) -> tuple[EdgeDefinition, ...]:
        """Draft-рёбра реестра (все или одно); отсутствие запрошенного — отказ."""
        query = _READ_DRAFT_SQL
        params: tuple[object, ...] = (_DRAFT_STATUS,)
        if edge_id is not None:
            query += " AND edge_id = %s"
            params += (edge_id,)
        query += " ORDER BY edge_id"
        try:
            with psycopg.connect(
                self._control_dsn, connect_timeout=self._connect_timeout_s
            ) as conn:
                rows = conn.execute(query, params).fetchall()
        except psycopg.Error as exc:
            raise EdgeCiRegistryError(f"реестр рёбер недоступен ({_error_reason(exc)})") from exc
        edges = tuple(self._edge_from_row(row) for row in rows)
        if edge_id is not None and not edges:
            raise EdgeCiRegistryError(
                f"ребро {edge_id!r} не найдено в статусе '{_DRAFT_STATUS}' — "
                "гейт проверяет только draft (активация — S84)"
            )
        return edges

    def write_report(self, edge_id: str, expected_version: int, report: dict[str, object]) -> str:
        """Записать `ci_report` для `draft`-ребра прочитанной версии.

        Возврат — `"written"` | `"unchanged"` (тот же fingerprint — R6).
        Изменённая версия/статус — `EdgeCiWriteConflictError` (не перетираем то,
        что не проверяли).
        """
        payload = json.dumps(report, ensure_ascii=False, sort_keys=True)
        fingerprint = str(report.get("fingerprint", ""))
        try:
            with psycopg.connect(
                self._control_dsn, connect_timeout=self._connect_timeout_s
            ) as conn:
                conn.execute(
                    pgsql.SQL("SET LOCAL lock_timeout = {}").format(
                        pgsql.Literal(f"{_LOCK_TIMEOUT_MS}ms")
                    )
                )
                # SELECT … FOR UPDATE, затем UPDATE только при реальной смене:
                # statement-триггер реестра срабатывает и на UPDATE с 0 строк.
                state = conn.execute(_REPORT_STATE_SQL, (edge_id,)).fetchone()
                if state is None:
                    raise EdgeCiWriteConflictError(
                        f"ребро {edge_id!r} не найдено — отчёт не записан"
                    )
                if state[0] != _DRAFT_STATUS or int(state[1]) != expected_version:
                    raise EdgeCiWriteConflictError(
                        f"ребро {edge_id!r} изменилось (status/version не совпали с "
                        "проверенной) — отчёт не записан, повторите прогон"
                    )
                if (state[2] or "") == fingerprint:
                    return "unchanged"
                conn.execute(
                    _WRITE_REPORT_SQL,
                    (payload, edge_id, _DRAFT_STATUS, expected_version, fingerprint),
                )
                return "written"
        except psycopg.Error as exc:
            raise EdgeCiRegistryError(
                f"запись ci_report не удалась ({_error_reason(exc)})"
            ) from exc

    # --- Пробы (data plane, роль agent_ci_probe) ---

    def measure(
        self,
        edge: EdgeDefinition,
        *,
        left_columns: tuple[str, ...],
        right_columns: tuple[str, ...],
        cast_required: bool,
    ) -> ProbeBundle:
        """Все пробы ребра в одной read-only REPEATABLE READ транзакции (R4).

        `left_columns`/`right_columns` — проверенные снимком колонки ключа (порядок
        ребра); `cast_required` — из статической проверки типов: join/overlap идут
        с `::text` с обеих сторон.
        """
        if not left_columns or not right_columns or len(left_columns) != len(right_columns):
            raise EdgeCiKeyShapeError(
                "форма ключа ребра невалидна (пусто/разная длина) — пробы не запускаются"
            )
        sides: dict[str, SideMeasurement] = {}
        orphans: dict[str, OrphanMeasurement] = {}
        overlap: OverlapMeasurement | None = None
        join_probe: JoinProbeMeasurement | None = None
        errors: list[dict[str, str]] = []
        cost: dict[str, int] = {"statements": 0}
        started = time.monotonic()
        role = ""
        try:
            with psycopg.connect(self._data_dsn, connect_timeout=self._connect_timeout_s) as conn:
                role = self._begin_probe(conn)
                self._estimates(conn, (edge.left_table, edge.right_table), cost)
                for side, table, columns in (
                    ("left", edge.left_table, left_columns),
                    ("right", edge.right_table, right_columns),
                ):
                    measurement, error = self._side_measurement(conn, side, table, columns, cost)
                    if measurement is not None:
                        sides[side] = measurement
                    if error is not None:
                        errors.append(error)
                if "left" in sides and "right" in sides:
                    for side, child, parent in (
                        ("left", edge.left_table, edge.right_table),
                        ("right", edge.right_table, edge.left_table),
                    ):
                        columns = left_columns if side == "left" else right_columns
                        other = right_columns if side == "left" else left_columns
                        measurement, error = self._orphan_measurement(
                            conn,
                            side,
                            child,
                            parent,
                            columns,
                            other,
                            sides[side].rows,
                            cast_required,
                            cost,
                        )
                        if measurement is not None:
                            orphans[side] = measurement
                        if error is not None:
                            errors.append(error)
                    try:
                        with conn.transaction():
                            overlap = self._overlap_measurement(
                                conn,
                                edge.left_table,
                                left_columns,
                                edge.right_table,
                                right_columns,
                                cast_required,
                                cost,
                            )
                    except psycopg.Error as exc:
                        errors.append(_error_entry("value_overlap", exc, CODE_PROBE_FAILED))
                    join_probe, error = self._join_probe(
                        conn,
                        edge.left_table,
                        left_columns,
                        edge.right_table,
                        right_columns,
                        cast_required,
                        cost,
                    )
                    if error is not None:
                        errors.append(error)
        except psycopg.Error as exc:
            raise EdgeCiProbeError(f"источник проб недоступен ({_error_reason(exc)})") from exc
        cost["elapsed_ms"] = int((time.monotonic() - started) * _MS_PER_SECOND)
        return ProbeBundle(
            sides=sides,
            orphans=orphans,
            overlap=overlap,
            join_probe=join_probe,
            errors=tuple(errors),
            cost=cost,
            role=role,
            cast_required=cast_required,
        )

    def measure_candidate(
        self,
        *,
        left_table: str,
        left_columns: tuple[str, ...],
        right_table: str,
        right_columns: tuple[str, ...],
        cast_required: bool,
    ) -> ProbeBundle:
        """Пробы FK-кандидата: value-overlap + join-probe (S90/BL-105, R4).

        Тот же канал и преамбула транзакции, что у ребра (роль `agent_ci_probe`,
        `REPEATABLE READ READ ONLY`, `statement_timeout`), но без side/orphans/
        fan-out: ранжированию очереди они не нужны (R4/R5). Cost-guard — тот же
        bounded-count обеих таблиц **до** overlap; превышение — `error`, не
        «проверим на части».
        """
        if not left_columns or not right_columns or len(left_columns) != len(right_columns):
            raise EdgeCiKeyShapeError(
                "форма ключа кандидата невалидна (пусто/разная длина) — пробы не запускаются"
            )
        overlap: OverlapMeasurement | None = None
        join_probe: JoinProbeMeasurement | None = None
        errors: list[dict[str, str]] = []
        cost: dict[str, int] = {"statements": 0}
        started = time.monotonic()
        role = ""
        try:
            with psycopg.connect(self._data_dsn, connect_timeout=self._connect_timeout_s) as conn:
                role = self._begin_probe(conn)
                scanned = True
                for side, table in (("left", left_table), ("right", right_table)):
                    rows, error = self._bounded_rows(conn, table, f"candidate:{side}", cost)
                    if error is not None:
                        errors.append(error)
                        scanned = False
                    elif rows is not None:
                        cost[f"{side}_rows"] = rows
                if scanned:
                    try:
                        with conn.transaction():
                            overlap = self._overlap_measurement(
                                conn,
                                left_table,
                                left_columns,
                                right_table,
                                right_columns,
                                cast_required,
                                cost,
                            )
                    except psycopg.Error as exc:
                        errors.append(_error_entry("value_overlap", exc, CODE_PROBE_FAILED))
                    join_probe, error = self._join_probe(
                        conn,
                        left_table,
                        left_columns,
                        right_table,
                        right_columns,
                        cast_required,
                        cost,
                    )
                    if error is not None:
                        errors.append(error)
        except psycopg.Error as exc:
            raise EdgeCiProbeError(f"источник проб недоступен ({_error_reason(exc)})") from exc
        cost["elapsed_ms"] = int((time.monotonic() - started) * _MS_PER_SECOND)
        return ProbeBundle(
            overlap=overlap,
            join_probe=join_probe,
            errors=tuple(errors),
            cost=cost,
            role=role,
            cast_required=cast_required,
        )

    # --- Внутренние шаги ---

    def _begin_probe(self, conn: psycopg.Connection) -> str:
        """Преамбула пробы: read-only snapshot, таймаут, проверка роли (R3/R4).

        Общая для ребра и кандидата: канал с правами владельца/иной роли обошёл
        бы RBAC/RLS — это отказ до измерений.
        """
        conn.execute(_SNAPSHOT_SQL)
        milliseconds = max(1, int(self._timeout_s * _MS_PER_SECOND))
        conn.execute(
            pgsql.SQL("SET LOCAL statement_timeout = {}").format(pgsql.Literal(f"{milliseconds}ms"))
        )
        role = str(conn.execute("SELECT current_user").fetchone()[0])
        if role != PROBE_ROLE:
            raise EdgeCiProbeRoleError(
                f"канал проб исполняется ролью {role!r}, ожидалась {PROBE_ROLE!r} "
                "(ADR-013 §4a.9, R3)"
            )
        return role

    @staticmethod
    def _edge_from_row(row: tuple[object, ...]) -> EdgeDefinition:
        return EdgeDefinition(
            edge_id=str(row[0]),
            version=int(row[1]),
            status=str(row[2]),
            left_table=str(row[3]).strip().lower(),
            left_columns=tuple(str(item) for item in row[4]),
            right_table=str(row[5]).strip().lower(),
            right_columns=tuple(str(item) for item in row[6]),
            join_operator=str(row[7]),
            join_type=str(row[8]),
            cardinality=str(row[9]),
        )

    def _estimates(
        self, conn: psycopg.Connection, tables: Iterable[str], cost: dict[str, int]
    ) -> dict[str, int]:
        """`reltuples` как информативная оценка (план не решает — решает count)."""
        estimates: dict[str, int] = {}
        for table in tables:
            row = conn.execute(_ESTIMATE_SQL, (self._schema_name, table)).fetchone()
            value = int(row[0]) if row is not None else -1
            if value >= 0:
                estimates[table] = value
                cost[f"estimated_{table}"] = value
        return estimates

    def _notnull(self, columns: tuple[str, ...]) -> pgsql.Composable:
        return pgsql.SQL(" AND ").join(
            pgsql.SQL("{} IS NOT NULL").format(_quote_ident(name)) for name in columns
        )

    def _columns(self, columns: tuple[str, ...]) -> pgsql.Composable:
        return pgsql.SQL(", ").join(_quote_ident(name) for name in columns)

    def _ordinals(self, columns: tuple[str, ...]) -> pgsql.Composable:
        return pgsql.SQL(", ").join(pgsql.SQL(str(index)) for index in range(1, len(columns) + 1))

    def _match(
        self,
        left_alias: str,
        left_columns: tuple[str, ...],
        right_alias: str,
        right_columns: tuple[str, ...],
        cast_required: bool,
    ) -> pgsql.Composable:
        """Равенства пар ключа; cast в text с обеих сторон при несовместимых типах."""
        if cast_required:
            template = pgsql.SQL("{}.{}::text = {}.{}::text")
        else:
            template = pgsql.SQL("{}.{} = {}.{}")
        return pgsql.SQL(" AND ").join(
            template.format(
                pgsql.SQL(left_alias),
                _quote_ident(left),
                pgsql.SQL(right_alias),
                _quote_ident(right),
            )
            for left, right in zip(left_columns, right_columns, strict=True)
        )

    def _bounded_rows(
        self,
        conn: psycopg.Connection,
        table: str,
        check_name: str,
        cost: dict[str, int],
    ) -> tuple[int | None, dict[str, str] | None]:
        """Bounded-count таблицы (R8): `LIMIT cap+1`, выше предела — cost-guard.

        Общий шаг ребра и кандидата: полный скан без предела не запускается;
        превышение — `error` (`cost_guard_refused`), а не «выборочная» проба.
        """
        cap = self._max_scan_rows + 1
        query = pgsql.SQL(_ROW_COUNT_SQL).format(
            table=_qualified(self._schema_name, table),
            cap=pgsql.Literal(cap),
        )
        try:
            with conn.transaction():
                cost["statements"] += 1
                rows = int(conn.execute(query).fetchone()[0])
        except psycopg.Error as exc:
            return None, _error_entry(check_name, exc, CODE_PROBE_FAILED)
        if rows > self._max_scan_rows:
            return None, {"check": check_name, "code": CODE_COST_GUARD, "sqlstate": "unknown"}
        return rows, None

    def _side_measurement(
        self,
        conn: psycopg.Connection,
        side: str,
        table: str,
        columns: tuple[str, ...],
        cost: dict[str, int],
    ) -> tuple[SideMeasurement | None, dict[str, str] | None]:
        rows, error = self._bounded_rows(conn, table, f"uniqueness:{side}", cost)
        if error is not None or rows is None:
            return None, error
        group_query = pgsql.SQL(_MAX_PER_KEY_SQL).format(
            table=_qualified(self._schema_name, table),
            notnull=self._notnull(columns),
            columns=self._columns(columns),
        )
        try:
            with conn.transaction():
                cost["statements"] += 1
                max_per_key = int(conn.execute(group_query).fetchone()[0] or 0)
        except psycopg.Error as exc:
            return None, _error_entry(f"fanout:{side}", exc, CODE_PROBE_FAILED)
        cost[f"{side}_rows"] = rows
        cost[f"{side}_max_per_key"] = max_per_key
        return SideMeasurement(table=table, rows=rows, max_per_key=max_per_key), None

    def _orphan_measurement(
        self,
        conn: psycopg.Connection,
        side: str,
        child: str,
        parent: str,
        child_columns: tuple[str, ...],
        parent_columns: tuple[str, ...],
        child_rows: int,
        cast_required: bool,
        cost: dict[str, int],
    ) -> tuple[OrphanMeasurement | None, dict[str, str] | None]:
        match = self._match("p", parent_columns, "c", child_columns, cast_required)
        query = pgsql.SQL(_ORPHANS_SQL).format(
            child=_qualified(self._schema_name, child),
            parent=_qualified(self._schema_name, parent),
            match=match,
            cap=pgsql.Literal(child_rows),
        )
        try:
            with conn.transaction():
                cost["statements"] += 1
                orphans = int(conn.execute(query).fetchone()[0])
        except psycopg.Error as exc:
            return None, _error_entry(f"orphans:{side}", exc, CODE_PROBE_FAILED)
        cost[f"{side}_orphans"] = orphans
        return OrphanMeasurement(table=child, rows=child_rows, orphans=orphans), None

    def _overlap_measurement(
        self,
        conn: psycopg.Connection,
        left_table: str,
        left_columns: tuple[str, ...],
        right_table: str,
        right_columns: tuple[str, ...],
        cast_required: bool,
        cost: dict[str, int],
    ) -> OverlapMeasurement | None:
        for retry in (False, True):
            match = self._match("r", right_columns, "s", left_columns, cast_required or retry)
            query = pgsql.SQL(_OVERLAP_SQL).format(
                columns=self._columns(left_columns),
                left_table=_qualified(self._schema_name, left_table),
                notnull=self._notnull(left_columns),
                ordinals=self._ordinals(left_columns),
                right_table=_qualified(self._schema_name, right_table),
                match=match,
            )
            try:
                with conn.transaction():
                    cost["statements"] += 1
                    row = conn.execute(query, (self._overlap_rows,)).fetchone()
            except psycopg.Error as exc:
                sqlstate = str(getattr(exc, "sqlstate", None) or "unknown")
                if not retry and sqlstate in _CAST_RETRY_SQLSTATES:
                    continue
                raise
            sampled, matched = int(row[0]), int(row[1])
            cost["overlap_sampled"] = sampled
            cost["overlap_matched"] = matched
            return OverlapMeasurement(sampled=sampled, matched=matched, cast_retry=retry)

    def _join_probe(
        self,
        conn: psycopg.Connection,
        left_table: str,
        left_columns: tuple[str, ...],
        right_table: str,
        right_columns: tuple[str, ...],
        cast_required: bool,
        cost: dict[str, int],
    ) -> tuple[JoinProbeMeasurement | None, dict[str, str] | None]:
        for retry in (False, True):
            match = self._match("l", left_columns, "r", right_columns, cast_required or retry)
            query = pgsql.SQL(_JOIN_PROBE_SQL).format(
                left_table=_qualified(self._schema_name, left_table),
                right_table=_qualified(self._schema_name, right_table),
                match=match,
            )
            try:
                with conn.transaction():
                    cost["statements"] += 1
                    row = conn.execute(query).fetchone()
            except psycopg.Error as exc:
                sqlstate = str(getattr(exc, "sqlstate", None) or "unknown")
                if not retry and sqlstate in _CAST_RETRY_SQLSTATES:
                    continue
                return None, _error_entry("join_probe", exc, CODE_PROBE_FAILED)
            return JoinProbeMeasurement(found=row is not None, cast_retry=retry), None
        return None, {"check": "join_probe", "code": CODE_JOIN_CAST_FAILED, "sqlstate": "unknown"}
