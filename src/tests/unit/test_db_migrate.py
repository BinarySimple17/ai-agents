"""Решение «stamp или upgrade» двух историй Alembic (S73/BL-067 1.3).

Чистая функция `plan_steps` (ruling R4): таблица состояний тома покрыта без БД.
Ключевые инварианты: fail-closed на отставшей legacy-ревизии; истории
независимы (недоделанный stamp одной не уводит другую в upgrade); stamp не
планируется на свежем томе; имена таблиц версий — из ini (R1).
"""

import pytest

from apps.db_migrate import (
    HISTORIES,
    LEGACY_REVISION,
    STAMP_OPERATION,
    UPGRADE_OPERATION,
    LegacyRevisionMismatch,
    SplitTopologyMismatch,
    migrate,
    plan_steps,
    version_table,
)


def test_split_topology_refused_before_any_connection(monkeypatch):
    """S75/R5: split — обе истории на один DSN запрещены; вход — migrate-split.sh.

    Guard стоит до resolve/probe: DSN не нужен, соединение не открывается.
    """
    monkeypatch.setenv("DB_TOPOLOGY", "split")
    with pytest.raises(SplitTopologyMismatch):
        migrate("postgresql://unused@127.0.0.1:5432/agent")


def test_split_dsn_map_refused_without_topology_variable(monkeypatch):
    """S86/R4: split-карта без DB_TOPOLOGY — отказ, а не молчаливый co-located.

    Дефолт приложения после cutover — split; отсутствие переменной не должно
    включать механики «обе истории на один DSN» (fail-open по env-дефолту).
    """
    monkeypatch.setenv("POSTGRES_DSN", "postgresql://postgres:pw@127.0.0.1:5432/agent")
    monkeypatch.setenv("AGENT_RO_DSN", "postgresql://agent_ro:pw@127.0.0.1:5433/agent")
    monkeypatch.delenv("DB_TOPOLOGY", raising=False)
    monkeypatch.delenv("ALEMBIC_DSN", raising=False)
    with pytest.raises(SplitTopologyMismatch):
        migrate()  # штатный вход: DSN из POSTGRES_DSN, карта окружения split


def test_co_located_map_allowed_without_topology_variable(monkeypatch):
    """S86/R4: co-located карта (один endpoint) без переменной — single-механика."""
    monkeypatch.setenv("POSTGRES_DSN", "postgresql://postgres:pw@127.0.0.1:5432/agent")
    monkeypatch.setenv("AGENT_RO_DSN", "postgresql://agent_ro:pw@127.0.0.1:5432/agent")
    monkeypatch.delenv("DB_TOPOLOGY", raising=False)
    # Guard не срабатывает; до соединения доходим — DSN недоступен, но это уже
    # другой класс ошибки (psycopg), а не SplitTopologyMismatch.
    with pytest.raises(Exception) as exc:  # noqa: PT011 - проверяем класс ниже
        migrate("postgresql://postgres:pw@127.0.0.1:1/agent")
    assert not isinstance(exc.value, SplitTopologyMismatch)


def _pairs(steps):
    return [(step.history, step.operation) for step in steps]


def test_version_tables_come_from_ini():
    """R1: у каждой истории своя таблица версий, имя — из ini, не из кода."""
    assert version_table(HISTORIES[0]) == "alembic_version_control"
    assert version_table(HISTORIES[1]) == "alembic_version_business"


def test_fresh_volume_upgrades_both_without_stamp():
    steps = plan_steps(None, {"control": False, "business": False})
    assert _pairs(steps) == [
        ("control", UPGRADE_OPERATION),
        ("business", UPGRADE_OPERATION),
    ]


def test_legacy_volume_stamps_then_upgrades_each_history():
    steps = plan_steps(LEGACY_REVISION, {"control": False, "business": False})
    assert _pairs(steps) == [
        ("control", STAMP_OPERATION),
        ("control", UPGRADE_OPERATION),
        ("business", STAMP_OPERATION),
        ("business", UPGRADE_OPERATION),
    ]


def test_partially_stamped_volume_handles_histories_independently():
    """Сбой между двумя stamp: control уже сконвертирован, business — нет."""
    steps = plan_steps(LEGACY_REVISION, {"control": True, "business": False})
    assert _pairs(steps) == [
        ("control", UPGRADE_OPERATION),
        ("business", STAMP_OPERATION),
        ("business", UPGRADE_OPERATION),
    ]


def test_stamped_volume_does_not_stamp_again():
    steps = plan_steps(LEGACY_REVISION, {"control": True, "business": True})
    assert _pairs(steps) == [
        ("control", UPGRADE_OPERATION),
        ("business", UPGRADE_OPERATION),
    ]


@pytest.mark.parametrize("revision", ["s35_0012_revoke_set_config", "unknown_rev", ""])
def test_stale_or_unknown_legacy_revision_refused(revision):
    with pytest.raises(LegacyRevisionMismatch):
        plan_steps(revision, {"control": False, "business": False})


def test_dsn_env_vars_match_alembic_env() -> None:
    """BL-095(5): копия `_DSN_ENV_VARS` в apps и migrations не должна разъехаться.

    Импорт migrations (namespace-пакет) допустим только в тесте: контракт слоёв
    запрещает apps зависеть от migrations, но не тестам — они пинят равенство.
    """
    from apps import db_migrate
    from migrations import alembic_env

    assert db_migrate._DSN_ENV_VARS == alembic_env._DSN_ENV_VARS
