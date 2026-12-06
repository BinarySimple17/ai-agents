"""Integration-тесты канала исполнения SQL (feat-013) — solution/sessions/S13_session.md.

Пункты behavior feat-013: SELECT под `agent_ro` возвращает данные; LIMIT режет
>1000 строк (и ровно 1000 не помечается усечением); INSERT под `agent_ro` → отказ
БД (read-only сессии — рубеж 5); pg_sleep > 30s → ошибка по таймауту, не зависание;
`query_trace` недоступна `agent_ro` (whitelist-гранты); пустой результат — валидный
исход. RLS (миграция 0004, FIX-007): employees/bonuses отдают строки только при
выставленном `app.user_id` — fail-closed tripwire.
Дрейф role-дефолта read-only не снимает замок исполнителя: `SET LOCAL
transaction_read_only` в транзакции запроса — независимый второй замок
(S45, §10.1 solution/research/db-separation.md).
Скипаются без инфры с понятной причиной (conftest).
"""

import os

import psycopg
import pytest
from psycopg.conninfo import make_conninfo
from psycopg.rows import dict_row

from text_to_sql_agent.application.ports.sql_executor import (
    ROW_LIMIT,
    STATEMENT_TIMEOUT_S,
    QueryRequest,
    SQLExecutionError,
    SQLFailureClass,
)
from text_to_sql_agent.domain.entities import RunContext
from text_to_sql_agent.infrastructure.persistence.postgres_executor import PostgresExecutor

# Демо-объёмы — зафиксированы миграцией 0003 (DEMO_COUNTS в test_infra_schema)
EMPLOYEES_COUNT = 12
BONUSES_COUNT = 7
OVER_LIMIT_ROWS = 2500  # > ROW_LIMIT: генерируем series длиннее капа
TIMEOUT_PROBE_S = STATEMENT_TIMEOUT_S + 5  # pg_sleep дольше канонного timeout 30s
TRIPWIRE_USER_ID = "integration-agent"  # непустой user_id открывает tripwire


def _ro_dsn() -> str:
    dsn = os.getenv("AGENT_RO_DSN")
    if not dsn:
        pytest.skip("AGENT_RO_DSN не задан — скопируйте .env.example в .env")
    return dsn


@pytest.fixture(scope="session")
def ro_dsn(postgres_available) -> str:
    return _ro_dsn()


@pytest.fixture()
def executor(ro_dsn) -> PostgresExecutor:
    return PostgresExecutor(ro_dsn)


# Полный демо-скоуп прав (сид 0003) — RLS 0011 отдаёт строки только таблицам
# из app.allowed_tables; тесты данных используют «все разрешённые», тесты
# границы — собственный узкий/пустой scope ниже.
FULL_SCOPE = {
    "tables": [
        "bonuses",
        "campaigns",
        "customers",
        "employees",
        "order_items",
        "orders",
        "products",
    ]
}


@pytest.fixture()
def ctx() -> RunContext:
    return RunContext(
        trace_id="integration-execute-sql", user_id=TRIPWIRE_USER_ID, scope=FULL_SCOPE
    )


def _ctx(scope: dict[str, object] | None) -> RunContext:
    return RunContext(trace_id="integration-execute-scope", user_id=TRIPWIRE_USER_ID, scope=scope)


def test_select_under_agent_ro_returns_data(executor, ctx) -> None:
    result = executor.execute(QueryRequest(sql="SELECT name FROM customers LIMIT 5"), ctx=ctx)
    assert result.row_count == 5
    assert "name" in result.columns
    assert result.truncated is False


def test_limit_caps_over_limit_query(executor, ctx) -> None:
    sql = f"SELECT generate_series(1, {OVER_LIMIT_ROWS}) AS n"
    result = executor.execute(QueryRequest(sql=sql), ctx=ctx)
    assert result.row_count == ROW_LIMIT
    assert result.truncated is True


def test_exactly_at_limit_not_marked_truncated(executor, ctx) -> None:
    sql = f"SELECT generate_series(1, {ROW_LIMIT}) AS n"
    result = executor.execute(QueryRequest(sql=sql), ctx=ctx)
    assert result.row_count == ROW_LIMIT
    assert result.truncated is False  # пост-срез row_limit+1 отличает «ровно» от «срезано»


def test_user_limit_preserved_inside_wrapper(executor, ctx) -> None:
    # Ловушка 3: пользовательский LIMIT/OFFSET не глотается — работает внутри подзапроса
    result = executor.execute(QueryRequest(sql="SELECT * FROM order_items LIMIT 3"), ctx=ctx)
    assert result.row_count == 3
    assert result.truncated is False


def test_stacked_statements_rejected_before_execution(executor, ctx) -> None:
    # Регрессия на ревью S13 Critical-1: psycopg без prepare уходит в simple query
    # protocol и исполнял бы стек операторов — SET statement_timeout=0 снимает таймаут,
    # pg_sleep(1000) вешает канал. Extended protocol (prepare=True) обязан отвергнуть
    # multi-command ДО исполнения (ошибка syntax, без задержки)
    adversarial = "SELECT 1) AS q; SET statement_timeout = 0; SELECT pg_sleep(0); --"
    with pytest.raises(SQLExecutionError) as exc:
        executor.execute(QueryRequest(sql=adversarial), ctx=ctx)
    assert exc.value.error_class == SQLFailureClass.SYNTAX


def test_two_statements_rejected(executor, ctx) -> None:
    with pytest.raises(SQLExecutionError) as exc:
        executor.execute(QueryRequest(sql="SELECT 1; SELECT pg_sleep(0)"), ctx=ctx)
    assert exc.value.error_class == SQLFailureClass.SYNTAX


def test_trailing_semicolon_normalized(executor, ctx) -> None:
    # Ловушка 8: LLM-выдача регулярно вешает хвостовое ";" — для psql валидно,
    # внутри подзапроса обёртки нет; срез пустых операторов — не правка семантики
    result = executor.execute(QueryRequest(sql="SELECT COUNT(*) AS n FROM customers;"), ctx=ctx)
    assert result.row_count == 1
    assert result.columns == ["n"]


def test_executor_wrapper_is_structurally_select_only(executor, ctx) -> None:
    # Обёртка LIMIT завернёт только SELECT: плоский DML — SYNTAX по построению;
    # writable CTE PostgreSQL запрещает в подзапросе (FeatureNotSupported → syntax).
    # Второй слой — read-only сессия роли — проверяется прямым подключением ниже.
    with pytest.raises(SQLExecutionError) as exc:
        executor.execute(QueryRequest(sql="INSERT INTO customers SELECT * FROM customers"), ctx=ctx)
    assert exc.value.error_class == SQLFailureClass.SYNTAX


def test_missing_column_is_semantics_not_syntax(executor, ctx) -> None:
    # Аудит 2026-11-23 A4/S33: «объекта нет» с уровня БД — семантика выборки
    # (UndefinedColumn → SEMANTICS), не грамматика: до фикса класс SYNTAX вёл
    # к детерминированному повтору того же SQL при temperature 0 (3 одинаковые
    # диагностики hw-05). Регенерация по подсказке с фактическими колонками —
    # путь diagnose_error (S33 Task 3)
    with pytest.raises(SQLExecutionError) as exc:
        executor.execute(QueryRequest(sql="SELECT orders.nonexistent_col FROM orders"), ctx=ctx)
    assert exc.value.error_class == SQLFailureClass.SEMANTICS


def test_missing_table_is_semantics(executor, ctx) -> None:
    # Аудит A4/S33, ветка UndefinedTable: несуществующая таблица — тоже семантика
    # (в валидаторе её поймает каталог мира как hallucination; канал БД — второй рубеж)
    with pytest.raises(SQLExecutionError) as exc:
        executor.execute(QueryRequest(sql="SELECT id FROM nonexistent_table_xyz"), ctx=ctx)
    assert exc.value.error_class == SQLFailureClass.SEMANTICS


def test_agent_ro_session_is_read_only_at_db_level(ro_dsn) -> None:
    # Рубеж 5 (ADR-005): read-only проверен попыткой INSERT — отказ БД, не кода
    with pytest.raises(psycopg.errors.ReadOnlySqlTransaction):
        with psycopg.connect(ro_dsn) as conn:
            # INSERT, который чисто планируется (identity-колонки не трогаем):
            # отказ — именно read-only сессия роли, не планирование
            conn.execute("INSERT INTO customers (name, country) VALUES ('probe', 'test')")


def test_query_trace_denied_to_agent_ro(executor, ctx, topology) -> None:
    # single: таблица есть на том же PG — отказ грантов (PERMISSION_DENIED).
    # split (S75): query_trace живёт на control-PG, для agent_ro она не существует
    # (UndefinedTable → SEMANTICS) — граница сильнее грантовой, доступ тоже закрыт.
    expected = (
        SQLFailureClass.SEMANTICS if topology == "split" else SQLFailureClass.PERMISSION_DENIED
    )
    with pytest.raises(SQLExecutionError) as exc:
        executor.execute(QueryRequest(sql="SELECT * FROM query_trace"), ctx=ctx)
    assert exc.value.error_class == expected


def test_empty_result_is_valid_outcome_not_error(executor, ctx) -> None:
    result = executor.execute(QueryRequest(sql="SELECT * FROM customers WHERE false"), ctx=ctx)
    assert result.row_count == 0
    assert result.rows == []
    assert result.truncated is False
    assert result.columns  # структура известна, строк нет


def test_timeout_by_pg_sleep_not_hang(executor, ctx) -> None:
    # Канонный тест поведения: statement_timeout 30s срабатывает в БД, тест завершается
    sql = f"SELECT pg_sleep({TIMEOUT_PROBE_S})"
    with pytest.raises(SQLExecutionError) as exc:
        executor.execute(QueryRequest(sql=sql), ctx=ctx)
    assert exc.value.error_class == SQLFailureClass.TIMEOUT


def test_rls_employees_visible_with_user_id(executor, ctx) -> None:
    result = executor.execute(QueryRequest(sql="SELECT * FROM employees"), ctx=ctx)
    assert result.row_count == EMPLOYEES_COUNT


def test_rls_bonuses_visible_with_user_id(executor, ctx) -> None:
    result = executor.execute(QueryRequest(sql="SELECT * FROM bonuses"), ctx=ctx)
    assert result.row_count == BONUSES_COUNT


def test_rls_tripwire_zero_rows_without_user_id(ro_dsn) -> None:
    # Прямое подключение agent_ro БЕЗ SET app.user_id: tripwire молчит — 0 строк
    with psycopg.connect(ro_dsn, row_factory=dict_row) as conn:
        row = conn.execute("SELECT count(*) AS n FROM employees").fetchone()
    assert row["n"] == 0


# --- Рубеж 5b: RLS по списку таблиц (0011/S35, аудит E2) ---

_ALL_BUSINESS_TABLES = (
    "customers",
    "campaigns",
    "products",
    "orders",
    "order_items",
    "employees",
    "bonuses",
)


def test_without_scope_all_business_tables_zero_rows(executor) -> None:
    # Scope отсутствует → app.allowed_tables пуст → fail-closed: 0 строк на всех
    # 7 бизнес-таблицах (не «всё»), даже при выставленном user_id.
    for table in _ALL_BUSINESS_TABLES:
        result = executor.execute(QueryRequest(sql=f"SELECT * FROM {table}"), ctx=_ctx(None))
        assert result.row_count == 0, f"{table}: без scope RLS обязан отдать 0 строк"


def test_forged_guc_via_set_config_denied(executor) -> None:
    """C1 ревью S35 (bite): сырой SQL не может переписать GUC рубежа.

    До фикса (0011 + set_config PUBLIC) CTE выставлял себе `employees` и читал
    12 строк при scope `{orders}`; после 0012 (revoke set_config) — отказ прав
    (permission_denied), запрос не исполняется. Тест падает на до-фиксовом коде.
    """
    forged = (
        "WITH s AS MATERIALIZED "
        "(SELECT set_config('app.allowed_tables', 'employees', true)) "
        "SELECT e.* FROM employees e, s"
    )
    with pytest.raises(SQLExecutionError) as exc:
        executor.execute(QueryRequest(sql=forged), ctx=_ctx({"tables": ["orders"]}))
    assert exc.value.error_class == SQLFailureClass.PERMISSION_DENIED


def test_scope_allows_only_listed_tables(executor) -> None:
    # scope {'orders'} — orders читается, остальные бизнес-таблицы — 0 строк.
    scoped = _ctx({"tables": ["orders"]})
    assert executor.execute(QueryRequest(sql="SELECT * FROM orders"), ctx=scoped).row_count == 400
    assert executor.execute(QueryRequest(sql="SELECT * FROM customers"), ctx=scoped).row_count == 0


def test_raw_sql_bonuses_without_rights_returns_zero_rows(executor) -> None:
    """Обязательная регрессия E2 (падает на до-фиксовом коде 0004).

    Сырой SQL `SELECT * FROM bonuses` под agent_ro с выставленным app.user_id,
    но БЕЗ bonuses в правах: до 0011 строки возвращались (обход валидатора),
    после — 0 строк.
    """
    result = executor.execute(
        QueryRequest(sql="SELECT * FROM bonuses"), ctx=_ctx({"tables": ["orders"]})
    )
    assert result.row_count == 0


def test_scope_listed_table_returns_rows(executor) -> None:
    # Контроль к регрессии: с таблицей в scope тот же запрос отдаёт строки.
    result = executor.execute(
        QueryRequest(sql="SELECT * FROM bonuses"), ctx=_ctx({"tables": ["bonuses"]})
    )
    assert result.row_count == BONUSES_COUNT


def test_role_default_drift_keeps_executor_read_only_lock(ro_dsn, ctx) -> None:
    # S45 / §10.1 db-separation.md: роль-дефолт — единственный замок read-only
    # исполнителя, смена DSN/роли или дрейф default его снимает. Второй замок —
    # SET LOCAL transaction_read_only в транзакции запроса. Дрейф моделируется
    # СЕССИОННО — клиентский options перебивает роль-дефолт (ревью S45 Important-2:
    # ALTER ROLE мутирует настройку на весь кластер и при обрыве восстановления
    # оставляет read-write всем потребителям dev-БД; сессионный options — без
    # побочных эффектов). Проба — current_setting через executor: прямой INSERT
    # здесь не годится — обёртка-подзапрос отвергает DML синтаксически (S13
    # Critical-1), фиксировался бы ложный «красный»
    # Не канал карты DSN (canon-check S72 R4): имитация дрейфа режима на том же
    # endpoint исполнителя — подстановка только session-options, не учётки.
    drifted_dsn = make_conninfo(ro_dsn, options="-c default_transaction_read_only=off")
    # Предусловие (ревью-2 Minor-2): drifted-сессия реально стартует read-write —
    # иначе при смене приоритета GUC/DSN-конфликта тест стал бы зелёным вхолостую
    with psycopg.connect(drifted_dsn) as probe:
        assert probe.execute("SHOW default_transaction_read_only").fetchone()[0] == "off"
    drifted = PostgresExecutor(drifted_dsn)
    result = drifted.execute(
        QueryRequest(sql="SELECT current_setting('transaction_read_only') AS ro"), ctx=ctx
    )
    assert result.rows[0]["ro"] == "on"
