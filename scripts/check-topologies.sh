#!/usr/bin/env bash
# scripts/check-topologies.sh — гейт обеих топологий (S75/BL-067 1.4; R6).
#
# single (co-located, .env) → split (control-PG + business-PG, .env.split):
# каждая топология поднимается, мигрирует и прогоняет общий интеграционный
# subset (схема/права/каталог, executor, реестр источников, интроспекция S78). fail-closed:
# любой шаг zero → exit != 0. Тома не удаляются (`down -v` запрещён, D-048).
#
# Режим: `both` (дефолт), `single`, `split` — для CI-шага и локальной отладки.
# split-тесты не скипаются молча: conftest при DB_TOPOLOGY=split и недоступном
# 5433 падает с причиной, а не пропускает набор.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

MODE="${1:-both}"
SUBSET=(
    src/tests/integration/test_infra_schema.py
    src/tests/integration/test_resolve_access.py
    src/tests/integration/test_execute_sql.py
    src/tests/integration/test_source_registry.py
    src/tests/integration/test_capability_check.py
    src/tests/integration/test_source_catalog.py
    # S83/BL-067 3.1: CI-гейт читает реестр на control, пробы — на data plane;
    # в split это разные инстансы — путь обязан проверяться обеими топологиями.
    src/tests/integration/test_edge_ci_gate.py
)

run_single() {
    echo "== single: up + migrate + ingest + pytest =="
    make infra-up
    make infra-migrate
    # S81/BL-067 2.6: runtime-каталог читает снимок — без ingest snapshot-путь
    # не тестируется (нет снимка → fail-closed, а не «тихо зелено»).
    make ingest-source-catalog
    DB_TOPOLOGY=single uv run --env-file .env pytest -q "${SUBSET[@]}"
    echo "OK: single"
}

run_split() {
    echo "== split: env + up + migrate + ingest + pytest =="
    bash scripts/split-env.sh
    make infra-split-up
    make infra-split-migrate
    # Снимок — из split-карты DSN: agent_ro@business-PG (make-цель читает .env
    # single и дала бы снимок чужого инстанса).
    uv run --env-file .env.split python -m apps.ingest_source_catalog
    DB_TOPOLOGY=split uv run --env-file .env.split pytest -q "${SUBSET[@]}"
    echo "OK: split"
}

case "$MODE" in
    single) run_single ;;
    split) run_split ;;
    both) run_single; run_split ;;
    *) echo "Usage: $0 [both|single|split]" >&2; exit 2 ;;
esac
