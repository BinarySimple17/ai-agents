"""Пины дефолтов capability-check (BL-097(1)/(3)): одна правка — одно место.

Дубли дефолтов между Settings, адаптером пробы и композитом монитора не ловятся
типами: расхождение — тихое поведение (проба дешевле/дороже канона, join при
stop() короче прохода пробы). Тесты фиксируют равенство, а не «примерно».
"""

import inspect

from text_to_sql_agent.application.ports.sql_executor import STATEMENT_TIMEOUT_S
from text_to_sql_agent.composition.capability import (
    _DEFAULT_PROBE_TIMEOUT_S,
    _PROBE_STATEMENTS,
    CapabilityMonitor,
    shutdown_join_bound_s,
)
from text_to_sql_agent.config.settings import CAPABILITY_TIMEOUT_MAX_S, Settings
from text_to_sql_agent.infrastructure.persistence.pg_capability_probe import (
    _DEFAULT_PROBE_TIMEOUT_S as PROBE_ADAPTER_TIMEOUT_S,
)
from text_to_sql_agent.infrastructure.persistence.pg_capability_probe import (
    MAX_STATEMENTS_PER_PROBE,
)


def test_probe_timeout_default_matches_settings() -> None:
    settings_default = Settings.model_fields["capability_check_timeout_s"].default
    assert PROBE_ADAPTER_TIMEOUT_S == settings_default == _DEFAULT_PROBE_TIMEOUT_S


def test_monitor_interval_default_matches_settings() -> None:
    default = inspect.signature(CapabilityMonitor).parameters["interval_s"].default
    assert default == Settings.model_fields["capability_check_interval_s"].default


def test_settings_timeout_cap_is_statement_canon() -> None:
    """`le=30` в Settings — тот же bound, что у SQL-канала, а не своё число."""
    assert CAPABILITY_TIMEOUT_MAX_S == STATEMENT_TIMEOUT_S


def test_probe_statement_count_matches_adapter_bound() -> None:
    """Review S87 I1/M3: бюджет stop() — из границы адаптера, а не литерал."""
    assert _PROBE_STATEMENTS == MAX_STATEMENTS_PER_PROBE


def test_shutdown_join_bound_follows_probe_timeout() -> None:
    """BL-097(1)/S87 I1: connect + проверки + чтение allowlist реестра.

    10 (connect) + 8×5 (проверки, включая второй SELECT grants) + 10+30
    (allowlist: своё соединение и канон statement) = 90; при поднятом bound'е
    пробы — 10 + 8×30 + 40 = 290.
    """
    assert shutdown_join_bound_s(5.0) == 90.0
    assert shutdown_join_bound_s(30.0) == 290.0
