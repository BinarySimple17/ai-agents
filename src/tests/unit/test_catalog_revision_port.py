"""Контракт порта `CatalogRevision` (S47, 0.4) — conformance + один тип ошибки.

Порт — только контракт (адаптер и пин-тест «GRANT отозван → хэш изменился» — A-lite,
`feat-025`: тест-лист `docs/something.md`). Здесь фиксируются две вещи, на которые
опирается A-lite: (1) фейки проходят runtime_checkable-Protocol — подмена адаптера в
юнит-тестах без наследования; (2) сбой пробы — ТОТ ЖЕ `RightsUnavailableError`, что у
чтения каталога (`permission_store`), не клон: fail-closed-ловля одна на стык (S00-8).
"""

import pytest

from text_to_sql_agent.application.ports import permission_store
from text_to_sql_agent.application.ports.catalog_revision import (
    CatalogRevision,
    RightsUnavailableError,
)


class _FakeRevision:
    """Фейк адаптера A′ в форме, которую увидят юнит-тесты A-lite."""

    def revision(self) -> str:
        return "deadbeef"


class _NotARevision:
    """Класс без `revision()` — не должен проходить conformance."""


class _FailingRevision:
    """Адаптер со сбоем пробы — обязан отдавать ошибку стыка, не хэш."""

    def revision(self) -> str:
        raise RightsUnavailableError("probe down")


def test_protocol_is_runtime_checkable_conformance() -> None:
    assert isinstance(_FakeRevision(), CatalogRevision)
    assert not isinstance(_NotARevision(), CatalogRevision)


def test_probe_failure_error_is_same_type_as_catalog_read() -> None:
    assert RightsUnavailableError is permission_store.RightsUnavailableError
    with pytest.raises(RightsUnavailableError):
        _FailingRevision().revision()
