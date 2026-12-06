"""Раскладка ролей БД по плоскостям (S75/R1, review I-1): пин без БД.

`agent_ro` создаёт business-история, control-история — только свои роли. Пин
ловит перенос роли не в ту плоскость: в split control-PG тогда получил бы (или
не получил) роль, на которую опирается проверка границ, и split-нога гейта
зеленела бы на остатках single-истории, а не на факте топологии.
"""

import importlib.util
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
CONTROL_BASELINE = (
    REPO_ROOT / "src" / "migrations" / "control" / "versions" / "20261206_0001_control_baseline.py"
)
BUSINESS_BASELINE = (
    REPO_ROOT
    / "src"
    / "migrations"
    / "business"
    / "versions"
    / "20261206_0001_business_baseline.py"
)


# Единственный источник ожидаемой раскладки: пин сверяет с ним baseline-файлы,
# integration auth-проба берёт отсюда же список ролей control (review M-2 S75).
EXPECTED_CONTROL_ROLES = frozenset(
    {"agent_planner", "agent_trace", "registry_writer", "agent_analytics", "auth_owner"}
)
EXPECTED_BUSINESS_ROLES = frozenset({"agent_ro", "agent_planner"})
# Роли control, у которых нет USAGE на схему auth (владелец схемы исключён).
CONTROL_ROLES_AUTH_BOUNDARY = tuple(sorted(EXPECTED_CONTROL_ROLES - {"auth_owner"}))


def _load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_control_plane_roles_have_no_agent_ro() -> None:
    control = _load(CONTROL_BASELINE, "ctrl_baseline_roles")
    assert (  # noqa: SLF001 — пин данных миграции
        frozenset(control._CONTROL_ROLES) == EXPECTED_CONTROL_ROLES
    )
    assert "agent_ro" not in control._CONTROL_ROLES  # noqa: SLF001


def test_business_plane_roles_are_agent_ro_and_planner() -> None:
    business = _load(BUSINESS_BASELINE, "biz_baseline_roles")
    # agent_planner — до 2.6: каталог колонок на data plane (R2/ADR-013 §4a.2).
    assert frozenset(business._BUSINESS_ROLES) == EXPECTED_BUSINESS_ROLES  # noqa: SLF001
