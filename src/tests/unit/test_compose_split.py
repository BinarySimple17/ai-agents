"""Split-топология compose (S75/BL-067 1.4, рулинги R2/R4): конфиг без Docker.

Проверяем: второй PG — vanilla `postgres:17` в профиле `split`, loopback-порт
5433, отдельный том и сеть `business` (только business-PG и agent-api);
контейнерные DSN передаются явными переменными `*_CONTAINER_DSN`, подстановки
паролей в строку DSN в `x-app-env` больше нет (R4).
"""

from pathlib import Path

import yaml

COMPOSE = Path(__file__).resolve().parents[3] / "docker-compose.yml"
CI_WORKFLOW = Path(__file__).resolve().parents[3] / ".github" / "workflows" / "ci.yml"


def _compose() -> dict:
    return yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))


def test_business_pg_service_is_split_profile_vanilla() -> None:
    service = _compose()["services"]["business-postgres"]
    assert service["profiles"] == ["split"]
    assert service["image"] == "postgres:17"  # vanilla: pgvector только control
    assert service["container_name"] == "hw-text2sql-business-postgres"
    assert service["ports"] == ["127.0.0.1:${BUSINESS_POSTGRES_PORT:-5433}:5432"]
    assert service["volumes"] == ["business_pgdata:/var/lib/postgresql/data"]
    assert set(service["networks"]) == {"business"}


def test_business_network_is_isolated() -> None:
    services = _compose()["services"]
    assert services["business-postgres"]["networks"] == ["business"]
    assert "business" in services["agent-api"]["networks"]
    for service in ("auth", "frontend", "envoy"):
        assert "business" not in services[service]["networks"], (
            f"{service} не должен быть клиентом business-сети (security §5)"
        )


def test_container_dsns_are_explicit_not_password_substitution() -> None:
    """R4: сервисы получают готовые `*_CONTAINER_DSN`, пароль в DSN не подставляется."""
    services = _compose()["services"]
    app_env = services["agent-api"]["environment"]
    dsn_keys = (
        "POSTGRES_DSN",
        "AGENT_RO_DSN",
        "AGENT_PLANNER_DSN",
        "AGENT_TRACE_DSN",
        "AGENT_ANALYTICS_DSN",
        "AUTH_OWNER_DSN",
    )
    for key in dsn_keys:
        value = app_env[key]
        assert "CONTAINER_DSN" in value, f"{key}: ожидалась явная *_CONTAINER_DSN"
        assert "PASSWORD" not in value, f"{key}: подстановка пароля в DSN вернулась"


def test_topology_default_is_split_everywhere() -> None:
    """S86/R4: один дефолт — split (Settings, compose-fallback, .env.example).

    Разъезд дефолтов — fail-open: compose/скрипты повели бы себя как single,
    а Settings/карта DSN — как split (архитектор S86, warning 4).
    """
    assert _compose()["services"]["agent-api"]["environment"]["DB_TOPOLOGY"] == (
        "${DB_TOPOLOGY:-split}"
    )
    example = (COMPOSE.parent / ".env.example").read_text(encoding="utf-8")
    assert "\nDB_TOPOLOGY=split\n" in example
    assert "AGENT_RO_DSN=postgresql://agent_ro:agent_ro@127.0.0.1:5433/" in example
    assert "AGENT_RO_CONTAINER_DSN=postgresql://agent_ro:agent_ro@business-postgres:" in example


def test_data_plane_container_dsns_point_to_business_pg() -> None:
    """S86/review I1: оба data-канала (исполнитель и пробы) — на business-PG.

    Регресс от удаления `split-env.sh`: CI-канал остался на control-PG, и
    `docker-compose` отдавал контейнерам co-located карту; `composition/edge_ci`
    отвергает такой DSN («канал проб должен быть на плоскости данных»).
    """
    example = (COMPOSE.parent / ".env.example").read_text(encoding="utf-8")
    assert "AGENT_CI_DSN=postgresql://agent_ci_probe:agent_ci_probe@127.0.0.1:5433/" in example
    assert (
        "AGENT_CI_CONTAINER_DSN=postgresql://agent_ci_probe:agent_ci_probe"
        "@business-postgres:" in example
    )


def test_split_targets_read_default_env_only() -> None:
    """S86/review I3: split-цели не параметризуются `ENV_FILE` (R2: читают `.env`).

    Экспортированный `ENV_FILE=.env.single` (его выставляет `hw06-smoke.sh`) иначе
    поднял бы split-профиль с co-located картой — тихий дрейф топологии.
    """
    makefile = (COMPOSE.parent / "Makefile").read_text(encoding="utf-8")
    start = makefile.index("\ninfra-split-up:")
    end = makefile.index("# Observability Plane", start)
    split_block = makefile[start:end]
    assert "$(ENV_FILE)" not in split_block
    assert "--env-file .env" in split_block
    assert "migrate-split.sh .env" in split_block


def test_ci_init_step_requests_split_topology_explicitly() -> None:
    """R3 (ADR-013 §4a.12): CI-прогон `bash init.sh` — при явном `DB_TOPOLOGY=split`.

    Строгий режим conftest включается только явным запросом топологии: без
    переменной падение стенда в CI прошло бы зелёным со скипнутыми БД-тестами
    (fail-open ровно там, где R3 закрывал, BL-108). Bite: удалить `env`-строку.
    """
    workflow = yaml.safe_load(CI_WORKFLOW.read_text(encoding="utf-8"))
    init_steps = [
        step
        for job in workflow["jobs"].values()
        for step in job.get("steps", [])
        if step.get("run", "").strip() == "bash init.sh"
    ]
    assert len(init_steps) == 1, "ожидался ровно один шаг `bash init.sh`"
    assert init_steps[0].get("env", {}).get("DB_TOPOLOGY") == "split"
