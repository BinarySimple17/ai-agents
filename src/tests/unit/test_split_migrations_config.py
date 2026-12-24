"""Unit-тесты конфигурации двух независимых историй Alembic (S11002, ADR-013).

Проверяются без Docker: две головы/две таблицы версий (`alembic.ini` control,
`alembic-business.ini` business), разделение DDL по плоскостям, роли и
env-пароли (fail-fast), точки входа миграций (scripts/migrate.sh — единственное
место вызова Alembic) и safe-описание цели без пароля.
"""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory

from migrations.alembic_env import describe_dsn

_REPO_ROOT = Path(__file__).resolve().parents[3]
_CONTROL_INI = _REPO_ROOT / "alembic.ini"
_BUSINESS_INI = _REPO_ROOT / "alembic-business.ini"
_CONTROL_BASELINE = (
    _REPO_ROOT / "src" / "migrations" / "control" / "versions" / "20261218_0001_control_baseline.py"
)
_BUSINESS_BASELINE = (
    _REPO_ROOT
    / "src"
    / "migrations"
    / "business"
    / "versions"
    / "20261218_0001_business_baseline.py"
)
_BUSINESS_COMMENTS = (
    _REPO_ROOT
    / "src"
    / "migrations"
    / "business"
    / "versions"
    / "20261218_0002_business_comments.py"
)
_BUSINESS_TABLES = {
    "customers",
    "campaigns",
    "products",
    "orders",
    "order_items",
    "employees",
    "bonuses",
}
_BARE_ALEMBIC_RE = re.compile(r"^\s*(?:uv run\b[^\n]*\s)?alembic\b.*\bupgrade\b")


def _load_revision(path: Path):
    spec = importlib.util.spec_from_file_location(path.stem, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _created_tables(path: Path) -> set[str]:
    return set(re.findall(r"CREATE TABLE (\w+) \(", path.read_text(encoding="utf-8")))


def test_two_independent_heads_and_version_tables() -> None:
    control_cfg = Config(str(_CONTROL_INI))
    business_cfg = Config(str(_BUSINESS_INI))
    assert control_cfg.get_main_option("script_location") == "src/migrations/control"
    assert business_cfg.get_main_option("script_location") == "src/migrations/business"
    assert control_cfg.get_main_option("version_table") == "alembic_version_control"
    assert business_cfg.get_main_option("version_table") == "alembic_version_business"

    control_script = ScriptDirectory.from_config(control_cfg)
    business_script = ScriptDirectory.from_config(business_cfg)
    # S11003: control-история получила ревизию снимка схемы;
    # S11014: business-история получила ревизию COMMENT ON (BL-101);
    # S11025/ADR-015: control — админ-контур (ctrl_0003_admin_contour);
    # S11026/ADR-015 v1.1: control — DELETE agent_admins для auth_owner (ctrl_0004).
    assert control_script.get_heads() == ["ctrl_0004_admin_user_grant"]
    assert business_script.get_heads() == ["biz_0002_comments"]
    control_head = control_script.get_revision("ctrl_0004_admin_user_grant")
    admin = control_script.get_revision("ctrl_0003_admin_contour")
    snapshot = control_script.get_revision("ctrl_0002_schema_snapshot")
    control_baseline = control_script.get_revision("ctrl_0001_baseline")
    business_head = business_script.get_revision("biz_0002_comments")
    business_rev = business_script.get_revision("biz_0001_baseline")
    assert control_head is not None and control_head.down_revision == "ctrl_0003_admin_contour"
    assert admin is not None and admin.down_revision == "ctrl_0002_schema_snapshot"
    assert snapshot is not None and snapshot.down_revision == "ctrl_0001_baseline"
    assert control_baseline is not None and control_baseline.down_revision is None
    assert business_head is not None and business_head.down_revision == "biz_0001_baseline"
    assert business_rev is not None and business_rev.down_revision is None
    grant_sql = control_head.path if control_head is not None else ""
    assert grant_sql.replace("\\", "/").endswith(
        "src/migrations/control/versions/20261224_0004_admin_user_grant.py"
    )


def test_business_comments_migration_maps_all_tables_and_baseline_columns() -> None:
    module = _load_revision(_BUSINESS_COMMENTS)
    assert module.revision == "biz_0002_comments"
    assert module.down_revision == "biz_0001_baseline"
    assert {(table, column) for table, column in module._BUSINESS_COMMENTS} == {
        *((table, None) for table in _BUSINESS_TABLES),
        ("orders", "campaign_id"),
        ("employees", "salary"),
    }
    for (_, _), text in module._BUSINESS_COMMENTS.items():
        assert all(table not in text for table in _BUSINESS_TABLES)
        assert "ADR-" not in text and "er-data-model" not in text
    assert module._comment_sql("orders", "campaign_id", "x") == (
        "COMMENT ON COLUMN orders.campaign_id IS 'x'"
    )
    assert module._comment_sql("orders", None, None) == "COMMENT ON TABLE orders IS NULL"


def test_control_and_business_baselines_separate_objects() -> None:
    control_tables = _created_tables(_CONTROL_BASELINE)
    business_tables = _created_tables(_BUSINESS_BASELINE)
    assert business_tables == _BUSINESS_TABLES
    assert control_tables.isdisjoint(_BUSINESS_TABLES), (
        f"control baseline содержит бизнес-таблицы: {sorted(control_tables & _BUSINESS_TABLES)}"
    )
    assert {"agent_knowledge", "query_trace", "agent_audit", "agent_data_sources"} <= control_tables
    assert "agent_knowledge" not in business_tables and "query_trace" not in business_tables
    business_sql = _BUSINESS_BASELINE.read_text(encoding="utf-8")
    assert not re.search(r"GRANT[^;]*\bTO\s+agent_planner\b", business_sql)
    assert "agent_planner" not in _load_revision(_BUSINESS_BASELINE)._BUSINESS_ROLES


def test_roles_and_password_env_fail_fast(monkeypatch: pytest.MonkeyPatch) -> None:
    control = _load_revision(_CONTROL_BASELINE)
    business = _load_revision(_BUSINESS_BASELINE)
    assert set(control._CONTROL_ROLES) == {
        "agent_planner",
        "agent_trace",
        "registry_writer",
        "agent_analytics",
        "auth_owner",
    }
    assert business._BUSINESS_ROLES == {"agent_ro": "AGENT_RO_PASSWORD"}

    for module, roles in ((control, control._CONTROL_ROLES), (business, business._BUSINESS_ROLES)):
        for role, env_var in roles.items():
            monkeypatch.delenv(env_var, raising=False)
            with pytest.raises(RuntimeError, match=env_var):
                module._create_role_sql(role)
            # Пароль с dollar-quote и одинарной кавычкой не ломает DO-блок:
            # dollar_quote выбирает тег, отсутствующий в теле (ревью S11002 I-1).
            monkeypatch.setenv(env_var, "pa$$word'; $q$")
            sql = module._create_role_sql(role)
            assert "CREATE ROLE" in sql and "ALTER ROLE" in sql
            assert "'pa$$word''; $q$'" in sql
            assert "DO $q1$" in sql and sql.endswith("$q1$;")
        assert module._sql_literal("a'b") == "'a''b'"
        assert module._sql_literal("pa$$word") == "'pa$$word'"


def test_describe_dsn_hides_credentials() -> None:
    described = describe_dsn("postgresql://user:super-secret@127.0.0.1:5433/business?ssl=0")
    assert described == "127.0.0.1:5433/business"
    assert "super-secret" not in described and "user" not in described


def test_no_bare_alembic_upgrade_outside_migrate_script() -> None:
    """Ruling 1: единственная точка входа Alembic — scripts/migrate.sh."""
    checked = [
        _REPO_ROOT / "Makefile",
        _REPO_ROOT / "scripts" / "hw06-demo.sh",
        _REPO_ROOT / ".github" / "workflows" / "ci.yml",
    ]
    for path in checked:
        for line in path.read_text(encoding="utf-8").splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            assert not _BARE_ALEMBIC_RE.search(stripped), (
                f"голый вызов Alembic вне scripts/migrate.sh: {path.name}: {stripped}"
            )

    migrate = (_REPO_ROOT / "scripts" / "migrate.sh").read_text(encoding="utf-8")
    assert "migrations.preflight" in migrate
    assert "alembic -c alembic.ini upgrade head" in migrate
    assert "alembic -c alembic-business.ini upgrade head" in migrate

    makefile = (_REPO_ROOT / "Makefile").read_text(encoding="utf-8")
    assert "infra-migrate:\n\tbash scripts/migrate.sh" in makefile
    gateway = re.search(r"^infra-gateway-up:.*?\n((?:\t.*\n)+)", makefile, re.MULTILINE)
    assert gateway is not None and "bash scripts/migrate.sh" in gateway.group(1)
    hw06 = (_REPO_ROOT / "scripts" / "hw06-demo.sh").read_text(encoding="utf-8")
    assert "bash scripts/migrate.sh" in hw06
    assert "business-postgres" in hw06  # seed check читает business-БД, не control


def test_legacy_migration_chain_removed() -> None:
    assert not (_REPO_ROOT / "src" / "migrations" / "versions").exists()
    assert not (_REPO_ROOT / "src" / "migrations" / "env.py").exists()
    assert (_REPO_ROOT / "src" / "migrations" / "control" / "env.py").exists()
    assert (_REPO_ROOT / "src" / "migrations" / "business" / "env.py").exists()
