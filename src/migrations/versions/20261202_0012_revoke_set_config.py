"""Миграция 0012 (S35, fix-волна C1 ревью): отзыв `set_config` у пользовательских ролей.

Находка ревью C1: RLS-политика 0011 читает `current_setting('app.allowed_tables')`,
но custom GUC пишется **любой ролью** через `set_config`, а `set_config` по
умолчанию доступен PUBLIC. Сырой SQL при обходе валидатора мог выставить себе
любой список таблиц одной инструкцией:

    WITH s AS MATERIALIZED (SELECT set_config('app.allowed_tables','employees',true))
    SELECT e.* FROM employees e, s

(проверено на стенде: 12 строк `employees` при scope `{orders}`); тем же приёмом
спуфились `app.user_id`/`app.trace_id` (корреляция аудита).

Фикс: `REVOKE EXECUTE ON FUNCTION pg_catalog.set_config(text, text, boolean)`
у PUBLIC и `agent_ro` — пользовательский SQL не может переписать GUC рубежа.
Исполнитель выставляет значения через `SET LOCAL ... = <Literal>` (utility-
инструкция, которую нельзя вложить в SELECT; multi-command режет `prepare=True`).
Миграция 0011 не правится (D-028) — правка отдельным файлом.

downgrade возвращает дефолтный грант PUBLIC (built-in функции PostgreSQL).
"""

from alembic import op

revision = "s35_0012_revoke_set_config"
down_revision = "s35_0011_rls_allowed_tables"
branch_labels = None
depends_on = None

_SET_CONFIG_SIGNATURE = "pg_catalog.set_config(text, text, boolean)"
# Роли, исполняющие пользовательский SQL (источник forgeable GUC). PUBLIC —
# дефолтный грант встроенной функции; agent_ro — явно (защита от будущих грантов).
_REVOKE_FROM = "PUBLIC, agent_ro"


def upgrade() -> None:
    op.execute(f"REVOKE EXECUTE ON FUNCTION {_SET_CONFIG_SIGNATURE} FROM {_REVOKE_FROM}")


def downgrade() -> None:
    op.execute(f"GRANT EXECUTE ON FUNCTION {_SET_CONFIG_SIGNATURE} TO PUBLIC")
