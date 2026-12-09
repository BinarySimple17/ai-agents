#!/usr/bin/env bash
# scripts/migrate-split.sh — миграции split-топологии (S75/BL-067 1.4; R5).
#
# control-история → control-PG (POSTGRES_DSN, 5432), business-история →
# business-PG (BUSINESS_POSTGRES_DSN, 5433) под owner-ролью инстанса. Истории
# независимы (ADR-013 §4a.2); каждая — идемпотентный `upgrade head`.
# Legacy-stamp касается только single (`apps/db_migrate.py`); здесь его нет —
# split-стенд всегда на свежих инстансах.
#
# env: аргумент — профиль env (cutover S86/R2): `.env` — split-карта (дефолт);
# `.env.split` больше не генерируется. ALEMBIC_DSN экспортируется на каждый шаг —
# uv --env-file его не перекрывает (проверено на uv 0.11.24: окружение процесса
# приоритетнее файла).
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

ENV_FILE="${1:-.env}"
[ -f "$ENV_FILE" ] || { echo "FAIL: $ENV_FILE не найден — скопируйте .env.example в .env" >&2; exit 1; }

value() {
    local name="$1" line
    line="$(grep -E "^${name}=" "$ENV_FILE" | head -1 || true)"
    printf '%s' "${line#*=}"
}

CONTROL_DSN="$(value POSTGRES_DSN)"
BUSINESS_DSN="$(value BUSINESS_POSTGRES_DSN)"
[ -n "$CONTROL_DSN" ] || { echo "FAIL: POSTGRES_DSN пуст в $ENV_FILE" >&2; exit 1; }
[ -n "$BUSINESS_DSN" ] || { echo "FAIL: BUSINESS_POSTGRES_DSN пуст в $ENV_FILE" >&2; exit 1; }

echo "== control → $(printf '%s' "$CONTROL_DSN" | sed -E 's#://[^@]*@#://***@#') =="
ALEMBIC_DSN="$CONTROL_DSN" uv run --env-file "$ENV_FILE" alembic -c alembic.ini upgrade head

echo "== business → $(printf '%s' "$BUSINESS_DSN" | sed -E 's#://[^@]*@#://***@#') =="
ALEMBIC_DSN="$BUSINESS_DSN" uv run --env-file "$ENV_FILE" alembic -c alembic-business.ini upgrade head

echo "OK: обе истории применены (control 5432, business 5433)"
