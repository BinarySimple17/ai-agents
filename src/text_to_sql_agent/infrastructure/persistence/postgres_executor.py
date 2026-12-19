"""Адаптер `SQLExecutor` на psycopg 3 — единственный канал SQL в данные (security §2.1).

Подключение — строго по DSN read-only роли `agent_ro` (рубеж 3; сервисный DSN
владельца схемы в этом канале не используется). Границы прав держит БД, а не код
(S13 правило 1):
роль не может DDL/DML (`default_transaction_read_only = on` — дублируется вторым
замком в коде, ниже), таймаут — сессионный `statement_timeout`. Код добавляет
четыре вещи:

- обёртка LIMIT — `SELECT * FROM (<sql>) AS q LIMIT <row_limit + 1>` с пост-срезом:
  извлечение row_limit+1 строки отличает «ровно limit» от «срезано» (флаг truncated).
  Пользовательский LIMIT/OFFSET не глотается — он применяется внутри подзапроса
  (ловушка 3: поведение документировано; AST-валидация SQL — S11);
- `SET LOCAL statement_timeout` — внутри транзакции запроса, не client-side cancel
  (значение дублирует сессионный дефолт роли — правило конфигурации pooler'а,
  ADR-005 §4);
- `SET LOCAL transaction_read_only = on` — независимый второй замок read-only
  (S45, §10.1 solution/research/db-separation.md): роль-дефолт (mig/0002:65) —
  единственный замок, и его снимают смена DSN/роли и дрейф default; транзакционный
  `SET LOCAL` от них не зависит. Замок — против дрейфа конфигурации/смены DSN-роли,
  НЕ против внедрения SQL: `SET TRANSACTION READ WRITE` в той же транзакции его
  снял бы, но пользовательский SQL не доходит — multi-command режет `prepare=True`,
  SET/`COPY`/`DO` держит AST-валидатор (рубеж 2);
- `SET LOCAL app.user_id / app.trace_id / app.allowed_tables = <Literal>` —
  значения подставляются `psycopg.sql.Literal` (данные, не литералы SQL): RLS
  (рубеж 5) и корреляция аудита БД (security §2.1, ADR-011). `set_config` НЕ
  используется намеренно (C1 ревью S35): custom GUC пишется любой ролью, и
  сырой SQL мог переписать GUC рубежа одной инструкцией-CTE; `set_config`
  отозван у PUBLIC/`agent_ro` (миграция 0012), а `SET` — utility-инструкция,
  которую нельзя вложить в SELECT (multi-command режет `prepare=True`).

RLS (миграции 0004 → 0011): все 7 бизнес-таблиц отдают строки только при выставленных
`app.user_id` И таблице в `app.allowed_tables` — fail-closed по построению
(`current_setting(..., true)` = NULL → `= ANY(NULL)` = NULL). Список таблиц — из
проверенных прав прогона (`ctx.scope`, заполняет узел из state.permissions), не из
текста SQL: граница RLS совпадает с границей прав и не зависит от вердикта валидатора
(ADR-005 §4 «RLS поверх scope»; ruling ARCH-GATE S35). ENABLE без FORCE (владелец
postgres не обрезается; ruling ARCH-GATE S13 Q2). Колоночный PII (`employees.salary`)
RLS не решает — S05/S11.

Соединение — на вызов (MVP без пула; transaction-pooling совместим с `SET LOCAL` —
ADR-005 §4), `connect_timeout` — установка соединения вне statement_timeout
(правило 9: «чёрная дыра» не должна зависать). Классификация ошибок psycopg 3 →
`SQLFailureClass` (вход ретраев M1 в V4; MRO проверены — psycopg 3 ≠ psycopg 2):
QueryCanceled → TIMEOUT; ReadOnlySqlTransaction → READ_ONLY;
InsufficientPrivilege → PERMISSION_DENIED (whitelist-гранты);
UndefinedColumn/UndefinedTable/UndefinedFunction → SEMANTICS (несуществующий
объект — переписать выборку по фактическим колонкам мира, аудит 2026-11-23 A4/S33);
FeatureNotSupported/ProgrammingError → SYNTAX (грамматика, DML, отклонённый
обёрткой); OperationalError → CONNECTION; прочее → UNKNOWN.
"""

import psycopg

from text_to_sql_agent.application.ports.sql_executor import (
    CONNECT_TIMEOUT_S,
    ROW_LIMIT,
    STATEMENT_TIMEOUT_S,
    QueryRequest,
    QueryResult,
    SQLExecutionError,
    SQLFailureClass,
)
from text_to_sql_agent.domain.entities import RunContext
from text_to_sql_agent.infrastructure.persistence._pg_readonly import (
    DB_ERROR_MESSAGE_MAX_CHARS as _DB_ERROR_MESSAGE_MAX_CHARS,  # noqa: F401 — реэкспорт unit-тестов S13
)
from text_to_sql_agent.infrastructure.persistence._pg_readonly import (
    allowed_tables_value as _allowed_tables_value,  # noqa: F401 — реэкспорт unit-тестов S35
)
from text_to_sql_agent.infrastructure.persistence._pg_readonly import (
    classify_pg_error as _classify,
)
from text_to_sql_agent.infrastructure.persistence._pg_readonly import (
    readonly_transaction as _readonly_transaction,
)
from text_to_sql_agent.infrastructure.persistence._pg_readonly import (
    shorten_db_message as _shorten,
)
from text_to_sql_agent.infrastructure.persistence._pg_readonly import (
    wrap_select as _wrap_select,
)


class PostgresExecutor:
    """Реализация `SQLExecutor` под read-only ролью `agent_ro` (psycopg 3)."""

    def __init__(
        self,
        dsn: str,
        *,
        row_limit: int = ROW_LIMIT,
        statement_timeout_s: int = STATEMENT_TIMEOUT_S,
    ) -> None:
        self._dsn = dsn
        self._row_limit = row_limit
        self._statement_timeout_s = statement_timeout_s

    def ping(self) -> None:
        """Проверка доступности канала (S50, `/readyz`; observability §5).

        Дешёвый `SELECT 1` под той же ролью `agent_ro` и тем же bounded
        `connect_timeout`, что у исполнения: readiness не должна висеть на
        недоступной БД. Исключение пробрасывается — решение (ok/unavailable)
        принимает composition.
        """
        with psycopg.connect(self._dsn, connect_timeout=CONNECT_TIMEOUT_S) as conn:
            conn.execute("SELECT 1")

    def execute(self, request: QueryRequest, *, ctx: RunContext) -> QueryResult:
        if request.kind != "sql":
            raise SQLExecutionError(
                "канал PG исполняет только kind='sql'; kind='spec' — SAP-канал "
                "(ADR-011, после ДЗ-06)",
                SQLFailureClass.UNKNOWN,
            )
        try:
            return self._execute_sql(request.sql, ctx)
        except psycopg.Error as exc:
            error_class = _classify(exc)
            raise SQLExecutionError(
                f"БД отклонила запрос ({error_class.value}): {_shorten(str(exc))}",
                error_class,
            ) from exc

    def _execute_sql(self, sql: str, ctx: RunContext) -> QueryResult:
        wrapped = _wrap_select(sql, self._row_limit)
        with _readonly_transaction(
            self._dsn, ctx=ctx, statement_timeout_s=self._statement_timeout_s
        ) as conn:
            # prepare=True → extended protocol: PostgreSQL отвергает multi-command
            # («cannot insert multiple commands…»). Без него psycopg уходит в simple
            # protocol, и текст LLM вида `SELECT 1) AS q; SET statement_timeout=0;
            # SELECT pg_sleep(1000); --` исполняется стеком операторов — снимает
            # таймаут и обходит LIMIT (ревью S13 Critical-1).
            cursor = conn.execute(wrapped, prepare=True)
            columns = [description.name for description in cursor.description or ()]
            rows = cursor.fetchall()
        truncated = len(rows) > self._row_limit
        if truncated:
            rows = rows[: self._row_limit]
        return QueryResult(columns=columns, rows=rows, row_count=len(rows), truncated=truncated)
