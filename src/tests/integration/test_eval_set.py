"""Интеграционные тесты eval-сета ДЗ-06 (S55/feat-032) — живая БД, без LLM.

Проверяется контракт behavior feat-032 на стенде:
- (а) датасет валиден против живой БД: пользователи с токенами/ролями, таблицы
  фикстур входят в права пользователя (RBAC-допуск не фиктивен);
- (б) каждый gold SQL исполняется под `agent_ro` с RLS-scope фикстуры;
- (в) верификатор детерминирован на fixtурax: равный результат — pass, иной —
  fail;
- (г) `v_eval_runs` читается только `agent_analytics`; базовая `query_trace`
  этой роли недоступна (security §2.2);
- (д) `u_boris` (сцена RBAC-допуска prd §6) имеет обе роли.

Живой шлюз не вызывается (S00 правило 7); прогон FSM — Layer 3 сессии.
Скипаются без инфры с понятной причиной (conftest).
"""

import os
from pathlib import Path

import psycopg
import pytest

from apps.eval_dataset import load_dataset
from apps.eval_verifier import execute_query, verify_gold_against_state
from text_to_sql_agent.application.ports.eval_rows import CapturedRows
from text_to_sql_agent.config.settings import load_settings
from text_to_sql_agent.infrastructure.persistence.postgres_executor import PostgresExecutor

DATASET_PATH = (
    Path(__file__).resolve().parents[1] / "eval" / "datasets" / "hw06" / "evaluation.json"
)
# u_boris — сид миграции 0015: logistics_viewer + hr_viewer (сцена 2 prd §6).
BORIS = "u_boris"
BORIS_ROLES = {"logistics_viewer", "hr_viewer"}


def _dsn(env_var: str) -> str:
    dsn = os.getenv(env_var)
    if not dsn:
        pytest.skip(f"{env_var} не задан — скопируйте .env.example в .env")
    return dsn


@pytest.fixture(scope="module")
def dataset():
    settings = load_settings()
    return load_dataset(DATASET_PATH, known_users=frozenset(settings.dev_token_map))


@pytest.fixture(scope="module")
def executor(business_available) -> PostgresExecutor:
    return PostgresExecutor(_dsn("AGENT_RO_DSN"))


def _user_tables(user_id: str) -> frozenset[str]:
    with psycopg.connect(_dsn("POSTGRES_DSN")) as conn:
        rows = conn.execute(
            "SELECT DISTINCT p.table_name FROM agent_user_roles r "
            "JOIN agent_permissions p ON p.role = r.role AND p.schema_name = 'public' "
            "WHERE r.user_id = %s",
            (user_id,),
        ).fetchall()
    return frozenset(row[0] for row in rows)


def test_dataset_valid_against_live_users(dataset, postgres_available) -> None:
    assert len(dataset.questions) >= 20
    for question in dataset.questions:
        if not question.positive:
            # Отрицательная фикстура намеренно спрашивает таблицы ВНЕ прав —
            # это и есть состязательный сценарий; права проверяются позитивными.
            continue
        rights = _user_tables(question.user)
        assert rights, f"{question.id}: у пользователя {question.user} нет прав в сиде"
        outside = set(question.table_names) - rights
        assert not outside, f"{question.id}: таблицы вне прав {question.user}: {sorted(outside)}"


def test_gold_sql_executes_under_agent_ro(dataset, executor, postgres_available) -> None:
    positives = [question for question in dataset.questions if question.positive]
    assert positives, "в датасете нет позитивных фикстур"
    for question in positives:
        result = execute_query(
            executor,
            question.gold_sql or "",
            user_id=question.user,
            tables=[table for _, table in question.tables],
            trace_id=f"eval-test-{question.id}",
        )
        assert result.row_count >= 1, f"{question.id}: gold SQL вернул пусто на стенде"


def test_verifier_passes_on_equal_and_fails_on_different(
    dataset, executor, postgres_available
) -> None:
    question = next(item for item in dataset.questions if item.id == "q03-orders-ru")
    rights = list(_user_tables(question.user))
    gold = execute_query(
        executor,
        question.gold_sql or "",
        user_id=question.user,
        tables=rights,
        trace_id="eval-test-gold",
    )
    equal = verify_gold_against_state(
        executor,
        gold_sql=question.gold_sql or "",
        agent=CapturedRows(
            rows=tuple(gold.rows), row_count=gold.row_count, truncated=gold.truncated
        ),
        user_id=question.user,
        tables=rights,
        trace_id="eval-test-equal",
    )
    assert equal.status == "pass", equal.reason
    tampered = execute_query(
        executor,
        "SELECT count(*) AS orders_count FROM orders o "
        "JOIN customers c ON o.customer_id = c.customer_id "
        "WHERE c.country = 'RU' AND 1 = 0",
        user_id=question.user,
        tables=rights,
        trace_id="eval-test-tampered",
    )
    different = verify_gold_against_state(
        executor,
        gold_sql=question.gold_sql or "",
        agent=CapturedRows(
            rows=tuple(tampered.rows),
            row_count=tampered.row_count,
            truncated=tampered.truncated,
        ),
        user_id=question.user,
        tables=rights,
        trace_id="eval-test-different",
    )
    assert different.status == "fail", different.reason


def test_analytics_role_reads_view_only(postgres_available) -> None:
    settings = load_settings()
    analytics_dsn = settings.agent_analytics_dsn
    assert analytics_dsn, "AGENT_ANALYTICS_PASSWORD не задан — DSN роли не собран"
    with psycopg.connect(analytics_dsn) as conn:
        conn.execute("SELECT count(*) FROM v_eval_runs")  # представление читается
    with psycopg.connect(analytics_dsn) as conn:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("SELECT count(*) FROM query_trace")  # PII-база закрыта
    with psycopg.connect(analytics_dsn) as conn:
        # Автообновляемое представление не даёт обход append-only: UPDATE через
        # view требует гранта, которого нет (ruling ARCH-GATE S55).
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("UPDATE v_eval_runs SET status = status")
    with psycopg.connect(analytics_dsn) as conn:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("DELETE FROM v_eval_runs")
    with psycopg.connect(analytics_dsn) as conn:
        # PII-поля вопроса/SQL в представление не входят (security §2.2).
        with pytest.raises(psycopg.errors.UndefinedColumn):
            conn.execute("SELECT question, sql FROM v_eval_runs LIMIT 1")


def test_boris_has_both_demo_roles(postgres_available) -> None:
    with psycopg.connect(_dsn("POSTGRES_DSN")) as conn:
        rows = conn.execute(
            "SELECT role FROM agent_user_roles WHERE user_id = %s", (BORIS,)
        ).fetchall()
    assert {row[0] for row in rows} >= BORIS_ROLES
