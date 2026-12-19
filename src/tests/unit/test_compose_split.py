"""Статический контракт split-инфраструктуры (S11001, ADR-013 v2).

Проверяет compose, `.env.example` и Makefile без Docker: два PostgreSQL-сервиса
(control + business), loopback-порты 5432/5433, DSN-карта x-app-env и синхронность
шаблона env. Живой подъём — Task 3 сессии (make infra-up).
"""

from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import urlsplit

import yaml

_REPO_ROOT = Path(__file__).resolve().parents[3]
_COMPOSE_YAML = _REPO_ROOT / "docker-compose.yml"
_ENV_EXAMPLE = _REPO_ROOT / ".env.example"
_MAKEFILE = _REPO_ROOT / "Makefile"


def _compose() -> dict:
    return yaml.safe_load(_COMPOSE_YAML.read_text(encoding="utf-8"))


def _env_example() -> dict[str, str]:
    values: dict[str, str] = {}
    for line in _ENV_EXAMPLE.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, _, value = stripped.partition("=")
        key = key.strip()
        assert key not in values, f".env.example: дубликат ключа {key}"
        values[key] = value.strip()
    return values


def _endpoint(dsn: str) -> tuple[str | None, int | None, str]:
    parts = urlsplit(dsn)
    return parts.hostname, parts.port, parts.path.lstrip("/")


def test_compose_has_control_and_business_postgres() -> None:
    services = _compose()["services"]
    control = services["postgres"]
    business = services["business-postgres"]

    assert control["image"] == "pgvector/pgvector:0.8.0-pg17"
    assert "127.0.0.1:5432:5432" in control["ports"]
    assert "profiles" not in control

    assert business["image"] == "postgres:17"
    assert business["container_name"] == "hw-text2sql-business-postgres"
    assert "127.0.0.1:${BUSINESS_POSTGRES_PORT:-5433}:5432" in business["ports"]
    assert "business_pgdata:/var/lib/postgresql/data" in business["volumes"]
    assert "profiles" not in business
    assert "pg_isready" in " ".join(business["healthcheck"]["test"])
    assert business["environment"]["POSTGRES_DB"] == "${BUSINESS_POSTGRES_DB:-business}"

    volumes = _compose()["volumes"]
    assert "pgdata" in volumes and "business_pgdata" in volumes


def test_compose_x_app_env_routes_dsn_by_plane() -> None:
    env = _compose()["services"]["agent-api"]["environment"]
    assert "business-postgres:5432" in env["BUSINESS_POSTGRES_DSN"]
    assert "business-postgres:5432" in env["AGENT_RO_DSN"]
    assert "BUSINESS_POSTGRES_PASSWORD:?" in env["BUSINESS_POSTGRES_DSN"]
    assert "@postgres:5432/${POSTGRES_DB:-agent}" in env["POSTGRES_DSN"]
    assert "@postgres:5432/${POSTGRES_DB:-agent}" in env["AGENT_TRACE_DSN"]
    assert "${BUSINESS_POSTGRES_DB:-business}" in env["AGENT_RO_DSN"]


def test_env_example_split_dsn_map() -> None:
    env = _env_example()
    for key in (
        "BUSINESS_POSTGRES_DB",
        "BUSINESS_POSTGRES_USER",
        "BUSINESS_POSTGRES_PASSWORD",
        "BUSINESS_POSTGRES_PORT",
        "BUSINESS_POSTGRES_DSN",
        "AGENT_RO_DSN",
        "POSTGRES_DSN",
        "AGENT_TRACE_DSN",
    ):
        assert key in env, f"нет {key} в .env.example"

    control_pg = _endpoint(env["POSTGRES_DSN"])
    control_trace = _endpoint(env["AGENT_TRACE_DSN"])
    business_owner = _endpoint(env["BUSINESS_POSTGRES_DSN"])
    business_ro = _endpoint(env["AGENT_RO_DSN"])

    assert control_pg == control_trace
    assert business_owner == business_ro
    assert (control_pg[0], control_pg[1]) != (business_owner[0], business_owner[1])
    assert business_owner[1] == int(env["BUSINESS_POSTGRES_PORT"])
    assert env["BUSINESS_POSTGRES_DSN"].startswith("postgresql://")
    assert env["AGENT_RO_DSN"].startswith("postgresql://")


def test_makefile_infra_up_checks_both_postgres() -> None:
    text = _MAKEFILE.read_text(encoding="utf-8")
    match = re.search(r"^infra-up:\n((?:\t.*\n)+)", text, re.MULTILINE)
    assert match is not None
    recipe = match.group(1)
    assert "--wait" in recipe
    assert "business-postgres" in recipe
    assert "business-postgres sh -c" in recipe
    # BL-100/п.3: проба берёт пользователя/БД из окружения контейнера
    # (docker compose → .env), а не из shell-дефолтов Makefile-рецепта.
    assert "postgres sh -c" in recipe
    assert "$$POSTGRES_USER" in recipe and "$$POSTGRES_DB" in recipe
    assert "$$BUSINESS_POSTGRES_USER" in recipe and "$$BUSINESS_POSTGRES_DB" in recipe
    assert "POSTGRES_USER:-postgres" not in recipe

    down = re.search(r"^infra-down:\n((?:\t.*\n)+)", text, re.MULTILINE)
    assert down is not None
    assert "docker compose" in down.group(1) and " down" in down.group(1)
