#!/usr/bin/env bash
# hw-06-demo.sh — тестовый прогон HW-06 «с нуля» одной командой.
#
# Что делает (идемпотентно, без удаления томов):
#   1) проверяет Docker/uv/curl и при отсутствии .env копирует .env.example;
#   2) ставит Python-зависимости из uv.lock;
#   3) проверяет настройки, LLM-шлюз и эмбеддер (размерность 1024) до долгих шагов;
#   4) поднимает PostgreSQL + Neo4j + Valkey и ждёт healthcheck'и;
#   5) применяет миграции Alembic (схема, демо-данные, права, роли, вьюхи);
#   6) синхронизирует граф связей (Neo4j) и индексирует знания (pgvector);
#   7) создаёт ключи JWT, поднимает Envoy + frontend/auth/agent-api + observability;
#   8) прогоняет mini-eval HW-05 (12 вопросов);
#   9) снимает живой сценарий HW-06 через Envoy, защиту и лимиты, печатает сводку.
#
# Переменные:
#   HW06_DEMO_DIR   каталог артефактов (по умолчанию .harness/hw06-demo)
#   HW06_DEMO_OBS=0 не поднимать observability (Jaeger/Prometheus/Grafana)
#   HW06_DEMO_ONLY  подмножество live-сценариев через запятую (ok,guard-acl,...)
#
# Секреты (.env, пароли, dev-токены) не печатаются; пароль демо-пользователя
# передаётся в дочерний процесс через окружение (не argv).
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

DEMO_DIR="${HW06_DEMO_DIR:-.harness/hw06-demo}"
case "$DEMO_DIR" in
    /* | [A-Za-z]:*) DEMO_DIR_ABS="$DEMO_DIR" ;;
    *) DEMO_DIR_ABS="$ROOT_DIR/$DEMO_DIR" ;;
esac
mkdir -p "$DEMO_DIR_ABS"

step() { printf '\n=== %s ===\n' "$1"; }
warn() { printf 'ВНИМАНИЕ: %s\n' "$1" >&2; }
die() { printf '\nОШИБКА: %s\n' "$1" >&2; exit 1; }

env_get() {
    local key="$1"
    local value="${!key:-}"
    if [ -z "$value" ] && [ -f .env ]; then
        value=$(
            grep -E "^${key}=" .env | tail -n 1 | cut -d= -f2- | tr -d '\r' |
                sed -e 's/^"//' -e 's/"$//' -e "s/^'//" -e "s/'$//" || true
        )
    fi
    printf '%s' "$value"
}

step "[1/9] Проверка окружения и .env"
for cmd in docker uv curl; do
    command -v "$cmd" >/dev/null 2>&1 || die \
        "не найдена команда '$cmd' — нужны Docker Desktop/Engine, uv (https://astral.sh/uv) и curl."
done
docker compose version >/dev/null 2>&1 || die "нужен Docker Compose v2 (плагин 'docker compose')."
docker info >/dev/null 2>&1 || die "Docker daemon недоступен — запустите Docker Desktop/Engine и повторите."
if [ ! -f .env ]; then
    cp .env.example .env
    echo "Создан .env из .env.example (по умолчанию локальный LM Studio 127.0.0.1:1234)."
    echo "Своя модель эмбеддера с dim=1024: EMBEDDING_MODEL, EMBEDDING_BASE_URL, GATEWAY_EMBEDDING_BASE_URL."
fi
echo "Окружение: Docker + uv + curl в порядке, .env на месте."

step "[2/9] Зависимости Python (uv sync --frozen)"
uv sync --frozen

step "[3/9] Префлайт настроек, LLM-шлюза и эмбеддера"
uv run --env-file .env python - <<'PY'
from text_to_sql_agent.composition.container import build_container
from text_to_sql_agent.config.settings import load_settings

settings = load_settings()
if "u_logist" not in settings.auth_demo_map:
    raise SystemExit(
        "AUTH_DEMO_USERS: нет демо-пользователя u_logist — добавьте пару в .env (см. .env.example)."
    )
if "u_logist" not in settings.dev_token_map:
    raise SystemExit(
        "AGENT_DEV_TOKENS: нет dev-токена u_logist — добавьте пару в .env (см. .env.example)."
    )
container = build_container(settings)
try:
    try:
        vectors = container.llm.embed(["preflight"])
    except Exception as exc:  # noqa: BLE001 — граница префлайта
        raise SystemExit(
            f"Эмбеддер недоступен ({settings.embedding_base_url}, модель "
            f"{settings.embedding_model}): {type(exc).__name__}: {exc}"
        ) from exc
    dimension = len(vectors[0]) if vectors else 0
    if dimension != 1024:
        raise SystemExit(
            f"Эмбеддер вернул размерность {dimension}, а схема agent_knowledge ждёт 1024 "
            "(фиксированная размерность pgvector). Укажите в EMBEDDING_MODEL модель с "
            "вектором 1024 и проверьте EMBEDDING_BASE_URL/GATEWAY_EMBEDDING_BASE_URL в .env."
        )
    print(
        f"Эмбеддер: OK ({settings.embedding_model}, dim={dimension}, {settings.embedding_base_url})"
    )
    try:
        response = container.llm.complete(
            "cheap", [{"role": "user", "content": "Ответь одним словом: ok"}]
        )
    except Exception as exc:  # noqa: BLE001 — граница префлайта
        raise SystemExit(
            f"LLM-шлюз недоступен ({settings.llm_base_url}, модель {settings.model_cheap}): "
            f"{type(exc).__name__}: {exc}"
        ) from exc
    print(f"LLM-шлюз: OK ({settings.llm_base_url}, модель {response.model})")
finally:
    container.close()
PY

step "[4/9] Инфраструктура: PostgreSQL (pgvector) + Neo4j + Valkey"
docker compose up -d --wait

step "[5/9] Миграции и сид данных, прав и пользователей"
bash scripts/migrate.sh
SEED_CHECK="$(
    docker compose exec -T business-postgres sh -c \
        'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -At -c "SELECT (SELECT count(*) FROM orders), (SELECT count(*) FROM customers), (SELECT count(*) FROM products), (SELECT count(*) FROM employees);"'
)"
echo "Сид проверен (orders|customers|products|employees): ${SEED_CHECK}"

step "[6/9] Снимок схемы (control), граф связей (Neo4j) и индекс знаний (pgvector)"
uv run --env-file .env python -m apps.ingest_schema
uv run --env-file .env python -m apps.sync_graph
uv run --env-file .env python -m apps.index_knowledge

step "[7/9] Ключи JWT, шлюз Envoy и наблюдаемость"
if [ ! -f .secrets/auth-jwt.pem ] || [ ! -f .secrets/auth-jwt.pub.pem ]; then
    uv run --env-file .env python -m apps.generate_auth_keys
else
    echo "Ключи JWT уже есть — оставляю без перезаписи."
fi
if [ "${HW06_DEMO_OBS:-1}" = "0" ]; then
    docker compose --profile gateway up -d --build --wait
else
    docker compose --profile observability --profile gateway up -d --build --wait
fi
GATEWAY_PORT_VALUE="$(env_get GATEWAY_PORT)"
GATEWAY_PORT_VALUE="${GATEWAY_PORT_VALUE:-8088}"
GATEWAY_URL="http://127.0.0.1:${GATEWAY_PORT_VALUE}"
ready=0
for _ in $(seq 1 60); do
    if curl -fsS -o /dev/null "${GATEWAY_URL}/login"; then
        ready=1
        break
    fi
    sleep 1
done
if [ "$ready" -ne 1 ]; then
    docker compose --profile gateway ps >&2 || true
    die "шлюз ${GATEWAY_URL}/login не ответил за 60 с — смотрите: docker compose --profile gateway logs envoy agent-api auth frontend"
fi
echo "Шлюз отвечает: ${GATEWAY_URL}/"

STATUS=0
MINI_DIR="$DEMO_DIR_ABS/mini-eval"
step "[8/9] Mini-eval HW-05 (12 вопросов)"
mkdir -p "$MINI_DIR"
if uv run --env-file .env python -m apps.mini_eval \
    --out-json "$MINI_DIR/report.json" \
    --out-md "$MINI_DIR/report.md" \
    --raw-dir "$MINI_DIR/raw"; then
    echo "Mini-eval завершён без провалов."
else
    warn "mini-eval завершился с ошибками — подробности в $MINI_DIR/report.md"
    STATUS=1
fi

step "[9/9] Лимиты, защита, живые сценарии HW-06 через Envoy и сводка"
if uv run --env-file .env python hw-06/repro_validator.py >"$DEMO_DIR_ABS/validator.txt"; then
    echo "Валидатор: runtime-лог записан ($DEMO_DIR_ABS/validator.txt)."
else
    warn "repro_validator.py завершился с ошибкой"
    STATUS=1
fi

TOKEN="$(
    uv run --env-file .env python -c \
        "from text_to_sql_agent.config.settings import load_settings; print(load_settings().dev_token_map.get('u_logist', ''))"
)"
[ -n "$TOKEN" ] || die "нет dev-токена u_logist в AGENT_DEV_TOKENS (.env)."
BUDGET_QUESTION="Сколько всего заказов в базе?"

if FSM_MAX_LLM_CALLS=1 uv run --env-file .env python -m apps.cli "$BUDGET_QUESTION" \
    --token "$TOKEN" >"$DEMO_DIR_ABS/budget-fsm-stdout.txt" 2>"$DEMO_DIR_ABS/budget-fsm-stderr.txt"; then
    :
else
    warn "CLI с FSM_MAX_LLM_CALLS=1 вернул ненулевой код — ожидаемый budget_stop проверяется в сводке"
fi
if ! grep -q "Исход: budget_stop" "$DEMO_DIR_ABS/budget-fsm-stdout.txt"; then
    warn "FSM_MAX_LLM_CALLS=1 не дал исход budget_stop"
    STATUS=1
fi

HAS_PRICES="$(
    uv run --env-file .env python -c \
        "from text_to_sql_agent.config.settings import load_settings; s=load_settings(); print('1' if max(s.model_cheap_price_in, s.model_cheap_price_out, s.model_mid_price_in, s.model_mid_price_out, s.model_strong_price_in, s.model_strong_price_out) > 0 else '0')"
)"
if [ "$HAS_PRICES" = "1" ]; then
    if BUDGET_PER_REQUEST_RUB=0.000001 uv run --env-file .env python -m apps.cli "$BUDGET_QUESTION" \
        --token "$TOKEN" >"$DEMO_DIR_ABS/budget-rub-stdout.txt" 2>"$DEMO_DIR_ABS/budget-rub-stderr.txt"; then
        :
    else
        warn "CLI с BUDGET_PER_REQUEST_RUB=0.000001 вернул ненулевой код — ожидаемый budget_stop проверяется в сводке"
    fi
    if ! grep -q "Исход: budget_stop" "$DEMO_DIR_ABS/budget-rub-stdout.txt"; then
        warn "BUDGET_PER_REQUEST_RUB=0.000001 не дал исход budget_stop"
        STATUS=1
    fi
else
    rm -f "$DEMO_DIR_ABS/budget-rub-stdout.txt" "$DEMO_DIR_ABS/budget-rub-stderr.txt"
    echo "₽-кап пропущен: цены ролей в .env нулевые (локальный шлюз)."
fi

PASSWORD="$(
    uv run --env-file .env python -c \
        "from text_to_sql_agent.config.settings import load_settings; print(load_settings().auth_demo_map.get('u_logist', ''))"
)"
[ -n "$PASSWORD" ] || die "нет демо-пароля u_logist в AUTH_DEMO_USERS (.env)."

run_scenarios() {
    HW06_DEMO_PASSWORD="$PASSWORD" uv run --env-file .env python -m apps.hw06_demo \
        --out-dir "$DEMO_DIR_ABS" scenarios --base-url "$GATEWAY_URL" "$@"
}
if [ -n "${HW06_DEMO_ONLY:-}" ]; then
    if ! run_scenarios --only "$HW06_DEMO_ONLY"; then
        warn "часть живых сценариев HW-06 не прошла проверку — подробности в сводке"
        STATUS=1
    fi
else
    if ! run_scenarios; then
        warn "часть живых сценариев HW-06 не прошла проверку — подробности в сводке"
        STATUS=1
    fi
fi
unset PASSWORD

if ! uv run --env-file .env python -m apps.hw06_demo \
    --out-dir "$DEMO_DIR_ABS" summary --gateway-url "$GATEWAY_URL"; then
    warn "сводка зафиксировала замечания"
    STATUS=1
fi

echo ""
if [ "$STATUS" -eq 0 ]; then
    echo "ГОТОВО: HW-06 demo прошёл успешно."
else
    echo "ГОТОВО с замечаниями (код $STATUS) — смотрите сводку выше."
fi
echo "Артефакты:"
echo "  mini-eval: $MINI_DIR/report.md"
echo "  сводка:    $DEMO_DIR_ABS/summary.md"
echo "  сценарии:  $DEMO_DIR_ABS/scenario-*-sse.txt"
echo "  UI:        $GATEWAY_URL/"
if [ "${HW06_DEMO_OBS:-1}" != "0" ]; then
    echo "  Jaeger:    http://127.0.0.1:16686"
    echo "  Grafana:   http://127.0.0.1:3000/d/agent-overview"
fi
echo "Остановить стек: make infra-down"
exit "$STATUS"
