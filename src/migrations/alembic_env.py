"""Общая механика env.py двух независимых историй Alembic (S11002, ADR-013).

У каждой истории свой `script_location`, своя `version_table` (задаётся в ini —
единственный источник имени) и свой канал DSN:

- control (`alembic.ini`) → `ALEMBIC_DSN` или `POSTGRES_DSN`;
- business (`alembic-business.ini`) → `ALEMBIC_DSN` или `BUSINESS_POSTGRES_DSN`.

Явный `sqlalchemy.url` в Config (его ставят `scripts/migrate.sh`/тесты)
приоритетнее env. В лог печатается только безопасная цель `host:port/db`
без пользователя/пароля/query (секреты не раскрываются — S00 правило 4).

Автогенерация off: схема рукописная под docs/diagrams/er-data-model.md.
"""

from __future__ import annotations

import os
from logging.config import fileConfig
from urllib.parse import urlsplit

from alembic import context
from alembic.config import Config
from sqlalchemy import engine_from_config, pool

# Миграции рукописные (схема = er-data-model.md), autogenerate не используется
_TARGET_METADATA = None
_DEFAULT_POSTGRES_PORT = 5432


def _resolve_dsn(config: Config, env_var: str) -> str:
    """DSN истории: явный url → ALEMBIC_DSN → профильная переменная плоскости."""
    dsn = config.get_main_option("sqlalchemy.url")
    if not dsn:
        dsn = os.environ.get("ALEMBIC_DSN") or os.environ.get(env_var)
    if not dsn:
        raise RuntimeError(
            f"DSN для истории не задан — нужен {env_var} (или ALEMBIC_DSN) в .env; "
            "fail-fast: секретов-дефолтов в коде нет — S00 правило 4."
        )
    return dsn


def _version_table(config: Config) -> str:
    """Имя таблицы версий — только из ini (у историй они независимы)."""
    version_table = config.get_main_option("version_table")
    if not version_table:
        raise RuntimeError(
            "В ini не задан [alembic] version_table — у каждой истории своя таблица "
            "версий (две независимые истории Alembic, S11002)."
        )
    return version_table


def describe_dsn(dsn: str) -> str:
    """Безопасная цель `host:port/db` — без кредов и параметров подключения."""
    parts = urlsplit(dsn)
    host = parts.hostname or "?"
    port = parts.port or _DEFAULT_POSTGRES_PORT
    database = parts.path.lstrip("/") or "?"
    return f"{host}:{port}/{database}"


def run_migrations(history: str, env_var: str) -> None:
    """Точка входа env.py истории: offline/online прогон с её version_table."""
    config = context.config

    if config.config_file_name is not None:
        fileConfig(config.config_file_name)

    dsn = _resolve_dsn(config, env_var)
    version_table = _version_table(config)
    # ConfigParser интерполирует %: percent-encoded пароли экранируются.
    config.set_main_option("sqlalchemy.url", dsn.replace("%", "%%"))
    print(
        f"[alembic:{history}] target {describe_dsn(dsn)} (version_table={version_table})",
        flush=True,
    )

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
