"""Control-ревизия: гранты админ-контура для управления пользователями (S11026).

Точечное расширение `auth_owner` (ADR-015 v1.1 §4 п.4, п.6; D-086):
- `DELETE` на `agent_admins` — деактивация администратора удаляет его строку
  в той же транзакции, что `auth_users.is_active=false` и аудит (иначе
  стателесс-JWT сохраняет админ-доступ до `AUTH_TOKEN_TTL_S`);
- остальные гранты `auth_owner`/`registry_writer`/других ролей не меняются.

Заодно закрывается BL-116: `REVOKE EXECUTE ... FROM PUBLIC` на trigger-функции
`forbid_admin_audit_mutation()` (консистентность с `bump_settings_version`;
функция не SECURITY DEFINER и напрямую не вызывается — вектора не было).

Downgrade отзывает `DELETE` у `auth_owner` и возвращает `EXECUTE` PUBLIC
на trigger-функции (состояние `ctrl_0003`). Применённые миграции не правятся.
"""

from alembic import op

revision = "ctrl_0004_admin_user_grant"
down_revision = "ctrl_0003_admin_contour"
branch_labels = None
depends_on = None

_UPGRADE_SQL = r"""
-- Деактивация администратора: удаление строки agent_admins (ADR-015 §4 п.6).
GRANT DELETE ON agent_admins TO auth_owner;

-- BL-116: trigger-функция аудита не должна быть доступна PUBLIC (консистентность
-- с bump_settings_version; прямой вызов trigger-функций PostgreSQL запрещает).
REVOKE EXECUTE ON FUNCTION forbid_admin_audit_mutation() FROM PUBLIC;
"""

_DOWNGRADE_SQL = r"""
REVOKE DELETE ON agent_admins FROM auth_owner;
GRANT EXECUTE ON FUNCTION forbid_admin_audit_mutation() TO PUBLIC;
"""


def upgrade() -> None:
    op.execute(_UPGRADE_SQL)


def downgrade() -> None:
    op.execute(_DOWNGRADE_SQL)
