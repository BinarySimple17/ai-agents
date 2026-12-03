# S54 — Envoy: дверь прод-контура (BL-047, этап 4)

Этап: V5 (ДЗ-06 «Контроль качества») · окно 18–22.12.2026 | Владелец: агент | Зависимости: S51, S52, S53 | Оценка: 1 | Статус: ◐ в работе (старт 2026-12-03)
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

- [ ] Через дверь доступны только `/`, `/login`, `/auth/login`, `/auth/logout`, `/auth/dev`, `/_nicegui/…`, `/_nicegui_ws/…`, `/api/*`; `/metrics`, `/livez`, `/readyz`, `/auth/jwks.json`, `/auth/livez` и прочее снаружи → 404
- [ ] `/api/ask` без cookie, с чужим токеном или Bearer-only → 401 от гейтвея, до `agent-api` (в трейсе агента запроса нет)
- [ ] С действующим cookie вопрос через дверь даёт SSE-ответ; clarify и resume работают через дверь (Layer 3)
- [ ] Подставленный клиентом identity-заголовок не влияет на identity (без cookie — 401; с cookie — identity = `sub` токена); подмена `X-Forwarded-For` не меняет IP-бакет auth
- [ ] SSE и WebSocket не обрываются на длине прогона (≥ 90 s): route timeout 120 s, WS 0 s, `stream_idle_timeout` 300 s; живой прогон — Layer 3
- [ ] Порты `frontend`, `auth`, `agent-api` и admin Envoy с хоста недоступны
- [ ] Пункты BL-047 вопрос 3 закрыты ссылками на документацию `v1.39.6`
- [ ] `make verify-feature F=feat-031` PASS (state=passing, evidence записан); `make check` EXIT=0
- [ ] Фичи закрыты или переданы: сессия-«закрывает» — все свои фичи в state=passing с evidence (`make verify-feature F=<id>` для каждой); сессия-«продолжает» — фича остаётся active с allowlist (`bash scripts/clean-state-check.sh . <id>`), продолжение зафиксировано в `progress.md`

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
- REVIEW-GATE: [✅ <Ready to merge? вердикт> + <BASE7>..<HEAD7> | N/A — <причина>]

## Отчёт по сессии (заполняется по факту)

- Сделано:
  - [Task: что реально сделано, коммиты, число тестов/ассертов, live-прогон]
- Отклонения от плана:
  - [что сделали не так, как в задаче, и почему; каждое отклонение — осознанное]
- Перенесено в другие сессии:
  - [ID сессии — что перенесено и почему; если в беклог — BL-NN-файл в solution/backlog/ (см. backlog/README.md)]
