#!/usr/bin/env bash
# Единая точка инициализации схемы (S73/BL-067 1.3): две истории Alembic.
# Семантика `make infra-migrate` сохранена: legacy-том → stamp обоих baseline
# без DDL; свежий том → upgrade head control → business; повторный прогон — no-op.
# Логика и fail-closed проверка версии legacy-тома — apps/db_migrate.py (R4).
# Аргумент — профиль env (cutover S86/R2): `.env` — split (дефолт), `.env.single` —
# co-located (якоря/однотопологический прогон). Разделение плоскостей в split
# по-прежнему запрещено здесь (R5 S75) — вход scripts/migrate-split.sh.
set -euo pipefail

ENV_FILE="${1:-.env}"
cd "$(dirname "$0")/.."
exec uv run --env-file "$ENV_FILE" python -m apps.db_migrate
