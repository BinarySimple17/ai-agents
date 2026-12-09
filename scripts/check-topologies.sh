#!/usr/bin/env bash
# scripts/check-topologies.sh — гейт обеих топологий (S75/BL-067 1.4; R6).
#
# Cutover S86 (R2): split (`.env`, дефолт) → single (co-located, `.env.single`,
# генерируется scripts/single-env.sh). Каждая топология поднимается, мигрирует и
# прогоняет общий интеграционный subset (схема/права/каталог, executor, реестр
# источников, интроспекция S78). fail-closed: любой шаг zero → exit != 0.
# Тома не удаляются (`down -v` запрещён, D-048). Порядок — split первым: он
# дефолт, и его поломка не должна маскироваться успехом co-located профиля.
#
# Режим: `both` (дефолт), `single`, `split` — для CI-шага и локальной отладки.
# split-тесты не скипаются молча: явный DB_TOPOLOGY=split (здесь) при недоступном
# 5433 падает с причиной, а не пропускает набор (R6 S75; S86/R1 — строгость
# привязана к явному прогону, не к значению из `.env`).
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
    # S90/BL-105: evidence кандидатов — та же развилка (очередь/evidence на
    # control, пробы на business-PG); политика комментариев читается из control.
    src/tests/integration/test_edge_ci_gate.py
    src/tests/integration/test_fk_candidate_evidence.py
    src/tests/integration/test_source_suppressions.py
)

run_single() {
    echo "== single: env.single + up + migrate + ingest + pytest =="
    bash scripts/single-env.sh
    ENV_FILE=.env.single make infra-up
    ENV_FILE=.env.single make infra-migrate
    # S81/BL-067 2.6: runtime-каталог читает снимок — без ingest snapshot-путь
    # не тестируется (нет снимка → fail-closed, а не «тихо зелено»).
    ENV_FILE=.env.single make ingest-source-catalog
    DB_TOPOLOGY=single uv run --env-file .env.single pytest -q "${SUBSET[@]}"
    echo "OK: single"
}

run_split() {
    echo "== split: up + migrate + ingest + pytest =="
    make infra-split-up
    make infra-split-migrate
    # Снимок — из split-карты DSN: agent_ro@business-PG.
    make ingest-source-catalog
    DB_TOPOLOGY=split uv run --env-file .env pytest -q "${SUBSET[@]}"
    echo "OK: split"
}

case "$MODE" in
    single) run_single ;;
    split) run_split ;;
    both) run_split; run_single ;;
    *) echo "Usage: $0 [both|single|split]" >&2; exit 2 ;;
esac
