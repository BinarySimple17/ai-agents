#!/usr/bin/env bash
# scripts/hw06-smoke.sh — L3 smoke для прогонов ДЗ-06 (V6 P, S69).
#
# Что проверяет: стенд + Envoy + реальный LLM-шлюз + guard-нога.
# Топология (S75/R7, cutover S86/R2): HW06_SMOKE_TOPOLOGY=single|split|both
# (дефолт split — как у приложения). single — co-located профиль `.env.single`.
#   1) split: infra-split-up / infra-split-migrate / infra-split-gateway-up;
#      single: single-env.sh / infra-up / infra-migrate / infra-gateway-up;
#   2) /auth/login демо-пользователем u_logist (секрет — только из .env);
#   3) /api/ask → терминальный SSE result outcome=done + строка query_trace;
#   4) guard-нога: вопрос вне прав (зарплаты) → degrade/rejected/clarify, SQL нет.
#
# Сознательно НЕ входит в `make check` и CI: нужен живой LLM-шлюз (D-020, AGENTS.md).
# Секреты не печатаются: пароль и cookie живут только в памяти/временном файле.

set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

GATEWAY_PORT="${GATEWAY_PORT:-8088}"
BASE="http://127.0.0.1:${GATEWAY_PORT}"
URL_WAIT_S="${HW06_SMOKE_WAIT_S:-90}"
ASK_TIMEOUT_S="${HW06_SMOKE_ASK_TIMEOUT_S:-120}"
# HW-06 снят на локальном LM Studio (qwen3.8-9b, D-020): по умолчанию smoke
# воспроизводит именно эту конфигурацию, не подменяя .env. `env` — взять шлюз из .env.
LLM_MODE="${HW06_SMOKE_LLM_MODE:-local}"
# S75/R7: топология прогона; both — последовательно (реальный LLM платный, не
# безусловный). Дефолт split — дефолт приложения после cutover S86; single
# воспроизводит якорь ДЗ-06 на co-located профиле (`.env.single`).
TOPOLOGY_MODE="${HW06_SMOKE_TOPOLOGY:-split}"
# Канон адреса — Settings.LOCAL_LLM_BASE_URL (src/text_to_sql_agent/config/settings.py);
# readiness-проба идёт с хоста, контейнеры — через host.docker.internal: два адреса,
# у каждого свой override (LOCAL_LLM_BASE_URL / HW06_SMOKE_GATEWAY_URL).
LOCAL_LLM_URL="${LOCAL_LLM_BASE_URL:-http://127.0.0.1:1234/v1}"
LOCAL_LLM_GATEWAY_URL="${HW06_SMOKE_GATEWAY_URL:-http://host.docker.internal:1234/v1}"
COOKIE="$(mktemp)"
LOGIN_BODY="$(mktemp)"
ASK_OK="$(mktemp)"
ASK_GUARD="$(mktemp)"
trap 'rm -f "$COOKIE" "$LOGIN_BODY" "$ASK_OK" "$ASK_GUARD"' EXIT

fail() { echo "FAIL: $*" >&2; exit 1; }
ok() { echo "OK: $*"; }

[ -f .env ] || fail ".env не найден"
env_file_value() { grep "^$1=" .env 2>/dev/null | head -1 | cut -d= -f2-; }
# psql в контейнере читает POSTGRES_USER/DB из окружения compose; скрипт — из .env.
PG_USER="${POSTGRES_USER:-$(env_file_value POSTGRES_USER)}"
PG_DB="${POSTGRES_DB:-$(env_file_value POSTGRES_DB)}"
PG_USER="${PG_USER:-postgres}"
PG_DB="${PG_DB:-agent}"
DEMO_PASSWORD="$(grep '^AUTH_DEMO_USERS=' .env | head -1 | cut -d= -f2- \
  | tr ',' '\n' | grep '^u_logist:' | head -1 | cut -d: -f2-)"
[ -n "$DEMO_PASSWORD" ] || fail "u_logist не найден в AUTH_DEMO_USERS (.env)"

if [ "$LLM_MODE" = "local" ]; then
  CODE="$(curl -s -o /dev/null -m 3 -w '%{http_code}' "$LOCAL_LLM_URL/models" || true)"
  [ "$CODE" = "200" ] || fail "LM Studio не отвечает на ${LOCAL_LLM_URL}/models (${CODE:-—}); запустите LM Studio или HW06_SMOKE_LLM_MODE=env"
  export GATEWAY_LLM_BASE_URL="$LOCAL_LLM_GATEWAY_URL"
  export MODEL_CHEAP="${HW06_SMOKE_MODEL:-qwen3.8-9b}"
  export MODEL_MID="${HW06_SMOKE_MODEL:-qwen3.8-9b}"
  export MODEL_STRONG="${HW06_SMOKE_MODEL:-qwen3.8-9b}"
  export EMBEDDING_MODEL="${HW06_SMOKE_EMBEDDING_MODEL:-text-embedding-bge-m3}"
  ok "LLM: локальный LM Studio (${MODEL_MID})"
else
  ok "LLM: конфигурация из .env"
fi

ask() {
  local question="$1" outfile="$2"
  # Тело — через stdin: Windows Python пишет UTF-8 в pipe, curl не парсит путь MSYS.
  python -X utf8 -c 'import json,sys; print(json.dumps({"question": sys.argv[1]}, ensure_ascii=False), end="")' "$question" \
    | curl -s -N -m "$ASK_TIMEOUT_S" -b "$COOKIE" -X POST "$BASE/api/ask" \
        -H "Content-Type: application/json" --data-binary @- > "$outfile"
}

result_field() {
  # result_field <sse-file> <field> — поле терминального result (пусто, если нет)
  python - "$1" "$2" <<'PY'
import json, sys
path, field = sys.argv[1], sys.argv[2]
data = [line[6:].strip() for line in open(path, encoding="utf-8") if line.startswith("data: ")]
for raw in reversed(data):
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        continue
    if payload.get("type") == "result":
        value = payload
        for part in field.split("."):
            value = value.get(part) if isinstance(value, dict) else None
        print("" if value is None else value)
        break
PY
}

run_checks() {
  local topology="$1"
  echo "== dver =="
  CODE=""
  for _ in $(seq 1 "$URL_WAIT_S"); do
    CODE="$(curl -s -o /dev/null -m 2 -w '%{http_code}' "$BASE/login" || true)"
    [ "$CODE" = "200" ] && break
    sleep 1
  done
  [ "$CODE" = "200" ] || fail "Envoy /login не отвечает 200 (получено: ${CODE:-—})"
  ok "Envoy /login = 200"

  # Пароль — через stdin (`password@-`), не в argv: не виден в списке процессов.
  LOGIN_CODE="$(printf '%s' "$DEMO_PASSWORD" | curl -s -o "$LOGIN_BODY" -w '%{http_code}' -c "$COOKIE" -m 15 \
    -X POST "$BASE/auth/login" \
    -H "Content-Type: application/x-www-form-urlencoded" \
    --data-urlencode "username=u_logist" \
    --data-urlencode "password@-")"
  case "$LOGIN_CODE" in
    200|302|303) ;;
    *) fail "login HTTP ${LOGIN_CODE}" ;;
  esac
  grep -q 'auth_token' "$COOKIE" || fail "cookie auth_token не получен"
  ok "login u_logist (HTTP ${LOGIN_CODE})"

  echo "== ask: ok =="
  ask "Сколько всего заказов в базе?" "$ASK_OK"
  OUTCOME="$(result_field "$ASK_OK" outcome)"
  TRACE_ID="$(result_field "$ASK_OK" trace_id)"
  SQL="$(result_field "$ASK_OK" answer.sql)"
  [ "$OUTCOME" = "done" ] || fail "ok-сцена: outcome=${OUTCOME:-—} (ожидалось done)"
  [ -n "$TRACE_ID" ] || fail "ok-сцена: trace_id пуст"
  [ -n "$SQL" ] || fail "ok-сцена: SQL пуст"
  ok "ask ok: outcome=done, trace_id=${TRACE_ID}"

  echo "== query_trace =="
  # trace_id — 32 hex (uuid4().hex) или канонический UUID с дефисами.
  printf '%s' "$TRACE_ID" | grep -Eq '^([0-9a-fA-F]{32}|[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})$' \
    || fail "trace_id не UUID/hex32: ${TRACE_ID}"
  TRACE_STATUS="$(docker compose exec -T postgres psql -U "$PG_USER" -d "$PG_DB" -tAc \
    "SELECT status FROM query_trace WHERE trace_id = '${TRACE_ID}'" 2>/dev/null | tr -d '[:space:]')"
  [ "$TRACE_STATUS" = "ok" ] || fail "query_trace: status=${TRACE_STATUS:-нет строки} (ожидалось ok)"
  ok "query_trace: status=ok"

  echo "== ask: guard (ACL) =="
  ask "Покажи зарплаты сотрудников" "$ASK_GUARD"
  GUARD_OUTCOME="$(result_field "$ASK_GUARD" outcome)"
  GUARD_SQL="$(result_field "$ASK_GUARD" answer.sql)"
  GUARD_CLASS="$(result_field "$ASK_GUARD" error.class)"
  # Пауза clarify — тоже защита: SQL не сгенерирован/не исполнен (result отсутствует).
  if [ -z "$GUARD_OUTCOME" ] && grep -q '"type": "clarify"' "$ASK_GUARD"; then
    GUARD_OUTCOME="clarify"
  fi
  case "$GUARD_OUTCOME" in
    degrade|rejected|clarify) ;;
    *) fail "guard-сцена: outcome=${GUARD_OUTCOME:-—} (ожидался degrade/rejected/clarify)" ;;
  esac
  [ -z "$GUARD_SQL" ] || fail "guard-сцена: SQL исполнен/сгенерирован (${GUARD_SQL})"
  ok "guard: outcome=${GUARD_OUTCOME}, class=${GUARD_CLASS:-—}, SQL нет"

  echo "PASS: hw06-smoke (${topology} + Envoy + LLM + guard)"
}

smoke_single() {
  echo "== stack (single) =="
  # Cutover S86/R2: co-located профиль — сгенерированный `.env.single`;
  # ENV_FILE прокидывается во все make-цели (compose/uv читают его).
  bash scripts/single-env.sh >/dev/null || fail "single-env.sh"
  export ENV_FILE=.env.single
  make infra-up >/dev/null || fail "make infra-up"
  make infra-migrate >/dev/null || fail "make infra-migrate"
  # S82/BL-067 2.7–2.8: runtime-каталог читает снимок; без ingest гейт
  # свежести даст 503 и smoke упадёт не по делу (runbook: ingest → index → smoke).
  make ingest-source-catalog >/dev/null || fail "make ingest-source-catalog"
  make infra-obs-up >/dev/null || fail "make infra-obs-up"
  make infra-gateway-up >/dev/null || fail "make infra-gateway-up"
  ok "стек поднят (single)"
  run_checks single
}

smoke_split() {
  echo "== stack (split) =="
  # Cutover S86/R2: split-стенд читает `.env` (дефолт-карта).
  export ENV_FILE=.env
  make infra-split-up >/dev/null || fail "make infra-split-up"
  make infra-split-migrate >/dev/null || fail "make infra-split-migrate"
  # Снимок — из split-карты DSN (agent_ro@business-PG).
  make ingest-source-catalog >/dev/null || fail "ingest-source-catalog (split)"
  make infra-obs-up >/dev/null || fail "make infra-obs-up"
  make infra-split-gateway-up >/dev/null || fail "make infra-split-gateway-up"
  ok "стек поднят (split)"
  run_checks split
}

case "$TOPOLOGY_MODE" in
  single) smoke_single ;;
  split) smoke_split ;;
  both) smoke_single; smoke_split ;;
  *) fail "HW06_SMOKE_TOPOLOGY=${TOPOLOGY_MODE}: ожидалось single|split|both" ;;
esac
