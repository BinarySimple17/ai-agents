"""Preflight миграций split-контура (S11002, rulings ARCH-GATE 2).

Проверяет СУЩЕСТВУЮЩИЕ тома до запуска Alembic и fail-closed отказывает,
если на control/business-томе лежит legacy-таблица версий V5 без таблицы
версий новой истории: автоматический `stamp` не поддерживается (trap 4
S11002), старые бизнес-таблицы в control-БД тоже признак V5-тома.

Секреты не печатаются: сообщение содержит только имя плоскости, имя env и
команду восстановления.
"""

from __future__ import annotations

import os
import sys

import psycopg

# Имя legacy-таблицы версий V5 (до S11002) и новые таблицы историй.
LEGACY_VERSION_TABLE = "alembic_version"
CONTROL_VERSION_TABLE = "alembic_version_control"
BUSINESS_VERSION_TABLE = "alembic_version_business"
_CONNECT_TIMEOUT_S = 5  # fail-fast: недоступный DSN не должен вешать preflight

_LEGACY_ERROR = (
    "{plane}: обнаружен legacy-том V5 (таблица {legacy} без {current}). "
    "Автоматический stamp не поддерживается (S11002): пересоздайте том "
    "(`make infra-down && docker compose down -v` — удалит локальные данные), "
    "затем `make infra-up && make infra-migrate`."
)


def _table_exists(conn: psycopg.Connection, table: str) -> bool:
    row = conn.execute(
        "SELECT to_regclass(%s) IS NOT NULL",
        (f"public.{table}",),
    ).fetchone()
    return bool(row and row[0])


def _require_dsn(env_var: str) -> str:
    dsn = os.environ.get(env_var, "").strip()
    if not dsn:
        raise RuntimeError(
            f"{env_var} не задан — скопируйте .env.example в .env "
            "(fail-fast: секретов-дефолтов в коде нет — S00 правило 4)."
        )
    return dsn


def check_target(
    *,
    plane: str,
    env_var: str,
    version_table: str,
    legacy_table: str = LEGACY_VERSION_TABLE,
) -> None:
    """Отказ на legacy-томе плоскости; пустой/новый том проходит."""
    dsn = _require_dsn(env_var)
    with psycopg.connect(dsn, connect_timeout=_CONNECT_TIMEOUT_S) as conn:
        has_legacy = _table_exists(conn, legacy_table)
        has_current = _table_exists(conn, version_table)
    if has_legacy and not has_current:
        raise RuntimeError(
            _LEGACY_ERROR.format(plane=plane, legacy=legacy_table, current=version_table)
        )


def main() -> int:
    """Точка входа `python -m migrations.preflight` (вызывается migrate.sh)."""
    try:
        # control: legacy-том V5 содержит alembic_version (и бизнес-таблицы).
        check_target(
            plane="control",
            env_var="POSTGRES_DSN",
            version_table=CONTROL_VERSION_TABLE,
        )
        check_target(
            plane="business",
            env_var="BUSINESS_POSTGRES_DSN",
            version_table=BUSINESS_VERSION_TABLE,
        )
    except Exception as exc:  # noqa: BLE001 — граница CLI: понятная ошибка и код 1
        print(f"ОШИБКА preflight миграций: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
