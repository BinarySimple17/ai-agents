"""Split-карта DSN (S11001, ADR-013 v2): fail-fast валидация двух плоскостей.

control-каналы и business-каналы должны сходиться внутри плоскости по endpoint
(host, port, db), а сами плоскости — различаться host:port (разные БД в одном
кластере — де-факто single). Ошибки не раскрывают DSN/пароль.
"""

from urllib.parse import urlsplit

import pytest
from pydantic import ValidationError

from tests.unit.test_settings import REQUIRED_ENV
from text_to_sql_agent.config.settings import Settings


def _settings(**overrides: str) -> Settings:
    return Settings(_env_file=None, **{**REQUIRED_ENV, **overrides})


def _endpoint(dsn: str) -> tuple[str | None, int | None, str]:
    parts = urlsplit(dsn)
    return parts.hostname, parts.port, parts.path.lstrip("/")


def test_valid_split_map_accepted() -> None:
    settings = _settings()
    assert (
        settings.business_postgres_dsn.get_secret_value() == (REQUIRED_ENV["BUSINESS_POSTGRES_DSN"])
    )
    # Производные control-DSN собираются от POSTGRES_DSN (control), не от business.
    assert _endpoint(settings.agent_planner_dsn) == ("127.0.0.1", 5432, "agent")
    settings = _settings(
        AUTH_OWNER_PASSWORD="auth-pw",
        AGENT_ANALYTICS_PASSWORD="analytics-pw",
    )
    assert _endpoint(settings.auth_owner_dsn) == ("127.0.0.1", 5432, "agent")
    assert _endpoint(settings.registry_writer_dsn) == ("127.0.0.1", 5432, "agent")
    assert _endpoint(settings.agent_analytics_dsn) == ("127.0.0.1", 5432, "agent")


def test_control_channels_must_match_endpoint() -> None:
    with pytest.raises(ValidationError, match="control-каналы"):
        _settings(AGENT_TRACE_DSN="postgresql://agent_trace:agent_trace@127.0.0.1:5432/other")


def test_business_channels_must_match_endpoint() -> None:
    with pytest.raises(ValidationError, match="business-каналы"):
        _settings(AGENT_RO_DSN="postgresql://agent_ro:agent_ro@127.0.0.1:5433/other")


def test_control_and_business_must_differ_by_host_port() -> None:
    with pytest.raises(ValidationError, match="разных host:port"):
        _settings(
            AGENT_RO_DSN="postgresql://agent_ro:agent_ro@127.0.0.1:5432/agent",
            BUSINESS_POSTGRES_DSN="postgresql://postgres:postgres@127.0.0.1:5432/agent",
        )


def test_same_cluster_different_db_is_rejected() -> None:
    # Один host:port с разными db — общий кластер/роли/владелец, де-факто single.
    with pytest.raises(ValidationError, match="разных host:port"):
        _settings(
            BUSINESS_POSTGRES_DSN="postgresql://postgres:postgres@127.0.0.1:5432/business",
            AGENT_RO_DSN="postgresql://agent_ro:agent_ro@127.0.0.1:5432/business",
        )


def test_business_dsn_is_required(monkeypatch) -> None:
    monkeypatch.delenv("BUSINESS_POSTGRES_DSN", raising=False)
    env = {k: v for k, v in REQUIRED_ENV.items() if k != "BUSINESS_POSTGRES_DSN"}
    with pytest.raises(ValidationError):
        Settings(_env_file=None, **env)


def test_business_dsn_secret_never_leaks_into_repr() -> None:
    settings = _settings(
        BUSINESS_POSTGRES_DSN=("postgresql://owner:super-secret-owner-pw@127.0.0.1:5433/business")
    )
    assert "super-secret-owner-pw" not in repr(settings)
    assert "super-secret-owner-pw" not in str(settings)


def test_validation_error_does_not_leak_dsn_password() -> None:
    with pytest.raises(ValidationError) as exc:
        _settings(AGENT_RO_DSN=("postgresql://agent_ro:super-secret-ro-pw@127.0.0.1:5433/other"))
    assert "super-secret-ro-pw" not in str(exc.value)

    with pytest.raises(ValidationError) as exc:
        _settings(
            BUSINESS_POSTGRES_DSN=(
                "postgresql://owner:super-secret-owner-pw@127.0.0.1:badport/business"
            )
        )
    assert "super-secret-owner-pw" not in str(exc.value)


@pytest.mark.parametrize(
    "bad_dsn",
    [
        "mysql://owner:super-secret-bad@127.0.0.1:5433/business",
        "postgresql://owner:super-secret-bad@:5433/business",
        "postgresql://owner:super-secret-bad@127.0.0.1:5433",
    ],
)
def test_malformed_business_dsn_rejected_without_leak(bad_dsn: str) -> None:
    with pytest.raises(ValidationError) as exc:
        _settings(BUSINESS_POSTGRES_DSN=bad_dsn)
    assert "super-secret-bad" not in str(exc.value)


def test_loopback_aliases_normalized_within_plane() -> None:
    # BL-100/п.2: localhost и 127.0.0.1 — один endpoint, иначе valid split-карта
    # ложно падала на строковом сравнении каналов плоскости.
    settings = _settings(
        POSTGRES_DSN="postgresql://postgres:postgres@localhost:5432/agent",
        AGENT_TRACE_DSN="postgresql://agent_trace:agent_trace@127.0.0.1:5432/agent",
    )
    assert settings.postgres_dsn.get_secret_value().startswith("postgresql://postgres")
    assert _endpoint(settings.agent_planner_dsn) == ("localhost", 5432, "agent")


def test_loopback_aliases_do_not_hide_same_cluster_between_planes() -> None:
    # Тот же host:port через разные loopback-алиасы — всё равно одна плоскость.
    with pytest.raises(ValidationError, match="разных host:port"):
        _settings(
            BUSINESS_POSTGRES_DSN="postgresql://postgres:postgres@localhost:5432/business",
            AGENT_RO_DSN="postgresql://agent_ro:agent_ro@127.0.0.1:5432/business",
        )
