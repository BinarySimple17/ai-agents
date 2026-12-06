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
