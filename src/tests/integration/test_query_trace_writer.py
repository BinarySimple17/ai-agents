"""Интеграционные тесты писателя трейса (S49/feat-026, BL-021) — живая БД.

Проверяется контракт behavior feat-026 на стенде:
- (а) терминальный прогон FSM → ровно одна строка `query_trace`, статус
  совпадает с контрактом ответа, node_timings — по событию на LLM-вызов;
- (б) append-only физически: UPDATE/DELETE под `agent_trace` невозможны
  (query_trace и agent_audit — гранты + триггер);
- (в) `agent_ro` не может INSERT в query_trace;
- (г) clarify-пауза строку не пишет, resume того же прогона — одна строка;
- (д) fail-open: недоступный DSN трейса не ломает прогон, событие
  trace_write_failed в JSONL;
- views `v_metrics_*` читает только `agent_analytics` (миграция 0013).

LLM-ноги — скриптовые сервисы (S00 правило 7), они же эмитят события llm.*
через порт Tracer — писатель собирает node_timings из событий, как в проде.
Скипаются без инфры с понятной причиной (conftest).
"""

import json
import os
import uuid
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import psycopg
import pytest
from pydantic import SecretStr

from text_to_sql_agent.application.ports.tracer import (
    EVENT_LLM_COMPLETE,
    EVENT_VALIDATE_SQL_VERDICT,
    Trace,
)
from text_to_sql_agent.application.services.clarify_service import (
    ClarifyOutcome,
    ClarifyResult,
)
from text_to_sql_agent.application.services.generate_sql_service import (
    GenerateSqlOutcome,
    GenerateSqlResult,
)
from text_to_sql_agent.application.services.interpret_result_service import (
    InterpretOutcome,
    InterpretResult,
)
from text_to_sql_agent.application.services.plan_joins_service import (
    PlanJoinsResult,
    PlanOutcome,
)
from text_to_sql_agent.composition.container import build_container
from text_to_sql_agent.config.settings import Settings
from text_to_sql_agent.domain.join_plan import JoinPlan, JoinPlanEdge
from text_to_sql_agent.infrastructure.observability.pg_trace_writer import PgTraceWriter

_QUESTION = "Сколько заказов у клиентов из РФ?"
_SQL = "SELECT count(*) FROM orders o INNER JOIN order_items i ON o.order_id = i.order_id"
_CLARIFY_QUESTION = "Заказы за какой период?"
_CLARIFY_ANSWER = "за 2026 календарный год"
_DEMO_TOKENS = "u_analyst:dev-analyst-token"


def _dsn(env_var: str) -> str:
    dsn = os.getenv(env_var)
    if not dsn:
        pytest.skip(f"{env_var} не задан — скопируйте .env.example в .env")
    return dsn


class _EventEmitter:
    """Скриптовый сервис + события llm.* через порт (замена адаптера шлюза)."""

    tracer = None

    def _emit(self) -> None:
        if self.tracer is not None:
            self.tracer.record(
                Trace(
                    event=EVENT_LLM_COMPLETE,
                    payload={
                        "role": "mid",
                        "model": "mid-test",
                        "ttft_ms": None,
                        "latency_ms": 120,
                        "tokens_in": 100,
                        "tokens_out": 20,
                        "cost_rub": 0.01,
                    },
                )
            )


class _ScriptedClarify(_EventEmitter):
    def __init__(self, outcome: ClarifyOutcome) -> None:
        self.outcome = outcome

    def clarify(
        self, question: str, *, ctx: object, permissions: object, **_kwargs: object
    ) -> ClarifyResult:
        self._emit()
        if self.outcome is ClarifyOutcome.CLARIFY:
            return ClarifyResult(outcome=self.outcome, question=_CLARIFY_QUESTION)
        return ClarifyResult(outcome=self.outcome)


class _ScriptedPlanJoins(_EventEmitter):
    def plan(
        self,
        question: str,
        *,
        ctx: object,
        permissions: object,
        retry_context=None,
        **_kwargs: object,
    ):
        self._emit()
        return PlanJoinsResult(
            outcome=PlanOutcome.PLAN,
            plan=JoinPlan(
                tables=["orders", "order_items"],
                edges=[
                    JoinPlanEdge(
                        rel_id="e_orders_items",
                        from_table="orders",
                        to_table="order_items",
                        from_columns=("order_id",),
                        to_columns=("order_id",),
                        join_type="inner",
                    )
                ],
                graph_version=1,
            ),
        )


class _ScriptedGenerateSql(_EventEmitter):
    def generate(self, **kwargs: object) -> GenerateSqlResult:
        self._emit()
        return GenerateSqlResult(outcome=GenerateSqlOutcome.SQL, sql=_SQL)


class _ScriptedInterpret:
    def interpret(self, **kwargs: object) -> InterpretResult:
        return InterpretResult(outcome=InterpretOutcome.ANSWER, text="400 заказов.")


def _settings(tmp_path: Path, *, trace_dsn: str | None = None) -> Settings:
    return Settings(
        _env_file=None,
        llm_api_key=SecretStr("sk-test"),
        model_cheap="cheap",
        model_mid="mid",
        model_strong="strong",
        budget_per_request_rub=2.0,
        model_cheap_price_in=0,
        model_cheap_price_out=0,
        model_mid_price_in=0,
        model_mid_price_out=0,
        model_strong_price_in=0,
        model_strong_price_out=0,
        embedding_model="embed-1",
        postgres_dsn=SecretStr(_dsn("POSTGRES_DSN")),
        business_postgres_dsn=SecretStr(_dsn("BUSINESS_POSTGRES_DSN")),
        agent_ro_dsn=SecretStr(_dsn("AGENT_RO_DSN")),
        agent_trace_dsn=SecretStr(trace_dsn or _dsn("AGENT_TRACE_DSN")),
        valkey_url=os.getenv("VALKEY_URL", "redis://127.0.0.1:6379/0"),
        neo4j_uri="bolt://127.0.0.1:7687",
        neo4j_user="neo4j",
        neo4j_password=SecretStr("neo4j-dev-password"),
        agent_ro_password=SecretStr("agent_ro"),
        agent_planner_password=SecretStr(os.getenv("AGENT_PLANNER_PASSWORD", "agent_planner")),
        agent_trace_password=SecretStr("agent_trace"),
        registry_writer_password=SecretStr("registry_writer"),
        trace_jsonl_path=tmp_path / "trace.jsonl",
        agent_dev_tokens=_DEMO_TOKENS,
        clarify_session_ttl_s=600,
    )


@pytest.fixture()
def cleanup_trace(postgres_available):
    """Удаление ровно тестовых строк (append-only снимается владельцем на время).

    Аудит чистится по уникальному вопросу, а не по демо-user_id: иначе вычищались
    бы чужие/ручные строки того же пользователя (ревью S49 Minor-4).
    """
    trace_ids: list[uuid.UUID] = []
    audit_questions: list[str] = []
    yield trace_ids, audit_questions
    if not trace_ids and not audit_questions:
        return
    with psycopg.connect(_dsn("POSTGRES_DSN")) as conn:
        conn.execute("ALTER TABLE query_trace DISABLE TRIGGER query_trace_append_only")
        conn.execute("ALTER TABLE agent_audit DISABLE TRIGGER agent_audit_append_only")
        conn.execute("DELETE FROM query_trace WHERE trace_id = ANY(%s)", (trace_ids,))
        conn.execute("DELETE FROM agent_audit WHERE question = ANY(%s)", (audit_questions,))
        conn.execute("ALTER TABLE query_trace ENABLE TRIGGER query_trace_append_only")
        conn.execute("ALTER TABLE agent_audit ENABLE TRIGGER agent_audit_append_only")


def _container(tmp_path, *, clarify_outcome=ClarifyOutcome.UNAMBIGUOUS, trace_dsn=None):
    clarify = _ScriptedClarify(clarify_outcome)
    plan = _ScriptedPlanJoins()
    generate = _ScriptedGenerateSql()
    ck = build_container(
        _settings(tmp_path, trace_dsn=trace_dsn),
        clarify_service=clarify,  # type: ignore[arg-type] — скриптовый двойник
        plan_joins_service=plan,  # type: ignore[arg-type]
        generate_sql_service=generate,  # type: ignore[arg-type]
        interpret_service=_ScriptedInterpret(),  # type: ignore[arg-type]
    )
    for service in (clarify, plan, generate):
        service.tracer = ck.tracer
    return ck


def _fetch_trace(trace_id: str) -> list[tuple]:
    with psycopg.connect(_dsn("POSTGRES_DSN")) as conn:
        return conn.execute(
            "SELECT status, node_timings, cost_rub, question, sql, latency_ms, ttft_ms, "
            "graph_version, retry_count, join_plan FROM query_trace WHERE trace_id = %s",
            (uuid.UUID(hex=trace_id),),
        ).fetchall()


class TestTerminalRun:
    @pytest.mark.xfail(
        strict=True,
        raises=AssertionError,
        reason="S11003: columns_catalog переезжает на снимок схемы",
    )
    def test_one_row_status_and_node_timings(
        self, tmp_path, postgres_available, business_available, valkey_available, cleanup_trace
    ) -> None:
        ck = _container(tmp_path)
        try:
            user_id = ck.auth_provider.verify("dev-analyst-token")
            result = ck.answer_question.run(_QUESTION, user_id=user_id, thread_id=uuid.uuid4().hex)
            assert result.outcome == "done"
            rows = _fetch_trace(result.state["trace_id"])
            cleanup_trace[0].append(uuid.UUID(hex=result.state["trace_id"]))
        finally:
            ck.checkpointer.close()

        assert len(rows) == 1  # одна строка на прогон (append-only)
        status, node_timings, cost, question, sql, latency, ttft, graph_version, retries, plan = (
            rows[0]
        )
        assert status == "ok"  # контракт done → ok
        assert question == _QUESTION
        # Валидатор перезаписывает SQL исполненным текстом (канонизация + LIMIT 1000,
        # ruling R1 S11) — в строку идёт ровно тот SQL, что ушёл исполнителю
        assert sql.startswith("SELECT COUNT(*) FROM orders")
        assert "JOIN order_items" in sql and "LIMIT 1000" in sql
        assert cost is not None
        assert latency is not None and latency >= 0
        assert ttft is None  # буферизованные вызовы: честный NULL
        assert graph_version == "0"  # скриптовый план не обновляет state-пин (как S10-тест)
        assert retries == 0
        # FR-11: edge_id плана обязан доехать до трейса (S55-регрессия: писатель
        # читал несуществующий ключ edge_id вместо каноничного rel_id — список
        # всегда был пуст)
        if isinstance(plan, str):
            plan = json.loads(plan)
        assert plan["edge_ids"] == ["e_orders_items"]
        timings = json.loads(node_timings) if isinstance(node_timings, str) else node_timings
        assert len(timings) == 3  # clarify + plan_joins + generate_sql — по событию на вызов
        assert [timing["node"] for timing in timings] == ["clarify", "plan_joins", "generate_sql"]
        assert [timing["attempt"] for timing in timings] == [1, 1, 1]


class TestAppendOnly:
    def test_agent_trace_cannot_mutate(self, postgres_available) -> None:
        with psycopg.connect(_dsn("AGENT_TRACE_DSN")) as conn:
            conn.execute(
                "INSERT INTO query_trace (trace_id, user_id, question, status) "
                "VALUES (%s, 'u_probe', 'probe', 'ok')",
                (uuid.uuid4(),),
            )
            conn.rollback()  # вставка проверена, следов не оставляем
            denied = (psycopg.errors.InsufficientPrivilege, psycopg.errors.RaiseException)
            for denied_sql in (
                "UPDATE query_trace SET status = 'fail'",
                "DELETE FROM query_trace",
                "UPDATE agent_audit SET user_id = 'x'",
                "DELETE FROM agent_audit",
            ):
                with pytest.raises(denied):
                    conn.execute(denied_sql)
                conn.rollback()

    def test_agent_ro_cannot_write_on_business_plane(self, business_available) -> None:
        # S11002 split: query_trace живёт в control-БД; agent_ro (business)
        # control-таблиц не видит, а запись в business-БД запрещена read-only.
        with psycopg.connect(_dsn("AGENT_RO_DSN")) as conn:
            assert conn.execute("SELECT to_regclass('public.query_trace')").fetchone()[0] is None
            with pytest.raises(
                (psycopg.errors.ReadOnlySqlTransaction, psycopg.errors.InsufficientPrivilege)
            ):
                conn.execute("INSERT INTO customers (name, country) VALUES ('x', 'RU')")
            conn.rollback()


class TestAuditRun:
    def test_denied_state_writes_audit_row(self, cleanup_trace, postgres_available) -> None:
        """Путь agent_audit через реальную роль/грант/триггер (ревью S49 Important-3)."""
        trace_ids, audit_questions = cleanup_trace
        trace_hex = uuid.uuid4().hex
        question = f"S49 audit probe {trace_hex}"
        writer = PgTraceWriter(_dsn("AGENT_TRACE_DSN"))
        writer.record(
            Trace(
                event=EVENT_VALIDATE_SQL_VERDICT,
                payload={"outcome": "denied", "issues_count": 2},
            )
        )
        writer.write_run(
            {
                "trace_id": trace_hex,
                "user_id": "u_analyst",
                "question": question,
                "sql": "SELECT * FROM bonuses",
                "join_plan": {"edges": [{"rel_id": "e_employees_bonuses"}]},
                "graph_version": 2,
                "row_count": 0,
                "budget_used": {"rub": 0.1},
                "validation": {"outcome": "denied", "issues_count": 2},
                "outcome": "degrade",
            }
        )
        trace_ids.append(uuid.UUID(hex=trace_hex))
        audit_questions.append(question)
        with psycopg.connect(_dsn("POSTGRES_DSN")) as conn:
            rows = conn.execute(
                "SELECT refusals, edge_ids FROM agent_audit WHERE question = %s", (question,)
            ).fetchall()
        assert len(rows) == 1
        refusals, edge_ids = rows[0]
        if isinstance(refusals, str):
            refusals = json.loads(refusals)
        assert refusals[0]["class"] == "acl_denied"
        assert edge_ids == "e_employees_bonuses"


class TestClarifyResume:
    @pytest.mark.xfail(
        strict=True,
        raises=AssertionError,
        reason="S11003: columns_catalog переезжает на снимок схемы",
    )
    def test_pause_writes_no_row_resume_writes_one(
        self, tmp_path, postgres_available, business_available, valkey_available, cleanup_trace
    ) -> None:
        ck = _container(tmp_path, clarify_outcome=ClarifyOutcome.CLARIFY)
        thread_id = uuid.uuid4().hex
        try:
            user_id = ck.auth_provider.verify("dev-analyst-token")
            paused = ck.answer_question.run(_QUESTION, user_id=user_id, thread_id=thread_id)
            assert paused.paused is True
            trace_id = paused.state["trace_id"]
            cleanup_trace[0].append(uuid.UUID(hex=trace_id))
            assert _fetch_trace(trace_id) == []  # пауза — не терминал, строки нет

            final = ck.answer_question.resume(
                _CLARIFY_ANSWER, thread_id=thread_id, question=_QUESTION
            )
            assert final.outcome == "done"
            rows = _fetch_trace(trace_id)
        finally:
            ck.checkpointer.close()

        assert len(rows) == 1  # один прогон (run + resume) — одна строка
        assert rows[0][0] == "ok"
        timings = rows[0][1]
        if isinstance(timings, str):
            timings = json.loads(timings)
        assert len(timings) == 3  # clarify (paза) + plan_joins + generate_sql


class TestFailOpen:
    @pytest.mark.xfail(
        strict=True,
        raises=AssertionError,
        reason="S11003: columns_catalog переезжает на снимок схемы",
    )
    def test_unreachable_trace_db_does_not_break_run(
        self, tmp_path, postgres_available, business_available, valkey_available
    ) -> None:
        # Неверный пароль на том же control-endpoint: split-валидатор требует
        # единства control-каналов, поэтому «недоступность» моделируем отказом
        # аутентификации, не подменой host:port.
        parts = urlsplit(_dsn("AGENT_TRACE_DSN"))
        bad_dsn = urlunsplit(
            (
                parts.scheme,
                f"{parts.username}:wrong-password-failopen@{parts.hostname}:{parts.port}",
                parts.path,
                parts.query,
                parts.fragment,
            )
        )
        ck = _container(tmp_path, trace_dsn=bad_dsn)
        try:
            user_id = ck.auth_provider.verify("dev-analyst-token")
            result = ck.answer_question.run(_QUESTION, user_id=user_id, thread_id=uuid.uuid4().hex)
        finally:
            ck.checkpointer.close()
        assert result.outcome == "done"  # ответ пользователю не потерян
        content = (tmp_path / "trace.jsonl").read_text(encoding="utf-8")
        events = [json.loads(line)["event"] for line in content.splitlines() if line.strip()]
        assert "trace_write_failed" in events


class TestAnalyticsViews:
    def test_analytics_reads_views_only(self, postgres_available) -> None:
        password = os.getenv("AGENT_ANALYTICS_PASSWORD")
        if not password:
            pytest.skip("AGENT_ANALYTICS_PASSWORD не задан — скопируйте .env.example в .env")
        dsn = f"postgresql://agent_analytics:{password}@127.0.0.1:5432/agent"
        with psycopg.connect(dsn) as conn:
            assert conn.execute("SELECT count(*) FROM v_metrics_daily").fetchone()[0] >= 0
            assert conn.execute("SELECT count(*) FROM v_metrics_per_node").fetchone()[0] >= 0
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                conn.execute("SELECT count(*) FROM query_trace")
            conn.rollback()
