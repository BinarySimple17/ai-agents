#!/usr/bin/env bash
# scripts/single-env.sh — co-located профиль topology=single (cutover S86, D-054/R2).
#
# Генерирует `.env.single` из `.env` (split-карта — дефолт после cutover; в git не
# попадает): все каналы — на control-PG (`127.0.0.1:5432`, в compose-сети —
# `postgres:5432`), `DB_TOPOLOGY=single`. Профиль нужен якорям ДЗ и
# однотопологическому прогону (`make check-topologies` single-нога,
# `HW06_SMOKE_TOPOLOGY=single`): `ENV_FILE=.env.single make infra-up`.
# Идемпотентен: повторный запуск перезаписывает `.env.single` теми же значениями.
# Тома не трогает; секретов в git не пишет.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SRC="$ROOT/.env"
OUT="$ROOT/.env.single"

[ -f "$SRC" ] || { echo "FAIL: .env не найден — скопируйте .env.example в .env" >&2; exit 1; }

value() {
    local name="$1" line
    line="$(grep -E "^${name}=" "$SRC" | head -1 || true)"
    printf '%s' "${line#*=}"
}

require() {
    local name="$1" value="$2"
    [ -n "$value" ] || { echo "FAIL: $name пуст в .env" >&2; exit 1; }
}

# Порт data plane — из BUSINESS_POSTGRES_PORT (единый источник с compose), не литерал.
DATA_PORT="$(value BUSINESS_POSTGRES_PORT)"
DATA_PORT="${DATA_PORT:-5433}"

business_to_host() {
    printf '%s' "$1" | sed -E "s#@127\\.0\\.0\\.1:${DATA_PORT}/#@127.0.0.1:5432/#"
}

business_to_container() {
    printf '%s' "$1" | sed -E 's#@business-postgres:5432/#@postgres:5432/#'
}

RO_DSN="$(value AGENT_RO_DSN)"; require AGENT_RO_DSN "$RO_DSN"
RO_CONTAINER_DSN="$(value AGENT_RO_CONTAINER_DSN)"; require AGENT_RO_CONTAINER_DSN "$RO_CONTAINER_DSN"
CI_DSN="$(value AGENT_CI_DSN)"; require AGENT_CI_DSN "$CI_DSN"
CI_CONTAINER_DSN="$(value AGENT_CI_CONTAINER_DSN)"; require AGENT_CI_CONTAINER_DSN "$CI_CONTAINER_DSN"
BUSINESS_DSN="$(value BUSINESS_POSTGRES_DSN)"; require BUSINESS_POSTGRES_DSN "$BUSINESS_DSN"

case "$BUSINESS_DSN" in
    *":${DATA_PORT}/"*) ;;
    *) echo "FAIL: BUSINESS_POSTGRES_DSN не на порту ${DATA_PORT} (BUSINESS_POSTGRES_PORT)" >&2; exit 1 ;;
esac

DATA_HOST_DSN="$(business_to_host "$RO_DSN")"
DATA_CONTAINER_DSN="$(business_to_container "$RO_CONTAINER_DSN")"
CI_HOST_DSN="$(business_to_host "$CI_DSN")"
CI_CONTAINER_SINGLE="$(business_to_container "$CI_CONTAINER_DSN")"

TMP="$(mktemp)"
trap 'rm -f "$TMP"' EXIT
# Всё из .env, кроме ключей, которые single-профиль переопределяет.
grep -vE '^(DB_TOPOLOGY|AGENT_RO_DSN|AGENT_RO_CONTAINER_DSN|AGENT_CI_DSN|AGENT_CI_CONTAINER_DSN)=' \
    "$SRC" > "$TMP"
cat >> "$TMP" <<EOF

# --- Сгенерировано scripts/single-env.sh (S86): co-located профиль ---
DB_TOPOLOGY=single
AGENT_RO_DSN=${DATA_HOST_DSN}
AGENT_RO_CONTAINER_DSN=${DATA_CONTAINER_DSN}
AGENT_CI_DSN=${CI_HOST_DSN}
AGENT_CI_CONTAINER_DSN=${CI_CONTAINER_SINGLE}
EOF
mv "$TMP" "$OUT"
echo "OK: .env.single (DB_TOPOLOGY=single, data plane → 5432/postgres)"
