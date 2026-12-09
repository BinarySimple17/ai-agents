"""JSON-логи frontend (S68/feat-035, observability §2.2).

Сборка FrontendRuntime ставит структурный stdout-логгер (прецедент auth_runtime):
каждая строка процесса — JSON, иначе логи frontend не попадают в поля
Loki-панели. Явный LOG_FORMAT=console уважается (форс-json не зашит).
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from pathlib import Path

import pytest
from pydantic import SecretStr

from text_to_sql_agent.composition.frontend_runtime import FrontendRuntime
from text_to_sql_agent.config.settings import Settings
from text_to_sql_agent.infrastructure.observability.json_logging import JsonFormatter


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
        "auth_owner_dsn": SecretStr(""),
        "registry_writer_dsn": SecretStr(""),
        "valkey_url": "redis://127.0.0.1:6379/0",
        "neo4j_uri": "bolt://127.0.0.1:7687",
        "neo4j_user": "neo4j",
        "neo4j_password": SecretStr("neo4j-dev-password"),
        "agent_ro_password": SecretStr("agent_ro"),
        "agent_planner_password": SecretStr("agent_planner"),
        "agent_trace_password": SecretStr("agent_trace"),
        "registry_writer_password": SecretStr("registry_writer"),
        "agent_dev_tokens": SecretStr("u_analyst:dev-analyst-token"),
        "trace_jsonl_path": tmp_path / "trace-frontend.jsonl",
        "frontend_session_ttl_s": 600,
    }
    values.update(overrides)
    return Settings(**values)


@pytest.fixture(autouse=True)
def _restore_root_logging() -> Iterator[None]:
    """build() перестраивает root-логгер — возвращаем состояние после теста."""
    root = logging.getLogger()
    handlers = list(root.handlers)
    level = root.level
    yield
    root.handlers[:] = handlers
    root.setLevel(level)


def test_build_installs_json_root_handler(tmp_path: Path) -> None:
    FrontendRuntime.build(_settings(tmp_path))
    root = logging.getLogger()
    assert any(isinstance(handler.formatter, JsonFormatter) for handler in root.handlers)


def test_explicit_console_format_is_honoured(tmp_path: Path) -> None:
    FrontendRuntime.build(_settings(tmp_path, log_format="console"))
    root = logging.getLogger()
    assert not any(isinstance(handler.formatter, JsonFormatter) for handler in root.handlers)
