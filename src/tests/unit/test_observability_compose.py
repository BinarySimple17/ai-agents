"""Инварианты границы плоскости телеметрии (S68/feat-035, security §5).

Статические проверки as-code конфигурации Loki/Alloy и Grafana: то, что в CI
не проверяется живым прогоном (профиль observability там не поднимается), но
является границей безопасности и топологии — без published-портов, сокет только
у alloy, метки низкой кардинальности, retention включён.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest
import yaml

_ROOT = Path(__file__).resolve().parents[3]
_OBSERVABILITY_PROFILE = "observability"
_TELEMETRY_NETWORK = "telemetry"
_LOKI_RETENTION = "336h"


def _compose() -> dict[str, Any]:
    return yaml.safe_load((_ROOT / "docker-compose.yml").read_text(encoding="utf-8"))


def _loki_config() -> dict[str, Any]:
    path = _ROOT / "infra/observability/loki/loki-config.yml"
    return yaml.safe_load(path.read_text(encoding="utf-8"))


@pytest.mark.parametrize("service", ["loki", "alloy"])
def test_plane_services_have_no_published_ports(service: str) -> None:
    spec = _compose()["services"][service]
    assert spec["profiles"] == [_OBSERVABILITY_PROFILE]
    assert spec["networks"] == [_TELEMETRY_NETWORK]
    # Плоскость loopback-only: Loki/Alloy доступны только из сети telemetry.
    assert "ports" not in spec


def test_only_alloy_mounts_docker_socket() -> None:
    services = _compose()["services"]
    holders = [
        name
        for name, spec in services.items()
        if any("docker.sock" in str(volume) for volume in spec.get("volumes", []))
    ]
    assert holders == ["alloy"], "Docker API — root-эквивалент, сокет только у Alloy"


@pytest.mark.parametrize("service", ["loki", "alloy"])
def test_images_are_pinned(service: str) -> None:
    image = _compose()["services"][service]["image"]
    assert ":" in image and not image.endswith(":latest"), image


def test_infra_obs_down_stops_loki_and_alloy() -> None:
    makefile = (_ROOT / "Makefile").read_text(encoding="utf-8")
    assert "rm -sf jaeger prometheus grafana alertmanager loki alloy" in makefile


def test_loki_retention_is_fourteen_days_and_compactor_on() -> None:
    config = _loki_config()
    assert config["limits_config"]["retention_period"] == _LOKI_RETENTION
    compactor = config["compactor"]
    assert compactor["retention_enabled"] is True
    assert compactor["delete_request_store"] == "filesystem"


def test_alloy_keeps_only_project_containers_and_low_cardinality_labels() -> None:
    text = (_ROOT / "infra/observability/alloy/config.alloy").read_text(encoding="utf-8")
    # Пробелы не фиксируем: конфиг может быть переформатирован `alloy fmt`.
    assert re.search(r'regex\s*=\s*"/hw-text2sql-\.\*"', text), "keep по имени контейнера проекта"
    assert re.search(r"forward_to\s*=", text)
    # Высококардинальные метки в stream-метки не попадают (ловушка 3 S68).
    assert not re.search(r'target_label\s*=\s*"container_id"', text)
    assert "__meta_docker_container_id" not in text


def test_grafana_datasource_loki_and_trace_correlation() -> None:
    path = _ROOT / "infra/observability/grafana/provisioning/datasources/datasources.yml"
    datasources = yaml.safe_load(path.read_text(encoding="utf-8"))["datasources"]
    by_uid = {ds["uid"]: ds for ds in datasources}
    assert {"loki", "jaeger"} <= set(by_uid)
    assert by_uid["loki"]["url"] == "http://loki:3100"
    derived = by_uid["loki"]["jsonData"]["derivedFields"][0]
    assert derived["datasourceUid"] == "jaeger"
    assert by_uid["jaeger"]["jsonData"]["tracesToLogsV2"]["datasourceUid"] == "loki"


def test_dashboard_app_logs_exposes_filters_and_panels() -> None:
    path = _ROOT / "infra/observability/grafana/dashboards/app-logs.json"
    dashboard = json.loads(path.read_text(encoding="utf-8"))
    assert dashboard["uid"] == "app-logs"
    assert len(dashboard["panels"]) >= 5
    variables = {item["name"] for item in dashboard["templating"]["list"]}
    assert variables == {"project", "service", "level", "search"}
    exprs = [target["expr"] for panel in dashboard["panels"] for target in panel["targets"]]
    # Панель приложений обязана уважать фильтр сервиса дашборда (M3 ревью S68).
    app_expr = next(
        target["expr"]
        for panel in dashboard["panels"]
        if panel["title"] == "Приложения (JSON)"
        for target in panel["targets"]
    )
    assert 'service=~"$service"' in app_expr
    titles = {panel["title"] for panel in dashboard["panels"]}
    assert "ERROR/WARNING по сервисам" in titles
    # Форматтер пишет record.levelname (WARNING), а LogQL-регэксп якорный.
    assert any('level=~"WARNING|ERROR"' in expr for expr in exprs)
    assert not any('level=~"WARN|ERROR"' in expr for expr in exprs)


def test_compose_project_name_is_pinned() -> None:
    # Метка project в Loki и фильтры теста/дашборда не зависят от имени каталога.
    assert _compose()["name"] == "hw"
