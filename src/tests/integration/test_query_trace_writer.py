"""Интеграционные тесты писателя трейса (S49/feat-026, BL-021) — живая БД.

Целевой ReAct-контур (S11013): `build_container` исполняет граф
resolve_access → clarify? → solve(reason ⇄ act) → interpret; LLM — скриптовый
`ScriptedLLM` с эмиссией `llm.complete` через `ck.tracer` (как адаптер шлюза).
Проверяется:
- (а) терминальный прогон FSM → ровно одна строка `query_trace`, статус
  совпадает с контрактом ответа, node_timings — по событию на LLM-вызов;
- (б) append-only физически: UPDATE/DELETE под `agent_trace` невозможны;
- (в) `agent_ro` не может INSERT в query_trace;
- (г) clarify-пауза строку не пишет, resume того же прогона — одна строка;
- (д) fail-open: недоступный DSN трейса не ломает прогон, событие
  trace_write_failed в JSONL;
- audit: `solve.tool` policy_denied → строка `agent_audit` под живой ролью.
Скипаются без инфры с понятной причиной (conftest).
"""

import json
import os
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import psycopg
import pytest
from pydantic import SecretStr

from tests.unit.react_fakes import FakeGraphStore, FakeVectorStore, ScriptedLLM, tool_response
from text_to_sql_agent.application.ports.tracer import (
    EVENT_LLM_COMPLETE,
    EVENT_SOLVE_TOOL,
    Trace,
)
from text_to_sql_agent.composition.container import build_container
from text_to_sql_agent.config.settings import Settings
from text_to_sql_agent.infrastructure.observability.pg_trace_writer import PgTraceWriter

_QUESTION = "Сколько заказов у клиентов из РФ?"
_SQL = "SELECT order_id FROM orders"
_CLARIFY_QUESTION = "Заказы за какой период?"
_CLARIFY_ANSWER = "за 2026 календарный год"
_FINISH_SUMMARY = "Заказы найдены."
_DEMO_TOKENS = "u_analyst:dev-analyst-token"


@pytest.fixture(autouse=True)
def _schema_snapshot(schema_snapshot_seeded) -> None:
    """S11003: свежесть снимка и columns_catalog — session-scoped ingest."""
    return None


def _dsn(env_var: str) -> str:
    dsn = os.getenv(env_var)
    if not dsn:
        pytest.skip(f"{env_var} не задан — скопируйте .env.example в .env")
    return dsn


class _EventEmitterLLM(ScriptedLLM):
    """Скриптовый LLM + события `llm.complete` (замена адаптера шлюза)."""

    def __init__(self, responses: list[Any]) -> None:
        super().__init__(responses)
        self.tracer: Any | None = None
        self._spent_rub = 0.0

    @property
    def budget_used_rub(self) -> float:
        return self._spent_rub

    def reset_request_budget(self) -> None:
        self._spent_rub = 0.0

    def complete(self, role: str, messages: Any, *, tools: Any = None) -> Any:
        response = super().complete(role, messages, tools=tools)
        self._spent_rub += 0.01
        if self.tracer is not None:
            self.tracer.record(
                Trace(
                    event=EVENT_LLM_COMPLETE,
                    payload={
                        "role": role,
                        "model": "mid-test",
                        "ttft_ms": None,
                        "latency_ms": 120,
                        "tokens_in": 100,
                        "tokens_out": 20,
                        "cost_rub": 0.01,
                    },
                )
            )
        return response


def _done_responses() -> list[Any]:
    return [
        tool_response("validate_sql", {"sql": _SQL}),
        tool_response("execute_query", {"sql": _SQL}),
        tool_response("finish", {"summary": _FINISH_SUMMARY}),
    ]


def _clarify_responses() -> list[Any]:
    return [
        tool_response(
            "ask_clarification",
            {"question": _CLARIFY_QUESTION, "assumptions": ["период — календарный год"]},
        ),
        tool_response("validate_sql", {"sql": _SQL}),
        tool_response("execute_query", {"sql": _SQL}),
        tool_response("finish", {"summary": _FINISH_SUMMARY}),
    ]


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


def _container(tmp_path, *, responses: list[Any] | None = None, trace_dsn: str | None = None):
    llm = _EventEmitterLLM(responses if responses is not None else _done_responses())
    ck = build_container(
        _settings(tmp_path, trace_dsn=trace_dsn),
        llm=llm,
        vector_store=FakeVectorStore(),
        graph_store=FakeGraphStore(),
    )
    llm.tracer = ck.tracer
    return ck


def _fetch_trace(trace_id: str) -> list[tuple]:
    with psycopg.connect(_dsn("POSTGRES_DSN")) as conn:
        return conn.execute(
            "SELECT status, node_timings, cost_rub, question, sql, latency_ms, ttft_ms, "
            "graph_version, retry_count, join_plan, query_plan FROM query_trace "
            "WHERE trace_id = %s",
            (uuid.UUID(hex=trace_id),),
        ).fetchall()


class TestTerminalRun:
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
        (
            status,
            node_timings,
            cost,
            question,
            sql,
            latency,
            ttft,
            graph_version,
            retries,
            plan,
            query_plan,
        ) = rows[0]
        assert status == "ok"  # контракт done → ok
        assert question == _QUESTION
        # Валидатор перезаписывает SQL исполненным текстом (канонизация + LIMIT 1000).
        assert sql.startswith("SELECT order_id FROM orders")
        assert "LIMIT 1000" in sql
        assert cost is not None
        assert latency is not None and latency >= 0
        assert ttft is None  # буферизованные вызовы: честный NULL
        assert graph_version == "7"  # FakeGraphStore.graph_version()
        assert retries == 0
        if isinstance(plan, str):
            plan = json.loads(plan)
        assert plan["edge_ids"] == []
        assert plan["tables"] == ["orders"]
        if isinstance(query_plan, str):
            query_plan = json.loads(query_plan)
        assert query_plan["join_plan"]["tables"] == ["orders"]
        timings = json.loads(node_timings) if isinstance(node_timings, str) else node_timings
        assert len(timings) == 3  # validate + execute + finish — по событию на вызов
        assert [timing["node"] for timing in timings] == ["reason", "reason", "reason"]
        # Три отдельных визита reason → attempt сбрасывается на каждом graph.node.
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
    def test_solve_tool_policy_denied_writes_audit_row(
        self, cleanup_trace, postgres_available
    ) -> None:
        """Путь agent_audit через реальную роль/грант/триггер (ревью S49 Important-3)."""
        trace_ids, audit_questions = cleanup_trace
        trace_hex = uuid.uuid4().hex
        question = f"S11013 audit probe {trace_hex}"
        writer = PgTraceWriter(_dsn("AGENT_TRACE_DSN"))
        writer.record(
            Trace(
                event=EVENT_SOLVE_TOOL,
                payload={
                    "tool": "validate_sql",
                    "step": 1,
                    "status": "denied",
                    "policy_denied": True,
                },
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
    def test_pause_writes_no_row_resume_writes_one(
        self, tmp_path, postgres_available, business_available, valkey_available, cleanup_trace
    ) -> None:
        ck = _container(tmp_path, responses=_clarify_responses())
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
        assert len(timings) == 4  # clarify + validate + execute + finish


class TestFailOpen:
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
