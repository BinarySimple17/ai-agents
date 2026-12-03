"""Миграция 0014 (S53/feat-030, BL-047 этап 3): схема auth — пользователи и хэши паролей.

Канон:
- ADR-005 «аутентификация вне агента»: таблица паролей живёт в отдельной схеме
  `auth` под ролью-владельцем `auth_owner`; грантов агентным ролям
  (`agent_ro`, `agent_planner`, `agent_trace`, `registry_writer`,
  `agent_analytics`) нет вовсе — deny-by-default (security §2).
- Отдельная схема — дополнительный рубеж: AST-валидатор пропускает только
  `public` (domain/sql_validation), таблица паролей отсекается и им.
- Роль — кластерный объект: условное создание по паттерну 0002, пароль из
  `.env` (`AUTH_OWNER_PASSWORD`, fail-fast: секретов-дефолтов в коде нет).
- Демо-пароли в миграцию не попадают (секрет в git): идемпотентный сид — при
  старте сервиса auth из `.env` (`composition/auth_runtime.py`).
- FK из `agent_user_roles` нет: пользователь — не сущность прав агента
  (er-data-model; замена на Keycloak — только ключ проверки в конфиге).

ER-модель — docs/diagrams/er-data-model.md, та же правка (AGENTS.md Escalation).
"""

import os

from alembic import op

revision = "s53_0014_auth_users"
down_revision = "s49_0013_trace_audit_views"
branch_labels = None
depends_on = None

_AUTH_ROLE = "auth_owner"
_AUTH_PASSWORD_ENV = "AUTH_OWNER_PASSWORD"
_AUTH_SCHEMA = "auth"
_AUTH_TABLE = f"{_AUTH_SCHEMA}.auth_users"


def _sql_literal(value: str) -> str:
    """Экранирование строкового литерала для SQL (пароль приходит из .env)."""
    return "'" + value.replace("'", "''") + "'"


def upgrade() -> None:
    password = os.environ.get(_AUTH_PASSWORD_ENV)
    if not password:
        raise RuntimeError(
            f"{_AUTH_PASSWORD_ENV} не задан — скопируйте .env.example в .env "
            "(fail-fast: пароли ролей только из .env — S00 правило 4, security.md §2.1)."
        )

    # Роль — кластерный объект: условное создание (повтор на другом инстансе
    # кластера не падает DuplicateObject), пароль синхронизируется с .env (0002).
    op.execute(
        f"DO $$ BEGIN "
        f"IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = '{_AUTH_ROLE}') THEN "
        f"CREATE ROLE {_AUTH_ROLE} LOGIN PASSWORD {_sql_literal(password)} "
        f"NOSUPERUSER NOINHERIT; "
        f"ELSE ALTER ROLE {_AUTH_ROLE} WITH LOGIN PASSWORD {_sql_literal(password)}; "
        f"END IF; END $$;"
    )

    # Схема принадлежит роли паролей; PUBLIC (включая агентные роли) — никаких прав
    op.execute(f"CREATE SCHEMA IF NOT EXISTS {_AUTH_SCHEMA} AUTHORIZATION {_AUTH_ROLE}")
    op.execute(f"REVOKE ALL ON SCHEMA {_AUTH_SCHEMA} FROM PUBLIC")

    op.execute(
        f"CREATE TABLE {_AUTH_TABLE} ("
        "user_id text PRIMARY KEY, "
        "password_hash text NOT NULL, "
        "is_active boolean NOT NULL DEFAULT true"
        ")"
    )
    op.execute(f"ALTER TABLE {_AUTH_TABLE} OWNER TO {_AUTH_ROLE}")


def downgrade() -> None:
    op.execute(f"DROP TABLE IF EXISTS {_AUTH_TABLE}")
    op.execute(f"DROP SCHEMA IF EXISTS {_AUTH_SCHEMA}")
    # DROP OWNED снимает гранты в текущей БД, затем роль удаляется (прецедент 0002)
    op.execute(f"DROP OWNED BY {_AUTH_ROLE}")
    op.execute(f"DROP ROLE IF EXISTS {_AUTH_ROLE}")
