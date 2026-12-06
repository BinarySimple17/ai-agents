"""Общий env-раннер двух историй Alembic (S73/BL-067 1.3).

Каждая история — свой script_location (`src/migrations/control` / `business`) и
своя таблица версий; имя таблицы задано в ini (`[alembic] version_table`) —
единственный источник (ruling R1), без него env.py падает fail-fast.

DSN: явный url в Config (его ставит `apps.db_migrate` и тесты) → `ALEMBIC_DSN`
(split-стенд S75 / догон) → `POSTGRES_DSN` (дефолт single). Секретов-дефолтов
в коде нет (S00 правило 4).

Автогенерация off: схема рукописная под er-data-model.md.
"""

from __future__ import annotations

import os

from alembic import context
from alembic.config import Config
from sqlalchemy import engine_from_config, pool

_DSN_ENV_VARS = ("ALEMBIC_DSN", "POSTGRES_DSN")
# Миграции рукописные (схема = er-data-model.md), autogenerate не используется
_TARGET_METADATA = None


def _resolve_dsn(config: Config) -> str:
    dsn = config.get_main_option("sqlalchemy.url")
    if not dsn:
        for env_var in _DSN_ENV_VARS:
            dsn = os.environ.get(env_var)
            if dsn:
                break
    if not dsn:
        raise RuntimeError(
            "DSN не задан — нужен ALEMBIC_DSN или POSTGRES_DSN (скопируйте "
            ".env.example в .env; fail-fast: секретов-дефолтов в коде нет — S00 правило 4)."
        )
    return dsn


def _version_table(config: Config) -> str:
    version_table = config.get_main_option("version_table")
    if not version_table:
        raise RuntimeError(
            "В ini не задан [alembic] version_table — у каждой истории своя таблица "
            "версий (S73 ruling R1); без неё истории затрут друг друга."
        )
    return version_table


def run_migrations() -> None:
    """Точка входа env.py истории: офлайн/онлайн прогон с её version_table."""
    from logging.config import fileConfig

    config = context.config

    if config.config_file_name is not None:
        fileConfig(config.config_file_name)

    dsn = _resolve_dsn(config)
    version_table = _version_table(config)
    # ConfigParser интерполирует %: percent-encoded пароли экранируются.
    config.set_main_option("sqlalchemy.url", dsn.replace("%", "%%"))

    if context.is_offline_mode():
        context.configure(
            url=dsn,
            target_metadata=_TARGET_METADATA,
            version_table=version_table,
            literal_binds=True,
            dialect_opts={"paramstyle": "named"},
        )
        with context.begin_transaction():
            context.run_migrations()
        return

    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    with connectable.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=_TARGET_METADATA,
            version_table=version_table,
        )
        with context.begin_transaction():
            context.run_migrations()
