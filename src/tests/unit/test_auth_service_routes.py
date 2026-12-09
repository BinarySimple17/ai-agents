"""Юнит-тесты HTTP-маршрутов сервиса auth (S53/feat-030).

Проверяются снаружи: cookie с верной парой получает атрибуты HttpOnly/
SameSite=Lax/Max-Age; неверная пара и неизвестное имя дают ОДИН И ТОТ ЖЕ отказ
(BL-047 п.3); перебор — 429 + Retry-After (R4: отдельные бакеты по адресу и по
логину). Сервис входа подменён стабом: БД и хэши — unit теста логики и
интеграционный тест.
"""

import inspect
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from apps.auth_service import MAX_PASSWORD_CHARS, MAX_USERNAME_CHARS, create_app
from text_to_sql_agent.composition.auth_runtime import AuthRuntime
from text_to_sql_agent.config.settings import Settings
from text_to_sql_agent.infrastructure.guardrails.rate_limiter import UserRateLimiter

_LOGIN = "/auth/login"
_COOKIE = "auth_token"
_TTL_S = 3600
_USER = "u_analyst"
_PASSWORD = "correct-password"
_TOKEN = "signed.jwt.token"


class _StubAuthService:
    """Подмена AuthService: пара логин/пароль → токен, иначе отказ."""

    def authenticate(self, user_id: str, password: str) -> str | None:
        if user_id == _USER and password == _PASSWORD:
            return _TOKEN
        return None

    def jwks(self) -> dict[str, object]:
        return {"keys": [{"kid": "auth-1", "kty": "RSA"}]}


def _settings(tmp_path: Path, **overrides: object) -> Settings:
    values: dict[str, object] = {
        "_env_file": None,
        "llm_api_key": SecretStr("sk-test"),
        "model_cheap": "cheap",
        "model_mid": "mid",
        "model_strong": "strong",
        "budget_per_request_rub": 2.0,
        "model_cheap_price_in": 0.0,
        "model_cheap_price_out": 0.0,
        "model_mid_price_in": 0.0,
        "model_mid_price_out": 0.0,
        "model_strong_price_in": 0.0,
        "model_strong_price_out": 0.0,
        "embedding_model": "embed-1",
        "postgres_dsn": SecretStr("postgresql://postgres:p@127.0.0.1:5432/db"),
        # S86: фикстура — co-located; топология явно (дефолт приложения — split).
        "db_topology": "single",
        "agent_ro_dsn": SecretStr("postgresql://agent_ro:p@127.0.0.1:5432/db"),
        "agent_planner_dsn": SecretStr("postgresql://agent_planner:p@127.0.0.1:5432/db"),
        "agent_trace_dsn": SecretStr("postgresql://agent_trace:p@127.0.0.1:5432/db"),
        "agent_analytics_dsn": SecretStr(""),
        "auth_owner_dsn": SecretStr("postgresql://auth_owner:p@127.0.0.1:5432/db"),
        "registry_writer_dsn": SecretStr(""),
        "valkey_url": "redis://127.0.0.1:6379/0",
        "neo4j_uri": "bolt://127.0.0.1:7687",
        "neo4j_user": "neo4j",
        "neo4j_password": SecretStr("neo4j-dev-password"),
        "agent_ro_password": SecretStr("agent_ro"),
        "agent_planner_password": SecretStr("agent_planner"),
        "agent_trace_password": SecretStr("agent_trace"),
        "registry_writer_password": SecretStr("registry_writer"),
        "auth_owner_password": SecretStr("auth_owner"),
        "agent_dev_tokens": SecretStr(""),
        "trace_jsonl_path": tmp_path / "trace-auth.jsonl",
        "auth_token_ttl_s": _TTL_S,
    }
    values.update(overrides)
    return Settings(**values)  # type: ignore[arg-type]


def _runtime(
    tmp_path: Path,
    *,
    ip_per_minute: int = 20,
    login_per_minute: int = 5,
    **settings_overrides: object,
) -> AuthRuntime:
    return AuthRuntime(
        settings=_settings(tmp_path, **settings_overrides),
        service=_StubAuthService(),  # type: ignore[arg-type]
        ip_limiter=UserRateLimiter(per_minute=ip_per_minute),
        login_limiter=UserRateLimiter(per_minute=login_per_minute),
    )


def _login(client: TestClient, user: str = _USER, password: str = _PASSWORD):
    # Без follow_redirects: проверяем сам отказ/успех и заголовки, не страницу.
    return client.post(
        _LOGIN, data={"username": user, "password": password}, follow_redirects=False
    )


def test_valid_pair_sets_hardened_cookie(tmp_path) -> None:
    with TestClient(create_app(runtime=_runtime(tmp_path))) as client:
        response = _login(client)
    assert response.status_code == 303
    assert response.headers["location"] == "/"
    cookie = response.headers["set-cookie"]
    assert f"{_COOKIE}={_TOKEN}" in cookie
    assert "HttpOnly" in cookie
    assert "SameSite=lax" in cookie
    assert f"Max-Age={_TTL_S}" in cookie
    assert "Path=/" in cookie


def test_wrong_password_and_unknown_user_share_one_refusal(tmp_path) -> None:
    with TestClient(create_app(runtime=_runtime(tmp_path))) as client:
        wrong_password = _login(client, password="wrong")
        unknown_user = _login(client, user="u_nobody", password=_PASSWORD)
    for response in (wrong_password, unknown_user):
        assert response.status_code == 303
        assert response.headers["location"] == "/login?error=invalid"
        assert "set-cookie" not in response.headers


def test_login_brute_force_is_rate_limited(tmp_path) -> None:
    # Ёмкость бакета логина — 1: первый вход проходит, второй — 429.
    with TestClient(create_app(runtime=_runtime(tmp_path, login_per_minute=1))) as client:
        first = _login(client, password="wrong")
        second = _login(client, password="wrong")
    assert first.status_code == 303
    assert second.status_code == 429
    assert int(second.headers["retry-after"]) >= 1


def test_ip_bucket_limits_many_names(tmp_path) -> None:
    # Ёмкость бакета адреса — 1: второй логин с другого имени тоже 429.
    with TestClient(create_app(runtime=_runtime(tmp_path, ip_per_minute=1))) as client:
        first = _login(client, user="u_one", password="x")
        second = _login(client, user="u_two", password="x")
    assert first.status_code == 303
    assert second.status_code == 429


def test_jwks_exposes_public_key(tmp_path) -> None:
    with TestClient(create_app(runtime=_runtime(tmp_path))) as client:
        response = client.get("/auth/jwks.json")
    assert response.status_code == 200
    assert response.json()["keys"][0]["kid"] == "auth-1"


def test_livez(tmp_path) -> None:
    with TestClient(create_app(runtime=_runtime(tmp_path))) as client:
        response = client.get("/auth/livez")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_empty_auth_owner_dsn_is_refused(tmp_path) -> None:
    """R1 canon-check S72: пусто ⇒ сервис auth не стартует (проверка по DSN)."""
    settings = _settings(tmp_path, auth_owner_dsn=SecretStr(""))
    with pytest.raises(ValueError, match="AUTH_OWNER_DSN"):
        AuthRuntime.build(settings)


def test_non_loopback_bind_is_refused(tmp_path) -> None:
    runtime = AuthRuntime(
        settings=_settings(tmp_path, auth_host="0.0.0.0"),
        service=_StubAuthService(),  # type: ignore[arg-type]
        ip_limiter=UserRateLimiter(per_minute=20),
        login_limiter=UserRateLimiter(per_minute=5),
    )
    with pytest.raises(ValueError, match="loopback"):
        AuthRuntime.build(runtime.settings)


def test_non_loopback_bind_allowed_only_with_private_net_flag(tmp_path) -> None:
    """S54/R1a: 0.0.0.0 разрешён только явным флагом (compose internal, без публикации)."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    key_path = tmp_path / "auth-jwt.pem"
    key_path.write_bytes(
        key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        )
    )
    settings = _settings(
        tmp_path,
        auth_host="0.0.0.0",
        service_bind_private_net=True,
        auth_jwt_private_key_path=key_path,
    )
    runtime = AuthRuntime.build(settings)
    assert runtime.settings.auth_host == "0.0.0.0"


def test_login_handler_runs_off_the_event_loop(tmp_path) -> None:
    """I-2 ревью: argon2/psycopg не блокируют loop — handler синхронный (threadpool)."""
    app = create_app(runtime=_runtime(tmp_path))
    route = next(route for route in app.routes if getattr(route, "path", "") == _LOGIN)
    assert not inspect.iscoroutinefunction(route.endpoint)


def test_oversized_username_is_rejected(tmp_path) -> None:
    """I-3 ревью: длина логина ограничена до попадания в бакет/БД."""
    with TestClient(create_app(runtime=_runtime(tmp_path))) as client:
        response = client.post(
            _LOGIN,
            data={"username": "u" * (MAX_USERNAME_CHARS + 1), "password": "pw"},
            follow_redirects=False,
        )
    assert response.status_code == 422


def test_oversized_password_is_not_echoed(tmp_path) -> None:
    """422 без эха credential: pydantic `input` не должен вернуть пароль."""
    secret = "S3cr3t-" + "x" * MAX_PASSWORD_CHARS
    with TestClient(create_app(runtime=_runtime(tmp_path))) as client:
        response = client.post(
            _LOGIN,
            data={"username": _USER, "password": secret},
            follow_redirects=False,
        )
    assert response.status_code == 422
    assert secret not in response.text
    assert "input" not in response.json()


def test_secure_cookie_is_configurable(tmp_path) -> None:
    """Прод/стенд за TLS (S54): Secure — настройка, не литерал."""
    runtime = _runtime(tmp_path, auth_cookie_secure=True)
    with TestClient(create_app(runtime=runtime)) as client:
        response = _login(client)
    assert "Secure" in response.headers["set-cookie"]


def test_build_wires_bounded_login_buckets(tmp_path) -> None:
    """I-3 ревью: проводка max_buckets в build — security-инвариант памяти."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    from text_to_sql_agent.composition.auth_runtime import LOGIN_BUCKET_CAPACITY

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    private_path = tmp_path / "auth-jwt.pem"
    private_path.write_bytes(
        key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        )
    )
    settings = _settings(
        tmp_path,
        auth_jwt_private_key_path=private_path,
        auth_demo_users=SecretStr(""),  # без демо-паролей — БД не нужна
    )
    runtime = AuthRuntime.build(settings)
    assert runtime.login_limiter._max_buckets == LOGIN_BUCKET_CAPACITY  # noqa: SLF001
