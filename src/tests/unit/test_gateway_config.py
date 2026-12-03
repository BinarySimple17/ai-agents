"""Статический контракт двери (S54/feat-031, R8): envoy.yaml, compose, Dockerfile.

Без Docker: разбираем YAML и сверяем инварианты, которые не поймает живой тест
(матрица маршрутов, default-deny jwt, таймауты, список стирания). Живой путь —
`src/tests/integration/test_gateway.py` (skip без профиля gateway).
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml
from pydantic import SecretStr

from text_to_sql_agent.config.settings import Settings

_REPO_ROOT = Path(__file__).resolve().parents[3]
_ENVOY_YAML = _REPO_ROOT / "infra" / "gateway" / "envoy.yaml"
_DOCKERFILE = _REPO_ROOT / "infra" / "gateway" / "Dockerfile"
_COMPOSE_YAML = _REPO_ROOT / "docker-compose.yml"

# Allow-list маршрутизации (R9): всё остальное — 404.
_EXPECTED_ROUTES = {
    ("path", "/auth/login"),
    ("path", "/auth/logout"),
    ("path", "/auth/dev"),
    ("path", "/login"),
    ("path", "/"),
    ("prefix", "/_nicegui_ws/"),
    ("prefix", "/_nicegui/"),
    ("prefix", "/api/"),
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


def _hcm() -> dict:
    envoy = _envoy()
    return envoy["static_resources"]["listeners"][0]["filter_chains"][0]["filters"][0][
        "typed_config"
    ]


def _routes() -> dict[tuple[str, str], dict]:
    routes = _hcm()["route_config"]["virtual_hosts"][0]["routes"]
    result: dict[tuple[str, str], dict] = {}
    for route in routes:
        match = route["match"]
        key = ("path", match["path"]) if "path" in match else ("prefix", match["prefix"])
        result[key] = route
    return result


def _jwt_provider() -> dict:
    hcm = _hcm()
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
        postgres_dsn=SecretStr("postgresql://u:p@127.0.0.1:5432/db"),
        agent_ro_dsn=SecretStr("postgresql://u:p@127.0.0.1:5432/db"),
        agent_trace_dsn=SecretStr("postgresql://u:p@127.0.0.1:5432/db"),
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


def test_non_exposed_paths_return_404_without_upstream() -> None:
    routes = _routes()
    for key in _NOT_EXPOSED:
        route = routes[key]
        assert "direct_response" in route, key
        assert route["direct_response"]["status"] == 404, key
        assert "route" not in route, key


def test_api_route_rewrites_prefix_and_has_long_timeout() -> None:
    route = _routes()[("prefix", "/api/")]["route"]
    assert route["cluster"] == "agent_api"
    assert route["prefix_rewrite"] == "/"
    assert route["timeout"] == f"{_API_ROUTE_TIMEOUT_S}s"
    hcm = _hcm()
    assert hcm["stream_idle_timeout"] == f"{_STREAM_IDLE_TIMEOUT_S}s"


def test_websocket_route_has_no_route_timeout() -> None:
    route = _routes()[("prefix", "/_nicegui_ws/")]["route"]
    assert route["cluster"] == "frontend"
    assert route["timeout"] == "0s"
    assert route["upgrade_configs"] == [{"upgrade_type": "websocket"}]


def test_jwt_is_required_for_api_and_only_from_cookie(tmp_path) -> None:
    settings = _settings(tmp_path)
    provider = _jwt_provider()
    assert provider["from_cookies"] == [settings.auth_cookie_name]
    # Пустышка в from_headers выключает дефолтные источники Bearer/?access_token.
    assert provider["from_headers"], "from_headers пуст — дефолтные источники активны"
    assert "local_jwks" not in provider
    assert "fail_open" not in provider["remote_jwks"]
    assert provider["remote_jwks"]["http_uri"]["cluster"] == "auth"
    assert provider["remote_jwks"]["http_uri"]["uri"].endswith("/auth/jwks.json")
    assert provider["remote_jwks"]["cache_duration"] == "300s"
    assert provider["issuer"] == settings.auth_jwt_issuer
    assert provider["audiences"] == [settings.auth_jwt_audience]

    hcm = _hcm()
    jwt_filter = next(
        item for item in hcm["http_filters"] if item["name"] == "envoy.filters.http.jwt_authn"
    )
    rules = jwt_filter["typed_config"]["rules"]
    assert rules == [{"match": {"prefix": "/api/"}, "requires": {"provider_name": "auth_service"}}]
    # Default-deny: единственный маршрут к agent-api покрыт правилом.
    assert _routes()[("prefix", "/api/")]["match"] == {"prefix": "/api/"}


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

    agent_api = (apps_dir / "agent_api.py").read_text(encoding="utf-8").lower()
    assert 'request.headers.get("authorization"' in agent_api
