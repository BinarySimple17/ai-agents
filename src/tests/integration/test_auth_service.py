"""Интеграционные тесты контура входа (S53/feat-030): auth → agent-api, живая БД.

Сценарий BL-047 этапа 3: вход по паролю выдаёт подписанный JWT в cookie; агент
принимает токен под identity пользователя (Bearer); подделанный токен — 401
ДО запуска графа (счётчик скриптового clarify не растёт, инвариант S05).
Ключи — эфемерные в `tmp_path` (`.secrets/` тесты не трогают); демо-пароль —
из `.env` (`AUTH_DEMO_USERS`), сид идемпотентный. Без инфры — skip (conftest).
"""

import os
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from pydantic import SecretStr

from apps.agent_api import create_app as create_agent_api
from apps.auth_service import create_app as create_auth_service
from tests.integration._legacy_v5 import build_legacy_v5_container as build_container
from text_to_sql_agent.application.services.clarify_service import (
    ClarifyOutcome,
    ClarifyResult,
)
from text_to_sql_agent.composition.auth_runtime import AuthRuntime
from text_to_sql_agent.composition.runtime import AppRuntime
from text_to_sql_agent.config.settings import Settings
from text_to_sql_agent.infrastructure.auth.service import AuthService
from text_to_sql_agent.infrastructure.guardrails.rate_limiter import UserRateLimiter
from text_to_sql_agent.infrastructure.observability.sse_sink_tracer import SseSinkTracer

_QUESTION = "Заказы за какой период?"
_CLARIFY_QUESTION = "Заказы за какой период?"
_DEMO_USER = "u_analyst"


class _ScriptedClarify:
    """Счётчик вызовов: после 401 в agent-api он обязан остаться нулевым."""

    def __init__(self) -> None:
        self.classifications = 0

    def clarify(
        self, question: str, *, ctx: object, permissions: object, **_kwargs: object
    ) -> ClarifyResult:
        self.classifications += 1
        return ClarifyResult(outcome=ClarifyOutcome.CLARIFY, question=_CLARIFY_QUESTION)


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
            sql="SELECT count(*) FROM orders",
        )


class _ScriptedInterpret:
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


def _write_keypair(tmp_path: Path) -> Path:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    (tmp_path / "auth-jwt.pem").write_bytes(
        key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        )
    )
    public_path = tmp_path / "auth-jwt.pub.pem"
    public_path.write_bytes(
        key.public_key().public_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PublicFormat.SubjectPublicKeyInfo,
        )
    )
    return public_path


def _settings(tmp_path: Path) -> Settings:
    auth_owner_password = os.getenv("AUTH_OWNER_PASSWORD", "")
    if not auth_owner_password:
        pytest.skip("AUTH_OWNER_PASSWORD не задан — скопируйте .env.example в .env")
    public_key_path = _write_keypair(tmp_path)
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
        auth_owner_password=SecretStr(auth_owner_password),
        auth_provider="jwt",
        auth_jwt_public_key_path=public_key_path,
        auth_demo_users=SecretStr(os.getenv("AUTH_DEMO_USERS", "")),
        agent_dev_tokens=SecretStr(""),
        trace_jsonl_path=tmp_path / "trace-auth-it.jsonl",
        trace_db_enabled=False,
        api_sse_heartbeat_s=100.0,
    )


@pytest.fixture()
def settings(tmp_path, postgres_available, valkey_available) -> Settings:
    return _settings(tmp_path)


@pytest.fixture()
def auth_client(settings: Settings, tmp_path: Path) -> TestClient:
    demo = settings.auth_demo_map
    if _DEMO_USER not in demo:
        pytest.skip("AUTH_DEMO_USERS: нет u_analyst — скопируйте .env.example в .env")
    private_key = (tmp_path / "auth-jwt.pem").read_bytes()
    service = AuthService(
        dsn=settings.auth_owner_dsn,
        private_key_pem=private_key,
        kid=settings.auth_jwt_kid,
        issuer=settings.auth_jwt_issuer,
        audience=settings.auth_jwt_audience,
        algorithm=settings.auth_jwt_algorithm,
        token_ttl_s=settings.auth_token_ttl_s,
    )
    service.seed_demo_users(demo)
    runtime = AuthRuntime(
        settings=settings,
        service=service,
        ip_limiter=UserRateLimiter(per_minute=settings.auth_login_rate_per_min_ip),
        login_limiter=UserRateLimiter(per_minute=settings.auth_login_rate_per_min_login),
    )
    with TestClient(create_auth_service(runtime=runtime)) as client:
        yield client


@pytest.fixture()
def agent_api(settings: Settings, business_available, schema_snapshot_seeded):
    service = _ScriptedClarify()
    sink = SseSinkTracer()
    container = build_container(
        settings,
        clarify_service=service,  # type: ignore[arg-type]
        plan_joins_service=_ScriptedPlanJoins(),  # type: ignore[arg-type]
        generate_sql_service=_ScriptedGenerateSql(),  # type: ignore[arg-type]
        interpret_service=_ScriptedInterpret(),  # type: ignore[arg-type]
        tracer_sink=sink,
    )
    runtime = AppRuntime.from_parts(settings, container, event_sink=sink)
    with TestClient(create_agent_api(runtime=runtime)) as client:
        yield client, service


def _login(auth_client: TestClient, password: str):
    return auth_client.post(
        "/auth/login",
        data={"username": _DEMO_USER, "password": password},
        follow_redirects=False,
    )


def _demo_password(settings: Settings) -> str:
    # Тот же парсер, что у сервиса: одно место (settings.auth_demo_map).
    password = settings.auth_demo_map.get(_DEMO_USER)
    if password is None:
        pytest.skip("AUTH_DEMO_USERS: нет u_analyst — скопируйте .env.example в .env")
    return password


def _token_from_cookie(response) -> str:
    cookie = response.headers["set-cookie"]
    prefix = "auth_token="
    start = cookie.index(prefix) + len(prefix)
    return cookie[start:].split(";", 1)[0]


def test_login_cookie_grants_access_to_agent_api(settings, auth_client, agent_api) -> None:
    client, _ = agent_api
    response = _login(auth_client, _demo_password(settings))
    assert response.status_code == 303
    token = _token_from_cookie(response)
    assert token.count(".") == 2  # структура JWT: header.payload.signature

    ask = client.post(
        "/ask",
        json={"question": _QUESTION},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert ask.status_code == 200
    assert "event:" in ask.text
    assert "unauthorized" not in ask.text


def test_forged_token_is_401_without_llm_call(settings, auth_client, agent_api) -> None:
    client, scripted = agent_api
    response = _login(auth_client, _demo_password(settings))
    token = _token_from_cookie(response)
    forged = token[:-4] + "AAAA"

    ask = client.post(
        "/ask",
        json={"question": _QUESTION},
        headers={"Authorization": f"Bearer {forged}"},
    )
    assert ask.status_code == 401
    assert scripted.classifications == 0, "граф не должен запускаться при отказе identity"


def test_token_from_another_key_is_401(agent_api) -> None:
    """Токен, подписанный чужим ключом того же iss/aud, — отказ (BL-047 п.4)."""
    import jwt

    client, scripted = agent_api
    foreign_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    from datetime import UTC, datetime, timedelta

    now = datetime.now(UTC)
    token = jwt.encode(
        {
            "sub": _DEMO_USER,
            "iss": "text-to-sql-auth",
            "aud": "agent-api",
            "iat": now,
            "exp": now + timedelta(hours=1),
        },
        foreign_key,
        algorithm="RS256",
    )
    ask = client.post(
        "/ask",
        json={"question": _QUESTION},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert ask.status_code == 401
    assert scripted.classifications == 0
