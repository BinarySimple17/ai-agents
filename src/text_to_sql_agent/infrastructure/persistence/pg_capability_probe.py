"""Capability-check источника — декларативные пробы рубежа 5 (S76/BL-067 1.5).

Рубеж 5 на внешней БД держится контрактом onboarding-kit (`docs/onboarding-kit.md`,
ADR-013 §4.4/R7): read-only роль, timeout, `GRANT SELECT` по allowlist, `search_path`,
RLS — опция источника. Здесь — проба заявленных свойств под **data-каналом**
(`AGENT_RO_DSN`, роль `agent_ro`), результат — честные статусы PASS/FAIL/UNKNOWN
на каждую проверку (не молчание, R7).

Рулинги canon-check S76 (R4–R7, R11) — пробы **декларативные**:
- `read_only` — `current_setting('default_transaction_read_only')` на том же DSN
  (ловит дрейф role-default и клиентский `options`, прецедент S45);
- `write_privileges` — `has_table_privilege`/`has_any_column_privilege` ложь для
  INSERT/UPDATE/DELETE/TRUNCATE по allowlist (DML-проба кита не исполняется:
  периодика писала бы ERROR в журнал источника);
- `timeout` — `pg_settings.statement_timeout` (0 < v ≤ `STATEMENT_TIMEOUT_S`),
  без `pg_sleep` (≥ 30 s на цикл и ERROR в журнале);
- `grants` — allowlist реестра (`agent_data_sources` на control) против фактов
  под `current_user`: недостающие и лишние — FAIL;
- `rls` — наблюдение (`relrowsecurity` + применимая PERMISSIVE-политика SELECT|ALL);
  «заявлено» в реестре нет: 0/n — UNKNOWN, включена без политики — FAIL;
- `role_attributes` — не суперпользователь/BYPASSRLS/CREATEDB/CREATEROLE/REPLICATION;
- `search_path` — `current_schema() = world_schema` (иначе имена SQL резолвятся
  в чужой схеме).

Секреты: в причинах/деталях — только коды, числа и имена таблиц схемы мира
(R8); DSN/пароль сюда не попадают, исключение — не текст, а `probe_error`.
"""

import re
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

import psycopg
from psycopg import sql as pgsql

from text_to_sql_agent.application.ports.permission_store import RightsUnavailableError
from text_to_sql_agent.application.ports.sql_executor import CONNECT_TIMEOUT_S, STATEMENT_TIMEOUT_S
from text_to_sql_agent.application.ports.tracer import (
    PAYLOAD_CHECKS,
    PAYLOAD_DETAILS,
    PAYLOAD_OVERALL,
    PAYLOAD_REASONS,
)
from text_to_sql_agent.domain.sql_validation import PUBLIC_SCHEMA

# Имена проверок — единый источник для payload событий, `/readyz` и тестов
# (AGENTS.md: повторяющийся литерал — именованная константа).
CHECK_READ_ONLY = "read_only"
CHECK_WRITE_PRIVILEGES = "write_privileges"
CHECK_TIMEOUT = "timeout"
CHECK_GRANTS = "grants"
CHECK_RLS = "rls"
CHECK_ROLE_ATTRIBUTES = "role_attributes"
CHECK_SEARCH_PATH = "search_path"

# Порядок — порядок отчёта (стабилен для снапшотов трейса).
ALL_CHECKS = (
    CHECK_READ_ONLY,
    CHECK_WRITE_PRIVILEGES,
    CHECK_TIMEOUT,
    CHECK_GRANTS,
    CHECK_RLS,
    CHECK_ROLE_ATTRIBUTES,
    CHECK_SEARCH_PATH,
)
# RLS — единственная необязательная проверка (R7): PASS/FAIL/UNKNOWN не гейтят
# прогон; остальные при FAIL дают отказ (R3).
MANDATORY_CHECKS = frozenset(set(ALL_CHECKS) - {CHECK_RLS})

# Причины — коды без текста исключений: host/port/user в них не уходят (R8).
REASON_OK = "ok"
REASON_ROLE_DEFAULT_OFF = "role_default_off"
REASON_WRITE_PRIVILEGE_PRESENT = "write_privilege_present"
REASON_TIMEOUT_DISABLED = "timeout_disabled"
REASON_TIMEOUT_ABOVE_CANON = "timeout_above_canon"
REASON_TIMEOUT_UNPARSABLE = "timeout_unparsable"
REASON_GRANT_MISSING = "grant_missing"
REASON_GRANT_EXTRA = "grant_extra"
REASON_ALLOWLIST_UNAVAILABLE = "allowlist_unavailable"
REASON_ALLOWLIST_EMPTY = "allowlist_empty"
REASON_RLS_NOT_DECLARED = "rls_not_declared"
REASON_RLS_NO_APPLICABLE_POLICY = "rls_no_applicable_policy"
REASON_RLS_PARTIAL = "rls_partial"
REASON_ROLE_ATTRIBUTE_SET = "role_attribute_set"
REASON_SEARCH_PATH_MISMATCH = "search_path_mismatch"
REASON_PROBE_ERROR = "probe_error"

# Тело пробы ограничиваем локально: connect_timeout — установка соединения,
# statement_timeout — сами SELECT'ы (R5); значение приходит из Settings
# (composition), дефолт — 5 s при каноне SQL-канала 30 s: проба дешевле запроса.
_DEFAULT_PROBE_TIMEOUT_S = 5.0
_MS_PER_SECOND = 1000
_TIMEOUT_PATTERN = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*([a-zµ]*)\s*$", re.IGNORECASE)


class CapabilityStatus(StrEnum):
    """Честный статус проверки (onboarding-kit §2)."""

    PASS = "pass"
    FAIL = "fail"
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class CapabilityCheck:
    """Результат одной проверки: имя, статус, код причины, безопасная деталь."""

    name: str
    status: CapabilityStatus
    reason: str
    detail: str = ""


@dataclass(frozen=True, slots=True)
class CapabilityReport:
    """Типизированный отчёт пробы; `overall` считается только по обязательным.

    RLS включён в отчёт, но не в `overall` (R7): его FAIL — операторский сигнал
    «тихие 0 строк», а не отказ готовности. Отсутствующая обязательная проверка
    трактуется как UNKNOWN (fail-open: проба не доказала нарушения).
    """

    checks: tuple[CapabilityCheck, ...]
    # Сбой самой пробы (соединение/DSN), а не наблюдённое свойство источника:
    # монитор эмитит отдельное WARNING-событие `capability.unavailable` (R11).
    probe_failed: bool = False

    @property
    def overall(self) -> CapabilityStatus:
        statuses = {check.name: check.status for check in self.checks}
        mandatory = [statuses.get(name, CapabilityStatus.UNKNOWN) for name in MANDATORY_CHECKS]
        if any(status is CapabilityStatus.FAIL for status in mandatory):
            return CapabilityStatus.FAIL
        if any(status is not CapabilityStatus.PASS for status in mandatory):
            return CapabilityStatus.UNKNOWN
        return CapabilityStatus.PASS

    def statuses(self) -> dict[str, str]:
        """Карта имя → статус для `/readyz` (без причин, R3)."""
        return {check.name: check.status.value for check in self.checks}

    def failed_checks(self) -> tuple[str, ...]:
        """Имена FAIL-проверок (включая необязательную RLS) — для события."""
        return tuple(check.name for check in self.checks if check.status is CapabilityStatus.FAIL)

    def payload(self) -> dict[str, Any]:
        """Payload события: статусы, коды причин и безопасные детали (R8)."""
        return {
            PAYLOAD_OVERALL: self.overall.value,
            PAYLOAD_CHECKS: self.statuses(),
            PAYLOAD_REASONS: {check.name: check.reason for check in self.checks},
            PAYLOAD_DETAILS: {check.name: check.detail for check in self.checks if check.detail},
        }

    @classmethod
    def unavailable(cls, reason: str = REASON_PROBE_ERROR) -> "CapabilityReport":
        """Сбой пробы/соединения — все проверки UNKNOWN (R3: прогон не валим)."""
        return cls(
            tuple(CapabilityCheck(name, CapabilityStatus.UNKNOWN, reason) for name in ALL_CHECKS),
            probe_failed=True,
        )


# --- Чистые оценки наблюдений (unit-матрица статусов без БД) ---


def evaluate_read_only(value: str) -> tuple[CapabilityStatus, str, str]:
    """`default_transaction_read_only` → статус: `on` PASS, иначе FAIL."""
    normalized = str(value).strip().lower()
    if normalized == "on":
        return CapabilityStatus.PASS, REASON_OK, ""
    return CapabilityStatus.FAIL, REASON_ROLE_DEFAULT_OFF, normalized


def evaluate_timeout(setting: str, unit: str) -> tuple[CapabilityStatus, str, str]:
    """`pg_settings.statement_timeout` → секунды → PASS/FAIL/UNKNOWN (R5)."""
    seconds = _timeout_seconds(setting, unit)
    if seconds is None:
        return CapabilityStatus.UNKNOWN, REASON_TIMEOUT_UNPARSABLE, str(setting)
    detail = f"{seconds:g}s"
    if seconds <= 0:
        return CapabilityStatus.FAIL, REASON_TIMEOUT_DISABLED, detail
    if seconds > STATEMENT_TIMEOUT_S:
        return CapabilityStatus.FAIL, REASON_TIMEOUT_ABOVE_CANON, detail
    return CapabilityStatus.PASS, REASON_OK, detail


def evaluate_grants(
    allowlist: frozenset[str], rows: list[tuple[str, bool, bool]]
) -> tuple[CapabilityStatus, str, str]:
    """Скоуп реестра против фактов SELECT (R6): missing/extra → FAIL."""
    missing = sorted(table for table, present, can_select in rows if not (present and can_select))
    if missing:
        return CapabilityStatus.FAIL, REASON_GRANT_MISSING, f"missing={len(missing)}"
    return CapabilityStatus.PASS, REASON_OK, f"allowlist={len(allowlist)}"


def evaluate_extra_grants(
    allowlist: frozenset[str], extra_tables: list[str]
) -> tuple[CapabilityStatus, str, str]:
    """Отношения схемы мира с SELECT вне allowlist → FAIL (R6)."""
    extras = sorted({name.strip().lower() for name in extra_tables if name} - allowlist)
    if extras:
        return CapabilityStatus.FAIL, REASON_GRANT_EXTRA, f"extra={len(extras)}"
    return CapabilityStatus.PASS, REASON_OK, ""


def evaluate_write_privileges(rows: list[tuple[str, bool]]) -> tuple[CapabilityStatus, str, str]:
    """Хоть одна таблица с правом записи → FAIL (R4)."""
    writable = [table for table, can_write in rows if can_write]
    if writable:
        return CapabilityStatus.FAIL, REASON_WRITE_PRIVILEGE_PRESENT, f"writable={len(writable)}"
    return CapabilityStatus.PASS, REASON_OK, ""


def evaluate_rls(rows: list[tuple[str, bool, bool]]) -> tuple[CapabilityStatus, str, str]:
    """RLS по наблюдению (R7): n/n → PASS, 0/n → UNKNOWN, без политики → FAIL."""
    total = len(rows)
    if total == 0:
        return CapabilityStatus.UNKNOWN, REASON_RLS_NOT_DECLARED, "0/0"
    enabled = [row for row in rows if row[1]]
    detail = f"{len(enabled)}/{total}"
    if any(relrowsecurity and not applicable for _, relrowsecurity, applicable in rows):
        return CapabilityStatus.FAIL, REASON_RLS_NO_APPLICABLE_POLICY, detail
    if not enabled:
        return CapabilityStatus.UNKNOWN, REASON_RLS_NOT_DECLARED, detail
    if len(enabled) == total and all(applicable for _, _, applicable in enabled):
        return CapabilityStatus.PASS, REASON_OK, detail
    return CapabilityStatus.UNKNOWN, REASON_RLS_PARTIAL, detail


def evaluate_role_attributes(
    row: tuple[bool, bool, bool, bool, bool] | None,
) -> tuple[CapabilityStatus, str, str]:
    """Атрибуты роли (R11): любой из super/bypassrls/createdb/createrole/replication → FAIL."""
    if row is None:
        return CapabilityStatus.UNKNOWN, REASON_PROBE_ERROR, ""
    if any(bool(value) for value in row):
        return CapabilityStatus.FAIL, REASON_ROLE_ATTRIBUTE_SET, ""
    return CapabilityStatus.PASS, REASON_OK, ""


def evaluate_search_path(
    current_schema: str | None, world_schema: str
) -> tuple[CapabilityStatus, str, str]:
    """`current_schema()` должен совпасть со схемой мира (R11)."""
    observed = (current_schema or "").strip().lower()
    if observed == world_schema:
        return CapabilityStatus.PASS, REASON_OK, observed
    return CapabilityStatus.FAIL, REASON_SEARCH_PATH_MISMATCH, observed or "none"


def _timeout_seconds(setting: str, unit: str) -> float | None:
    """`pg_settings.setting`+`unit` → секунды; неизвестная форма — None (UNKNOWN)."""
    match = _TIMEOUT_PATTERN.match(str(setting))
    if not match:
        return None
    value = float(match.group(1))
    suffix = (match.group(2) or unit or "").strip().lower()
    if suffix in ("", "ms"):
        return value / _MS_PER_SECOND
    if suffix in ("s", "sec", "secs"):
        return value
    if suffix in ("min", "mins", "m"):
        return value * 60
    if suffix in ("h", "hour", "hours"):
        return value * 3600
    if suffix in ("d", "day", "days"):
        return value * 86400
    return None


# --- SQL проб (только чтение; соединение autocommit — без транзакций) ---

_READ_ONLY_SQL = "SELECT current_setting('default_transaction_read_only')"

_ROLE_ATTRIBUTES_SQL = (
    "SELECT rolsuper, rolbypassrls, rolcreatedb, rolcreaterole, rolreplication "
    "FROM pg_roles WHERE rolname = current_user"
)

_TIMEOUT_SQL = "SELECT setting, unit FROM pg_settings WHERE name = 'statement_timeout'"

_SEARCH_PATH_SQL = "SELECT current_schema()"

# allowlist — SQL-массив; имя отношения собирается через quote_ident (не f-string):
# таблица из реестра не может инжектировать SQL. to_regclass возвращает NULL для
# отсутствующей таблицы — «не существует» и «нет SELECT» различаем по present.
_GRANTS_SQL = (
    "SELECT t.table_name, r.oid IS NOT NULL AS present, "
    "CASE WHEN r.oid IS NULL THEN false "
    "ELSE has_table_privilege(current_user, r.oid, 'SELECT') END AS can_select "
    "FROM unnest(%s::text[]) AS t(table_name) "
    "LEFT JOIN pg_class r "
    "ON r.oid = to_regclass(quote_ident(%s) || '.' || quote_ident(t.table_name)) "
    "ORDER BY t.table_name"
)

_EXTRA_GRANTS_SQL = (
    "SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
    "WHERE n.nspname = %s AND c.relkind IN ('r', 'p', 'v', 'm', 'f') "
    "AND (has_table_privilege(current_user, c.oid, 'SELECT') "
    "OR has_any_column_privilege(current_user, c.oid, 'SELECT')) ORDER BY c.relname"
)

# Запись в данных недопустима даже при read_only=on: проверяем и права (R4) —
# роль-дефолт снимается дрейфом, а GRANT может вернуться. Привилегии перечислены
# по одной: список через запятую у has_table_privilege = «любая из», смешал бы.
_WRITE_PRIVILEGES_SQL = (
    "SELECT t.table_name, "
    "CASE WHEN r.oid IS NULL THEN false ELSE "
    "has_table_privilege(current_user, r.oid, 'INSERT') OR "
    "has_table_privilege(current_user, r.oid, 'UPDATE') OR "
    "has_table_privilege(current_user, r.oid, 'DELETE') OR "
    "has_table_privilege(current_user, r.oid, 'TRUNCATE') OR "
    "has_any_column_privilege(current_user, r.oid, 'INSERT') OR "
    "has_any_column_privilege(current_user, r.oid, 'UPDATE') "
    "END AS writable "
    "FROM unnest(%s::text[]) AS t(table_name) "
    "LEFT JOIN pg_class r "
    "ON r.oid = to_regclass(quote_ident(%s) || '.' || quote_ident(t.table_name)) "
    "ORDER BY t.table_name"
)

# PERMISSIVE-политика SELECT|ALL применима к роли напрямую или через PUBLIC
# (polroles = {0} — oid PUBLIC). Семантику условий (qual/with_check) не
# разбираем: структурная проверка, не доказательство бизнес-правил (R7).
_RLS_SQL = (
    "SELECT c.relname, c.relrowsecurity, "
    "EXISTS (SELECT 1 FROM pg_policy p WHERE p.polrelid = c.oid "
    "AND p.polpermissive AND p.polcmd IN ('r', '*') "
    "AND (p.polroles = '{0}'::oid[] OR current_user::regrole::oid = ANY(p.polroles))) "
    "AS applicable "
    "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
    "WHERE n.nspname = %s AND c.relname = ANY(%s) AND c.relkind IN ('r', 'p') "
    "ORDER BY c.relname"
)


def _short_ident(name: object) -> str:
    return str(name).strip().lower()


class PgCapabilityProbe:
    """Проба способностей источника под data-каналом (`agent_ro`).

    Allowlist приходит из реестра на control (planner-DSN, R6): в split роль
    исполнителя не может прочитать `agent_data_sources`, а allowlist — его мир.
    `statement_timeout_s` — предел самой пробы (Settings), не канон SQL-канала.
    """

    def __init__(
        self,
        ro_dsn: str,
        *,
        allowlist_provider: Callable[[], frozenset[str]],
        world_schema: str = PUBLIC_SCHEMA,
        connect_timeout_s: float = CONNECT_TIMEOUT_S,
        statement_timeout_s: float = _DEFAULT_PROBE_TIMEOUT_S,
    ) -> None:
        self._ro_dsn = ro_dsn
        self._allowlist_provider = allowlist_provider
        self._world_schema = world_schema.strip().lower()
        self._connect_timeout_s = connect_timeout_s
        self._statement_timeout_s = statement_timeout_s

    def probe(self) -> CapabilityReport:
        """Выполнить все проверки; сбой соединения — отчёт UNKNOWN (fail-open, R3).

        Allowlist читается из реестра (control) ДО data-соединения: в split роль
        исполнителя реестр не видит (R6). Пустой/недоступный allowlist не мешает
        остальным проверкам — три проверки честно UNKNOWN.
        """
        allowlist = self._load_allowlist()
        try:
            with psycopg.connect(
                self._ro_dsn,
                connect_timeout=self._connect_timeout_s,
                autocommit=True,
            ) as conn:
                # SHOW — до локального ограничения: читаем роль-дефолт, не предел пробы.
                timeout = self._safe(CHECK_TIMEOUT, self._check_timeout, conn)
                self._bound_probe_timeout(conn)
                read_only = self._safe(CHECK_READ_ONLY, self._check_read_only, conn)
                role = self._safe(CHECK_ROLE_ATTRIBUTES, self._check_role_attributes, conn)
                search_path = self._safe(CHECK_SEARCH_PATH, self._check_search_path, conn)
                if allowlist is None:
                    reason = REASON_ALLOWLIST_UNAVAILABLE
                    grants = CapabilityCheck(CHECK_GRANTS, CapabilityStatus.UNKNOWN, reason)
                    write = CapabilityCheck(
                        CHECK_WRITE_PRIVILEGES, CapabilityStatus.UNKNOWN, reason
                    )
                    rls = CapabilityCheck(CHECK_RLS, CapabilityStatus.UNKNOWN, reason)
                elif not allowlist:
                    reason = REASON_ALLOWLIST_EMPTY
                    grants = CapabilityCheck(CHECK_GRANTS, CapabilityStatus.UNKNOWN, reason)
                    write = CapabilityCheck(
                        CHECK_WRITE_PRIVILEGES, CapabilityStatus.UNKNOWN, reason
                    )
                    rls = CapabilityCheck(CHECK_RLS, CapabilityStatus.UNKNOWN, reason)
                else:
                    grants = self._safe(CHECK_GRANTS, self._check_grants, conn, allowlist)
                    write = self._safe(
                        CHECK_WRITE_PRIVILEGES, self._check_write_privileges, conn, allowlist
                    )
                    rls = self._safe(CHECK_RLS, self._check_rls, conn, allowlist)
        except psycopg.Error:
            return CapabilityReport.unavailable()
        return CapabilityReport((read_only, write, timeout, grants, rls, role, search_path))

    def _bound_probe_timeout(self, conn: psycopg.Connection) -> None:
        """Ограничить SELECT'ы пробы (не роль-дефолт источника)."""
        milliseconds = max(1, int(self._statement_timeout_s * _MS_PER_SECOND))
        conn.execute(
            pgsql.SQL("SET statement_timeout = {}").format(pgsql.Literal(f"{milliseconds}ms"))
        )

    def _load_allowlist(self) -> frozenset[str] | None:
        """Allowlist реестра (control); любой сбой — None → UNKNOWN, не FAIL."""
        try:
            return frozenset(
                name for name in (_short_ident(item) for item in self._allowlist_provider()) if name
            )
        except RightsUnavailableError:
            return None
        except Exception:
            return None

    def _safe(
        self, name: str, sampler: Callable[..., CapabilityCheck], *args: Any
    ) -> CapabilityCheck:
        """Одна проверка не роняет отчёт: исключение → UNKNOWN probe_error (R3)."""
        try:
            return sampler(*args)
        except Exception:
            return CapabilityCheck(name, CapabilityStatus.UNKNOWN, REASON_PROBE_ERROR)

    def _check_read_only(self, conn: psycopg.Connection) -> CapabilityCheck:
        row = conn.execute(_READ_ONLY_SQL).fetchone()
        status, reason, detail = evaluate_read_only(row[0] if row else "")
        return CapabilityCheck(CHECK_READ_ONLY, status, reason, detail)

    def _check_role_attributes(self, conn: psycopg.Connection) -> CapabilityCheck:
        row = conn.execute(_ROLE_ATTRIBUTES_SQL).fetchone()
        status, reason, detail = evaluate_role_attributes(tuple(row) if row else None)
        return CapabilityCheck(CHECK_ROLE_ATTRIBUTES, status, reason, detail)

    def _check_timeout(self, conn: psycopg.Connection) -> CapabilityCheck:
        row = conn.execute(_TIMEOUT_SQL).fetchone()
        setting, unit = (str(row[0]), str(row[1])) if row else ("", "")
        status, reason, detail = evaluate_timeout(setting, unit)
        return CapabilityCheck(CHECK_TIMEOUT, status, reason, detail)

    def _check_search_path(self, conn: psycopg.Connection) -> CapabilityCheck:
        row = conn.execute(_SEARCH_PATH_SQL).fetchone()
        status, reason, detail = evaluate_search_path(row[0] if row else None, self._world_schema)
        return CapabilityCheck(CHECK_SEARCH_PATH, status, reason, detail)

    def _check_grants(self, conn: psycopg.Connection, allowlist: frozenset[str]) -> CapabilityCheck:
        rows = conn.execute(_GRANTS_SQL, (sorted(allowlist), self._world_schema)).fetchall()
        observed = [
            (_short_ident(table), bool(present), bool(can_select))
            for table, present, can_select in rows
        ]
        status, reason, detail = evaluate_grants(allowlist, observed)
        if status is CapabilityStatus.PASS:
            extra_rows = conn.execute(_EXTRA_GRANTS_SQL, (self._world_schema,)).fetchall()
            extra_status, extra_reason, extra_detail = evaluate_extra_grants(
                allowlist, [str(row[0]) for row in extra_rows]
            )
            if extra_status is not CapabilityStatus.PASS:
                return CapabilityCheck(CHECK_GRANTS, extra_status, extra_reason, extra_detail)
        return CapabilityCheck(CHECK_GRANTS, status, reason, detail)

    def _check_write_privileges(
        self, conn: psycopg.Connection, allowlist: frozenset[str]
    ) -> CapabilityCheck:
        rows = conn.execute(
            _WRITE_PRIVILEGES_SQL, (sorted(allowlist), self._world_schema)
        ).fetchall()
        observed = [(_short_ident(table), bool(writable)) for table, writable in rows]
        status, reason, detail = evaluate_write_privileges(observed)
        return CapabilityCheck(CHECK_WRITE_PRIVILEGES, status, reason, detail)

    def _check_rls(self, conn: psycopg.Connection, allowlist: frozenset[str]) -> CapabilityCheck:
        rows = conn.execute(_RLS_SQL, (self._world_schema, sorted(allowlist))).fetchall()
        observed = [
            (_short_ident(table), bool(relrowsecurity), bool(applicable))
            for table, relrowsecurity, applicable in rows
        ]
        status, reason, detail = evaluate_rls(observed)
        return CapabilityCheck(CHECK_RLS, status, reason, detail)
