"""Миграция 0011 (S35): рубеж 5 — RLS по списку разрешённых таблиц (аудит 2026-11-23 E2).

Проблема (E2): рубеж 5 (0004) проверял только read-only и непустой `app.user_id`
на `employees`/`bonuses`; обход валидатора сырым SQL оставлял чтение прочих
бизнес-таблиц. Рекомендация аудита №2: RLS на всех бизнес-таблицах по списку
разрешённых таблиц, который выставляет исполнитель, — при обходе валидатора
чужие таблицы возвращают 0 строк (колонки остаются за рубежами 2–4).

Дизайн (ruling ARCH-GATE S35):
- 7 бизнес-таблиц (0001: витрина заказов + HR-домен): `ENABLE ROW LEVEL SECURITY`
  + ровно ОДНА политика на таблицу `FOR SELECT TO agent_ro`:
  `current_setting('app.user_id', true) IS NOT NULL
   AND '<таблица>' = ANY(string_to_array(current_setting('app.allowed_tables', true), ','))`.
  PERMISSIVE-политики складываются через ИЛИ — вторая политика рядом с 0004
  расширила бы доступ, поэтому политика 0004 (`agent_ro_requires_user_id`)
  снимается и заменяется этой (условие «user_id выставлен» сохранено внутри).
- Fail-closed по построению: `app.allowed_tables` не выставлен →
  `current_setting(..., true)` = NULL → `string_to_array(NULL, ',')` = NULL →
  `= ANY(NULL)` = NULL → строк нет. Пустая строка → массив `{""}` → совпадений нет.
  Список таблиц — из проверенных прав пользователя (state.permissions), не из SQL.
- `ENABLE` без `FORCE` — прецедент 0004: владелец (миграции/сид) не режется;
  `agent_planner` с SELECT-грантом 0002 на бизнес-таблицах теперь получает
  0 строк (default-deny RLS) — это осознанная граница: планёр читает реестр,
  права-таблицы и `information_schema` (RLS на каталог/has_table_privilege не
  влияет, `columns_catalog` S33 жив); ассерт — test_infra_schema.
- Re-homing-совместимость (S47/рамка §10.1, R8; ADR-013): политики — данные
  бизнес-истории Alembic, при разделении БД (BL-067 волна 1) переезжают в
  бизнес-историю без обнуления — этот файл отдельный, применённые не правятся
  (D-028).
"""

from alembic import op

revision = "s35_0011_rls_allowed_tables"
down_revision = "s26_0010_hybrid_memory_fts"
branch_labels = None
depends_on = None

# Бизнес-таблицы схемы 0001 (7): витрина заказов + HR-домен.
_BUSINESS_TABLES = (
    "customers",
    "campaigns",
    "products",
    "orders",
    "order_items",
    "employees",
    "bonuses",
)

# Политика 0004, которую заменяет новая (снять перед созданием новой: PERMISSIVE
# складываются через ИЛИ — оставленная расширила бы доступ).
_LEGACY_POLICY_NAME = "agent_ro_requires_user_id"
_LEGACY_POLICY_TABLES = ("employees", "bonuses")

# Новая политика: рубеж 5 — таблица входит в список разрешённых прогона.
_POLICY_NAME = "agent_ro_allowed_tables"


def _create_allowed_tables_policy(table: str) -> None:
    op.execute(
        f"CREATE POLICY {_POLICY_NAME} ON {table} "
        "FOR SELECT TO agent_ro "
        f"USING (current_setting('app.user_id', true) IS NOT NULL "
        f"AND '{table}' = ANY("
        "string_to_array(current_setting('app.allowed_tables', true), ',')))"
    )


def upgrade() -> None:
    for table in _LEGACY_POLICY_TABLES:
        op.execute(f"DROP POLICY IF EXISTS {_LEGACY_POLICY_NAME} ON {table}")
    for table in _BUSINESS_TABLES:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        _create_allowed_tables_policy(table)


def downgrade() -> None:
    # Возврат к состоянию 0004: снять новую политику со всех таблиц, RLS
    # оставить только на чувствительных (employees/bonuses) и вернуть tripwire.
    for table in _BUSINESS_TABLES:
        op.execute(f"DROP POLICY IF EXISTS {_POLICY_NAME} ON {table}")
        op.execute(f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY")
    for table in _LEGACY_POLICY_TABLES:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY {_LEGACY_POLICY_NAME} ON {table} "
            "FOR SELECT TO agent_ro "
            "USING (current_setting('app.user_id', true) IS NOT NULL)"
        )
