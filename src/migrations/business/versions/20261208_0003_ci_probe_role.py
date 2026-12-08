"""Роль CI-проб активации рёбер (S83/BL-067 3.1; ADR-013 §4a.9, ADR-006 §4.2).

Контекст: CI-гейт `draft → active` проверяет ребро «по факту» — уникальность
ключа, долю сирот, измеренный fan-out, value-overlap и join-probe. Это **чтение
данных** источника вне пользовательского запроса, поэтому канон (ADR-013 §5,
research §9) требует отдельной сервисной роли: `agent_ro` — роль исполнителя с
RLS-политикой по `app.user_id`; подстановка пользовательского scope в аудит БД
недопустима (canon-check S83 B1/B2, R3).

Решение владельца 2026-12-08: вариант A — роль создаётся business-историей
(«роли создаёт история своей плоскости», ADR-013 §4a.2) и получает:

- `default_transaction_read_only = on` и `statement_timeout` — второй замок
  read-only и предел пробы (прецедент `agent_ro`, рубеж 5);
- `GRANT SELECT` по allowlist демо-мира — табличные права, не колонковые:
  ключом ребра бывает любая объявленная колонка (PII-метки машинно не известны,
  residual risk — docs/RISKS.md);
- собственную RLS-политику `agent_ci_allowed_tables ... USING (true)`: пробы
  меряют данные всего объявленного мира, а не подмножество прав пользователя.

Запись в реестр эта роль не получает: пробы read-only, `ci_report` пишет
сервисный DSN gate runner (S79/R4). Пароль — `AGENT_CI_PASSWORD` из `.env`
(fail-fast: секретов-дефолтов в коде нет, S00 правило 4).

Downgrade снимает политики и гранты плоскости; роль не удаляется — кластерный
объект общий для обеих историй (прецедент baseline, ruling R2).
"""

import os

from alembic import op

revision = "biz_0003_ci_probe_role"
down_revision = "biz_0002_revoke_planner_grants"
branch_labels = None
depends_on = None

# Имя роли — контракт с Settings.agent_ci_dsn/default и .env.example.
_CI_PROBE_ROLE = "agent_ci_probe"
_CI_PROBE_PASSWORD_ENV = "AGENT_CI_PASSWORD"

_BUSINESS_TABLES = (
    "customers",
    "campaigns",
    "products",
    "orders",
    "order_items",
    "employees",
    "bonuses",
)


def _sql_literal(value: str) -> str:
    """Экранирование строкового литерала (пароль приходит из .env)."""
    return "'" + value.replace("'", "''") + "'"


def _create_role_sql() -> str:
    """CREATE ROLE if absent (ruling R2: без ALTER — атрибуты не перетираются)."""
    password = os.environ.get(_CI_PROBE_PASSWORD_ENV)
    if not password:
        raise RuntimeError(
            f"{_CI_PROBE_PASSWORD_ENV} не задан — скопируйте .env.example в .env "
            "(fail-fast: пароли ролей только из .env — S00 правило 4)."
        )
    return (
        "DO $$ BEGIN "
        f"IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = '{_CI_PROBE_ROLE}') THEN "
        f"CREATE ROLE {_CI_PROBE_ROLE} LOGIN PASSWORD {_sql_literal(password)} "
        "NOSUPERUSER NOINHERIT; "
        "END IF; END $$;"
    )


def upgrade() -> None:
    op.execute(_create_role_sql())
    # Рубеж read-only + предел пробы — настройки роли (идемпотентны).
    op.execute(f"ALTER ROLE {_CI_PROBE_ROLE} SET default_transaction_read_only = on")
    op.execute(f"ALTER ROLE {_CI_PROBE_ROLE} SET statement_timeout = '30s'")
    op.execute(f"GRANT USAGE ON SCHEMA public TO {_CI_PROBE_ROLE}")
    op.execute(f"GRANT SELECT ON {', '.join(_BUSINESS_TABLES)} TO {_CI_PROBE_ROLE}")
    # Таблицы уже под RLS (baseline 0004→0011): без политики роль увидит 0 строк
    # и «тихие нули» пройдут гейт — политика обязательна тем же коммитом.
    for table in _BUSINESS_TABLES:
        op.execute(
            f"CREATE POLICY agent_ci_allowed_tables ON {table} FOR SELECT "
            f"TO {_CI_PROBE_ROLE} USING (true)"
        )


def downgrade() -> None:
    for table in _BUSINESS_TABLES:
        op.execute(f"DROP POLICY IF EXISTS agent_ci_allowed_tables ON {table}")
    op.execute(f"REVOKE SELECT ON {', '.join(_BUSINESS_TABLES)} FROM {_CI_PROBE_ROLE}")
    op.execute(f"REVOKE USAGE ON SCHEMA public FROM {_CI_PROBE_ROLE}")
    # Роль не удаляется: кластерный объект общих историй (прецедент baseline).
