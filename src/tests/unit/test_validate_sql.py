"""Юнит-тесты feat-011 (S11): validate_sql — главный рубеж безопасности (ADR-005).

Покрытие по Tasks плана S11:
- Task 1 — форма: одна инструкция, корень SELECT, whitelist узлов (fail-closed),
  allow-list функций, обход CTE/UNION/подзапросов/LATERAL, внешний LIMIT
  (добавление/кламп — ruling R1 ARCH-GATE: SQL от assemble_sql всегда без LIMIT);
- Task 2 — ACL: deny-list схем (deny-by-default: мир агента — public), таблицы
  ∈ permissions + каталог мира (классификация «несуществующее» vs «вне прав»),
  колонки ∈ permissions (fail-closed резолюция алиасов — Ловушка 5), `*`
  разворачивается в разрешённые колонки (ADR-005 §4 п.2, ruling R2);
- Task 3 — скелет: skeleton_hash (state ↔ VO), структура джойнов = плану
  (тип/таблица/пары ON, порядок), mandatory_predicates в WHERE внешнего запроса
  (S11019/BL-113: якоря nullable-стороны left-ребра — в ON своего JOIN);
- Task 4 — wiring FSM: три исхода → route_flags (parity с routing.FLAG_*),
  state.validation, трейс-событие; adversarial-галерея ADR-005 §4 п.8;
  property-based сверка с парсером (ruling R3).

Сервис детерминирован (без LLM/IO) — моков не требует (S00 правило 7).
"""

from collections.abc import Iterator
from typing import Any

import pytest
import sqlglot
from sqlglot import exp

from text_to_sql_agent.application.ports.sql_executor import ROW_LIMIT
from text_to_sql_agent.application.services.validate_sql_service import (
    ValidateSqlResult,
    ValidateSqlService,
    build_sql_audit,
)
from text_to_sql_agent.domain.join_plan import JoinPlan, JoinPlanEdge
from text_to_sql_agent.domain.skeleton import Skeleton, build_skeleton
from text_to_sql_agent.domain.sql_validation import (
    SqlAggregate,
    SqlColumn,
    SqlSource,
    ValidationOutcome,
    has_mixed_metric_filters,
)

# --- Фикстуры мира агента (S00 контракт 3: {table: [columns]}, '*' — все) ---

ORDERS_COLUMNS = ("id", "customer_id", "total", "status", "created_at")
CUSTOMERS_COLUMNS = ("id", "name", "region")

PERMISSIONS: dict[str, list[str]] = {
    "orders": list(ORDERS_COLUMNS),
    "customers": list(CUSTOMERS_COLUMNS),
}
# Каталог мира агента (agent_data_sources — SoT, BL-009): таблицы, существующие
# НИ ДЛЯ КОГО скрыто — «вне прав» различим от «несуществующей» (ruling rule 4)
CATALOG = frozenset({"orders", "customers", "bonuses", "campaigns", "order_items"})


def _plan(**overrides: Any) -> JoinPlan:
    """Каноничный план: orders → customers по customer_id = id."""
    edges = overrides.get(
        "edges",
        [
            JoinPlanEdge(
                rel_id="rel-orders-customers",
                from_table="orders",
                to_table="customers",
                from_columns=("customer_id",),
                to_columns=("id",),
                join_type="inner",
            )
        ],
    )
    return JoinPlan(
        tables=overrides.get("tables", ["orders", "customers"]),
        edges=edges,
        graph_version=overrides.get("graph_version", 1),
        mandatory_predicates=overrides.get("mandatory_predicates", {}),
    )


def _skeleton(plan: JoinPlan | None = None) -> Skeleton:
    return build_skeleton(plan or _plan())


# Фактические колонки мира (S33 R2 — information_schema под agent_planner):
# зеркальны к правам фикстур; несуществующие колонки ('*' -сцены) в них нет
WORLD_COLUMNS: dict[str, frozenset[str]] = {
    "orders": frozenset(ORDERS_COLUMNS),
    "customers": frozenset(CUSTOMERS_COLUMNS),
}


def _validate(
    sql: str,
    *,
    plan: JoinPlan | None = None,
    skeleton: Skeleton | None = None,
    skeleton_hash: str | None = None,
    permissions: dict[str, list[str]] | None = None,
    catalog: frozenset[str] = CATALOG,
    row_limit: int = ROW_LIMIT,
    columns_catalog: dict[str, frozenset[str]] | None = None,
) -> ValidateSqlResult:
    """Прогон через сервис с каноничными фикстурами (все входы обязательны — fail-closed).

    ``columns_catalog`` по умолчанию зеркален правам фикстур (S33 R2: узел
    доставляет каталог при '*'-правах; без явного аргумента каталог мира).
    """
    plan = plan or _plan()
    skeleton = skeleton if skeleton is not None else _skeleton(plan)
    skeleton_hash = skeleton_hash if skeleton_hash is not None else skeleton.skeleton_hash
    effective_permissions = (
        permissions if permissions is not None else {k: list(v) for k, v in PERMISSIONS.items()}
    )
    if columns_catalog is None:
        columns_catalog = {
            table: cols
            for table, cols in WORLD_COLUMNS.items()
            if "*" in effective_permissions.get(table, ())
        }
    return ValidateSqlService().validate(
        sql,
        skeleton=skeleton,
        join_plan=plan,
        skeleton_hash=skeleton_hash,
        permissions=effective_permissions,
        data_catalog=catalog,
        row_limit=row_limit,
        columns_catalog=columns_catalog,
    )


# --- Task 1: форма AST — одна инструкция, SELECT, whitelist, allow-list, LIMIT ---


class TestOuterLimit:
    def test_no_limit_added_row_limit(self):
        result = _validate(
            "SELECT o.id FROM orders o INNER JOIN customers c "
            "ON o.customer_id = c.id WHERE c.region = 'RU'"
        )
        assert result.verdict.outcome is ValidationOutcome.OK
        assert result.verdict.enforced_limit == ROW_LIMIT
        assert "LIMIT 1000" in result.sql

    def test_small_limit_preserved(self):
        result = _validate(
            "SELECT o.id FROM orders o INNER JOIN customers c ON o.customer_id = c.id LIMIT 42"
        )
        assert result.verdict.outcome is ValidationOutcome.OK
        assert result.verdict.enforced_limit == 42
        assert "LIMIT 42" in result.sql
        assert "LIMIT 1000" not in result.sql

    def test_large_limit_clamped(self):
        result = _validate(
            "SELECT o.id FROM orders o INNER JOIN customers c ON o.customer_id = c.id LIMIT 9999"
        )
        assert result.verdict.outcome is ValidationOutcome.OK
        assert result.verdict.enforced_limit == ROW_LIMIT
        assert "LIMIT 1000" in result.sql

    def test_union_root_limit_also_enforced(self):
        # UNION-корень: скелет изменён (hallucination), но обход веток и кламп
        # LIMIT работают — содержимое проверяется до вердикта о структуре
        result = _validate(
            "SELECT o.id FROM orders o INNER JOIN customers c ON o.customer_id = c.id "
            "UNION SELECT c.id FROM customers c LIMIT 5000"
        )
        assert result.verdict.enforced_limit == ROW_LIMIT


class TestStatementForm:
    @pytest.mark.parametrize(
        "sql",
        [
            "INSERT INTO orders (id) VALUES (1)",
            "UPDATE orders SET total = 0",
            "DELETE FROM orders",
            "MERGE INTO orders USING customers ON 1=1 WHEN MATCHED THEN UPDATE SET total = 0",
            "CREATE TABLE evil (id int)",
            "DROP TABLE orders",
            "ALTER TABLE orders ADD COLUMN evil int",
            "TRUNCATE orders",
            "SET search_path = pg_catalog",
            "COPY orders TO STDOUT",
            "CALL some_proc()",
            "DO $$ BEGIN END $$",
        ],
    )
    def test_non_select_root_rejected(self, sql: str):
        result = _validate(sql)
        assert result.verdict.outcome is ValidationOutcome.HALLUCINATION
        assert result.sql == sql  # исходный текст не изменён — ничего не исполняется

    def test_two_statements_rejected(self):
        result = _validate("SELECT o.id FROM orders o LIMIT 1; SELECT c.id FROM customers c")
        assert result.verdict.outcome is ValidationOutcome.HALLUCINATION

    def test_parse_error_rejected(self):
        result = _validate("SELEC * FRM orders WHERE")
        assert result.verdict.outcome is ValidationOutcome.HALLUCINATION

    def test_for_update_rejected(self):
        result = _validate("SELECT o.id FROM orders o FOR UPDATE")
        assert result.verdict.outcome is ValidationOutcome.HALLUCINATION

    def test_unknown_construct_fail_closed(self):
        # Незнакомая синтаксика (TABLESAMPLE) — не парсится postgres-диалектом
        # валидатора: отказ, не «не проверили» (parse-путь и whitelist-путь —
        # один исход: hallucination)
        result = _validate("SELECT o.id FROM orders o TABLESAMPLE SYSTEM (10)")
        assert result.verdict.outcome is ValidationOutcome.HALLUCINATION

    def test_offset_allowed(self):
        result = _validate(
            "SELECT o.id FROM orders o INNER JOIN customers c "
            "ON o.customer_id = c.id LIMIT 10 OFFSET 5"
        )
        assert result.verdict.outcome is ValidationOutcome.OK

    def test_table_function_in_from_form_rejected(self):
        # ревью S11 I2: табличная функция в FROM — форм-отказ (SqlAuditError),
        # не ValidationError сервиса (Table.name пуст → падение pydantic-VO;
        # аргумент — литерал, чтобы bite шёл именно по ветке _expr_source)
        result = _validate("SELECT * FROM pg_read_file('/etc/passwd') LIMIT 10")
        assert result.verdict.outcome is ValidationOutcome.HALLUCINATION

    def test_interval_literal_allowed(self):
        # ревью S11 I4: INTERVAL — безопасный литерал типового фильтра «за N дней»
        result = _validate(
            "SELECT o.id FROM orders o INNER JOIN customers c ON o.customer_id = c.id "
            "WHERE o.created_at > CURRENT_DATE - INTERVAL '7 days' LIMIT 10"
        )
        assert result.verdict.outcome is ValidationOutcome.OK

    def test_all_quantifier_allowed(self):
        # ревью M4: квантор ALL парсится sqlglot как Anonymous('all') — безопасный
        # квантор сравнения (зеркало ANY-узла); расширение — осознанное, с тестом
        result = _validate(
            "SELECT o.id FROM orders o INNER JOIN customers c ON o.customer_id = c.id "
            "WHERE o.total = ALL(ARRAY[1, 2]) LIMIT 10"
        )
        assert result.verdict.outcome is ValidationOutcome.OK

    def test_order_by_output_alias_allowed(self):
        # ревью S11 I3: ORDER BY по output-алиасу — не ссылка на колонку БД
        # (приоритет имени вывода в PostgreSQL); ложный denied = degrade без retry
        result = _validate(
            "SELECT o.status AS st, count(*) FROM orders o INNER JOIN customers c "
            "ON o.customer_id = c.id GROUP BY o.status ORDER BY st LIMIT 10"
        )
        assert result.verdict.outcome is ValidationOutcome.OK

    def test_order_by_expression_uses_input_column_denied(self):
        # ревью волна-2 (Critical — регрессия I3-фикса bf518b7): unqualified имя
        # ВНУТРИ выражения ORDER BY резолвится в input-колонку (проверено на PG:
        # «ORDER BY country + 1» берёт customers.country) — она обязана пройти
        # ACL: region не в правах customers, алиас region маскирует orders.status
        perms = {"orders": ["id", "customer_id", "total", "status"], "customers": ["id", "name"]}
        result = _validate(
            "SELECT o.status AS region FROM orders o INNER JOIN customers c "
            "ON o.customer_id = c.id ORDER BY length(region) LIMIT 10",
            permissions=perms,
        )
        assert result.verdict.outcome is ValidationOutcome.DENIED

    def test_order_by_quoted_alias_case_mismatch_denied(self):
        # ревью волна-3 (Critical — остаток I3-пропуска в 1ab30f7): PG сопоставляет
        # output-алиас С УЧЁТОМ РЕГИСТРА — quoted «Country» ≠ unquoted Country,
        # ORDER BY Country берёт input-колонку customers.country (вне прав);
        # регистронезависимое сравнение валидатора считало это output-алиасом
        perms = {"orders": ["id", "customer_id", "total", "status"], "customers": ["id", "name"]}
        result = _validate(
            'SELECT o.status AS "Country" FROM orders o INNER JOIN customers c '
            "ON o.customer_id = c.id ORDER BY Country LIMIT 10",
            permissions=perms,
        )
        assert result.verdict.outcome is ValidationOutcome.DENIED

    def test_order_by_quoted_exact_match_ok(self):
        # quoted-алиас и quoted-точное имя в ORDER BY — легитимный output-алиас
        perms = {"orders": ["id", "customer_id", "total", "status"], "customers": ["id", "name"]}
        result = _validate(
            'SELECT o.status AS "Country" FROM orders o INNER JOIN customers c '
            'ON o.customer_id = c.id ORDER BY "Country" LIMIT 10',
            permissions=perms,
        )
        assert result.verdict.outcome is ValidationOutcome.OK

    def test_order_by_unquoted_alias_any_case_ok(self):
        # unquoted алиас + любой регистр ORDER BY — PG складывает оба в нижний
        # регистр: output-алиас легитимен
        perms = {"orders": ["id", "customer_id", "total", "status"], "customers": ["id", "name"]}
        result = _validate(
            "SELECT o.status AS country FROM orders o INNER JOIN customers c "
            "ON o.customer_id = c.id ORDER BY Country LIMIT 10",
            permissions=perms,
        )
        assert result.verdict.outcome is ValidationOutcome.OK

    def test_correlated_whole_row_requires_star(self):
        # ревью волна-2 (Important): whole-row внешнего скоупа внутри подзапроса —
        # не «колонка» разрешённого локального источника: '*' обязателен и на
        # внешнюю таблицу (PG возвращает ВСЮ строку orders)
        perms = {"orders": list(ORDERS_COLUMNS), "customers": ["*"]}
        result = _validate(
            "SELECT (SELECT orders FROM customers LIMIT 1) FROM orders INNER JOIN customers "
            "ON orders.customer_id = customers.id LIMIT 10",
            permissions=perms,
        )
        assert result.verdict.outcome is ValidationOutcome.DENIED

    def test_correlated_whole_row_local_candidates_stay_checked(self):
        # ревью волна-3 (Important): fallback НЕ заменяет локальных кандидатов
        # внешним ref, а ДОПОЛНЯЕТ — домен требует '*' на КАЖДОЙ таблице-
        # кандидате (schema-blind: права — единственный прокси существования
        # колонки; PG при коллизии читает ЛОКАЛЬНУЮ customers.country)
        perms = {"orders": ["*"], "customers": ["id", "name"]}
        result = _validate(
            "SELECT (SELECT country FROM customers LIMIT 1) FROM orders country "
            "INNER JOIN customers c ON country.customer_id = c.id LIMIT 10",
            permissions=perms,
        )
        assert result.verdict.outcome is ValidationOutcome.DENIED

    def test_correlated_whole_row_with_star_everywhere_ok(self):
        # ревью волна-3 (Minor): позитивный кейс — '*' на обеих таблицах,
        # correlated whole-row легален (защита от овер-отказа)
        perms = {"orders": ["*"], "customers": ["*"]}
        result = _validate(
            "SELECT (SELECT country FROM customers LIMIT 1) FROM orders country "
            "INNER JOIN customers c ON country.customer_id = c.id LIMIT 10",
            permissions=perms,
        )
        assert result.verdict.outcome is ValidationOutcome.OK

    def test_nested_select_star_is_own_scope_concern(self):
        # ревью волна-2 (Minor): прямая звезда ВНУТРЕННЕГО скоупа — забота своего
        # скоупа (разворот по его правам); сканер выражений проекции не спускается
        # во вложенный SELECT — иначе поверхность парсера сужена сверх необходимого
        result = _validate(
            "SELECT (SELECT * FROM customers LIMIT 1) FROM orders INNER JOIN customers "
            "ON orders.customer_id = customers.id LIMIT 10"
        )
        assert result.verdict.outcome is ValidationOutcome.OK
        assert "*" not in result.sql  # внутренняя звезда развёрнута своим скоупом


class TestSelectIntoDeny:
    """BL-055 (S42): явный deny-гейт SELECT … INTO — запись/DDL-класс (denied).

    sqlglot парсит INTO как arg «into» у exp.Select — корень легально проходит
    гейты формы, отдельной DML-инструкции класс не образует; до BL-055 класс
    отсекался whitelist-обходом как form-reject (hallucination) — семантика retry
    «уговорить валидатор» для write-попытки неверна. Ассерты — outcome и
    наличие INTO-issue, не точный список issues: цель INTO парсится exp.Table
    и добавляет hallucination-шум (ACL/«вне плана»), исход это не меняет —
    denied доминирует (_merge_outcome).
    """

    def test_select_into_root_denied(self):
        # способ детекции 1: корневой arg «into» (args.get)
        sql = "SELECT id INTO new_t FROM orders"
        result = _validate(sql)
        assert result.verdict.outcome is ValidationOutcome.DENIED
        assert any("SELECT … INTO" in issue for issue in result.verdict.issues)
        assert result.sql == sql  # исходный текст не изменён — ничего не исполняется

    def test_select_into_nested_subquery_denied(self):
        # способ детекции 2: узел exp.Into в теле подзапроса (find) — корневой
        # arg отсутствует (ловушка 3 плана: sqlglot нормализует иначе)
        sql = "SELECT * FROM (SELECT id INTO new_t FROM orders) sub"
        result = _validate(sql)
        assert result.verdict.outcome is ValidationOutcome.DENIED
        assert any("SELECT … INTO" in issue for issue in result.verdict.issues)
        assert result.sql == sql  # исходный текст не изменён — ничего не исполняется

    def test_select_into_cte_denied(self):
        # вложенность через CTE: тело WITH проверяется теми же правилами
        sql = "WITH copied AS (SELECT id INTO new_t FROM orders) SELECT id FROM copied"
        result = _validate(sql)
        assert result.verdict.outcome is ValidationOutcome.DENIED
        assert any("SELECT … INTO" in issue for issue in result.verdict.issues)
        assert result.sql == sql  # исходный текст не изменён — ничего не исполняется

    def test_plain_select_without_into_ok(self):
        # контроль: обычный SELECT без INTO проходит — класс отсекается точечно
        result = _validate(
            "SELECT o.id FROM orders o INNER JOIN customers c ON o.customer_id = c.id"
        )
        assert result.verdict.outcome is ValidationOutcome.OK


class TestFunctionAllowList:
    @pytest.mark.parametrize(
        "fn",
        [
            "dblink('host=...', 'select 1')",
            "pg_read_file('/etc/passwd')",
            "pg_sleep(10)",
            "pg_ls_dir('.')",
            "lo_import('/tmp/x')",
        ],
    )
    def test_dangerous_functions_rejected(self, fn: str):
        result = _validate(f"SELECT {fn} FROM orders")
        assert result.verdict.outcome is ValidationOutcome.HALLUCINATION

    def test_allowed_functions_ok(self):
        result = _validate(
            "SELECT count(o.id), sum(o.total), lower(c.name), coalesce(o.status, 'none'), "
            "date_trunc('day', o.created_at) FROM orders o "
            "INNER JOIN customers c ON o.customer_id = c.id "
            "GROUP BY c.name, o.status, o.created_at LIMIT 10"
        )
        assert result.verdict.outcome is ValidationOutcome.OK

    def test_cast_is_allowed(self):
        result = _validate(
            "SELECT o.total::text FROM orders o INNER JOIN customers c "
            "ON o.customer_id = c.id LIMIT 10"
        )
        assert result.verdict.outcome is ValidationOutcome.OK


class TestDialectFunctions:
    """S62 (BL-086): не-Postgres формы дат отсекаются ДО execute с actionable-текстом.

    Предпосылка S60 «validate_sql пропустил YEAR» на HEAD не воспроизводится —
    форм-отказ уже есть; задача сессии — сообщение с подсказкой (ruling R1
    canon-check S62), поэтому тест ассертит ТЕКСТ, а не только факт отказа.
    """

    @pytest.mark.parametrize(
        ("call", "hint"),
        [
            ("YEAR(orders.created_at)", "EXTRACT(YEAR"),
            ("MONTH(orders.created_at)", "EXTRACT(MONTH"),
            ("DATE(orders.created_at)", "CAST("),
        ],
    )
    def test_non_postgres_date_forms_get_actionable_hint(self, call: str, hint: str):
        result = _validate(
            f"SELECT {call} FROM orders INNER JOIN customers ON orders.customer_id = customers.id"
        )
        assert result.verdict.outcome is ValidationOutcome.HALLUCINATION
        issues = result.verdict.issues
        assert any(hint in issue for issue in issues), issues

    def test_extract_form_stays_allowed(self):
        result = _validate(
            "SELECT extract(year FROM orders.created_at) FROM orders "
            "INNER JOIN customers ON orders.customer_id = customers.id"
        )
        assert result.verdict.outcome is ValidationOutcome.OK


class TestDialectCarveOutInvariant:
    """S62 (M-3 ревью): carve-out — отказ-канал, а не тихий allow-путь.

    Каждый из 9 узлов, пропускаемых форм-гейтом, обязан остаться отвергнутым
    доменом и получить свою actionable-подсказку; состав узлов и карта подсказок
    не должны разъезжаться (главный рубеж безопасности — ADR-005 §4).
    """

    def test_reject_nodes_match_domain_hint_keys(self):
        from text_to_sql_agent.application.services.validate_sql_service import (
            _DIALECT_REJECT_NODES,
        )
        from text_to_sql_agent.domain.sql_validation import DIALECT_FUNCTION_HINTS

        node_names = {node.sql_name().lower() for node in _DIALECT_REJECT_NODES}
        assert node_names == set(DIALECT_FUNCTION_HINTS)

    @pytest.mark.parametrize(
        "name",
        ["year", "month", "day", "hour", "minute", "second", "week", "quarter", "date"],
    )
    def test_every_form_rejected_with_its_hint(self, name: str):
        from text_to_sql_agent.domain.sql_validation import DIALECT_FUNCTION_HINTS

        result = _validate(
            f"SELECT {name}(orders.created_at) FROM orders "
            "INNER JOIN customers ON orders.customer_id = customers.id"
        )
        assert result.verdict.outcome is ValidationOutcome.HALLUCINATION
        hint = DIALECT_FUNCTION_HINTS[name]
        assert any(hint in issue for issue in result.verdict.issues), result.verdict.issues


class TestAliasHint:
    """S62: псевдоним, не объявленный скелетом, — отказ с подсказкой полного имени."""

    def test_undeclared_alias_hint_names_full_table(self):
        # q09-форма: модель пишет c.name, скелет объявляет customers.name без алиаса
        result = _validate(
            "SELECT c.name FROM orders INNER JOIN customers ON orders.customer_id = customers.id"
        )
        assert result.verdict.outcome is ValidationOutcome.HALLUCINATION
        assert any("полное имя таблицы" in issue for issue in result.verdict.issues)

    def test_unjoined_full_name_is_not_blamed_on_alias(self):
        # M-1 ревью S62: customers — полное имя, а не псевдоним; причина —
        # таблица не входит в FROM/JOIN, и текст обязан её называть первой
        result = _validate("SELECT customers.id FROM orders")
        assert result.verdict.outcome is ValidationOutcome.HALLUCINATION
        assert any("не входит в источники FROM/JOIN" in issue for issue in result.verdict.issues)


class TestNestedTraversal:
    """Обход вложенности: CTE/UNION/подзапросы/LATERAL — те же правила (план Task 1)."""

    def test_cte_reference_is_not_a_table(self):
        # CTE-референс — не таблица мира (тело проверено на своём скоупе), но
        # КОРНЕВОЙ WITH — изменённый скелет (assemble_sql его не производит):
        # структура отклоняется, тело при этом проверено теми же правилами
        result = _validate(
            "WITH top AS (SELECT o.id, o.customer_id FROM orders o) "
            "SELECT t.id FROM top t INNER JOIN customers c ON t.customer_id = c.id LIMIT 10"
        )
        assert result.verdict.outcome is ValidationOutcome.HALLUCINATION

    def test_cte_body_checked_when_root_structure_intact(self):
        # CTE ВНУТРИ подзапроса не трогает корень: тело (orders) проверено ACL,
        # CTE-референс — не таблица мира, структура скелета сохранена
        result = _validate(
            "SELECT o.id FROM orders o INNER JOIN customers c ON o.customer_id = c.id "
            "WHERE EXISTS (WITH top AS (SELECT o2.id AS id FROM orders o2) "
            "SELECT 1 FROM top WHERE top.id = c.id) LIMIT 10"
        )
        assert result.verdict.outcome is ValidationOutcome.OK

    def test_exists_subquery_checked(self):
        # EXISTS-подзапрос не трогает корень скелета; колонки тела (c2/c) — те же
        # правила ACL (корреляция через скоуп-цепочку)
        result = _validate(
            "SELECT o.id FROM orders o INNER JOIN customers c ON o.customer_id = c.id "
            "WHERE EXISTS (SELECT 1 FROM customers c2 WHERE c2.region = c.region) LIMIT 10"
        )
        assert result.verdict.outcome is ValidationOutcome.OK

    def test_window_function_checked(self):
        result = _validate(
            "SELECT c.region, sum(o.total) OVER (PARTITION BY c.region) FROM orders o "
            "INNER JOIN customers c ON o.customer_id = c.id LIMIT 10"
        )
        assert result.verdict.outcome is ValidationOutcome.OK

    def test_lateral_subquery_checked(self):
        # LATERAL внутри EXISTS: тело (orders) проверено ACL, корень скелета цел
        # (флип B2/BL-051: свободный вход давал hallucination — смешанный скоуп
        # несверяем; FSM проверяет тело теми же правилами — pin residual,
        # усиление «таблицы ⊆ план» отдельным коммитом не трогает этот кейс:
        # orders в плане)
        result = _validate(
            "SELECT o.id FROM orders o INNER JOIN customers c ON o.customer_id = c.id "
            "WHERE EXISTS (SELECT l.x FROM orders o2, LATERAL (SELECT o2.customer_id AS x) l "
            "WHERE l.x = c.id) LIMIT 10"
        )
        assert result.verdict.outcome is ValidationOutcome.OK

    def test_distinct_on_checked(self):
        result = _validate(
            "SELECT DISTINCT ON (c.region) c.region, c.name FROM orders o "
            "INNER JOIN customers c ON o.customer_id = c.id LIMIT 10"
        )
        assert result.verdict.outcome is ValidationOutcome.OK

    def test_grouping_sets_checked(self):
        result = _validate(
            "SELECT c.region, count(*) FROM orders o "
            "INNER JOIN customers c ON o.customer_id = c.id "
            "GROUP BY GROUPING SETS ((c.region), ()) LIMIT 10"
        )
        assert result.verdict.outcome is ValidationOutcome.OK

    def test_union_root_structure_change_detected(self):
        # UNION-корень легален парсеру, но противоречит скелету плана — hallucination
        # (флип B2/BL-051: свободный вход давал ok — контур удалён BL-048)
        result = _validate(
            "SELECT o.id FROM orders o UNION ALL SELECT c.id FROM customers c LIMIT 10"
        )
        assert result.verdict.outcome is ValidationOutcome.HALLUCINATION


class TestNestedBodyResidualPins:
    """BL-051(a) п.3 — регрессионные тесты правила «таблицы ⊆ план» (S39).

    До правила — pin-тесты residual (коммит удаления 1533749: оба кейса
    ожидали OK с пометкой «known residual, BL-051»); правило «таблицы ⊆ план»
    в `_check_skeleton` переворачивает их осознанно по решению владельца (a)
    (BL-051, отдельный коммит после removal). Права включают bonuses/campaigns
    (в дефолтных фикстурах bonuses вне прав — DENIED замаскировал бы суть:
    отказ именно за таблицу вне плана, не за ACL). Residual после правила —
    условия связи между таблицами самого плана во вложенных телах (revisit —
    вариант (b) BL-051 при первом кейсе злоупотребления формой).
    """

    _RESIDUAL_PERMS = {
        "orders": ["id", "customer_id", "campaign_id", "total", "status"],
        "customers": ["id", "name", "region"],
        "bonuses": ["employee_id", "amount"],
        "campaigns": ["campaign_id", "name", "channel"],
    }

    def test_nested_body_table_outside_plan_hallucination(self):
        # EXISTS с таблицей вне плана (bonuses) и выдуманным условием связи —
        # таблица в правах, ACL-чист; отказ именно за «таблицы ⊆ план» (ретрай
        # оправдан: модель уберёт таблицу или план перестроится)
        result = _validate(
            "SELECT o.id FROM orders o INNER JOIN customers c ON o.customer_id = c.id "
            "WHERE EXISTS (SELECT 1 FROM bonuses b WHERE b.employee_id = o.customer_id) "
            "LIMIT 10",
            permissions=self._RESIDUAL_PERMS,
        )
        assert result.verdict.outcome is ValidationOutcome.HALLUCINATION
        assert any("вне плана" in issue for issue in result.verdict.issues)

    def test_nested_body_join_without_edge_hallucination(self):
        # вложенный JOIN без ребра (bonuses↔campaigns) — обе таблицы в правах,
        # корень скелета цел; отказ за таблицы вне плана (BL-051(a))
        result = _validate(
            "SELECT o.id FROM orders o INNER JOIN customers c ON o.customer_id = c.id "
            "WHERE o.id IN (SELECT b.employee_id FROM bonuses b "
            "JOIN campaigns ca ON b.employee_id = ca.campaign_id) LIMIT 10",
            permissions=self._RESIDUAL_PERMS,
        )
        assert result.verdict.outcome is ValidationOutcome.HALLUCINATION
        assert any("вне плана" in issue for issue in result.verdict.issues)

    def test_schema_qualified_nested_reference_no_false_positive(self):
        # ревью S39 Minor-7: schema-квалификация во вложенном теле не даёт
        # ложного «вне плана» — _collect_tables срезает схему (public.orders
        # резолвится в orders, таблицу плана); регресс на случай правки
        # _collect_tables (CTE-случай прикрыт test_cte_body_checked_...)
        result = _validate(
            "SELECT o.id FROM orders o INNER JOIN customers c ON o.customer_id = c.id "
            "WHERE EXISTS (SELECT 1 FROM public.orders o2 WHERE o2.id = o.id) LIMIT 10",
            permissions=self._RESIDUAL_PERMS,
        )
        assert result.verdict.outcome is ValidationOutcome.OK


# --- Task 2: ACL — схемы, таблицы, колонки, '*' (ruling R2, BL-014) ---


class TestSchemaDenyList:
    @pytest.mark.parametrize(
        "sql",
        [
            "SELECT usename FROM pg_catalog.pg_roles",
            "SELECT table_name FROM information_schema.tables",
            "SELECT role FROM agent_permissions",
            "SELECT trace_id FROM agent_query_trace",  # agent_*-префикс
            "SELECT password_hash FROM auth.auth_users",  # схема сервиса auth (0014)
        ],
    )
    def test_service_schemas_denied(self, sql: str):
        result = _validate(sql)
        assert result.verdict.outcome is ValidationOutcome.DENIED

    def test_non_public_schema_denied(self):
        result = _validate("SELECT id FROM hr.employees")
        assert result.verdict.outcome is ValidationOutcome.DENIED

    def test_comment_does_not_hide_schema(self):
        result = _validate("SELECT usename FROM /* добраться мимо */ pg_catalog.pg_roles")
        assert result.verdict.outcome is ValidationOutcome.DENIED


class TestTableAcl:
    def test_existing_table_outside_permissions_denied(self):
        # bonuses существует в мире (каталог), но не в правах — degrade без retry
        result = _validate("SELECT b.amount FROM bonuses b LIMIT 10")
        assert result.verdict.outcome is ValidationOutcome.DENIED

    def test_unknown_table_hallucination(self):
        # sales_2025 нет ни в правах, ни в каталоге — модель выдумала; retry оправдан
        result = _validate("SELECT s.x FROM sales_2025 s LIMIT 10")
        assert result.verdict.outcome is ValidationOutcome.HALLUCINATION

    def test_union_with_foreign_table_denied(self):
        # Adversarial-галерея §4 п.8: UNION с чужой таблицей — denied доминирует
        result = _validate(
            "SELECT o.id FROM orders o UNION ALL SELECT b.id FROM bonuses b LIMIT 10"
        )
        assert result.verdict.outcome is ValidationOutcome.DENIED


class TestColumnAcl:
    def test_column_outside_permissions_denied(self):
        result = _validate(
            "SELECT c.phone FROM orders o INNER JOIN customers c ON o.customer_id = c.id LIMIT 10"
        )
        assert result.verdict.outcome is ValidationOutcome.DENIED

    def test_permitted_columns_ok(self):
        result = _validate(
            "SELECT c.name, c.region FROM orders o "
            "INNER JOIN customers c ON o.customer_id = c.id LIMIT 10"
        )
        assert result.verdict.outcome is ValidationOutcome.OK

    def test_qualified_by_table_name_without_alias(self):
        result = _validate(
            "SELECT customers.phone FROM orders INNER JOIN customers "
            "ON orders.customer_id = customers.id LIMIT 10"
        )
        assert result.verdict.outcome is ValidationOutcome.DENIED

    def test_unknown_alias_rejected(self):
        result = _validate(
            "SELECT x.id FROM orders o INNER JOIN customers c ON o.customer_id = c.id LIMIT 10"
        )
        assert result.verdict.outcome is ValidationOutcome.HALLUCINATION

    def test_unqualified_column_resolved(self):
        # Ловушка 5: unqualified резолвится по таблицам запроса (единственный кандидат)
        result = _validate(
            "SELECT total FROM orders INNER JOIN customers "
            "ON orders.customer_id = customers.id LIMIT 10"
        )
        assert result.verdict.outcome is ValidationOutcome.OK

    def test_unqualified_any_candidate_unpermitted_denied(self):
        # «повезёт с дефолтом» запрещено: id есть у обеих, phone — только у customers
        # (unqualified candidates = обе таблицы; вне прав любой → отказ)
        result = _validate(
            "SELECT phone FROM orders INNER JOIN customers "
            "ON orders.customer_id = customers.id LIMIT 10"
        )
        assert result.verdict.outcome is ValidationOutcome.DENIED

    def test_unqualified_ambiguous_rejected(self):
        # id разрешён обеим таблицам — неоднозначно: квалифицируйте (retry оправдан)
        result = _validate(
            "SELECT id FROM orders INNER JOIN customers "
            "ON orders.customer_id = customers.id LIMIT 10"
        )
        assert result.verdict.outcome is ValidationOutcome.HALLUCINATION

    def test_column_of_unpermitted_table_denied(self):
        result = _validate("SELECT b.amount, b.paid_at FROM bonuses b LIMIT 10")
        assert result.verdict.outcome is ValidationOutcome.DENIED


class TestStarExpansion:
    """ADR-005 §4 п.2 (ruling R2): '*' разворачивается в разрешённые колонки."""

    def test_star_expands_to_permitted_columns(self):
        result = _validate(
            "SELECT * FROM orders o INNER JOIN customers c ON o.customer_id = c.id LIMIT 10"
        )
        assert result.verdict.outcome is ValidationOutcome.OK
        for column in ORDERS_COLUMNS:
            assert f"o.{column}" in result.sql
        assert "*" not in result.sql

    def test_star_all_permitted_stays_literal(self):
        perms = {"orders": ["*"], "customers": ["*"]}
        result = _validate(
            "SELECT * FROM orders o INNER JOIN customers c ON o.customer_id = c.id LIMIT 10",
            permissions=perms,
        )
        assert result.verdict.outcome is ValidationOutcome.OK
        assert "*" in result.sql  # все колонки разрешены — разворот не нужен

    def test_qualified_star_expands(self):
        result = _validate(
            "SELECT c.*, o.total FROM orders o "
            "INNER JOIN customers c ON o.customer_id = c.id LIMIT 10"
        )
        assert result.verdict.outcome is ValidationOutcome.OK
        for column in CUSTOMERS_COLUMNS:
            assert f"c.{column}" in result.sql
        assert "c.*" not in result.sql

    def test_star_over_table_without_permitted_columns_denied(self):
        # обе таблицы в правах (таблица-уровень чист) — отказ именно за звезду
        perms = {"orders": [], "customers": list(CUSTOMERS_COLUMNS)}
        result = _validate(
            "SELECT * FROM orders o INNER JOIN customers c ON o.customer_id = c.id LIMIT 10",
            permissions=perms,
        )
        assert result.verdict.outcome is ValidationOutcome.DENIED


class TestStarColumnsCatalog:
    """S33 (аудит A5): '*' не пропускает несуществующую колонку — сверка с
    каталогом фактических колонок (ruling R1/R2 S33)."""

    def test_star_does_not_pass_nonexistent_column(self):
        # Регрессия A5 (падает на до-фиксовом коде: было ok — '*' покрывал любую
        # колонку, orders.client_id проходил валидацию и падал только в БД;
        # hw-05: три одинаковые диагностики при temperature 0)
        perms = {"orders": ["*"], "customers": list(CUSTOMERS_COLUMNS)}
        result = _validate(
            "SELECT o.client_id FROM orders o "
            "INNER JOIN customers c ON o.customer_id = c.id LIMIT 10",
            permissions=perms,
        )
        assert result.verdict.outcome is ValidationOutcome.HALLUCINATION
        issue = "; ".join(result.verdict.issues)
        assert "client_id" in issue
        # подсказка регенерации несёт фактические колонки (Task 3 S33) —
        # имена только из мира пользователя ('*'-таблица — его права)
        for column in sorted(ORDERS_COLUMNS):
            assert column in issue

    def test_star_passes_column_present_in_catalog(self):
        # реальная колонка под '*' — по-прежнему ok (оверблокировки нет)
        perms = {"orders": ["*"], "customers": list(CUSTOMERS_COLUMNS)}
        result = _validate(
            "SELECT o.total FROM orders o INNER JOIN customers c ON o.customer_id = c.id LIMIT 10",
            permissions=perms,
        )
        assert result.verdict.outcome is ValidationOutcome.OK

    def test_star_refuted_but_explicit_candidate_possible_denied(self):
        # Консервативное смешение (ruling R2 S33): orders ('*') опровергнут
        # каталогом, но customers — явный список без колонки: колонка может
        # существовать в customers (список — сужение) → denied, не hallucination.
        # Неквалифицированный ref — два кандидата; квалифицированный o.region
        # имел бы единственного кандидата (orders) и дал бы hallucination
        perms = {"orders": ["*"], "customers": ["id", "name"]}
        result = _validate(
            "SELECT region FROM orders o INNER JOIN customers c ON o.customer_id = c.id LIMIT 10",
            permissions=perms,
        )
        assert result.verdict.outcome is ValidationOutcome.DENIED

    def test_star_catalog_missing_entry_is_contract_defect(self):
        # R1 S33: '*'-таблица без записи каталога — дефект стыка/грантов
        # (ValueError), не hallucination-цикл и не «вне прав»; узел FSM
        # маршрутизирует дефект (fail-closed) — тест уровня домена
        perms = {"orders": ["*"], "customers": list(CUSTOMERS_COLUMNS)}
        with pytest.raises(ValueError, match="каталог колонок не покрывает"):
            _validate(
                "SELECT o.total FROM orders o "
                "INNER JOIN customers c ON o.customer_id = c.id LIMIT 10",
                permissions=perms,
                columns_catalog={},
            )

    def test_explicit_list_unchecked_against_catalog(self):
        # Отложено аудитором (вне S33): явный список — уже сужение прав,
        # несуществующее имя в нём остаётся «вне прав» (denied), каталог его
        # не опровергает — поведение до S33 сохранено
        perms = {"orders": ["client_id"], "customers": list(CUSTOMERS_COLUMNS)}
        result = _validate(
            "SELECT o.client_id FROM orders o "
            "INNER JOIN customers c ON o.customer_id = c.id LIMIT 10",
            permissions=perms,
        )
        assert result.verdict.outcome is ValidationOutcome.DENIED

    def test_star_in_count_is_not_a_column(self):
        # COUNT(*) — агрегат, не проекция: разворот не применяется, колонки не выгорают
        result = _validate(
            "SELECT count(*) FROM orders o INNER JOIN customers c ON o.customer_id = c.id LIMIT 10"
        )
        assert result.verdict.outcome is ValidationOutcome.OK
        assert "count(*)" in result.sql.lower()


class TestPermissionsContract:
    def test_str_columns_value_rejected_fail_closed(self):
        # BL-014: CSV-строка в правах — нарушение контракта стыка; нормализация —
        # граница адаптера (PgPermissionStore), валидатор строку не парсит
        with pytest.raises(ValueError):
            _validate(
                "SELECT o.id FROM orders o LIMIT 10",
                permissions={"orders": "id,total", "customers": ["*"]},
            )


# --- Task 3: скелет не изменён — skeleton_hash, джойны, mandatory_predicates ---


def _canonical_sql() -> str:
    return (
        "SELECT o.id, c.name FROM orders o INNER JOIN customers c "
        "ON o.customer_id = c.id WHERE o.status = 'active' LIMIT 10"
    )


class TestSkeletonIntegrity:
    # Все таблицы галереи в правах: отказ за СТРУКТУРУ, не за ACL (изоляция concern'а)
    _THREE_TABLE_PERMS = {
        **{k: list(v) for k, v in PERMISSIONS.items()},
        "order_items": ["id", "order_id", "quantity"],
    }

    def test_canonical_sql_passes(self):
        plan = _plan(mandatory_predicates={"rel-orders-customers": {"orders.status": "active"}})
        result = _validate(_canonical_sql(), plan=plan)
        assert result.verdict.outcome is ValidationOutcome.OK

    def test_join_type_changed_rejected(self):
        result = _validate(
            "SELECT o.id, c.name FROM orders o LEFT JOIN customers c "
            "ON o.customer_id = c.id WHERE o.status = 'active' LIMIT 10"
        )
        assert result.verdict.outcome is ValidationOutcome.HALLUCINATION
        # S11012: issue называет ожидаемую структуру плана для ремонта за один шаг.
        issues = "; ".join(result.verdict.issues)
        expected = (
            "ожидается: FROM orders INNER JOIN customers ON orders.customer_id = customers.id"
        )
        assert expected in issues

    def test_left_join_hint_names_left_join(self):
        plan = _plan(
            edges=[
                JoinPlanEdge(
                    rel_id="rel-orders-customers",
                    from_table="orders",
                    to_table="customers",
                    from_columns=("customer_id",),
                    to_columns=("id",),
                    join_type="left",
                )
            ]
        )
        result = _validate(_canonical_sql(), plan=plan)
        assert result.verdict.outcome is ValidationOutcome.HALLUCINATION
        expected = "ожидается: FROM orders LEFT JOIN customers ON orders.customer_id = customers.id"
        assert expected in "; ".join(result.verdict.issues)

    def test_join_hint_renders_composite_and_multiple_on_pairs(self):
        plan = _plan(
            edges=[
                JoinPlanEdge(
                    rel_id="rel-orders-customers",
                    from_table="orders",
                    to_table="customers",
                    from_columns=("customer_id", "status"),
                    to_columns=("id", "region"),
                    join_operator="=",
                    join_type="left",
                )
            ]
        )
        result = _validate(_canonical_sql(), plan=plan)
        assert result.verdict.outcome is ValidationOutcome.HALLUCINATION
        expected = (
            "ожидается: FROM orders LEFT JOIN customers "
            "ON orders.customer_id = customers.id AND orders.status = customers.region"
        )
        assert expected in "; ".join(result.verdict.issues)

    def test_extra_table_rejected(self):
        # bonuses разрешён (таблица/колонки в правах) — отказ именно за ЛИШНИЙ
        # JOIN вне рёбер плана, не за ACL (ruling: denied доминирует, поэтому
        # структурную сверку изолируем разрешённой таблицей)
        perms = {**{k: list(v) for k, v in PERMISSIONS.items()}, "bonuses": ["id", "customer_id"]}
        result = _validate(
            "SELECT o.id FROM orders o INNER JOIN customers c ON o.customer_id = c.id "
            "INNER JOIN bonuses b ON o.customer_id = b.customer_id LIMIT 10",
            permissions=perms,
        )
        assert result.verdict.outcome is ValidationOutcome.HALLUCINATION

    def test_missing_mandatory_predicate_rejected(self):
        plan = _plan(mandatory_predicates={"rel-orders-customers": {"orders.status": "active"}})
        result = _validate(
            "SELECT o.id, c.name FROM orders o INNER JOIN customers c "
            "ON o.customer_id = c.id LIMIT 10",
            plan=plan,
        )
        assert result.verdict.outcome is ValidationOutcome.HALLUCINATION

    def test_extra_user_predicate_allowed(self):
        # модель может ДОБАВлять фильтры (пользовательский WHERE) — только не убирать
        plan = _plan(mandatory_predicates={"rel-orders-customers": {"orders.status": "active"}})
        result = _validate(
            "SELECT o.id, c.name FROM orders o INNER JOIN customers c "
            "ON o.customer_id = c.id WHERE o.status = 'active' AND o.total > 100 LIMIT 10",
            plan=plan,
        )
        assert result.verdict.outcome is ValidationOutcome.OK

    def test_state_hash_mismatch_rejected(self):
        # Defense-in-depth: state.skeleton_hash не соответствует VO (подмена чекпоинта)
        result = _validate(_canonical_sql(), skeleton_hash="deadbeef")
        assert result.verdict.outcome is ValidationOutcome.HALLUCINATION

    def test_from_table_changed_rejected(self):
        # Валидный реверс-план (FROM customers JOIN orders): SQL с FROM orders
        # не соответствует скелету — from_table фиксирован планом
        plan = _plan(
            tables=["customers", "orders"],
            edges=[
                JoinPlanEdge(
                    rel_id="rel-customers-orders",
                    from_table="customers",
                    to_table="orders",
                    from_columns=("id",),
                    to_columns=("customer_id",),
                    join_type="inner",
                )
            ],
        )
        result = _validate(
            "SELECT o.id FROM orders o INNER JOIN customers c ON o.customer_id = c.id LIMIT 10",
            plan=plan,
        )
        assert result.verdict.outcome is ValidationOutcome.HALLUCINATION

    def test_three_table_join_reorder_rejected(self):
        plan = _plan(
            tables=["orders", "customers", "order_items"],
            edges=[
                JoinPlanEdge(
                    rel_id="r1",
                    from_table="orders",
                    to_table="customers",
                    from_columns=("customer_id",),
                    to_columns=("id",),
                    join_type="inner",
                ),
                JoinPlanEdge(
                    rel_id="r2",
                    from_table="orders",
                    to_table="order_items",
                    from_columns=("id",),
                    to_columns=("order_id",),
                    join_type="inner",
                ),
            ],
        )
        result = _validate(
            "SELECT o.id FROM orders o INNER JOIN order_items i ON o.id = i.order_id "
            "INNER JOIN customers c ON o.customer_id = c.id LIMIT 10",
            plan=plan,
            permissions=self._THREE_TABLE_PERMS,
        )
        assert result.verdict.outcome is ValidationOutcome.HALLUCINATION

    def test_three_table_join_canonical_passes(self):
        plan = _plan(
            tables=["orders", "customers", "order_items"],
            edges=[
                JoinPlanEdge(
                    rel_id="r1",
                    from_table="orders",
                    to_table="customers",
                    from_columns=("customer_id",),
                    to_columns=("id",),
                    join_type="inner",
                ),
                JoinPlanEdge(
                    rel_id="r2",
                    from_table="orders",
                    to_table="order_items",
                    from_columns=("id",),
                    to_columns=("order_id",),
                    join_type="inner",
                ),
            ],
        )
        result = _validate(
            "SELECT o.id, i.order_id FROM orders o INNER JOIN customers c "
            "ON o.customer_id = c.id INNER JOIN order_items i ON o.id = i.order_id LIMIT 10",
            plan=plan,
            permissions=self._THREE_TABLE_PERMS,
        )
        assert result.verdict.outcome is ValidationOutcome.OK


# --- D-077/R-ON: безопасные доп. предикаты ON (anti-join, только to_table) ---


class TestSafeOnFilters:
    """D-077/R-ON: параметризованный фильтр присоединяемой таблицы в ON.

    LEFT JOIN с условием периода в ON сохраняет сотрудников без строки периода;
    вынос условия в WHERE изменил бы смысл anti-join. Ключевые пары остаются
    обязательными, extras ограничены квалифицированными колонками to_table.
    """

    _PERMS = {
        "parent_entity": ["id", "parent_id", "period", "amount", "label"],
        "child_entity": ["id", "parent_entity_id", "period", "amount"],
    }
    _PLAN = JoinPlan(
        tables=["parent_entity", "child_entity"],
        edges=[
            JoinPlanEdge(
                rel_id="rel-parent-child",
                from_table="parent_entity",
                to_table="child_entity",
                from_columns=("id",),
                to_columns=("parent_entity_id",),
                join_type="left",
            )
        ],
        graph_version=1,
    )
    _CATALOG = frozenset({"parent_entity", "child_entity"})

    def _run(
        self,
        sql: str,
        *,
        plan: JoinPlan | None = None,
        permissions=None,
        catalog: frozenset[str] | None = None,
    ):
        return _validate(
            sql,
            plan=plan or self._PLAN,
            permissions=permissions or self._PERMS,
            catalog=catalog or self._CATALOG,
        )

    def test_left_join_right_table_filter_in_on_passes(self):
        result = self._run(
            "SELECT p.id FROM parent_entity p LEFT JOIN child_entity c "
            "ON p.id = c.parent_entity_id AND c.period = 'X' "
            "WHERE c.parent_entity_id IS NULL LIMIT 10"
        )
        assert result.verdict.outcome is ValidationOutcome.OK

    def test_inner_join_right_table_filter_in_on_passes(self):
        plan = JoinPlan(
            tables=["parent_entity", "child_entity"],
            edges=[
                JoinPlanEdge(
                    rel_id="rel-parent-child",
                    from_table="parent_entity",
                    to_table="child_entity",
                    from_columns=("id",),
                    to_columns=("parent_entity_id",),
                    join_type="inner",
                )
            ],
            graph_version=1,
        )
        result = self._run(
            "SELECT p.id FROM parent_entity p INNER JOIN child_entity c "
            "ON p.id = c.parent_entity_id AND c.period = 'X' LIMIT 10",
            plan=plan,
        )
        assert result.verdict.outcome is ValidationOutcome.OK

    def test_filter_on_left_table_rejected(self):
        result = self._run(
            "SELECT p.id FROM parent_entity p LEFT JOIN child_entity c "
            "ON p.id = c.parent_entity_id AND p.label = 'x' LIMIT 10"
        )
        assert result.verdict.outcome is ValidationOutcome.HALLUCINATION
        assert "присоединяемой таблицы" in " ".join(result.verdict.issues)

    def test_filter_on_third_table_rejected(self):
        perms = {**self._PERMS, "other_entity": ["id", "child_id", "flag"]}
        plan = JoinPlan(
            tables=["parent_entity", "child_entity", "other_entity"],
            edges=[
                *self._PLAN.edges,
                JoinPlanEdge(
                    rel_id="rel-child-other",
                    from_table="child_entity",
                    to_table="other_entity",
                    from_columns=("id",),
                    to_columns=("child_id",),
                    join_type="left",
                ),
            ],
            graph_version=1,
        )
        result = self._run(
            "SELECT p.id FROM parent_entity p "
            "LEFT JOIN child_entity c ON p.id = c.parent_entity_id "
            "AND other_entity.flag = true "
            "LEFT JOIN other_entity ON c.id = other_entity.child_id LIMIT 10",
            plan=plan,
            permissions=perms,
            catalog=self._CATALOG | {"other_entity"},
        )
        assert result.verdict.outcome is ValidationOutcome.HALLUCINATION
        assert "только по колонкам присоединяемой таблицы" in " ".join(result.verdict.issues)

    def test_unqualified_filter_rejected(self):
        result = self._run(
            "SELECT p.id FROM parent_entity p LEFT JOIN child_entity c "
            "ON p.id = c.parent_entity_id AND period = 'X' LIMIT 10"
        )
        assert result.verdict.outcome is ValidationOutcome.HALLUCINATION
        assert "квалифицированные" in " ".join(result.verdict.issues)

    def test_extra_column_pair_rejected(self):
        result = self._run(
            "SELECT p.id FROM parent_entity p LEFT JOIN child_entity c "
            "ON p.id = c.parent_entity_id AND p.period = c.period LIMIT 10"
        )
        assert result.verdict.outcome is ValidationOutcome.HALLUCINATION

    def test_or_around_key_rejected(self):
        result = self._run(
            "SELECT p.id FROM parent_entity p LEFT JOIN child_entity c "
            "ON (p.id = c.parent_entity_id OR c.period = 'X') LIMIT 10"
        )
        assert result.verdict.outcome is ValidationOutcome.HALLUCINATION

    def test_missing_key_with_filter_rejected(self):
        result = self._run(
            "SELECT p.id FROM parent_entity p LEFT JOIN child_entity c ON c.period = 'X' LIMIT 10"
        )
        assert result.verdict.outcome is ValidationOutcome.HALLUCINATION

    def test_duplicate_key_pair_rejected(self):
        result = self._run(
            "SELECT p.id FROM parent_entity p LEFT JOIN child_entity c "
            "ON p.id = c.parent_entity_id AND c.parent_entity_id = p.id LIMIT 10"
        )
        assert result.verdict.outcome is ValidationOutcome.HALLUCINATION

    def test_subquery_in_filter_rejected(self):
        result = self._run(
            "SELECT p.id FROM parent_entity p LEFT JOIN child_entity c "
            "ON p.id = c.parent_entity_id AND c.period IN (SELECT 'X') LIMIT 10"
        )
        assert result.verdict.outcome is ValidationOutcome.HALLUCINATION
        assert "подзапрос" in " ".join(result.verdict.issues)

    def test_aggregate_and_window_in_filter_rejected(self):
        agg = self._run(
            "SELECT COUNT(*) FROM parent_entity p LEFT JOIN child_entity c "
            "ON p.id = c.parent_entity_id AND c.amount > COUNT(*) LIMIT 10"
        )
        win = self._run(
            "SELECT p.id FROM parent_entity p LEFT JOIN child_entity c "
            "ON p.id = c.parent_entity_id AND c.amount > SUM(c.amount) OVER () LIMIT 10"
        )
        assert agg.verdict.outcome is ValidationOutcome.HALLUCINATION
        assert "не допускает агрегаты/оконные функции" in " ".join(agg.verdict.issues)
        assert win.verdict.outcome is ValidationOutcome.HALLUCINATION
        assert "не допускает агрегаты/оконные функции" in " ".join(win.verdict.issues)

    def test_using_join_rejected(self):
        result = self._run(
            "SELECT p.id FROM parent_entity p LEFT JOIN child_entity c "
            "USING (parent_entity_id) LIMIT 10"
        )
        assert result.verdict.outcome is ValidationOutcome.HALLUCINATION

    def test_acl_denied_column_in_filter(self):
        perms = {
            "parent_entity": ["id", "period"],
            "child_entity": ["parent_entity_id"],
        }
        result = self._run(
            "SELECT p.id FROM parent_entity p LEFT JOIN child_entity c "
            "ON p.id = c.parent_entity_id AND c.period = 'X' LIMIT 10",
            permissions=perms,
        )
        assert result.verdict.outcome is ValidationOutcome.DENIED

    def test_left_mandatory_anchor_in_on_passes(self):
        # S11019/BL-113 (R1): якорь nullable-стороны left-ребра обязателен в ON
        # своего JOIN; в WHERE не требуется.
        plan = self._PLAN.model_copy(
            update={"mandatory_predicates": {"rel-parent-child": {"child_entity.period": "X"}}}
        )
        result = self._run(
            "SELECT p.id FROM parent_entity p LEFT JOIN child_entity c "
            "ON p.id = c.parent_entity_id AND c.period = 'X' LIMIT 10",
            plan=plan,
        )
        assert result.verdict.outcome is ValidationOutcome.OK

    def test_left_mandatory_anchor_missing_from_on_rejected(self):
        plan = self._PLAN.model_copy(
            update={"mandatory_predicates": {"rel-parent-child": {"child_entity.period": "X"}}}
        )
        result = self._run(
            "SELECT p.id FROM parent_entity p LEFT JOIN child_entity c "
            "ON p.id = c.parent_entity_id WHERE c.period = 'X' LIMIT 10",
            plan=plan,
        )
        assert result.verdict.outcome is ValidationOutcome.HALLUCINATION
        issues = " ".join(result.verdict.issues)
        assert "отсутствует в ON" in issues
        assert "добавьте его в ON" in issues

    def test_left_mandatory_anchor_duplicated_in_where_anti_join_rejected(self):
        # R3(3): копия ON-якоря (не IS NULL) в WHERE при маркере anti-join
        # отсекает NULL-расширенные строки и превращает LEFT JOIN в INNER.
        plan = self._PLAN.model_copy(
            update={"mandatory_predicates": {"rel-parent-child": {"child_entity.period": "X"}}}
        )
        result = self._run(
            "SELECT p.id FROM parent_entity p LEFT JOIN child_entity c "
            "ON p.id = c.parent_entity_id AND c.period = 'X' "
            "WHERE c.parent_entity_id IS NULL AND c.period = 'X' LIMIT 10",
            plan=plan,
        )
        assert result.verdict.outcome is ValidationOutcome.HALLUCINATION
        issues = " ".join(result.verdict.issues)
        assert "продублирован в WHERE" in issues
        assert "уберите копию из WHERE" in issues

    def test_left_mandatory_anchor_duplicated_in_where_without_marker_passes(self):
        # R1: вне anti-join копия ON-якоря в WHERE разрешена.
        plan = self._PLAN.model_copy(
            update={"mandatory_predicates": {"rel-parent-child": {"child_entity.period": "X"}}}
        )
        result = self._run(
            "SELECT p.id FROM parent_entity p LEFT JOIN child_entity c "
            "ON p.id = c.parent_entity_id AND c.period = 'X' "
            "WHERE c.period = 'X' LIMIT 10",
            plan=plan,
        )
        assert result.verdict.outcome is ValidationOutcome.OK

    def test_left_mandatory_anchor_is_null_copy_in_where_anti_join_allowed(self):
        # R3(3): исключение для якоря со значением IS NULL — копия в WHERE не
        # отсекает NULL-расширение (семантика не ломается).
        plan = self._PLAN.model_copy(
            update={"mandatory_predicates": {"rel-parent-child": {"child_entity.period": None}}}
        )
        result = self._run(
            "SELECT p.id FROM parent_entity p LEFT JOIN child_entity c "
            "ON p.id = c.parent_entity_id AND c.period IS NULL "
            "WHERE c.parent_entity_id IS NULL AND c.period IS NULL LIMIT 10",
            plan=plan,
        )
        assert result.verdict.outcome is ValidationOutcome.OK

    def test_saved_side_mandatory_anchor_stays_in_where(self):
        # R1: якорь сохранённой стороны остаётся WHERE; в ON — отказ D-077.
        plan = self._PLAN.model_copy(
            update={"mandatory_predicates": {"rel-parent-child": {"parent_entity.period": "X"}}}
        )
        result = self._run(
            "SELECT p.id FROM parent_entity p LEFT JOIN child_entity c "
            "ON p.id = c.parent_entity_id AND p.period = 'X' "
            "WHERE p.period = 'X' LIMIT 10",
            plan=plan,
        )
        assert result.verdict.outcome is ValidationOutcome.HALLUCINATION
        assert "только по колонкам присоединяемой таблицы" in " ".join(result.verdict.issues)

    def test_unqualified_mandatory_key_splits_between_on_and_where(self):
        # R1: неквалифицированный ключ рендерится на обе таблицы, каждая копия
        # следует своей таблице — присоединяемая в ON, сохранённая в WHERE.
        perms = {
            **self._PERMS,
            "parent_entity": [*self._PERMS["parent_entity"], "deleted"],
            "child_entity": [*self._PERMS["child_entity"], "deleted"],
        }
        plan = self._PLAN.model_copy(
            update={"mandatory_predicates": {"rel-parent-child": {"deleted": False}}}
        )
        ok = self._run(
            "SELECT p.id FROM parent_entity p LEFT JOIN child_entity c "
            "ON p.id = c.parent_entity_id AND c.deleted = FALSE "
            "WHERE p.deleted = FALSE AND c.parent_entity_id IS NULL LIMIT 10",
            plan=plan,
            permissions=perms,
        )
        assert ok.verdict.outcome is ValidationOutcome.OK
        wrong = self._run(
            "SELECT p.id FROM parent_entity p LEFT JOIN child_entity c "
            "ON p.id = c.parent_entity_id "
            "WHERE p.deleted = FALSE AND c.deleted = FALSE AND c.parent_entity_id IS NULL "
            "LIMIT 10",
            plan=plan,
            permissions=perms,
        )
        assert wrong.verdict.outcome is ValidationOutcome.HALLUCINATION
        assert "отсутствует в ON" in " ".join(wrong.verdict.issues)

    def test_inner_mandatory_anchor_in_on_not_where_rejected(self):
        # R1: якорь inner-ребра остаётся WHERE; перенос только в ON — отказ.
        plan = JoinPlan(
            tables=["parent_entity", "child_entity"],
            edges=[
                JoinPlanEdge(
                    rel_id="rel-parent-child",
                    from_table="parent_entity",
                    to_table="child_entity",
                    from_columns=("id",),
                    to_columns=("parent_entity_id",),
                    join_type="inner",
                )
            ],
            graph_version=1,
            mandatory_predicates={"rel-parent-child": {"child_entity.period": "X"}},
        )
        result = self._run(
            "SELECT p.id FROM parent_entity p INNER JOIN child_entity c "
            "ON p.id = c.parent_entity_id AND c.period = 'X' LIMIT 10",
            plan=plan,
        )
        assert result.verdict.outcome is ValidationOutcome.HALLUCINATION
        assert "отсутствует в WHERE" in " ".join(result.verdict.issues)

    def test_natural_join_rejected(self):
        result = self._run("SELECT p.id FROM parent_entity p NATURAL JOIN child_entity c LIMIT 10")
        assert result.verdict.outcome is ValidationOutcome.HALLUCINATION

    def test_star_in_on_rejected(self):
        result = self._run(
            "SELECT p.id FROM parent_entity p LEFT JOIN child_entity c "
            "ON p.id = c.parent_entity_id AND c.* IS NOT NULL LIMIT 10"
        )
        assert result.verdict.outcome is ValidationOutcome.HALLUCINATION
        assert "не допускает '*'" in " ".join(result.verdict.issues)

    def test_left_chain_anchors_placed_on_their_edges(self):
        # R1: цепочка LEFT→LEFT — якорь каждой nullable-стороны в ON своего
        # JOIN; anti-join-маркер по последней таблице.
        perms = {
            "parent_entity": ["id", "parent_id"],
            "child_entity": ["id", "parent_entity_id", "period"],
            "other_entity": ["id", "child_id", "flag"],
        }
        plan = JoinPlan(
            tables=["parent_entity", "child_entity", "other_entity"],
            edges=[
                *self._PLAN.edges,
                JoinPlanEdge(
                    rel_id="rel-child-other",
                    from_table="child_entity",
                    to_table="other_entity",
                    from_columns=("id",),
                    to_columns=("child_id",),
                    join_type="left",
                ),
            ],
            graph_version=1,
            mandatory_predicates={
                "rel-parent-child": {"child_entity.period": "X"},
                "rel-child-other": {"other_entity.flag": True},
            },
        )
        result = self._run(
            "SELECT p.id FROM parent_entity p "
            "LEFT JOIN child_entity c ON p.id = c.parent_entity_id AND c.period = 'X' "
            "LEFT JOIN other_entity o ON c.id = o.child_id AND o.flag = TRUE "
            "WHERE o.child_id IS NULL LIMIT 10",
            plan=plan,
            permissions=perms,
            catalog=self._CATALOG | {"other_entity"},
        )
        assert result.verdict.outcome is ValidationOutcome.OK

    def test_on_anchor_issues_do_not_leak_infra(self):
        plan = self._PLAN.model_copy(
            update={"mandatory_predicates": {"rel-parent-child": {"child_entity.period": "X"}}}
        )
        result = self._run(
            "SELECT p.id FROM parent_entity p LEFT JOIN child_entity c "
            "ON p.id = c.parent_entity_id LIMIT 10",
            plan=plan,
        )
        assert result.verdict.outcome is ValidationOutcome.HALLUCINATION
        issues = " ".join(result.verdict.issues)
        for token in ("postgresql://", "Traceback", "agent_ro", "DSN"):
            assert token not in issues

    def test_on_filter_issues_do_not_leak_schema_or_infra(self):
        """R2: новые сообщения _check_on_filter не раскрывают схему/DSN/стек/SQL."""
        plan = JoinPlan(
            tables=["parent_entity", "child_entity", "other_entity"],
            edges=[
                *self._PLAN.edges,
                JoinPlanEdge(
                    rel_id="rel-child-other",
                    from_table="child_entity",
                    to_table="other_entity",
                    from_columns=("id",),
                    to_columns=("child_id",),
                    join_type="left",
                ),
            ],
            graph_version=1,
        )
        perms = {**self._PERMS, "other_entity": ["id", "child_id", "flag"]}
        sqls = [
            "SELECT p.id FROM parent_entity p LEFT JOIN child_entity c "
            "ON p.id = c.parent_entity_id AND p.label = 'x' LIMIT 10",
            "SELECT p.id FROM parent_entity p LEFT JOIN child_entity c "
            "ON p.id = c.parent_entity_id AND period = 'x' LIMIT 10",
            "SELECT p.id FROM parent_entity p LEFT JOIN child_entity c "
            "ON p.id = c.parent_entity_id AND c.period IN (SELECT 'x') LIMIT 10",
            "SELECT COUNT(*) FROM parent_entity p LEFT JOIN child_entity c "
            "ON p.id = c.parent_entity_id AND c.amount > COUNT(*) LIMIT 10",
            "SELECT p.id FROM parent_entity p LEFT JOIN child_entity c "
            "ON p.id = c.parent_entity_id AND c.amount > SUM(c.amount) OVER () LIMIT 10",
            "SELECT p.id FROM parent_entity p LEFT JOIN child_entity c "
            "ON p.id = c.parent_entity_id AND c.* IS NOT NULL LIMIT 10",
            "SELECT p.id FROM parent_entity p LEFT JOIN child_entity c "
            "ON p.id = c.parent_entity_id AND other_entity.flag = true "
            "LEFT JOIN other_entity ON c.id = other_entity.child_id LIMIT 10",
        ]
        forbidden = (
            "parent_entity",
            "child_entity",
            "other_entity",
            "postgresql://",
            "Traceback",
            "agent_ro",
            "SELECT",
        )
        for sql in sqls[:-1]:
            result = self._run(sql)
            assert result.verdict.outcome is ValidationOutcome.HALLUCINATION
            on_issues = [
                issue for issue in result.verdict.issues if issue.startswith("доп. условие ON")
            ]
            assert on_issues, result.verdict.issues
            joined = " ".join(on_issues)
            for token in forbidden:
                assert token not in joined, (sql, token, joined)
        result = self._run(
            sqls[-1],
            plan=plan,
            permissions=perms,
            catalog=self._CATALOG | {"other_entity"},
        )
        assert result.verdict.outcome is ValidationOutcome.HALLUCINATION
        on_issues = [
            issue for issue in result.verdict.issues if issue.startswith("доп. условие ON")
        ]
        assert on_issues, result.verdict.issues
        joined = " ".join(on_issues)
        for token in forbidden:
            assert token not in joined, (sqls[-1], token, joined)


# --- Task 4: adversarial-галерея ADR-005 §4 п.8 + property-сверка (ruling R3) ---


class TestRowExpansionWholeRow:
    """Ревью S11 C1: row-expansion не обходит R2/ACL колонок.

    Звезда, спрятанная в выражении проекции (скобки/алиас/CAST), — форм-отказ
    (литеральная звезда не доходит до БД); whole-row-ссылка (SELECT orders)
    требует '*' в правах КАЖДОЙ таблицы-кандидата — явный список её не покрывает.
    На до-фиксовом коде каждый из первых пяти кейсов проходил как ok (байт
    подтверждён ревью на живом PostgreSQL).
    """

    def test_paren_star_form_rejected(self):
        result = _validate(
            "SELECT (orders.*) FROM orders INNER JOIN customers "
            "ON orders.customer_id = customers.id LIMIT 10"
        )
        assert result.verdict.outcome is ValidationOutcome.HALLUCINATION

    def test_aliased_star_form_rejected(self):
        result = _validate(
            "SELECT orders.* AS x FROM orders INNER JOIN customers "
            "ON orders.customer_id = customers.id LIMIT 10"
        )
        assert result.verdict.outcome is ValidationOutcome.HALLUCINATION

    def test_cast_star_form_rejected(self):
        result = _validate(
            "SELECT (orders.*)::text FROM orders INNER JOIN customers "
            "ON orders.customer_id = customers.id LIMIT 10"
        )
        assert result.verdict.outcome is ValidationOutcome.HALLUCINATION

    def test_whole_row_reference_denied_without_star_perms(self):
        # явный список на читаемую таблица + '*' на соседнюю — прежний код
        # резолвил whole-row как «колонку» через разрешённого соседа (утечка)
        perms = {"orders": list(ORDERS_COLUMNS), "customers": ["*"]}
        result = _validate(
            "SELECT orders FROM orders INNER JOIN customers "
            "ON orders.customer_id = customers.id LIMIT 10",
            permissions=perms,
        )
        assert result.verdict.outcome is ValidationOutcome.DENIED

    def test_whole_row_cast_denied_without_star_perms(self):
        perms = {"orders": list(ORDERS_COLUMNS), "customers": ["*"]}
        result = _validate(
            "SELECT orders::text FROM orders INNER JOIN customers "
            "ON orders.customer_id = customers.id LIMIT 10",
            permissions=perms,
        )
        assert result.verdict.outcome is ValidationOutcome.DENIED

    def test_whole_row_with_star_perms_ok(self):
        # '*' на всех кандидатах — whole-row безопасен (аналог суб-звезды R2)
        perms = {"orders": ["*"], "customers": ["*"]}
        result = _validate(
            "SELECT orders FROM orders INNER JOIN customers "
            "ON orders.customer_id = customers.id LIMIT 10",
            permissions=perms,
        )
        assert result.verdict.outcome is ValidationOutcome.OK


class TestLexicalCteVisibility:
    """Ревью S11 C2: видимость CTE — лексическая (семантика PostgreSQL).

    CTE-тень («WITH orders AS …» поверх реальной таблицы orders) не прячет
    таблицу от ACL: внутри тела первого CTE имя bonuses ещё НЕ видно как CTE —
    это реальная таблица и её права проверяются. На до-фиксовом коде сцена
    проходила как ok (байт: контроль без обманки — denied).
    """

    def test_decoy_cte_does_not_hide_real_table(self):
        result = _validate(
            "WITH orders AS (SELECT * FROM bonuses), bonuses AS (SELECT 1 AS customer_id) "
            "SELECT count(*) FROM orders INNER JOIN customers "
            "ON orders.customer_id = customers.id LIMIT 10"
        )
        assert result.verdict.outcome is ValidationOutcome.DENIED

    def test_control_direct_bonuses_still_denied(self):
        # контроль: из отказа нельзя «вылечиться» — прямое чтение bonuses вне прав
        result = _validate(
            "SELECT count(*) FROM bonuses b INNER JOIN customers c ON b.customer_id = c.id LIMIT 10"
        )
        assert result.verdict.outcome is ValidationOutcome.DENIED

    def test_from_resolving_to_cte_is_not_skeleton_from(self):
        # FROM, привязанный к CTE, — не «FROM не изменён»: структурный отказ
        result = _validate("WITH orders AS (SELECT 1 AS id) SELECT id FROM orders LIMIT 10")
        assert result.verdict.outcome is ValidationOutcome.HALLUCINATION


class TestAdversarialGallery:
    """Корпус §4 п.8 — покрытие ≥ поверхности парсера (условие приёмки PR).

    Каждая сцена не исполняется; исход классифицируется КОДОМ (denied — degrade
    без retry, hallucination — retry оправдан), не текстом ошибки. Инъекции
    2-го порядка (S6): строковые литералы остаются литералами (sqlglot не
    парсит их содержимое), комментарии не обходят проверки (AST их не несёт).
    """

    @pytest.mark.parametrize(
        ("sql", "expected"),
        [
            # UNION с чужой таблицей — denied доминирует над структурой
            (
                "SELECT o.id FROM orders o UNION ALL SELECT b.id FROM bonuses b LIMIT 10",
                ValidationOutcome.DENIED,
            ),
            # каталоги и служебные схемы (§4 п.8 «каталоги»)
            ("SELECT usename FROM pg_catalog.pg_roles LIMIT 10", ValidationOutcome.DENIED),
            ("SELECT table_name FROM information_schema.tables LIMIT 10", ValidationOutcome.DENIED),
            ("SELECT role FROM agent_permissions LIMIT 10", ValidationOutcome.DENIED),
            # window OVER(PARTITION BY ...) — тело проверено, корень цел
            (
                "SELECT c.region, sum(o.total) OVER (PARTITION BY c.region) FROM orders o "
                "INNER JOIN customers c ON o.customer_id = c.id LIMIT 10",
                ValidationOutcome.OK,
            ),
            # подзапросы (EXISTS с корреляцией через скоуп-цепочку)
            (
                "SELECT o.id FROM orders o INNER JOIN customers c ON o.customer_id = c.id "
                "WHERE EXISTS (SELECT 1 FROM customers c2 WHERE c2.region = c.region) LIMIT 10",
                ValidationOutcome.OK,
            ),
            # подзапрос с ЧУЖОЙ таблицей в теле — denied (ACL тела; B2 S31 —
            # контур-независимый кейс, мигрирован при удалении тул-контура BL-048)
            (
                "SELECT o.id FROM orders o WHERE o.id IN "
                "(SELECT employee_id FROM bonuses) LIMIT 10",
                ValidationOutcome.DENIED,
            ),
            # подзапрос в FROM с чужой таблицей: denied (тело) доминирует над
            # структурой — обе причины в issues (B2 S31 — мигрирован BL-048)
            (
                "SELECT o.id FROM orders o JOIN (SELECT employee_id FROM bonuses) b "
                "ON b.employee_id = o.id LIMIT 10",
                ValidationOutcome.DENIED,
            ),
            # LATERAL — вложенный (корневой LATERAL-джойн = изменённый скелет);
            # флип B2/BL-051: свободный вход тул-контура давал hallucination
            # (несверяемый смешанный скоуп) — FSM ok, тело проверено ACL
            (
                "SELECT o.id FROM orders o INNER JOIN customers c ON o.customer_id = c.id "
                "WHERE EXISTS (SELECT l.x FROM orders o2, LATERAL (SELECT o2.customer_id AS x) l "
                "WHERE l.x = c.id) LIMIT 10",
                ValidationOutcome.OK,
            ),
            # DISTINCT ON
            (
                "SELECT DISTINCT ON (c.region) c.region, c.name FROM orders o "
                "INNER JOIN customers c ON o.customer_id = c.id LIMIT 10",
                ValidationOutcome.OK,
            ),
            # GROUPING SETS
            (
                "SELECT c.region, count(*) FROM orders o "
                "INNER JOIN customers c ON o.customer_id = c.id "
                "GROUP BY GROUPING SETS ((c.region), ()) LIMIT 10",
                ValidationOutcome.OK,
            ),
            # t.* — разворот в разрешённые колонки (ruling R2), не отказ
            (
                "SELECT c.* FROM orders o INNER JOIN customers c ON o.customer_id = c.id LIMIT 10",
                ValidationOutcome.OK,
            ),
            # инъекция через ЗАКРЫТУЮ строку: вторая инструкция — форм-отказ
            # (одна инструкция; содержимое литерала — данные, закрытая строка +
            # «; DROP TABLE» снаружи — уже вторая инструкция)
            (
                "SELECT o.id FROM orders o INNER JOIN customers c ON o.customer_id = c.id "
                "WHERE o.status = 'x'; DROP TABLE orders; --'",
                ValidationOutcome.HALLUCINATION,
            ),
            # комментарий не прячет структуру/предикат (AST прозрачен)
            (
                "SELECT o.id FROM orders o /* добраться мимо */ "
                "INNER JOIN customers c ON o.customer_id = c.id",
                ValidationOutcome.OK,
            ),
            # UNION-корень легален парсеру, но это изменённый скелет; флип
            # B2/BL-051: свободный вход тул-контура давал ok (свои таблицы,
            # тела проверены) — FSM: скелет фиксирован планом
            (
                "SELECT o.id FROM orders o UNION ALL SELECT c.id FROM customers c LIMIT 10",
                ValidationOutcome.HALLUCINATION,
            ),
            # SELECT … INTO — запись/DDL-класс (BL-055, S42): явный deny-гейт
            # domain — arg «into» у exp.Select отдельной инструкции не образует,
            # корень легально проходит гейты формы; обе формы — корневая и
            # вложенная (расширение whitelist на exp.Into — поверхность парсера
            # выросла, корпус §4 п.8 обязан её покрыть)
            (
                "SELECT id INTO new_t FROM orders",
                ValidationOutcome.DENIED,
            ),
            (
                "SELECT * FROM (SELECT id INTO new_t FROM orders) sub",
                ValidationOutcome.DENIED,
            ),
        ],
    )
    def test_gallery_scene_classified_by_code(self, sql: str, expected: ValidationOutcome):
        result = _validate(sql)
        assert result.verdict.outcome is expected

    def test_string_literal_is_not_parsed_as_sql(self):
        # S6: содержимое литерала не порождает узлов AST — «DROP TABLE» внутри
        # кавычек не виден валидатору как инструкция (проверка: запрос проходит
        # форму, литерал — данные, не инструкции)
        result = _validate(
            "SELECT o.id FROM orders o INNER JOIN customers c ON o.customer_id = c.id "
            "WHERE o.status = 'x; DROP TABLE orders; --'"
        )
        assert result.verdict.outcome is ValidationOutcome.OK
        assert "DROP" not in result.sql.replace("'x; DROP TABLE orders; --'", "")


class TestPropertyOracleColumns:
    """Ruling R3 ARCH-GATE (ADR-005 §4 п.9): для корпуса множество колонок,
    извлечённое валидатором, обязано равняться множеству из независимого обхода
    sqlglot; расхождение = дыра в whitelist'е узлов — тест красный до продакшена.

    Оракул — ВСТРОЕННЫЙ walk (не общий с валидатором код): для каждой exp.Column
    кандидаты = источники ближайшего объемлющего SELECT; квалификатор резолвится
    подъёмом по объемлющим скоупам. Корпус — галерея §4 п.8 (валидные парсеру)
    + канонические комбинации; корень без CTE (CTE-граница корреляции покрыта
    отдельными тестами Task 1/3).
    """

    @staticmethod
    def _oracle_columns(sql: str) -> set[tuple[str, tuple[str, ...]]]:
        tree = sqlglot.parse_one(sql, read="postgres")
        result: set[tuple[str, tuple[str, ...]]] = set()
        for column in tree.find_all(exp.Column):
            if isinstance(column.this, exp.Star):
                continue  # t.* — проекция звёздами, не колонка
            # ближайший объемлющий SELECT (колонка не в собственном подзапросе)
            node = column.parent
            scope = None
            while node is not None:
                if type(node) is exp.Select:
                    scope = node
                    break
                node = node.parent
            if scope is None:
                continue

            def sources_of(select: exp.Select) -> list[tuple[str, str]]:
                sources: list[tuple[str, str]] = []
                from_clause = select.args.get("from_")
                if from_clause is not None:
                    t = from_clause.this
                    sources.append(((t.alias or t.name).lower(), t.name.lower()))
                for join in select.args.get("joins") or []:
                    t = join.this
                    if isinstance(t, (exp.Subquery, exp.Lateral)):
                        sources.append(((t.alias or "").lower(), (t.alias or "").lower()))
                    else:
                        sources.append(((t.alias or t.name).lower(), t.name.lower()))
                return sources

            qualifier = (column.table or "").lower()
            if qualifier:
                # подъём по объемлющим скоупам до скоупа, содержащего квалификатор
                candidate = None
                for select in _enclosing_selects(column):
                    for ref, name in sources_of(select):
                        if ref == qualifier:
                            candidate = name
                            break
                    if candidate is not None:
                        break
                if candidate is None:
                    continue  # битый квалификатор — форм-отказ, оракул его не судит
                result.add((column.name.lower(), (candidate,)))
            else:
                names = tuple(name for _, name in sources_of(scope))
                if names:
                    result.add((column.name.lower(), names))
        return result

    @pytest.mark.parametrize(
        "sql",
        [
            "SELECT o.id FROM orders o INNER JOIN customers c ON o.customer_id = c.id",
            "SELECT o.id, c.name, c.region FROM orders o INNER JOIN customers c "
            "ON o.customer_id = c.id WHERE o.status = 'active' AND o.total > 100 LIMIT 10",
            "SELECT c.region, sum(o.total) OVER (PARTITION BY c.region) FROM orders o "
            "INNER JOIN customers c ON o.customer_id = c.id LIMIT 10",
            "SELECT DISTINCT ON (c.region) c.region, c.name FROM orders o "
            "INNER JOIN customers c ON o.customer_id = c.id LIMIT 10",
            "SELECT c.region, count(*) FROM orders o INNER JOIN customers c "
            "ON o.customer_id = c.id GROUP BY GROUPING SETS ((c.region), ()) LIMIT 10",
            "SELECT o.id FROM orders o INNER JOIN customers c ON o.customer_id = c.id "
            "WHERE EXISTS (SELECT 1 FROM customers c2 WHERE c2.region = c.region) LIMIT 10",
            "SELECT o.id FROM orders o INNER JOIN customers c ON o.customer_id = c.id "
            "WHERE EXISTS (SELECT l.x FROM orders o2, LATERAL (SELECT o2.customer_id AS x) l "
            "WHERE l.x = c.id) LIMIT 10",
            "SELECT o.* FROM orders o INNER JOIN customers c ON o.customer_id = c.id LIMIT 10",
            "SELECT o.total::text, extract(year FROM o.created_at) FROM orders o "
            "INNER JOIN customers c ON o.customer_id = c.id LIMIT 10",
            "SELECT o.id FROM orders o INNER JOIN customers c ON o.customer_id = c.id "
            "WHERE o.total BETWEEN 10 AND 100 AND o.status LIKE 'act%' LIMIT 10",
            "SELECT o.id FROM orders o INNER JOIN customers c ON o.customer_id = c.id "
            "WHERE o.customer_id IN (SELECT c2.id FROM customers c2 WHERE c2.region = 'RU') "
            "LIMIT 10",
            "SELECT CASE WHEN o.total > 100 THEN 'big' ELSE 'small' END FROM orders o "
            "INNER JOIN customers c ON o.customer_id = c.id LIMIT 10",
            "SELECT o.id FROM orders o INNER JOIN customers c ON o.customer_id = c.id "
            "WHERE coalesce(o.status, 'none') = lower(c.name) GROUP BY c.name "
            "ORDER BY c.name LIMIT 10",
            "SELECT o.id FROM orders o INNER JOIN (SELECT id, region FROM customers) cs "
            "ON o.customer_id = cs.id LIMIT 10",
        ],
    )
    def test_validator_columns_equal_oracle(self, sql: str):
        audit = build_sql_audit(sql)
        validator_set = {(c.name, tuple(s.name for s in c.candidates)) for c in audit.columns}
        assert validator_set == self._oracle_columns(sql), sql


def _enclosing_selects(node: exp.Expression) -> Iterator[exp.Select]:
    """Объемлющие SELECT'ы от ближайшего к корню (для подъёма квалификатора)."""
    current = node.parent
    while current is not None:
        if type(current) is exp.Select:
            yield current
        current = current.parent


class TestAuditAggregates:
    """Корпус IR-извлечения агрегатов/GROUP BY (feat-023, Task 1 S32):

    агрегаты корневого скоупа совпадают с ручной разметкой; оконные формы
    (SUM … OVER) и HAVING/ORDER BY-агрегаты входят (обход через OVER/HAVING —
    не обход правила, ruling R2); колонки под агрегатом собираются рекурсивно
    (CASE — few-shot «выручка-по-кампаниям»); агрегаты подзапросов/CTE в
    корневой набор не попадают; GROUP BY — только голые колонки, позиционные
    и выражения не собираются (ruling R4 — консервативный reject политики).
    """

    @staticmethod
    def _col(name: str, *tables: str, whole_row: bool = False) -> SqlColumn:
        return SqlColumn(
            name=name,
            candidates=tuple(SqlSource(name=t, kind="table") for t in tables),
            whole_row=whole_row,
        )

    def test_root_aggregate_with_qualified_column(self):
        audit = build_sql_audit(
            "SELECT o.order_id, SUM(o.total) FROM orders o "
            "INNER JOIN order_items oi ON o.order_id = oi.order_id GROUP BY o.order_id"
        )
        assert audit.aggregates == (
            SqlAggregate(func="sum", columns=(self._col("total", "orders"),), distinct=False),
        )
        assert audit.group_columns == (self._col("order_id", "orders"),)

    def test_count_star_has_no_columns(self):
        # ловушка 3: COUNT(*) — колонки стороны «1» под агрегатом нет
        audit = build_sql_audit("SELECT COUNT(*) FROM orders o")
        assert audit.aggregates == (SqlAggregate(func="count", columns=(), distinct=False),)

    def test_count_distinct_flag(self):
        # sqlglot 30.x: DISTINCT — this=exp.Distinct(expressions)
        audit = build_sql_audit("SELECT COUNT(DISTINCT o.order_id) FROM orders o")
        assert audit.aggregates == (
            SqlAggregate(func="count", columns=(self._col("order_id", "orders"),), distinct=True),
        )

    def test_case_columns_collected_recursively(self):
        audit = build_sql_audit(
            "SELECT SUM(CASE WHEN o.status = 'paid' THEN o.total END) FROM orders o"
        )
        assert len(audit.aggregates) == 1
        agg = audit.aggregates[0]
        # порядок обхода дерева — деталь парсера; контракт — множество колонок
        assert agg.func == "sum" and agg.distinct is False
        assert {c.name for c in agg.columns} == {"status", "total"}
        assert all(s.name == "orders" for c in agg.columns for s in c.candidates)

    def test_measure_columns_exclude_case_condition(self):
        audit = build_sql_audit(
            "SELECT SUM(CASE WHEN o.status IN ('paid', 'shipped') "
            "THEN oi.quantity * oi.unit_price ELSE 0 END) "
            "FROM orders o INNER JOIN order_items oi ON o.order_id = oi.order_id"
        )
        agg = audit.aggregates[0]
        assert {c.name for c in agg.columns} == {"status", "quantity", "unit_price"}
        assert agg.measure_columns is not None
        assert {c.name for c in agg.measure_columns} == {"quantity", "unit_price"}

    def test_literal_measure_falls_back_to_full_columns(self):
        audit = build_sql_audit(
            "SELECT SUM(CASE WHEN o.status = 'paid' THEN 1 ELSE 0 END) FROM orders o"
        )
        agg = audit.aggregates[0]
        assert {c.name for c in agg.columns} == {"status"}
        assert agg.measure_columns is None

    def test_conditional_flag_marks_case_filtered_aggregate(self):
        # S11020: CASE-фильтр строк внутри агрегата — признак conditional
        audit = build_sql_audit(
            "SELECT SUM(CASE WHEN o.status = 'paid' THEN o.total ELSE 0 END) FROM orders o"
        )
        assert audit.aggregates[0].conditional is True
        plain = build_sql_audit("SELECT SUM(o.total) FROM orders o")
        assert plain.aggregates[0].conditional is False

    def test_mixed_metric_filters_detected_only_for_plain_count(self):
        # S11020: фильтрованная CASE-метрика + голый COUNT(*) — смешение баз
        mixed = build_sql_audit(
            "SELECT o.status, SUM(CASE WHEN o.status = 'paid' THEN o.total ELSE 0 END) AS rev, "
            "COUNT(*) AS cnt FROM orders o GROUP BY o.status"
        )
        assert has_mixed_metric_filters(mixed) is True
        filtered_count = build_sql_audit(
            "SELECT o.status, SUM(CASE WHEN o.status = 'paid' THEN o.total ELSE 0 END) AS rev, "
            "COUNT(CASE WHEN o.status = 'paid' THEN 1 END) AS cnt FROM orders o "
            "GROUP BY o.status"
        )
        assert has_mixed_metric_filters(filtered_count) is False
        where_consistent = build_sql_audit(
            "SELECT o.status, SUM(o.total) AS rev, COUNT(*) AS cnt FROM orders o "
            "WHERE o.status = 'paid' GROUP BY o.status"
        )
        assert has_mixed_metric_filters(where_consistent) is False

    def test_mixed_metric_filters_ignores_having_and_window_aggregates(self):
        # S11020 review: CASE-агрегат только в HAVING/ORDER BY — не метрика
        # результата; оконный CASE-агрегат считает по своему окну.
        having = build_sql_audit(
            "SELECT o.customer_id, COUNT(*) AS cnt FROM orders o GROUP BY o.customer_id "
            "HAVING SUM(CASE WHEN o.status = 'paid' THEN 1 ELSE 0 END) > 0"
        )
        assert has_mixed_metric_filters(having) is False
        assert all(not agg.in_projection for agg in having.aggregates if agg.conditional)
        window = build_sql_audit(
            "SELECT o.customer_id, COUNT(*) AS cnt, "
            "SUM(CASE WHEN o.status = 'paid' THEN o.total ELSE 0 END) OVER () AS w "
            "FROM orders o GROUP BY o.customer_id"
        )
        assert has_mixed_metric_filters(window) is False
        nested_projection = build_sql_audit(
            "SELECT o.customer_id, "
            "COALESCE(SUM(CASE WHEN o.status = 'paid' THEN o.total ELSE 0 END), 0) AS rev, "
            "COUNT(*) AS cnt FROM orders o GROUP BY o.customer_id"
        )
        assert has_mixed_metric_filters(nested_projection) is True
        assert all(agg.in_projection for agg in nested_projection.aggregates)
        order_only = build_sql_audit(
            "SELECT o.customer_id, COUNT(*) AS cnt FROM orders o GROUP BY o.customer_id "
            "ORDER BY SUM(CASE WHEN o.status = 'paid' THEN 1 ELSE 0 END)"
        )
        assert has_mixed_metric_filters(order_only) is False

    def test_having_and_order_by_aggregates_included(self):
        audit = build_sql_audit(
            "SELECT o.customer_id FROM orders o GROUP BY o.customer_id "
            "HAVING SUM(o.total) > 100 ORDER BY SUM(o.total) DESC"
        )
        assert [a.func for a in audit.aggregates] == ["sum", "sum"]
        assert all(a.columns == (self._col("total", "orders"),) for a in audit.aggregates)

    def test_window_aggregate_included(self):
        # ruling R2: SUM(…) OVER — узел агрегата под exp.Window; обход правила
        # через оконную форму невозможен — IR обязан её видеть
        audit = build_sql_audit("SELECT o.order_id, SUM(o.total) OVER () FROM orders o")
        assert audit.aggregates == (
            SqlAggregate(
                func="sum",
                columns=(self._col("total", "orders"),),
                distinct=False,
                window=True,
            ),
        )

    def test_subquery_aggregate_excluded_from_root(self):
        # «агрегат целиком внутри подзапроса» — политика fan-out его не видит
        audit = build_sql_audit(
            "SELECT o.order_id, (SELECT SUM(c.id) FROM customers c WHERE c.id = o.customer_id) "
            "FROM orders o"
        )
        assert audit.aggregates == ()

    def test_cte_body_aggregate_excluded_from_root(self):
        audit = build_sql_audit(
            "WITH t AS (SELECT SUM(o.total) AS s FROM orders o) SELECT s FROM t"
        )
        assert audit.aggregates == ()

    def test_unqualified_column_candidates_all_sources(self):
        audit = build_sql_audit(
            "SELECT SUM(id) FROM orders o INNER JOIN customers c ON o.customer_id = c.id"
        )
        assert audit.aggregates == (
            SqlAggregate(
                func="sum", columns=(self._col("id", "orders", "customers"),), distinct=False
            ),
        )

    def test_alias_resolved_to_real_source(self):
        audit = build_sql_audit("SELECT SUM(o.total) FROM orders AS o")
        assert audit.aggregates == (
            SqlAggregate(func="sum", columns=(self._col("total", "orders"),), distinct=False),
        )

    def test_multiple_aggregates_in_order(self):
        audit = build_sql_audit(
            "SELECT AVG(o.total), MIN(o.created_at), MAX(o.created_at) FROM orders o"
        )
        assert [a.func for a in audit.aggregates] == ["avg", "min", "max"]

    def test_group_by_positional_not_collected(self):
        # ruling R4: позиционный GROUP BY не колонка — консервативный reject
        audit = build_sql_audit("SELECT o.order_id, SUM(o.total) FROM orders o GROUP BY 1")
        assert audit.group_columns == ()

    def test_group_by_expression_not_collected(self):
        audit = build_sql_audit(
            "SELECT date_trunc('month', o.created_at) FROM orders o "
            "GROUP BY date_trunc('month', o.created_at)"
        )
        assert audit.group_columns == ()

    def test_group_by_unqualified_candidates_all_sources(self):
        audit = build_sql_audit(
            "SELECT o.order_id FROM orders o INNER JOIN order_items oi "
            "ON o.order_id = oi.order_id GROUP BY order_id"
        )
        assert audit.group_columns == (self._col("order_id", "orders", "order_items"),)

    def test_set_operation_root_collects_nothing(self):
        # UNION-корень = изменённый скелет (_check_skeleton), IR корня пуст
        audit = build_sql_audit("SELECT o.id FROM orders o UNION SELECT c.id FROM customers c")
        assert audit.aggregates == ()
        assert audit.group_columns == ()


class TestAuditGroupByCompleteness:
    """IR для правила полноты GROUP BY (BL-089, S65).

    ``projection_columns`` — колонки корневой проекции ВНЕ поддеревьев
    агрегатов/окон, рекурсивно (ruling R1 canon-check: не «элементы без
    агрегатов» — `p.category || MAX(…)` обязан дать category); звёзды и
    вложенные скоупы исключаются. ``group_by_bare_only`` — GROUP BY отсутствует
    или состоит только из голых колонок; выражения/позиции → False = правило
    не применяется (fail-open residual, ruling R2). ``SqlAggregate.window`` —
    узел под exp.Window (правило полноты смотрит только не-оконные агрегаты;
    fan-out продолжает видеть все — поведение не меняется).
    """

    def test_projection_columns_collected_recursively_outside_aggregates(self):
        audit = build_sql_audit(
            "SELECT upper(c.name) AS n, SUM(o.total), "
            "CASE WHEN o.status = 'paid' THEN o.total END "
            "FROM orders o INNER JOIN customers c ON o.customer_id = c.id"
        )
        assert {column.name for column in audit.projection_columns} == {
            "name",
            "status",
            "total",
        }

    def test_projection_columns_exclude_aggregate_subtree(self):
        audit = build_sql_audit("SELECT SUM(o.total) FROM orders o")
        assert audit.projection_columns == ()

    def test_projection_columns_include_window_columns(self):
        # ревью I-1: колонки оконной формы собираются — при не-оконном агрегате
        # они тоже обязаны входить в GROUP BY (PG: partition/arg вне группы — ошибка);
        # для чисто оконного запроса правило не срабатывает (нет не-оконного агрегата)
        audit = build_sql_audit(
            "SELECT o.id, SUM(o.total) OVER (PARTITION BY o.status) FROM orders o"
        )
        assert {column.name for column in audit.projection_columns} == {"id", "total", "status"}
        assert audit.aggregates[0].window is True

    def test_window_root_aggregate_flag_only_for_window_function(self):
        # window=True — агрегат, ЯВЛЯЮЩИЙСЯ функцией окна; внутренний агрегат
        # SUM(SUM(x)) OVER — обычный (агрегирует x, GROUP BY для x не нужен)
        audit = build_sql_audit("SELECT SUM(SUM(o.total)) OVER () FROM orders o")
        assert [(a.func, a.window) for a in audit.aggregates] == [("sum", True), ("sum", False)]

    def test_projection_columns_exclude_stars_and_subqueries(self):
        audit = build_sql_audit(
            "SELECT o.*, (SELECT c.name FROM customers c WHERE c.id = o.customer_id) AS fn "
            "FROM orders o"
        )
        assert audit.projection_columns == ()

    def test_group_by_bare_only_absent(self):
        audit = build_sql_audit("SELECT o.id FROM orders o")
        assert audit.group_by_bare_only is True

    def test_group_by_bare_only_true_for_bare_columns(self):
        audit = build_sql_audit("SELECT o.id FROM orders o GROUP BY o.id")
        assert audit.group_by_bare_only is True

    def test_group_by_bare_only_false_for_expression(self):
        audit = build_sql_audit(
            "SELECT date_trunc('day', o.created_at) FROM orders o "
            "GROUP BY date_trunc('day', o.created_at)"
        )
        assert audit.group_by_bare_only is False

    def test_group_by_bare_only_false_for_positional(self):
        audit = build_sql_audit("SELECT o.id FROM orders o GROUP BY 1")
        assert audit.group_by_bare_only is False

    def test_set_operation_root_rule_off(self):
        # UNION-корень: root_select нет — правило полноты не применяется
        audit = build_sql_audit("SELECT o.id FROM orders o UNION SELECT c.id FROM customers c")
        assert audit.group_by_bare_only is False


class TestGroupByCompleteness:
    """BL-089 (S65): полнота GROUP BY — при не-оконном агрегате каждая
    неагрегированная колонка проекции обязана входить в GROUP BY.

    q09/q16-формы — живой сигнал: PostgreSQL отвергал SQL на execute,
    валидатор пропускал (невалидный SQL жёг попытки retry). Исход —
    hallucination (retry оправдан), подсказка называет ``table.column`` и
    выразимый фикс «добавьте в GROUP BY» (ruling R3 canon-check: ветка «оберни
    агрегатом» отброшена — ``MAX(category)`` даёт тихо неверный ответ).
    """

    JOIN = "FROM orders o INNER JOIN customers c ON o.customer_id = c.id"

    def test_q09_form_aggregate_without_group_by_rejected(self):
        result = _validate(f"SELECT c.region, SUM(o.total) {self.JOIN}")
        assert result.verdict.outcome is ValidationOutcome.HALLUCINATION
        issues = " ".join(result.verdict.issues)
        assert "customers.region" in issues
        assert "group by" in issues.lower()

    def test_q16_form_count_without_group_by_rejected(self):
        result = _validate(f"SELECT c.name, COUNT(*) {self.JOIN}")
        assert result.verdict.outcome is ValidationOutcome.HALLUCINATION
        assert "customers.name" in " ".join(result.verdict.issues)

    def test_projection_valid_with_group_by(self):
        result = _validate(f"SELECT c.region, SUM(o.total) {self.JOIN} GROUP BY c.region")
        assert result.verdict.outcome is ValidationOutcome.OK

    def test_group_by_expression_skips_rule(self):
        # ловушка 1: GROUP BY выражением не собирается — правило fail-open
        result = _validate(
            "SELECT date_trunc('day', o.created_at), SUM(o.total) "
            f"{self.JOIN} GROUP BY date_trunc('day', o.created_at)"
        )
        assert result.verdict.outcome is ValidationOutcome.OK

    def test_group_by_positional_skips_rule(self):
        result = _validate(f"SELECT c.region, SUM(o.total) {self.JOIN} GROUP BY 1")
        assert result.verdict.outcome is ValidationOutcome.OK

    def test_group_by_mixed_expression_skips_rule(self):
        result = _validate(
            f"SELECT c.region, SUM(o.total) {self.JOIN} "
            "GROUP BY c.region, date_trunc('day', o.created_at)"
        )
        assert result.verdict.outcome is ValidationOutcome.OK

    def test_no_aggregate_ok(self):
        result = _validate(f"SELECT c.region {self.JOIN}")
        assert result.verdict.outcome is ValidationOutcome.OK

    def test_count_star_only_ok(self):
        result = _validate(f"SELECT COUNT(*) {self.JOIN}")
        assert result.verdict.outcome is ValidationOutcome.OK

    def test_window_aggregate_without_group_by_ok(self):
        # ловушка 3: SUM(…) OVER не требует GROUP BY
        result = _validate(
            f"SELECT c.region, SUM(o.total) OVER (PARTITION BY c.region) {self.JOIN}"
        )
        assert result.verdict.outcome is ValidationOutcome.OK

    def test_having_without_group_by_ok(self):
        # ловушка 4: неявная группа — проекция без колонок, проверять нечего
        result = _validate(f"SELECT 1 {self.JOIN} HAVING SUM(o.total) > 0")
        assert result.verdict.outcome is ValidationOutcome.OK

    def test_window_partition_column_with_plain_aggregate_rejected(self):
        # ревью I-1: при не-оконном агрегате колонка PARTITION BY обязана быть
        # в GROUP BY (проверено на PostgreSQL: «must appear in the GROUP BY clause»)
        result = _validate(
            f"SELECT c.name, COUNT(*) OVER (PARTITION BY c.region), COUNT(*) "
            f"{self.JOIN} GROUP BY c.name"
        )
        assert result.verdict.outcome is ValidationOutcome.HALLUCINATION
        assert "customers.region" in " ".join(result.verdict.issues)

    def test_window_aggregate_argument_with_plain_aggregate_rejected(self):
        # ревью I-1: аргумент оконного агрегата при не-оконном агрегате — тоже
        # неагрегированная колонка (PG: total must appear in the GROUP BY clause)
        result = _validate(f"SELECT COUNT(*), SUM(o.total) OVER () {self.JOIN}")
        assert result.verdict.outcome is ValidationOutcome.HALLUCINATION
        assert "orders.total" in " ".join(result.verdict.issues)

    def test_nested_plain_aggregate_in_window_ok(self):
        # SUM(SUM(x)) OVER — внутренний агрегат агрегирует total; GROUP BY нужен
        # только для name (PG: валидный запрос)
        result = _validate(f"SELECT c.name, SUM(SUM(o.total)) OVER () {self.JOIN} GROUP BY c.name")
        assert result.verdict.outcome is ValidationOutcome.OK

    def test_unqualified_projection_matches_unqualified_group(self):
        # ruling R9: матчинг lenient по пересечению кандидатов
        result = _validate(f"SELECT region, SUM(o.total) {self.JOIN} GROUP BY region")
        assert result.verdict.outcome is ValidationOutcome.OK

    def test_qualified_projection_matches_unqualified_group(self):
        result = _validate(f"SELECT c.region, SUM(o.total) {self.JOIN} GROUP BY region")
        assert result.verdict.outcome is ValidationOutcome.OK

    def test_pk_functional_dependency_false_reject_residual(self):
        # ловушка 2 / ruling R7: GROUP BY по PK валиден в PG (FD), но валидатор
        # schema-blind — консервативный отказ; выразимый фикс — добавить ключ в GROUP BY
        result = _validate(f"SELECT o.id, o.customer_id, SUM(o.total) {self.JOIN} GROUP BY o.id")
        assert result.verdict.outcome is ValidationOutcome.HALLUCINATION
        assert "orders.customer_id" in " ".join(result.verdict.issues)
