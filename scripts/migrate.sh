#!/usr/bin/env bash
# scripts/migrate.sh — единая точка инициализации схемы split-контура (S11002).
# Две независимые истории Alembic:
#   control  (alembic.ini)         → POSTGRES_DSN          (control-БД)
#   business (alembic-business.ini) → BUSINESS_POSTGRES_DSN (business-БД)
# Префикс DSN/пароли не печатаются: env.py выводит только host:port/db.
# Preflight fail-closed: legacy-том V5 (alembic_version без таблицы версий
# новой истории) → отказ с инструкцией пересоздать том (без автоматического stamp).
set -euo pipefail

cd "$(dirname "$0")/.."

if [ ! -f .env ]; then
    echo "ОШИБКА: .env не найден — скопируйте .env.example в .env и заполните." >&2
    exit 1
fi

uv run --env-file .env python -m migrations.preflight
uv run --env-file .env alembic -c alembic.ini upgrade head
uv run --env-file .env alembic -c alembic-business.ini upgrade head
