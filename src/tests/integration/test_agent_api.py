"""Интеграционные тесты `agent-api` (S50/feat-027): HTTP + живые PG/Valkey.

LLM-ноги — скриптовые сервисы (S00 правило 7), как в `test_clarify_resume`:
реальный `PgPermissionStore` (сиды 0003), реальный `ValkeyCheckpointer` (TTL),
реальный граф FSM; проверяется HTTP-контракт SSE, владение resume и health.
Скипаются без инфры с понятной причиной (conftest).
"""

import json
import os
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from apps.agent_api import create_app
from text_to_sql_agent.application.services.clarify_service import (
    ClarifyOutcome,
    ClarifyResult,
)
from text_to_sql_agent.composition.container import build_container
from text_to_sql_agent.composition.runtime import AppRuntime
from text_to_sql_agent.config.settings import Settings
from text_to_sql_agent.infrastructure.observability.sse_sink_tracer import SseSinkTracer

_QUESTION = "Заказы за какой период?"
_ANSWER = "за 2026 календарный год"
_ANALYST_TOKEN = "dev-analyst-token"
_LOGIST_TOKEN = "dev-logist-token"
_DEMO_TOKENS = f"u_analyst:{_ANALYST_TOKEN},u_logist:{_LOGIST_TOKEN}"


class _ScriptedClarify:
    def __init__(self) -> None:
        self.classifications = 0

    def clarify(
        self, question: str, *, ctx: object, permissions: object, **_kwargs: object
    ) -> ClarifyResult:
        self.classifications += 1
        return ClarifyResult(outcome=ClarifyOutcome.CLARIFY, question=_QUESTION)


class _ScriptedPlanJoins:
    def plan(
        self,
        question: str,
        *,
        ctx: object,
        permissions: object,
        retry_context: object = None,
        **_kwargs: object,
    ) -> object:
        from text_to_sql_agent.application.services.plan_joins_service import (
            PlanJoinsResult,
            PlanOutcome,
        )
        from text_to_sql_agent.domain.join_plan import JoinPlan, JoinPlanEdge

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


class _ScriptedGenerateSql:
    def generate(self, **kwargs: object) -> object:
        from text_to_sql_agent.application.services.generate_sql_service import (
            GenerateSqlOutcome,
            GenerateSqlResult,
        )

        return GenerateSqlResult(
            outcome=GenerateSqlOutcome.SQL,
            sql=(
                "SELECT count(*) FROM orders o INNER JOIN order_items i ON o.order_id = i.order_id"
            ),
        )


class _ScriptedInterpret:
    """Финальное объяснение — мок (S00-7): тест не вызывает реальный шлюз."""

    def interpret(self, **kwargs: object) -> object:
        from text_to_sql_agent.application.services.interpret_result_service import (
            InterpretOutcome,
            InterpretResult,
        )

        return InterpretResult(
            outcome=InterpretOutcome.ANSWER,
            text="В базе 1000 заказов.",
            llm_calls=1,
        )


def _dsn(env_var: str) -> str:
    dsn = os.getenv(env_var)
    if not dsn:
        pytest.skip(f"{env_var} не задан — скопируйте .env.example в .env")
    return dsn


def _settings(tmp_path: Path, *, ttl_s: int = 600, rate_limit_user: int = 10) -> Settings:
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
        agent_trace_dsn=SecretStr(_dsn("AGENT_TRACE_DSN")),
        valkey_url=os.getenv("VALKEY_URL", "redis://127.0.0.1:6379/0"),
        neo4j_uri="bolt://127.0.0.1:7687",
        neo4j_user="neo4j",
        neo4j_password=SecretStr("neo4j-dev-password"),
        agent_ro_password=SecretStr("agent_ro"),
        agent_planner_password=SecretStr(os.getenv("AGENT_PLANNER_PASSWORD", "agent_planner")),
        agent_trace_password=SecretStr("agent_trace"),
        registry_writer_password=SecretStr("registry_writer"),
        agent_dev_tokens=SecretStr(_DEMO_TOKENS),
        trace_jsonl_path=tmp_path / "trace-api.jsonl",
        trace_db_enabled=False,
        clarify_session_ttl_s=ttl_s,
        api_sse_heartbeat_s=100.0,
        rate_limit_user=rate_limit_user,
    )


@pytest.fixture()
def api(tmp_path, postgres_available, business_available, valkey_available):
    service = _ScriptedClarify()
    sink = SseSinkTracer()
    settings = _settings(tmp_path)
    container = build_container(
        settings,
        clarify_service=service,
        plan_joins_service=_ScriptedPlanJoins(),  # type: ignore[arg-type]
        generate_sql_service=_ScriptedGenerateSql(),  # type: ignore[arg-type]
        interpret_service=_ScriptedInterpret(),  # type: ignore[arg-type]
        tracer_sink=sink,
    )
    runtime = AppRuntime.from_parts(settings, container, event_sink=sink)
    with TestClient(create_app(runtime=runtime)) as client:
        yield client, service


@pytest.fixture()
def api_guard(tmp_path, postgres_available, valkey_available):
    """Runtime с rate_limit_user=1: burst из одного токена — тест 429 без сна."""
    service = _ScriptedClarify()
    sink = SseSinkTracer()
    settings = _settings(tmp_path / "guard", rate_limit_user=1)
    container = build_container(
        settings,
        clarify_service=service,
        plan_joins_service=_ScriptedPlanJoins(),  # type: ignore[arg-type]
        generate_sql_service=_ScriptedGenerateSql(),  # type: ignore[arg-type]
        interpret_service=_ScriptedInterpret(),  # type: ignore[arg-type]
        tracer_sink=sink,
    )
    runtime = AppRuntime.from_parts(settings, container, event_sink=sink)
    with TestClient(create_app(runtime=runtime)) as client:
        yield client, service, settings


def _trace_events(settings: Settings) -> list[dict[str, Any]]:
    path = settings.trace_jsonl_path
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _events(body: str) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for block in body.strip().split("\n\n"):
        data_lines = [line[6:] for line in block.splitlines() if line.startswith("data: ")]
        if data_lines:
            events.append(json.loads("\n".join(data_lines)))
    return events


@pytest.mark.xfail(
    strict=True, raises=AssertionError, reason="S11003: columns_catalog переезжает на снимок схемы"
)
def test_ask_clarify_then_resume_same_identity(api) -> None:
    client, service = api
    response = client.post("/ask", json={"question": _QUESTION}, headers=_auth(_ANALYST_TOKEN))
    assert response.status_code == 200
    clarify = _events(response.text)[-1]
    assert clarify["type"] == "clarify"
    assert clarify["question"] == _QUESTION
    assert clarify["thread_id"]
    assert clarify["trace_id"]
    assert service.classifications == 1

    resumed = client.post(
        f"/ask/{clarify['thread_id']}/resume",
        json={"answer": _ANSWER},
        headers=_auth(_ANALYST_TOKEN),
    )
    assert resumed.status_code == 200
    result = _events(resumed.text)[-1]
    assert result["type"] == "result"
    assert result["outcome"] == "done"
    assert result["thread_id"] == clarify["thread_id"]
    assert result["answer"]["sql"]
    assert service.classifications == 1  # resume не повторяет LLM-вызов


def test_resume_foreign_identity_is_404_without_run(api) -> None:
    client, service = api
    response = client.post("/ask", json={"question": _QUESTION}, headers=_auth(_ANALYST_TOKEN))
    clarify = _events(response.text)[-1]
    calls_before = service.classifications

    foreign = client.post(
        f"/ask/{clarify['thread_id']}/resume",
        json={"answer": _ANSWER},
        headers=_auth(_LOGIST_TOKEN),
    )
    assert foreign.status_code == 404
    assert foreign.json()["code"] == "not_found"
    assert service.classifications == calls_before


def test_ask_without_token_is_401_without_llm(api) -> None:
    client, service = api
    response = client.post("/ask", json={"question": _QUESTION})
    assert response.status_code == 401
    assert service.classifications == 0


def test_expired_ttl_resume_yields_clarification(
    tmp_path, postgres_available, valkey_available
) -> None:
    sink = SseSinkTracer()
    settings = _settings(tmp_path / "ttl", ttl_s=1)
    container = build_container(
        settings,
        clarify_service=_ScriptedClarify(),
        plan_joins_service=_ScriptedPlanJoins(),  # type: ignore[arg-type]
        generate_sql_service=_ScriptedGenerateSql(),  # type: ignore[arg-type]
        interpret_service=_ScriptedInterpret(),  # type: ignore[arg-type]
        tracer_sink=sink,
    )
    runtime = AppRuntime.from_parts(settings, container, event_sink=sink)
    with TestClient(create_app(runtime=runtime)) as client:
        response = client.post("/ask", json={"question": _QUESTION}, headers=_auth(_ANALYST_TOKEN))
        clarify = _events(response.text)[-1]
        time.sleep(1.6)  # TTL=1 c + запас
        resumed = client.post(
            f"/ask/{clarify['thread_id']}/resume",
            json={"answer": _ANSWER},
            headers=_auth(_ANALYST_TOKEN),
        )
    result = _events(resumed.text)[-1]
    assert result["type"] == "result"
    assert result["outcome"] == "clarification"


def test_health_and_metrics_on_live_infra(api) -> None:
    client, _ = api
    ready = client.get("/readyz")
    assert ready.status_code == 200
    assert ready.json()["checks"] == {"postgres": "ok", "valkey": "ok"}
    metrics = client.get("/metrics")
    assert "agent_api_info" in metrics.text


def test_guard_long_question_is_422_without_llm(api_guard) -> None:
    client, service, settings = api_guard
    response = client.post("/ask", json={"question": "я" * 8001}, headers=_auth(_ANALYST_TOKEN))
    assert response.status_code == 422
    assert response.json()["code"] == "input_too_long"
    assert service.classifications == 0  # ни одного LLM-вызова
    blocked = [e for e in _trace_events(settings) if e["event"] == "guardrail_block"]
    assert blocked
    assert blocked[-1]["payload"]["category"] == "length"
    assert blocked[-1]["payload"]["length"] == 8001
    assert blocked[-1]["payload"]["limit"] == 8000


def test_rate_limit_second_request_is_429_without_llm(api_guard) -> None:
    client, service, settings = api_guard
    first = client.post("/ask", json={"question": _QUESTION}, headers=_auth(_ANALYST_TOKEN))
    assert first.status_code == 200
    calls_after_first = service.classifications

    second = client.post("/ask", json={"question": _QUESTION}, headers=_auth(_ANALYST_TOKEN))
    assert second.status_code == 429
    assert second.headers["retry-after"] == "60"  # RATE_LIMIT_USER=1 → 60 s
    assert second.json()["code"] == "rate_limited"
    assert service.classifications == calls_after_first  # отказ не запускает граф

    other = client.post("/ask", json={"question": _QUESTION}, headers=_auth(_LOGIST_TOKEN))
    assert other.status_code == 200  # бакет per user

    limited = [e for e in _trace_events(settings) if e["event"] == "rate_limited"]
    assert limited and limited[-1]["payload"]["retry_after_s"] == 60
