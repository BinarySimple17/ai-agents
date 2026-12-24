"""Порты админ-контура (S11025, ADR-015).

`AdminDirectory` — членство в `agent_admins` (platform_admin — не бизнес-роль);
проверяется на каждый админ-запрос по verified `user_id`, fail-closed (сбой БД —
`AdminUnavailableError`, не тихий `False`).

`AdminAuditLog` — append-only журнал административных действий
(`agent_admin_audit_log`): запись `record(...)` и чтение последних записей
`list_recent(limit)` (просмотр в `/admin/audit`). Секреты, пароли/хэши и DSN в
аудит не передаются — ответственность вызывающего кода.

Ошибки стыка типизированы (прецедент `EdgeProposalError`/`VectorStoreError`):
`AdminUnavailableError` — сбой control-БД (соединение/права/запрос) с коротким
безопасным сообщением; нарушение контракта вызова — `ValueError`.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol, runtime_checkable

# Лимит просмотра журнала действий: 50 — рабочий экран, 200 — потолок запроса
# (защита от вытягивания всей таблицы одним GET; ADR-015 §4 п.5).
ADMIN_AUDIT_LIMIT_DEFAULT = 50
ADMIN_AUDIT_LIMIT_MAX = 200


class AdminUnavailableError(Exception):
    """Сбой control-БД админ-контура: человекочитаемое безопасное сообщение."""


@dataclass(frozen=True, slots=True)
class AuditEntry:
    """Запись `agent_admin_audit_log` для чтения/API."""

    log_id: int
    actor_user_id: str
    action: str
    object_type: str
    object_id: str | None
    before: Any
    after: Any
    created_at: datetime | None


@runtime_checkable
class AdminDirectory(Protocol):
    """Членство в `agent_admins` (platform_admin)."""

    def is_admin(self, user_id: str) -> bool:
        """True — пользователь администратор; сбой БД → `AdminUnavailableError`."""
        ...


@runtime_checkable
class AdminAuditLog(Protocol):
    """Append-only журнал действий администраторов."""

    def record(
        self,
        *,
        actor_user_id: str,
        action: str,
        object_type: str,
        object_id: str | None = None,
        before: Any = None,
        after: Any = None,
    ) -> None:
        """INSERT записи аудита; пустой return — успех."""
        ...

    def list_recent(self, limit: int = ADMIN_AUDIT_LIMIT_DEFAULT) -> list[AuditEntry]:
        """Последние записи по `created_at DESC` (новые первыми)."""
        ...
