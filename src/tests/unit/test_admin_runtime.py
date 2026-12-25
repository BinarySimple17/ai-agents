"""Юнит-тесты сборки админ-контура (S11025/ADR-015) — без инфры.

Проверяются: fail-fast пустого `REGISTRY_WRITER_PASSWORD`, состав адаптеров
(`registry_writer` DSN), протоколы `AdminDirectory`/`AdminAuditLog` и тонкий
фасад `AdminRuntime` для `apps`.
"""

from __future__ import annotations

import pytest

from tests.unit.test_settings import REQUIRED_ENV
from text_to_sql_agent.application.ports.admin import (
    AdminAuditLog,
    AdminDirectory,
    AuditEntry,
)
from text_to_sql_agent.composition.admin_runtime import AdminRuntime
from text_to_sql_agent.config.settings import Settings
from text_to_sql_agent.infrastructure.persistence.pg_admin_audit_log import PgAdminAuditLog
from text_to_sql_agent.infrastructure.persistence.pg_admin_directory import PgAdminDirectory
from text_to_sql_agent.infrastructure.persistence.pg_admin_proposals import PgAdminProposals


def _settings(**overrides: str) -> Settings:
    return Settings(_env_file=None, **{**REQUIRED_ENV, **overrides})


class _FakeDirectory:
    def __init__(self, admins: set[str]) -> None:
        self.admins = admins
        self.calls: list[str] = []

    def is_admin(self, user_id: str) -> bool:
        self.calls.append(user_id)
        return user_id in self.admins


class _FakeAudit:
    def __init__(self, entries: list[AuditEntry] | None = None) -> None:
        self.entries = list(entries or [])
        self.recorded: list[dict[str, object]] = []
        self.limits: list[int] = []

    def record(self, **kwargs: object) -> None:
        self.recorded.append(kwargs)

    def list_recent(self, limit: int = 50) -> list[AuditEntry]:
        self.limits.append(limit)
        return self.entries[:limit]


def test_build_fails_fast_on_empty_registry_writer_password() -> None:
    settings = _settings(REGISTRY_WRITER_PASSWORD="")
    with pytest.raises(ValueError, match="REGISTRY_WRITER_PASSWORD"):
        AdminRuntime.build(settings)


def test_build_wires_pg_adapters_with_registry_writer_dsn() -> None:
    settings = _settings()
    runtime = AdminRuntime.build(settings)
    assert isinstance(runtime.directory, PgAdminDirectory)
    assert isinstance(runtime.audit, PgAdminAuditLog)
    assert isinstance(runtime.proposals, PgAdminProposals)
    # Оба адаптера собраны на производном DSN роли registry_writer.
    assert runtime.settings.registry_writer_dsn == settings.registry_writer_dsn
    assert "registry_writer:" in settings.registry_writer_dsn


def test_facade_delegates_to_directory_and_audit() -> None:
    directory = _FakeDirectory({"u_admin"})
    entry = AuditEntry(
        log_id=1,
        actor_user_id="u_admin",
        action="test.action",
        object_type="user",
        object_id="u_x",
        before=None,
        after=None,
        created_at=None,
    )
    audit = _FakeAudit([entry])
    assert isinstance(directory, AdminDirectory)
    assert isinstance(audit, AdminAuditLog)
    runtime = AdminRuntime(settings=_settings(), directory=directory, audit=audit)

    assert runtime.is_admin("u_admin") is True
    assert runtime.is_admin("u_analyst") is False
    assert directory.calls == ["u_admin", "u_analyst"]

    assert runtime.audit_recent(5) == [entry]
    assert audit.limits == [5]

    runtime.record_audit(
        actor_user_id="u_admin",
        action="user.create",
        object_type="user",
        object_id="u_new",
        before=None,
        after={"user_id": "u_new"},
    )
    assert audit.recorded == [
        {
            "actor_user_id": "u_admin",
            "action": "user.create",
            "object_type": "user",
            "object_id": "u_new",
            "before": None,
            "after": {"user_id": "u_new"},
        }
    ]
