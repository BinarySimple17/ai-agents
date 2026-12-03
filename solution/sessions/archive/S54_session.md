# S54 — Envoy: дверь прод-контура (BL-047, этап 4)

Этап: V5 (ДЗ-06 «Контроль качества») · окно 18–22.12.2026 | Владелец: агент | Зависимости: S51, S52, S53 | Оценка: 1 | Статус: ✅ 2026-12-03
Фичи: feat-031 — Envoy: дверь прод-контура; их dependencies уже в passing
Роль по фиче: закрывает feat-031 — финальная сессия, через make verify-feature

## ⚠️ Прочитай перед началом

Исполнитель: ИИ-агент; куратор: пользователь. Предмет — замыкающий элемент контура входа
(BL-047): гейтвей **Envoy** — единственная опубликованная дверь. Решение владельца
2026-11-26 («и всё-таки ещё нужен гейтвей», инструмент — Envoy); роль гейтвея (единый вход,
маршрутизация, ранняя проверка токена) — трактовка агента, принятая владельцем вместе с полным
контуром (D-045).

Что стоит к старту (сверка кода 2026-12-02, S48): три сервиса на хосте — `agent-api` (S50),
`frontend` (S52), `auth` с `GET /auth/jwks.json` (S53); JWT в cookie `auth_token`; guardrails
(S51); `/metrics` (S50/S18); compose — postgres/neo4j/valkey и профиль observability (S18).
Чего нет: конфигурации Envoy, каталога `infra/gateway/`, контейнеров сервисов. BL-047 вопрос 3
перечисляет несверенное: таймауты маршрутов для SSE и WebSocket, стирание заголовков, источник
ключей (`local_jwks` / `remote_jwks`), поведение при ротации ключа. Сверено владельцем только
`jwt_authn` (документация 1.40-dev): чтение JWT из cookie; правило по префиксу пути с пустым
требованием = «без проверки»; ответ 401 при неудачной проверке. Всё остальное сверить по
документации **зафиксированной версии образа** до кода и закрыть здесь.

Границы скоупа: без TLS на локальном стенде (http; cookie без `Secure` — настройка S53; TLS —
с внешним контуром, security §5); без k8s и NetworkPolicy как таковых — эквивалент на
compose-сетях (топология — ADR-012, S50); admin-интерфейс Envoy наружу не публикуется;
rate limit на гейтвее не строится (per-user лимит — S51 в `agent-api`).

### Правила для исполнителя

1. Ветка `feat-031-envoy-gateway` от `milestone/v5`; merge — в `milestone/v5` напрямую (D-045); пуш — по команде владельца.
2. Наружу публикуется ТОЛЬКО Envoy (127.0.0.1:<GATEWAY_PORT>); `frontend`, `auth`, `agent-api` с хоста недоступны. Как именно сервисы скрыты — ruling ARCH-GATE: (а) контейнеры compose во внутренней сети (Dockerfile на uv-образе, одна сборка на три сервиса) либо (б) сервисы на хосте, upstream'ы `host.docker.internal`. Критерий владельца — «правильная и не слишком сложная» (BL-047 п.3); вариант (а) заодно закрывает скрейп Prometheus из контейнера (ловушка 6 в S18).
3. Проверка на Envoy — ранний отсев (401 до сервиса), не замена проверке в `agent-api`: тот же токен агент проверяет сам (BL-047 п.8, ADR-005).
4. `/metrics`, `/livez`, `/readyz` через дверь не маршрутизируются: телеметрия и проверки ходят по внутренней сети.
5. Клиентские заголовки identity не доверяются: гейтвей стирает то, что может подставить клиент (имена — по документации зафиксированной версии).
6. Образ Envoy — фиксированный тег; конфиг — `infra/gateway/envoy.yaml`; концы строк LF (`.gitattributes` — до первого запуска); `envoy --mode validate` — в проверке теста.

### Рулинги canon-check (ARCH-GATE 2026-12-03, verdict needs-decision; blocker'ы B1–B5 закрыты правками плана до кода)

- **R1 — изоляция = (а) контейнеры** (вариант (б) отклонён: `host.docker.internal` достижим из любого контейнера — критерий S54:137 / BL-047:162-163 не выполняется). Сети: `edge` = {envoy}; `internal` = {envoy, frontend, auth, agent-api} с фиксированной подсетью и статическим IP Envoy (нужен для XFF-trust R10); данные (postgres/neo4j/valkey) остаются на default; `auth` и `agent-api` дополнительно в default (PG), `agent-api` ещё и в `telemetry`; envoy — только edge+internal. Ни одного `ports` у frontend/auth/agent-api; admin Envoy не публикуется. `.dockerignore` (без `.env`/`.secrets/`), `--profile gateway` в `infra-down`. security §5 — честно: изоляция от хоста/LAN/чужих проектов, направление egress внутри bridge не контролируется (≠ NetworkPolicy).
- **R1a — bind:** одна настройка `SERVICE_BIND_PRIVATE_NET: bool = False` (комментарий: только compose-профиль gateway, порт не опубликован); `auth_runtime.py:55` — отказ только при `not loopback and not flag`. `frontend_runtime.py:148` и `frontend.py:283` не трогать: в контейнере только `FRONTEND_LOGIN_MODE=auth` + `AUTH_PROVIDER=jwt`, dev-вход в auth-режиме недостижим ⇒ Secure-cookie на http не возникает. Хвосты (явный `FRONTEND_COOKIE_SECURE`, dev-в-контейнере, bind-guard agent-api) — BL-078.
- **R2 — jwt_authn:** ключи — `remote_jwks` (cluster `auth`, `http://auth:8001/auth/jwks.json`, `cache_duration` явно, без `fail_open`), `issuer`/`audiences` явно (= Settings), `from_cookies: [auth_token]`. **`forward` для cookie не работает (proto: «has no effect … from_cookies»), agent-api читает только Bearer (agent_api.py:227) ⇒ агент принимает cookie `auth_token` (то же `auth_cookie_name`, приоритет над Bearer); ADR-012 §3.1 п.6 + openapi.** Дефолтные источники (`Authorization Bearer`, `?access_token=`) подавить пустышками `from_headers`/`from_params`. Default-deny: каждый маршрут к agent-api имеет правило `requires` (статический тест). Ротация: v1 — один ключ, смена = рестарт auth+agent-api; multi-key — BL-076.
- **R3 — прокси frontend снять полностью**, без флага: маршруты `/api/*`, адаптер `infrastructure/agent_api/`, `AGENT_API_BASE_URL`/`agent_api_base_url`, proxy-тесты, строка AGENTS.md:150. Сессии/страницы/JS не трогать (JS `agentStream(/api/ask)` — same-origin через дверь). AGENTS.md Tools & Permissions (`make infra-gateway-up` без подтверждения) — только с согласия владельца, отложено.
- **R4 — список стирания (точные имена):** `x-user-id, x-authenticated-user, x-auth-request-user, x-remote-user, x-forwarded-user, x-auth-user, remote-user, x-original-url, x-rewrite-url`. НЕ стирать: `x-forwarded-for` (Envoy дописывает реальный адрес), `cookie`, `authorization`, служебные WS/SSE (`upgrade`, `connection`, `sec-websocket-*`, `last-event-id`, `accept`, `content-type`, `origin`, `x-forwarded-proto`) — статический тест «∩ служебных = ∅».
- **R5 — таймауты/стриминг:** route `timeout` по умолчанию 15 s ⇒ `/api/*` явно `120s` (fsm_deadline 90 + запас), WS-маршрут `/_nicegui_ws/` — `timeout: 0s`; HCM `stream_idle_timeout: 300s` (≥ 2× heartbeat 15 s). `request_timeout`/`max_stream_duration` не задавать. Access log — JSON stdout, путь без query (там может быть `access_token`), без `authorization`/`cookie`/payload.
- **R6 — наблюдаемость:** `/metrics`, `/livez`, `/readyz`, `/auth/jwks.json`, `/auth/livez` наружу не маршрутизируются (allow-list без default ⇒ 404). Prometheus: target `agent-api:8000` по сети `telemetry` (второй target рядом не ставить — alerts `TelemetryTargetDown` горел бы всегда); `extra_hosts` у prometheus убрать. ADR-010 → v1.5, observability §5, комментарий compose — в S54.
- **R7 — окружение:** compose без значений секретов (только `${VAR}` из `.env`); `env_file: .env` целиком не использовать (DSN с 127.0.0.1) — явные `environment:` с адресами по именам сервисов (`POSTGRES_DSN=…@postgres:5432/…`, `VALKEY_URL`, `NEO4J_URI`, `OTEL_TRACES_ENDPOINT=http://jaeger:4318/v1/traces`, `LLM_BASE_URL`/`EMBEDDING_BASE_URL` = `${GATEWAY_LLM_BASE_URL:-http://host.docker.internal:1234/v1}`, `SERVICE_BIND_PRIVATE_NET=true`, `AUTH_PROVIDER=jwt`, `FRONTEND_LOGIN_MODE=auth`, пути ключей `/app/.secrets/…`). Ключи: приватный — только auth, публичный — auth+agent-api; read-only mount. В evidence не вставлять `docker compose config`/`inspect` (раскрывают секреты).
- **R8 — тесты:** (1) `src/tests/unit/test_gateway_config.py` — статический разбор envoy.yaml/compose: матрица маршрутов R9, default-deny R2, issuer/aud/cookie = Settings, список стирания R4, таймауты R5, тег образа; без Docker (PyYAML — dev-зависимость). (2) `src/tests/integration/test_gateway.py` — live, session-fixture `gateway_available` (TCP `GATEWAY_PORT`, причина «профиль gateway не поднят — make infra-gateway-up»); реальный LLM-шлюз не вызывается (B5): identity через дверь проверяется отказом guardrails 422 (без LLM), полный SSE-прогон → Layer 3 вручную. `envoy --mode validate` — предусловие live-файла.
- **R9 — маршруты (allow-list, без default; «`/auth/*` → auth» неверно):** `/auth/login` → auth; `/auth/logout`, `/auth/dev`, `/login`, `/` → frontend; `/_nicegui/` + `/_nicegui_ws/` (upgrade) → frontend; `/api/` → agent-api (`prefix_rewrite: /`); `/metrics`, `/livez`, `/readyz`, `/auth/jwks.json`, `/auth/livez` → 404; остальное → 404.
- **R10 — доказательство стирания:** эхо-контейнер в боевом конфиге отклонён; (а) статический тест списка; (б) unit-тесты «identity — только из токена/cookie, `x-user-id` игнорируется» + guard-тест «единственный читаемый request-заголовок в `src/apps` — `authorization`»; (в) live: IP-бакет auth (`FORWARDED_ALLOW_IPS` = статический IP Envoy в internal; uvicorn доверяет только ему и берёт правый неподделанный XFF — `TrustedHosts.get_trusted_client_address`): 21 неудачный вход с подменой `X-Forwarded-For` → 429 (общий бакет), затем `restart auth`. Живое эхо произвольных заголовков — BL-077.
- **W3:** тег образа — `envoyproxy/envoy:v1.39.6` (релизный срез; сверка по `envoyproxy.io/docs/envoy/v1.39.6/…`); BL-047 вопрос 3 закрывается ссылками на эту версию.

## Предусловия

- [ ] S51 закрыта: `grep -n "| S51 |" solution/sessions.md` → ✅ (✅ + дата; файл — в `sessions/archive/`)
- [ ] S52 закрыта: `grep -n "| S52 |" solution/sessions.md` → ✅ (✅ + дата; файл — в `sessions/archive/`)
- [ ] S53 закрыта: `grep -n "| S53 |" solution/sessions.md` → ✅ (✅ + дата; файл — в `sessions/archive/`)
- [ ] `make check` зелёный (baseline репозитория)
- [ ] Фичи-зависимости полей «Фичи» уже в state=passing (сверка `feature_list.json`; незакрытая зависимость = сессия не начинается, а переупорядочивается)
- [ ] Docker Desktop запущен: `docker info` → OK (гейтвей и тесты двери — контейнеры)
- [x] Сессия СТАРТУЕТ: статус в шапке переведён в «◐ в работе» и ARCH-GATE резолвлен ДО кода (canon-check architect ✅ либо обоснованный N/A) — старт-гейт (`guard-subagents.sh --phase start`, D-027) проверяет только стартованные (◐) сессии; «[ ] не начата» — план, гейт её скипает

## Задачи

### Task 1: Compose-профиль `gateway` и цели Makefile

`docker-compose.yml`, профиль `gateway`: `envoy` (образ `envoyproxy/envoy:v1.39.6`, volume
`infra/gateway/envoy.yaml`, публикация `127.0.0.1:${GATEWAY_PORT:-8088}:8088`, admin 9901 —
только внутри); `frontend`/`auth`/`agent-api` — контейнеры одной сборки
(`infra/gateway/Dockerfile` на `ghcr.io/astral-sh/uv:0.11.24-python3.13-trixie-slim`,
`infra/gateway/.dockerignore`). Сети (R1): `edge` = {envoy}; `internal` =
{envoy, frontend, auth, agent-api} с фиксированной подсетью и статическим IP Envoy
(XFF-trust R10); данные (postgres/neo4j/valkey) — default; `auth`/`agent-api` — ещё и
default, `agent-api` — ещё и `telemetry`. Окружение (R7) — только `${VAR}` из `.env`,
без `env_file`; ключи — read-only mount `.secrets/`; `SERVICE_BIND_PRIVATE_NET=true` (R1a).
Makefile: `infra-gateway-up` (миграции → `docker compose --profile gateway up -d --build --wait`),
`infra-gateway-down`, `--profile gateway` в `infra-down`.

**✅ Самопроверка:**

```bash
make infra-gateway-up && docker compose ps --format "{{.Service}} {{.Status}}" | grep envoy   # envoy healthy
```

---

### Task 2: `infra/gateway/envoy.yaml`

Listener и filter chains; `jwt_authn`: JWT из cookie `auth_token` (`from_cookies`), правило
`requires` только для `/api/*`; `forward` для cookie не работает (R2) — `agent-api` сам читает
cookie; ключи — `remote_jwks` кластера `auth` (`cache_duration` явно, без `fail_open`), `issuer`/
`audiences` явно; дефолтные источники подавлены пустышками `from_headers`/`from_params`.
Маршруты — allow-list R9: `/auth/login` → auth; `/auth/logout`, `/auth/dev`, `/login`, `/` →
frontend; `/_nicegui/` и `/_nicegui_ws/` (upgrade) → frontend; `/api/` → agent-api
(`prefix_rewrite: /`); `/metrics`, `/livez`, `/readyz`, `/auth/jwks.json`, `/auth/livez` →
404; остальное → 404. Стирание заголовков identity — список R4; таймауты R5 (`/api/*` 120 s,
WS 0 s, `stream_idle_timeout` 300 s — литералы с комментарием «почему»); access log — JSON
stdout без query/`authorization`/`cookie`. Документация — по тегу v1.39.6.

**✅ Самопроверка:**

```bash
MSYS_NO_PATHCONV=1 docker compose exec -T envoy envoy --mode validate -c /etc/envoy/envoy.yaml   # OK
```

---

### Task 3: Изоляция

Сервисы не публикуются на хост (нет `ports` у frontend/auth/agent-api; admin Envoy 9901 не
публикуется); `/metrics`, `/livez`, `/readyz`, `/auth/jwks.json`, `/auth/livez` через дверь →
404; наружу только `127.0.0.1:${GATEWAY_PORT:-8088}`.

**✅ Самопроверка:**

```bash
for p in /metrics /livez /readyz /auth/jwks.json /auth/livez; do curl -s -o /dev/null -w "$p %{http_code}\n" http://127.0.0.1:${GATEWAY_PORT:-8088}$p; done   # все 404
docker compose config --format json | node -e '...'   # у frontend/auth/agent-api нет publishers; у envoy только 127.0.0.1:GATEWAY_PORT
```

---

### Task 4: Тесты двери

Два файла (R8): `src/tests/unit/test_gateway_config.py` — статический разбор
`envoy.yaml`/compose без Docker (маршруты R9, default-deny R2, issuer/audience/cookie-name =
Settings, список стирания R4, таймауты R5, фиксированный тег образа; PyYAML — dev-зависимость);
`src/tests/integration/test_gateway.py` — live (skip без профиля, fixture `gateway_available`):
`envoy --mode validate`; `/api/ask` без cookie / с чужим / Bearer-only → 401 от гейтвея
(`server` = gateway), в трейсе `agent-api` запроса нет; с cookie после входа → 422 guardrails
(identity прошла, без LLM); `/` без cookie → 303, с cookie → 200; `/metrics` и внутренние
эндпоинты → 404; WS `/_nicegui_ws/` переживает 15 s простоя; подмена `X-Forwarded-For` →
общий IP-бакет auth (21 отказ → 429; затем `restart auth`). Реальный LLM-шлюз в тестах не
вызывается (B5); полный SSE-прогон ≥ 90 s — Layer 3 вручную.

**✅ Самопроверка:**

```bash
make infra-up && make infra-gateway-up && uv run pytest src/tests/unit/test_gateway_config.py src/tests/integration/test_gateway.py -q   # passed, скипов нет
```

---

### Task 5: Канон — факт в том же коммите

`docs/security.md` §5 (Envoy — единственная дверь; сети edge/internal/default; стираемые
заголовки R4; честная граница: compose-сети ≠ NetworkPolicy; шлюз LLM из контейнера —
`host.docker.internal`), `docs/diagrams/c4-l2-container.md` (as-is: Envoy построен; прокси
снят), ADR-012 → v1.3 (§3.1 п.6 cookie-проверка в agent-api, §3.6 прокси снят, Compliance),
ADR-010 → v1.5 (скрейп `agent-api:8000` из compose), ADR-005 (факт: проверка на Envoy и в
`agent-api`), `docs/prd.md` §Auth, `docs/PRODUCT.md`, `docs/ARCHITECTURE.md` (`infra/gateway/`,
адаптеры), `docs/observability.md` §5, `docs/api/agent-api-v1.openapi.yaml` (cookieAuth, 1.2.0),
AGENTS.md:150 (удалить снятый `agent_api/`; Tools & Permissions — отложено до согласия
владельца). BL-047: этап 4 исполнен; вопрос 3 закрыт ссылками на документацию v1.39.6;
BL-076/077/078 — хвосты.

**✅ Самопроверка:**

```bash
grep -n -i "envoy" docs/security.md docs/diagrams/c4-l2-container.md | wc -l   # ≥ 2
```

## Критерии приёмки

- [x] Через дверь доступны только `/`, `/login`, `/auth/login`, `/auth/logout`, `/auth/dev`, `/_nicegui/…`, `/_nicegui_ws/…`, `/api/*`; `/metrics`, `/livez`, `/readyz`, `/auth/jwks.json`, `/auth/livez` и прочее снаружи → 404 (unit-матрица + live)
- [x] `/api/ask` без cookie, с чужим токеном или Bearer-only → 401 от гейтвея, до `agent-api` (live: 3 теста, `server: text-to-sql-gateway`)
- [x] С действующим cookie вопрос через дверь даёт SSE-ответ; clarify и resume работают через дверь (Layer 3: result done 10 узлов; clarify → resume 200, FSM продолжил и задал уточнение повторно — поведение локальной модели, не двери)
- [x] Подставленный клиентом identity-заголовок не влияет на identity (live: с cookie — 422 guardrails, без cookie — 401; `x-user-id`/`x-authenticated-user` игнорируются); подмена `X-Forwarded-For` не меняет IP-бакет auth (21 вход → 429)
- [x] SSE и WebSocket не обрываются на длине прогона (≥ 90 s): route timeout 120 s, WS 0 s, `stream_idle_timeout` 300 s; live: SSE 18.8 s result done, WS 16 s + ping
- [x] Порты `frontend`, `auth`, `agent-api` и admin Envoy с хоста недоступны (compose-тест: только `127.0.0.1:${GATEWAY_PORT}`)
- [x] Пункты BL-047 вопрос 3 закрыты ссылками на документацию `v1.39.6` (запись BL-047 + ADR-012 v1.3)
- [x] `make verify-feature F=feat-031` PASS (state=passing, evidence записан); `make check` EXIT=0
- [x] Фичи закрыты или переданы: feat-031 → passing (`make verify-feature`); других фич сессия не трогает

## Ловушки

1. **CRLF в `envoy.yaml`** (checkout на Windows): bind mount с CRLF ломает разбор — `.gitattributes` (`infra/** text eol=lf`) до первого запуска.
2. **Таймауты Envoy для SSE**: дефолтный route timeout 15 s оборвёт стрим — явно `120s` для `/api/*`, WS `0s` (R5).
3. **`jwt_authn`: пустое/несовпавшее правило = «без проверки»** — `/api/*` обязан иметь `requires`; проверять статически (R2/R9).
4. **WebSocket NiceGUI 4.1.0** — путь `/_nicegui_ws/` (не `/ws`); статика — `/_nicegui/`; upgrade в HCM включён по умолчанию.
5. **LLM-шлюз из контейнера**: `LLM_BASE_URL` хоста (localhost LM Studio, D-020) из контейнера не работает — `GATEWAY_LLM_BASE_URL` / `host.docker.internal`.
6. **`aud`/`iss` у Envoy и `agent-api`** должны совпадать — один источник конфигурации (Settings).
7. **`host.docker.internal`** — добавить `extra_hosts: host.docker.internal:host-gateway` для Linux-движка.
8. **Ротация ключа**: `kid` в JWKS; смена ключа инвалидирует сессии (v1: один ключ, multi-key — BL-076).
9. **validate до подъема** ловит ошибки конфига быстрее, чем unhealthy-контейнер.
10. **verify-feature требует state=active**: активировать feat-031 в первый же день (сделано).
11. **Git Bash конвертирует `/etc/…` в `C:/Program Files/Git/etc/…`** — `MSYS_NO_PATHCONV=1` перед `docker compose exec … envoy --mode validate -c /etc/…` (Makefile и тест).
12. **`forward` не переносит cookie в Bearer** (`has no effect … from_cookies`) — agent-api принимает cookie сам (R2).
13. **Дефолтные источники JWT** (Bearer/`?access_token=`) активны при пустых `from_headers`/`from_params` — подавить пустышками.
14. **uvicorn XFF**: `FORWARDED_ALLOW_IPS` = статический IP Envoy в internal; `*` берёт левый (подделываемый) адрес (R10).
15. **Образ Envoy без curl/wget/python** — healthcheck только `envoy --mode validate`.

## Гейты субагентов (заполняется по факту, до закрытия сессии)

- ARCH-GATE: ✅ needs-decision — рулинги R1–R10 записаны в план, blocker'ы B1–B5 закрыты правками плана до кода (canon-check architect 2026-12-03; остаток «Cannot verify» — проверяется по докам v1.39.6 при реализации)
- REVIEW-GATE: ✅ Ready to merge: Yes — ревью 1 `d75a8d7..23dba4f` (2C/5I/5M) → фикс `18b40b3`; re-review-2 (1C/2I/6M) → фикс-2 `bfda6fa`; re-review-3 Yes 0C/0I/4M → фикс-3 `4f94d45`; итоговый диапазон `d75a8d7..4f94d45`, `make check` 1182 passed, live gateway 12 passed

## Отчёт по сессии (заполняется по факту)

- Сделано:
  - **Task 1:** `infra/gateway/Dockerfile` (uv-образ 0.11.24-python3.13, `uv sync --frozen --no-dev`, один образ на три сервиса),
    `.dockerignore` в корне (без `.env`/`.secrets`/`.git`), compose-профиль `gateway`: `envoy` 1.39.6 + `frontend`/`auth`/`agent-api`;
    сети `edge`/`internal` (10.42.0.0/24, Envoy 10.42.0.10)/default/telemetry; только `127.0.0.1:${GATEWAY_PORT}:8088`;
    `SERVICE_BIND_PRIVATE_NET`; `FORWARDED_ALLOW_IPS`; healthchecks; `make infra-gateway-up/down` (+ `--profile gateway` в `infra-down`).
  - **Task 2:** `infra/gateway/envoy.yaml` — allow-list маршрутов (R9), `jwt_authn` (cookie `auth_token`, `remote_jwks`,
    `issuer`/`audiences` из Settings, default-deny), strip-list R4, timeout 120 s / WS 0 s / idle 300 s, JSON access-log
    без query/cookie/auth; `envoy --mode validate` в healthcheck и live-тесте.
  - **Task 3:** изоляция и bind-флаг; `Settings.service_bind_private_net`; `auth_runtime` пускает 0.0.0.0 только с флагом;
    Prometheus target `agent-api:8000`.
  - **Task 4:** `agent-api` читает cookie (приоритет над Bearer), identity-заголовки не читает; прокси frontend снят
    (адаптер `infrastructure/agent_api/`, `AGENT_API_BASE_URL`, пасс-тру-тесты удалены), форма входа нативная; OpenAPI 1.2.0.
  - **Task 5:** канон — ADR-012 v1.3, ADR-005 v1.9, ADR-010 v1.5, security §2/§5, c4-l2 v2.5, observability v1.11,
    prd/PRODUCT/ARCHITECTURE, AGENTS.md:150, BL-047 закрыт (вопрос 3), BL-076/077/078.
  - **Коммиты:** `04213a9` (дверь/compose), `89eeea2` (cookie/прокси/тесты/контракт), `23dba4f` (канон/беклог).
  - **Проверки:** `make check` EXIT=0 — 1182 passed, 4 skipped (после двух фикс-волн ревью);
    `uv run pytest src/tests/integration/test_gateway.py -q` — 12 passed; статический контракт — 15 тестов.
  - **Ревью-волна (BASE `d75a8d7`..HEAD `23dba4f`, «With fixes» 2C/5I/5M):** C1 access log писал query
    (`%REQ(:PATH)%`) → `%PATH(NQ)%` + тест; C2 `prefix /api/` + rewrite `/` был общим прокси
    (`/api/metrics` → `/metrics`, `/api/readyz` → `/readyz`) → `path_separated_prefix /api/ask`
    (+ rewrite `/ask`, то же в правиле jwt_authn) + live 404; I3 issuer/audience/cookie были
    захардкожены → entrypoint рендерит шаблон из AUTH_* compose, тест сверки с Settings;
    I4 канон про bind-guard приведён к факту; I5 OpenAPI `cookieAuth` объявлен; I6 AGENTS.md —
    снят прокси; I7 dummy `from_headers` убран (from_cookies сам гасит дефолты), live валидный
    Bearer/`?access_token=` без cookie → 401; Minors 8–11 закрыты, non-root → BL-078.
    Фикс-коммит `18b40b3`; повторный `make check` 1180 passed, live 12 passed.
  - **Re-review-2 (BASE `18b40b3`..HEAD):** новый Critical — entrypoint запускался напрямую,
    bind-mount на Linux сохраняет 100644 (Docker Desktop маскирует права) → `["/bin/sh",
    "…/gateway-entrypoint.sh"]` + тест формы entrypoint; Important — канон всё ещё говорил
    «`jwt_authn` на `/api/*`» → `/api/ask` (и `/api/ask/*`) в security/ADR-005/012, c4-l2,
    ARCHITECTURE, PRODUCT; тест исполняет реальный скрипт через `sh` (валидные значения,
    `evil|value`/`x&y`/пусто → exit 1 без эха). Minors: env-резолвинг в тесте, плейсхолдер
    audience, значения access-log, имя cookie из env в live, openapi-формулировка cookie,
    401→`/login` покрыт тестом. Фикс-коммит `bfda6fa`; `make check` 1182 passed, live 12 passed.
  - **Layer 3 (живой прогон через дверь):** login 303 → cookie; `POST /api/ask` SSE → 10 status + `result done`
    (SQL COUNT+JOIN, ответ «В базе всего 1000 заказов»), 18.8 s; clarify-поток → `clarify` с thread_id → resume 200
    (FSM продолжил, повторное уточнение — поведение локальной модели); WebSocket `/_nicegui_ws/` 16 s с pong; с хоста
    SSE стримится сразу (проверено `http.client`-трассой), 33 кадра.
- Отклонения от плана:
  - `api/ask` через `httpx` с хоста в первом ручном прогоне дал `ReadError` на 15 s — воспроизведено только клиентом
    (`http.client` и curl-трасса показывают немедленный стрим; Envoy `duration` 14.7 s, `DC` — закрыл клиент);
    это артефакт клиента/окружения, не конфигурации; в отчёт — как наблюдение, хвост BL-077 (живой echo-тест).
  - Форма входа: вместо HTML-строки — NiceGUI-элементы (`ui.element("form")`/`input`/`button`), чтобы тест мог обойти
    дерево клиента (SSR не содержит DOM страницы).
  - `identity_token` в auth-режиме падал на `None` без cookie (500 вместо 303) — исправлено до live-прогона, покрыто тестом страницы.
  - Маршрут к agent-api сужен до `/api/ask` (R9 называл `/api/`): ревью показало, что `prefix /api/`
    с rewrite `/` открывал `/api/metrics`, `/api/livez`, `/api/readyz` — принят `path_separated_prefix`;
    контракт (`/api/ask`, `/api/ask/{id}/resume`) не изменился.
  - `issuer`/`audience`/имя cookie в `envoy.yaml` — плейсхолдеры, рендерит entrypoint контейнера
    (`infra/gateway/docker-entrypoint.sh`), чтобы не было дрейфа с AUTH_* auth/agent-api.
- Перенесено в другие сессии:
  - BL-076 — multi-key JWKS и процедура ротации; BL-077 — живой SSE-echo overlay, метрики Envoy, x-request-id↔trace_id,
    тело 401 двери; BL-078 — Secure-cookie за TLS, bind-guard agent-api, dev-вход в compose. Сводный синк канона — S56.
