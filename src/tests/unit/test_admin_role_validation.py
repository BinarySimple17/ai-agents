"""Единый контракт роли админ-контура (S11032/BL-119).

`validate_role` из порта `admin.py` — единственный источник формата роли для
application-валидации и адаптера `PgAdminUserRoles`.
"""

from __future__ import annotations

import pytest

from text_to_sql_agent.application.ports.admin import AdminValidationError, validate_role
from text_to_sql_agent.infrastructure.persistence.pg_admin_user_roles import PgAdminUserRoles


def test_validate_role_rejects_non_bare_identifiers() -> None:
    for bad in ("", "bad role", "a/b", "роль", "x" * 129):
        with pytest.raises(AdminValidationError, match="некорректная роль"):
            validate_role(bad)
    assert validate_role("analyst") == "analyst"


def test_pg_admin_user_roles_uses_shared_role_validation_before_db() -> None:
    adapter = PgAdminUserRoles("postgresql://invalid:invalid@127.0.0.1:1/none")
    with pytest.raises(AdminValidationError, match="некорректная роль"):
        adapter.assign_role(actor_user_id="u_admin", user_id="u_1", role="bad role")
    with pytest.raises(AdminValidationError, match="некорректная роль"):
        adapter.unassign_role(actor_user_id="u_admin", user_id="u_1", role="bad role")
