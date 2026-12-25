"""Статический контракт двери (S54/feat-031, R8): envoy.yaml, compose, Dockerfile.

Без Docker: разбираем YAML и сверяем инварианты, которые не поймает живой тест
(матрица маршрутов, default-deny jwt, таймауты, список стирания). Живой путь —
`src/tests/integration/test_gateway.py` (skip без профиля gateway).
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml
from pydantic import SecretStr

from text_to_sql_agent.config.settings import Settings

_REPO_ROOT = Path(__file__).resolve().parents[3]
_ENVOY_YAML = _REPO_ROOT / "infra" / "gateway" / "envoy.yaml"
_DOCKERFILE = _REPO_ROOT / "infra" / "gateway" / "Dockerfile"
_COMPOSE_YAML = _REPO_ROOT / "docker-compose.yml"
_OPENAPI = _REPO_ROOT / "docs" / "api" / "agent-api-v1.openapi.yaml"

# Allow-list маршрутизации (R9): всё остальное — 404.
_EXPECTED_ROUTES = {
    ("path", "/auth/login"),
    ("path", "/auth/logout"),
    ("path", "/auth/dev"),
    ("path", "/login"),
    ("path", "/"),
    ("prefix", "/_nicegui_ws/"),
    ("prefix", "/_nicegui/"),
    ("path_separated_prefix", "/api/ask"),
    ("path", "/admin"),
    ("path_separated_prefix", "/api/admin"),
    ("path_separated_prefix", "/auth/admin"),
    ("path", "/metrics"),
    ("path", "/livez"),
    ("path", "/readyz"),
    ("path", "/auth/jwks.json"),
    ("path", "/auth/livez"),
}
_NOT_EXPOSED = {
    ("path", "/metrics"),
    ("path", "/livez"),
    ("path", "/readyz"),
    ("path", "/auth/jwks.json"),
    ("path", "/auth/livez"),
}
# Маршрут → кластер (перепутанный upstream тест матрицы обязан ловить).
_EXPECTED_CLUSTERS = {
    ("path", "/auth/login"): "auth",
    ("path", "/auth/logout"): "frontend",
    ("path", "/auth/dev"): "frontend",
    ("path", "/login"): "frontend",
    ("path", "/"): "frontend",
    ("prefix", "/_nicegui_ws/"): "frontend",
    ("prefix", "/_nicegui/"): "frontend",
    ("path_separated_prefix", "/api/ask"): "agent_api",
    ("path", "/admin"): "frontend",
    ("path_separated_prefix", "/api/admin"): "agent_api",
    ("path_separated_prefix", "/auth/admin"): "auth",
}
# R4: стираемые identity-заголовки и служебные, которые трогать нельзя.
_STRIPPED = {
    "x-user-id",
    "x-authenticated-user",
    "x-auth-request-user",
    "x-remote-user",
    "x-forwarded-user",
    "x-auth-user",
    "remote-user",
    "x-original-url",
    "x-rewrite-url",
}
_SERVICE_HEADERS = {
    "x-forwarded-for",
    "cookie",
    "authorization",
    "content-type",
    "accept",
    "last-event-id",
    "upgrade",
    "connection",
    "origin",
    "x-forwarded-proto",
}
# R5: 120 s > fsm_deadline_s (90); heartbeat 15 s → idle 300 s.
_API_ROUTE_TIMEOUT_S = 120
_STREAM_IDLE_TIMEOUT_S = 300


def _envoy() -> dict:
    return yaml.safe_load(_ENVOY_YAML.read_text(encoding="utf-8"))


def _compose() -> dict:
    return yaml.safe_load(_COMPOSE_YAML.read_text(encoding="utf-8"))


def _env_resolved(raw: str) -> str:
    """`${VAR:-default}` так, как его разрешает docker compose: env важнее дефолта."""
    match = re.fullmatch(r"\$\{([A-Z_]+):-(.*)\}", raw)
    if match is None:
        return raw
    return os.getenv(match.group(1), match.group(2))


def _render_envoy() -> dict:
    """Шаблон + окружение envoy из compose — то, что увидит Envoy после entrypoint."""
    text = _ENVOY_YAML.read_text(encoding="utf-8")
    env = _compose()["services"]["envoy"]["environment"]
    for key in ("AUTH_JWT_ISSUER", "AUTH_JWT_AUDIENCE", "AUTH_COOKIE_NAME"):
        text = text.replace("${" + key + "}", _env_resolved(env[key]))
    assert "${" not in text, "в envoy.yaml остались неразрешённые плейсхолдеры"
    return yaml.safe_load(text)


def _hcm(envoy: dict | None = None) -> dict:
    envoy = envoy or _envoy()
    return envoy["static_resources"]["listeners"][0]["filter_chains"][0]["filters"][0][
        "typed_config"
    ]


def _routes(envoy: dict | None = None) -> dict[tuple[str, str], dict]:
    routes = _hcm(envoy)["route_config"]["virtual_hosts"][0]["routes"]
    result: dict[tuple[str, str], dict] = {}
    for route in routes:
        match = route["match"]
        for field in ("path", "prefix", "path_separated_prefix"):
            if field in match:
                result[(field, match[field])] = route
                break
    return result


def _jwt_provider(envoy: dict | None = None) -> dict:
    hcm = _hcm(envoy)
    jwt_filter = next(
        item for item in hcm["http_filters"] if item["name"] == "envoy.filters.http.jwt_authn"
    )
    return jwt_filter["typed_config"]["providers"]["auth_service"]


def _settings(tmp_path: Path) -> Settings:
    return Settings(
        _env_file=None,  # type: ignore[call-arg]
        llm_api_key=SecretStr("sk-test"),
        model_cheap="cheap",
        model_mid="mid",
        model_strong="strong",
        budget_per_request_rub=2.0,
        model_cheap_price_in=0.0,
        model_cheap_price_out=0.0,
        model_mid_price_in=0.0,
        model_mid_price_out=0.0,
        model_strong_price_in=0.0,
        model_strong_price_out=0.0,
        embedding_model="embed-1",
        postgres_dsn=SecretStr("postgresql://u:p@127.0.0.1:5432/control"),
        business_postgres_dsn=SecretStr("postgresql://u:p@127.0.0.1:5433/business"),
        agent_ro_dsn=SecretStr("postgresql://u:p@127.0.0.1:5433/business"),
        agent_trace_dsn=SecretStr("postgresql://u:p@127.0.0.1:5432/control"),
        valkey_url="redis://127.0.0.1:6379/0",
        neo4j_uri="bolt://127.0.0.1:7687",
        neo4j_user="neo4j",
        neo4j_password=SecretStr("neo4j-dev-password"),
        agent_ro_password=SecretStr("agent_ro"),
        agent_planner_password=SecretStr("agent_planner"),
        agent_trace_password=SecretStr("agent_trace"),
        registry_writer_password=SecretStr("registry_writer"),
        trace_jsonl_path=tmp_path / "trace.jsonl",
    )


def test_route_matrix_is_allow_list() -> None:
    assert set(_routes()) == _EXPECTED_ROUTES
    for key, cluster in _EXPECTED_CLUSTERS.items():
        assert _routes()[key]["route"]["cluster"] == cluster, key


def test_no_catch_all_api_route_exposes_internal_endpoints() -> None:
    """R6: `/api/*` не общий прокси — иначе /api/metrics дошёл бы до /metrics."""
    assert ("prefix", "/api/") not in _routes()
    route = _routes()[("path_separated_prefix", "/api/ask")]["route"]
    assert route["prefix_rewrite"] == "/ask"


def test_access_log_path_has_no_query_string() -> None:
    """R5: в query может быть access_token — log только query-free путь."""
    json_format = _hcm()["access_log"][0]["typed_config"]["log_format"]["json_format"]
    assert json_format["path"] == "%PATH(NQ)%"
    # Проверяем значения целиком: %REQ(COOKIE)%/%REQ(AUTHORIZATION)% тоже утёк бы.
    rendered = str(json_format).lower()
    assert "%req(:path)%" not in rendered
    assert "cookie" not in rendered and "authorization" not in rendered


def test_non_exposed_paths_return_404_without_upstream() -> None:
    routes = _routes()
    for key in _NOT_EXPOSED:
        route = routes[key]
        assert "direct_response" in route, key
        assert route["direct_response"]["status"] == 404, key
        assert "route" not in route, key


def test_api_route_rewrites_prefix_and_has_long_timeout() -> None:
    route = _routes()[("path_separated_prefix", "/api/ask")]["route"]
    assert route["cluster"] == "agent_api"
    assert route["prefix_rewrite"] == "/ask"
    assert route["timeout"] == f"{_API_ROUTE_TIMEOUT_S}s"
    hcm = _hcm()
    assert hcm["stream_idle_timeout"] == f"{_STREAM_IDLE_TIMEOUT_S}s"


def test_admin_routes_contract() -> None:
    """S11025/ADR-015: /admin → frontend; /api/admin → agent_api (rewrite /admin);
    /auth/admin → auth без rewrite; jwt_authn обязателен для /api/admin и /auth/admin."""
    routes = _routes()
    assert routes[("path", "/admin")]["route"] == {"cluster": "frontend"}
    api_admin = routes[("path_separated_prefix", "/api/admin")]["route"]
    assert api_admin == {"cluster": "agent_api", "prefix_rewrite": "/admin"}
    auth_admin = routes[("path_separated_prefix", "/auth/admin")]["route"]
    assert auth_admin == {"cluster": "auth"}
    # /auth/* целиком наружу не открывается — только точечный /auth/admin.
    assert ("prefix", "/auth/") not in routes

    rules = _hcm(_render_envoy())["http_filters"]
    jwt_filter = next(item for item in rules if item["name"] == "envoy.filters.http.jwt_authn")
    required = {
        rule["match"]["path_separated_prefix"]
        for rule in jwt_filter["typed_config"]["rules"]
        if rule.get("requires", {}).get("provider_name") == "auth_service"
    }
    assert {"/api/ask", "/api/admin", "/auth/admin"} <= required


def test_websocket_route_has_no_route_timeout() -> None:
    route = _routes()[("prefix", "/_nicegui_ws/")]["route"]
    assert route["cluster"] == "frontend"
    assert route["timeout"] == "0s"
    assert route["upgrade_configs"] == [{"upgrade_type": "websocket"}]


def test_jwt_is_required_for_api_and_only_from_cookie(tmp_path) -> None:
    settings = _settings(tmp_path)
    rendered = _render_envoy()
    provider = _jwt_provider(rendered)
    # Entrypoint рендерит значения из того же окружения, что auth/agent-api:
    # после рендера они обязаны совпасть с Settings (источник истины).
    assert provider["issuer"] == settings.auth_jwt_issuer
    assert provider["audiences"] == [settings.auth_jwt_audience]
    assert provider["from_cookies"] == [settings.auth_cookie_name]
    # Дефолтные источники Envoy добавляет только при пустых ВСЕХ трёх полях
    # (extractor.cc v1.39.6): заданный cookie-источник их уже выключает.
    assert "from_headers" not in provider
    assert "from_params" not in provider
    assert "local_jwks" not in provider
    assert "fail_open" not in provider["remote_jwks"]
    assert provider["remote_jwks"]["http_uri"]["cluster"] == "auth"
    assert provider["remote_jwks"]["http_uri"]["uri"].endswith("/auth/jwks.json")
    assert provider["remote_jwks"]["cache_duration"] == "300s"

    hcm = _hcm(rendered)
    jwt_filter = next(
        item for item in hcm["http_filters"] if item["name"] == "envoy.filters.http.jwt_authn"
    )
    rules = jwt_filter["typed_config"]["rules"]
    assert rules == [
        {
            "match": {"path_separated_prefix": "/api/ask"},
            "requires": {"provider_name": "auth_service"},
        },
        {
            "match": {"path_separated_prefix": "/api/admin"},
            "requires": {"provider_name": "auth_service"},
        },
        {
            "match": {"path_separated_prefix": "/auth/admin"},
            "requires": {"provider_name": "auth_service"},
        },
    ]
    # Default-deny: единственный маршрут к agent-api покрыт правилом.
    assert _routes()[("path_separated_prefix", "/api/ask")]["match"] == {
        "path_separated_prefix": "/api/ask"
    }


def test_compose_env_values_render_into_gateway() -> None:
    """Один источник истины: compose передаёт AUTH_* — entrypoint рендерит шаблон."""
    envoy_service = _compose()["services"]["envoy"]
    # sh-префикс: bind-mount сохраняет 100644, прямой exec скрипта на Linux невозможен.
    assert envoy_service["entrypoint"][0] in {"/bin/sh", "sh"}
    assert envoy_service["entrypoint"][-1] == "/usr/local/bin/gateway-entrypoint.sh"
    assert "/tmp/envoy.yaml" in " ".join(envoy_service["healthcheck"]["test"])
    assert set(envoy_service["environment"]) == {
        "AUTH_JWT_ISSUER",
        "AUTH_JWT_AUDIENCE",
        "AUTH_COOKIE_NAME",
    }
    template = _ENVOY_YAML.read_text(encoding="utf-8")
    for name in envoy_service["environment"]:
        assert "${" + name + "}" in template, f"{name} не рендерится из окружения"


def test_gateway_entrypoint_renders_and_rejects_unsafe_values(tmp_path: Path) -> None:
    """Реальный скрипт: подстановка значений и защита sed от инъекции (не только YAML)."""
    sh = shutil.which("sh")
    if sh is None:
        pytest.skip("POSIX sh недоступен на этой платформе")
    script = _REPO_ROOT / "infra" / "gateway" / "docker-entrypoint.sh"
    template = tmp_path / "envoy.yaml"
    template.write_text(
        'issuer: "${AUTH_JWT_ISSUER}"\n'
        'audiences: ["${AUTH_JWT_AUDIENCE}"]\n'
        'from_cookies: ["${AUTH_COOKIE_NAME}"]\n',
        encoding="utf-8",
    )
    rendered = tmp_path / "rendered.yaml"
    base_env = {
        **os.environ,
        "AUTH_JWT_ISSUER": "custom-issuer",
        "AUTH_JWT_AUDIENCE": "custom-aud",
        "AUTH_COOKIE_NAME": "custom_cookie",
        "ENVOY_TEMPLATE_PATH": str(template),
        "ENVOY_RENDERED_PATH": str(rendered),
        "ENVOY_RENDER_ONLY": "1",
    }
    result = subprocess.run(
        [sh, str(script)], env=base_env, capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr
    text = rendered.read_text(encoding="utf-8")
    assert "custom-issuer" in text
    assert "custom-aud" in text
    assert "custom_cookie" in text
    assert "${" not in text

    for unsafe in ("evil|value", "x&y", ""):
        result = subprocess.run(
            [sh, str(script)],
            env={**base_env, "AUTH_JWT_ISSUER": unsafe},
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 1
        assert "AUTH_JWT_ISSUER" in result.stderr
        if unsafe:
            assert unsafe not in result.stderr  # значение не эхоится в лог


def test_identity_headers_are_stripped_and_service_headers_untouched() -> None:
    stripped = set(_hcm()["route_config"]["request_headers_to_remove"])
    assert stripped == _STRIPPED
    assert stripped & _SERVICE_HEADERS == set()
    assert not any(name.startswith("sec-websocket-") for name in stripped)


def test_compose_publishes_only_envoy_on_loopback() -> None:
    compose = yaml.safe_load(_COMPOSE_YAML.read_text(encoding="utf-8"))
    services = compose["services"]
    for name in ("frontend", "auth", "agent-api"):
        assert "ports" not in services[name], f"{name} не должен публиковаться"
        assert "gateway" in services[name]["profiles"]

    envoy = services["envoy"]
    ports = envoy["ports"]
    assert len(ports) == 1
    assert ports[0].startswith("127.0.0.1:")
    assert ":9901" not in ports[0]  # admin не публикуется
    assert envoy["image"] == "envoyproxy/envoy:v1.39.6"


def test_compose_networks_and_xff_trust() -> None:
    compose = yaml.safe_load(_COMPOSE_YAML.read_text(encoding="utf-8"))
    services = compose["services"]
    assert set(services["envoy"]["networks"]) == {"internal", "edge"}
    assert set(services["frontend"]["networks"]) == {"internal"}
    assert set(services["auth"]["networks"]) == {"internal", "default"}
    assert set(services["agent-api"]["networks"]) == {"internal", "default", "telemetry"}

    internal_ip = services["envoy"]["networks"]["internal"]["ipv4_address"]
    assert services["auth"]["environment"]["FORWARDED_ALLOW_IPS"] == internal_ip
    assert (
        compose["networks"]["internal"]["ipam"]["config"][0]["subnet"]
        == internal_ip.rsplit(".", 1)[0] + ".0/24"
    )
    # Bind 0.0.0.0 в контейнере — только явным флагом S54/R1a.
    assert services["auth"]["environment"]["SERVICE_BIND_PRIVATE_NET"] == "true"
    assert services["auth"]["environment"]["AUTH_PROVIDER"] == "jwt"
    assert services["frontend"]["environment"]["FRONTEND_LOGIN_MODE"] == "auth"


def test_compose_embedding_endpoint_is_independent_of_llm_endpoint() -> None:
    """Облачный LLM не обязан быть эмбеддером: у контейнеров свой URL эмбеддера.

    Раньше EMBEDDING_BASE_URL наследовал GATEWAY_LLM_BASE_URL (облачный шлюз) —
    при локальном bge-m3 приходилось подменять compose через /tmp override.
    """
    env = _compose()["services"]["agent-api"]["environment"]
    assert env["EMBEDDING_BASE_URL"] == (
        "${GATEWAY_EMBEDDING_BASE_URL:-http://host.docker.internal:1234/v1}"
    )
    assert "GATEWAY_LLM_BASE_URL" not in str(env["EMBEDDING_BASE_URL"])


def test_compose_requires_embedding_model_setting() -> None:
    # Контейнеры получают ту же настраиваемую модель из .env; без неё compose падает
    env = _compose()["services"]["agent-api"]["environment"]
    assert env["EMBEDDING_MODEL"] == "${EMBEDDING_MODEL:?EMBEDDING_MODEL не задан в .env}"


def test_images_are_pinned() -> None:
    dockerfile = _DOCKERFILE.read_text(encoding="utf-8")
    base = re.search(r"^FROM\s+(\S+)$", dockerfile, re.MULTILINE)
    assert base is not None
    assert base.group(1) == "ghcr.io/astral-sh/uv:0.11.24-python3.13-trixie-slim"
    assert ":latest" not in dockerfile
    assert ":latest" not in _ENVOY_YAML.read_text(encoding="utf-8")


def test_apps_never_read_identity_headers() -> None:
    """R10: identity — только из проверенного токена; заголовки клиента не читаются."""
    apps_dir = _REPO_ROOT / "src" / "apps"
    forbidden = {
        "x-user-id",
        "x-authenticated-user",
        "x-auth-request-user",
        "x-remote-user",
        "x-forwarded-user",
        "x-auth-user",
        "remote-user",
    }
    for path in apps_dir.glob("*.py"):
        text = path.read_text(encoding="utf-8").lower()
        for header in forbidden:
            assert header not in text, f"{path.name} читает identity-заголовок {header}"

    admin_common = (apps_dir / "admin_common.py").read_text(encoding="utf-8").lower()
    agent_api = (apps_dir / "agent_api.py").read_text(encoding="utf-8").lower()
    assert 'request.headers.get("authorization"' in admin_common
    assert "verified_user_from_request" in agent_api


def test_openapi_security_schemes_are_defined() -> None:
    """cookieAuth из security обязан быть объявлен в securitySchemes."""
    spec = yaml.safe_load(_OPENAPI.read_text(encoding="utf-8"))
    schemes = spec["components"]["securitySchemes"]
    for requirement in spec["security"]:
        for name in requirement:
            assert name in schemes, f"схема {name} не объявлена"
    assert schemes["cookieAuth"] == {
        "type": "apiKey",
        "in": "cookie",
        "name": "auth_token",
        "description": schemes["cookieAuth"]["description"],
    }
