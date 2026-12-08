#!/usr/bin/env bash
# scripts/split-env.sh — окружение split-топологии (S75/BL-067 1.4; R4).
#
# Генерирует `.env.split` из `.env` (в git не попадает): явные DSN обеих
# плоскостей, без подстановки паролей в compose. Различия split — только карта:
#   - host/container-DSN исполнителя → business-PG (5433 / business-postgres:5432);
#     с S81/R3 интроспекция снимка идёт под этой же ролью agent_ro;
#   - CI-канал проб agent_ci (S83/R3) — тот же data plane: пробы читают данные
#     источника, значит обязаны ходить на business-PG, а не на control;
#   - control-каналы остаются на control-PG (5432/postgres); legacy-ключи
#     AGENT_CATALOG_DSN вычищаются — канал каталога удалён.
# Валидатор Settings дополнительно проверяет endpoint'ы (ADR-013 §4a.1).
#
# Идемпотентен: повторный запуск перезаписывает `.env.split` теми же значениями.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SRC="$ROOT/.env"
OUT="$ROOT/.env.split"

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

# Порт data plane — из BUSINESS_POSTGRES_PORT (единый источник с compose),
# а не литерал: смена порта в .env не должна давать «конфиг валиден, коннект нет».
DATA_PORT="$(value BUSINESS_POSTGRES_PORT)"
DATA_PORT="${DATA_PORT:-5433}"

host_to_business() {
    printf '%s' "$1" | sed -E "s#@127\\.0\\.0\\.1:5432/#@127.0.0.1:${DATA_PORT}/#"
}

container_to_business() {
    printf '%s' "$1" | sed -E 's#@postgres:5432/#@business-postgres:5432/#'
}

RO_DSN="$(value AGENT_RO_DSN)"; require AGENT_RO_DSN "$RO_DSN"
RO_CONTAINER_DSN="$(value AGENT_RO_CONTAINER_DSN)"; require AGENT_RO_CONTAINER_DSN "$RO_CONTAINER_DSN"
CI_DSN="$(value AGENT_CI_DSN)"; require AGENT_CI_DSN "$CI_DSN"
CI_CONTAINER_RAW="$(value AGENT_CI_CONTAINER_DSN)"; require AGENT_CI_CONTAINER_DSN "$CI_CONTAINER_RAW"
BUSINESS_DSN="$(value BUSINESS_POSTGRES_DSN)"; require BUSINESS_POSTGRES_DSN "$BUSINESS_DSN"
BUSINESS_PASSWORD="$(value BUSINESS_POSTGRES_PASSWORD)"; require BUSINESS_POSTGRES_PASSWORD "$BUSINESS_PASSWORD"

case "$BUSINESS_DSN" in
    *":${DATA_PORT}/"*) ;;
    *) echo "FAIL: BUSINESS_POSTGRES_DSN не на порту ${DATA_PORT} (BUSINESS_POSTGRES_PORT)" >&2; exit 1 ;;
esac

DATA_HOST_DSN="$(host_to_business "$RO_DSN")"
DATA_CONTAINER_DSN="$(container_to_business "$RO_CONTAINER_DSN")"
CI_HOST_DSN="$(host_to_business "$CI_DSN")"
CI_CONTAINER_BUSINESS="$(container_to_business "$CI_CONTAINER_RAW")"
[ "$DATA_HOST_DSN" = "$RO_DSN" ] && {
    echo "FAIL: AGENT_RO_DSN не на 127.0.0.1:5432 — split-перезапись endpoint'а не применилась" >&2
    exit 1
}
[ "$DATA_CONTAINER_DSN" = "$RO_CONTAINER_DSN" ] && {
    echo "FAIL: AGENT_RO_CONTAINER_DSN не на postgres:5432 — split-перезапись endpoint'а не применилась" >&2
    exit 1
}
[ "$CI_HOST_DSN" = "$CI_DSN" ] && {
    echo "FAIL: AGENT_CI_DSN не на 127.0.0.1:5432 — split-перезапись endpoint'а не применилась" >&2
    exit 1
}
[ "$CI_CONTAINER_BUSINESS" = "$CI_CONTAINER_RAW" ] && {
    echo "FAIL: AGENT_CI_CONTAINER_DSN не на postgres:5432 — split-перезапись endpoint'а не применилась" >&2
    exit 1
}

TMP="$(mktemp)"
trap 'rm -f "$TMP"' EXIT
# Всё из .env, кроме ключей, которые split переопределяет/удаляет. Канал каталога
# удалён S81/R3: legacy-ключи вычищаются из .env.split, чтобы не расходились с
# картой DSN (интроспекция идёт под AGENT_RO_DSN).
grep -vE '^(DB_TOPOLOGY|AGENT_RO_DSN|AGENT_RO_CONTAINER_DSN|AGENT_CI_DSN|AGENT_CI_CONTAINER_DSN|AGENT_CATALOG_DSN|AGENT_CATALOG_CONTAINER_DSN)=' \
    "$SRC" > "$TMP"
cat >> "$TMP" <<EOF

# --- Сгенерировано scripts/split-env.sh (S75): split-топология ---
DB_TOPOLOGY=split
AGENT_RO_DSN=${DATA_HOST_DSN}
AGENT_RO_CONTAINER_DSN=${DATA_CONTAINER_DSN}
AGENT_CI_DSN=${CI_HOST_DSN}
AGENT_CI_CONTAINER_DSN=${CI_CONTAINER_BUSINESS}
EOF
mv "$TMP" "$OUT"
echo "OK: .env.split (DB_TOPOLOGY=split, data plane → ${DATA_PORT}/business-postgres)"
