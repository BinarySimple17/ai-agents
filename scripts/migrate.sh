#!/usr/bin/env bash
# Единая точка инициализации схемы (S73/BL-067 1.3): две истории Alembic.
# Семантика `make infra-migrate` сохранена: legacy-том → stamp обоих baseline
# без DDL; свежий том → upgrade head control → business; повторный прогон — no-op.
# Логика и fail-closed проверка версии legacy-тома — apps/db_migrate.py (R4).
set -euo pipefail

cd "$(dirname "$0")/.."
exec uv run --env-file .env python -m apps.db_migrate
